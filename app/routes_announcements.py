# -*- coding: utf-8 -*-
"""公告 API(T09):發布、有效公告、逐人已讀。

用途: 讓 `announcer` 發布一則對多人的公告;讓任何 `reader` 看到目前有效的
      公告,並標記**自己**讀過。
副作用: 發布會 INSERT 一列 `announcement`;標已讀會 INSERT 一列
      `announcement_read`(冪等)。

🔴 **三條紅線在本模組的落點:**

1. **身分不信前端** —— `author_sub` 一律自 token 取得。
   請求模型裡**根本沒有** `author_sub` 這個欄位(Pydantic 預設 `extra="ignore"`),
   所以不是「收下來再忽略」,是**沒有任何一條路徑讀得到它**。
   ⚠ 刻意不用 `extra="forbid"`:那會讓 API 反過來告訴呼叫方
   「這個欄位名存在」,等於幫人列出可以試的欄位。

2. **零人名** —— 回應**不含 `author_sub`、不含任何姓名**(契約 §4.2a L1;
   DI-3「同儕可見的顯示名稱」portal 尚未裁決)。與 T08 `_serialize` 同一條。
   公告的作者是一個**人**,而訊息階段一全是系統發的 —— 也就是說,
   公告才是這條紅線第一次真的有人名可以洩漏的地方。

3. **內容不進 log** —— log 只記公告 id、`sub`、事件類型。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select

from app.templating import make_templates, nav_context
from app.authz import (
    CAP_PUBLISH_ANNOUNCEMENT,
    CAP_READ_OWN,
    require_capability,
)
from app.csrf import csrf_token_for, require_csrf
from app import announce_email
from app.announce_email import (
    AlreadySent,
    DuplicateSubmit,
    check_email_quota,
    deliver_in_background,
    mail_config,
    scope_label,
    select_recipients,
    start_run,
)
from app.direct import lock_quota
from app.db import session_scope
from app.directory import last_sync
from app.models import AUDIENCE_ALL, AUDIENCES, Announcement, AnnouncementEmailRun
from app.oidc import log_event
from app.deps import resolve_session
from app.repo import (
    create_announcement,
    list_active_announcements,
    mark_announcement_read,
)
from app.validation import (
    IDEMPOTENCY_KEY_RE,
    BadRequest,
    NotFound,
    iso_utc,
    parse_aware_datetime,
    require_choice,
    require_text,
)

# 對應 `Announcement.title` 的欄寬。🔴 超長必須在這裡擋掉:
# PostgreSQL 會報錯(500),而 SQLite 直接無視 —— 也就是本機測試綠、上線 500。
TITLE_MAX = 255

# 🔴 表單的 `datetime-local` **不帶時區**,而 `parse_aware_datetime` 拒收不帶時區的值。
#    這裡用**固定位移 +08:00** 把表單值補成有時區的值,而頁面上明寫「台北時間」。
#    ⚠ **這不是放寬 T09 的規則**:API 拒收是因為「呼叫方可能在任何時區,我方無從得知」;
#    表單可以補是因為「頁面已經告訴使用者這個欄位是什麼時區」—— 宣告不是猜。
#    ⚠ 用固定位移而非 `ZoneInfo("Asia/Taipei")`:台灣**沒有日光節約**,兩者恆等,
#    而固定位移不依賴 tzdata。🔴 換到有 DST 的時區時這個寫法會錯,屆時必須改成 ZoneInfo。
FORM_TZ = timezone(timedelta(hours=8))
FORM_TZ_LABEL = "台北時間(UTC+8)"

# T35d:勾了「同時寄 Email」的公告,生效時間最多只能比現在晚這麼多(表單填寫與兩邊時鐘差的寬限)。
# 🔴 本服務沒有排程器:排在未來的公告若也勾寄信,信會在**發布當下**寄出,而公告要到之後才看得到 ——
#    收件人點信裡的連結會找不到那則公告。所以直接 400(計畫書 §3.1 ③)。
SCHEDULE_GRACE = timedelta(seconds=60)
# 名冊超過這麼多天沒同步,發布頁提醒(計畫書 §3.7 緩解 1:信箱與部門是名冊副本,有空窗期)
STALE_SYNC_DAYS = 7
# T35e 複驗 F1:缺送出代碼時給人看的話(表單與 API 各一句;錯誤代碼相同)
KEY_HINT_FORM = "這張表單少了送出代碼(可能是開太久或從別處複製);請重新整理頁面再送"
KEY_HINT_API = "勾寄 Email 時必須帶 Idempotency-Key:1–128 個可見 ASCII 字元,每次發布一把,重送時沿用同一把"


class PublishRequest(BaseModel):
    """發布公告的請求。

    🔴 **沒有 `author_sub` 欄位**,見模組檔頭第 1 條。
    ⚠ 時間一律是**帶時區的 ISO 8601 字串**(例 `2026-08-30T02:00:00+08:00`),
      不是 datetime 型別 —— 交給 Pydantic 解析的話,不帶時區的值會被
      安靜地收成 naive datetime,而那正是我方要擋的東西
      (見 `app/validation.py::parse_aware_datetime`)。
    """

    model_config = ConfigDict(extra="ignore")

    title: str = ""
    body: str = ""
    audience: str = AUDIENCE_ALL
    starts_at: str | None = None
    ends_at: str | None = None
    # T35d:同時寄 Email(只寄 CB、HY)。🔴 `StrictBool`:只有 JSON 的 true / false 算數,
    #    `"yes"`、`"false"`、`1` 一律 422 —— 寬鬆轉型會讓字串 `"false"` 被當成「要寄」。
    send_email: StrictBool = False


def serialize_announcement(ann, is_read: bool) -> dict:
    """把一則公告轉成回應/模板用的 dict。

    參數: ann — Announcement;is_read — **這個人**讀過沒
    回傳: dict
    副作用: 無

    🔴 **刻意不輸出 `author_sub`,也不輸出任何姓名。**
       契約 §4.2a L1 禁止顯示名稱出現在一般使用者可見頁面,而 DI-3 未裁決。
       連 `author_sub` 都不給的理由與 T08 的 `sender_sub` 相同:
       欄位一旦存在,前端就會拿它去查姓名,那就繞過了裁決。
    """
    return {
        "id": str(ann.id),
        "title": ann.title,
        "body": ann.body,
        # 🔴 一律經 `iso_utc` 輸出:我方拒收不帶時區的**輸入**,
        #    那就不能吐出不帶時區的**輸出**(見 `app/validation.py::iso_utc`)。
        "starts_at": iso_utc(ann.starts_at),
        "ends_at": iso_utc(ann.ends_at),
        "is_read": is_read,
        "created_at": iso_utc(ann.created_at),
    }


def _validate_and_create(
    *, author_sub: str, title: str, body: str, audience: str,
    starts_at_raw: str | None, ends_at_raw: str | None,
    send_email: bool = False, mail=None,
    submit_key: str | None = None, key_hint: str = KEY_HINT_API,
) -> tuple[str, int | None]:
    """驗值 → 建立公告(+ 寄送紀錄)→ 回傳 id。**API 與表單共用這一條路。**

    參數: `*_raw` 為**帶時區**的 ISO 8601 字串(表單那邊已先補上位移);
          send_email — 發布人勾了「同時寄 Email」;mail — `mail_config()` 通過的設定,沒設定為 None;
          submit_key — 送出代碼(表單的一次性 UUID / API 的 `Idempotency-Key`;勾寄信時必填);
          key_hint — 缺送出代碼時的說明(表單與 API 各一句)
    回傳: (新公告的 id 字串, 寄送紀錄 id 或 None)
    副作用: INSERT 一列 `announcement`;勾選時**同一個交易**再 INSERT 一列 `announcement_email_run`
    錯誤: 任何值不合法 → BadRequest(400),且**不寫入任何東西**;
          同一個人、同一個送出代碼第二次 → DuplicateSubmit(**整筆回滾,公告也不建**;T35e 複驗 F1)

    🔴 T35d:寄送紀錄與公告同一次 commit。分兩次的話,中間任何一步失敗會留下
       「有公告、沒紀錄」(沒寄而發布人以為寄了)或「有紀錄、沒公告」兩種半套狀態。

    🔴 **抽成一處而不是各寫一份。** 兩份各驗一半的話,兩邊遲早會漂移,
       而**漂移之後寬的那一邊贏** —— 攻擊者只會走那一邊。
    🔴 所有驗證都在 INSERT 之前。順序反過來的話,400 的回應旁邊
       已經留下一列公告,而下一個查詢就會把它端出來。
    """
    safe_title = require_text(title, field="title", max_length=TITLE_MAX)
    safe_body = require_text(body, field="body", max_length=20000)
    safe_audience = require_choice(audience, field="audience", allowed=AUDIENCES)

    starts_at = parse_aware_datetime(starts_at_raw, field="starts_at") if starts_at_raw else None
    ends_at = parse_aware_datetime(ends_at_raw, field="ends_at") if ends_at_raw else None
    now = datetime.now(timezone.utc)
    if starts_at is None:
        # 沒給就是「現在起生效」。用資料庫預設會讓 starts_at 與比對用的
        # 「現在」來自兩個不同的時鐘,而差幾毫秒的症狀是**剛發布的公告
        # 第一次重新整理看不到**。
        starts_at = now
    if ends_at is not None and ends_at <= starts_at:
        raise BadRequest("invalid_window", "失效時間必須晚於生效時間")
    if send_email:
        # 🔴 誠實標示紅線:沒設定就 400,不收下公告再「靜靜地不寄」
        if mail is None:
            raise BadRequest("email_not_configured", "Email 未設定,無法同時寄 Email;請拿掉勾選再發布")
        if starts_at > now + SCHEDULE_GRACE:
            raise BadRequest("scheduled_email",
                             "排程公告不能同時寄 Email(本服務沒有排程器);請拿掉勾選,或把生效時間留空")
        # 🔴 T35e 複驗 F5:失效時間已過的公告站內永遠看不到,信卻照寄 —— 收件人點連結什麼都找不到
        if ends_at is not None and ends_at <= now:
            raise BadRequest("expired_email",
                             "失效時間已經過了:站內看不到這則公告,信卻會寄出;請改失效時間或拿掉勾選")
        if not submit_key or not IDEMPOTENCY_KEY_RE.fullmatch(submit_key):
            raise BadRequest("missing_submit_key", key_hint)

    try:
        with session_scope() as session:
            if send_email:
                # 🔴 T35e 複驗 F1 + D1,順序是刻意的:
                #   ① 先取這個人的鎖(PostgreSQL;同一個人的兩個請求排隊,第二個看得到第一個寫的列);
                #   ② 查送出代碼 —— 連點兩下的第二下在這裡就停,**連公告都不建**;
                #   ③ 再數額度 —— 放在 ② 之後:第 3 則連點兩下,第二下該導到第一下的狀態頁,不是「額度用完」。
                lock_quota(session, kind="announce_email", sub=author_sub)
                first = announce_email.find_submission(session, actor_sub=author_sub, submit_key=submit_key)
                if first is not None:
                    raise DuplicateSubmit(first)
                check_email_quota(session, actor_sub=author_sub, now=now)
            row = create_announcement(
                session,
                author_sub=author_sub,      # 🔴 來自 token,不是 payload / 表單
                title=safe_title,
                body=safe_body,
                starts_at=starts_at,
                ends_at=ends_at,
                audience=safe_audience,
            )
            run_id = None
            if send_email:
                run_id = start_run(session, announcement_id=row.id, actor_sub=author_sub, now=now,
                                   submit_key=submit_key)
            return str(row.id), run_id
    except AlreadySent:
        # UNIQUE(actor_sub, submit_key)撞到:兩個請求都過了 ②(鎖沒排到隊,例如 SQLite)。
        # 交易已整筆回滾(公告也沒了);回頭查第一次那則。查不到 = 撞的是別的 UNIQUE,是程式錯 → 500
        with session_scope() as session:
            first = announce_email.find_submission(session, actor_sub=author_sub, submit_key=submit_key)
        if first is None:
            raise
        raise DuplicateSubmit(first) from None


def _mail_of(settings):
    """`.env` 的四個 SMTP 變數 → `MailConfig`;沒設定或不合格回 None(原因在啟動時已 log)。"""
    mail, _reason = mail_config(host=settings.smtp_host, port=settings.smtp_port,
                                from_addr=settings.smtp_from, helo=settings.smtp_helo)
    return mail


def _schedule_delivery(background: BackgroundTasks, request: Request, *, settings, mail, run_id: int) -> None:
    """把寄信排進背景工作(回應送出之後才跑;那時公告與寄送紀錄都已 commit)。

    副作用: 無(只排工作)。`smtp_factory` 取 `app.state` 上的(測試注入假 SMTP),沒有就用預設的 smtplib。
    ⚠ 信裡的連結用 `public_base_url`(對外網址),不用 `request.base_url` —— 後者在 gateway 之後是內部位址。
    """
    base = settings.public_base_url.rstrip("/") + settings.base_path.rstrip("/")
    background.add_task(
        deliver_in_background, run_id, mail=mail, link=f"{base}/", settings_link=f"{base}/settings",
        smtp_factory=getattr(request.app.state, "smtp_factory", None),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    """資料庫取回的時間視為 UTC(SQLite 不存時區;寫入端一律 UTC,與 `iso_utc` 同一個慣例)。"""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _email_panel(mail) -> dict:
    """發布頁勾選框旁的資訊:能不能寄、會寄幾人、名冊何時同步、是否太久沒同步。

    副作用: 只讀資料庫
    🔴 人數用 `select_recipients()` 算 —— 與真正寄的時候**同一個函式**,不另寫一份計數
       (兩份會漂移,而頁面上的數字就會和實際寄出的對不上)。只回人數,**不回任何信箱**。
    """
    with session_scope() as s:
        count = len(select_recipients(s).addresses)
        run = last_sync(s)
        synced_at = _as_utc(run.synced_at) if run is not None else None
    stale_days = None
    if synced_at is not None:
        age = datetime.now(timezone.utc) - synced_at
        if age > timedelta(days=STALE_SYNC_DAYS):
            stale_days = age.days
    return {"ready": mail is not None, "recipients": count, "synced_at": synced_at,
            "stale_days": stale_days, "scope_label": scope_label(),
            # T35e 複驗 D1:頁面上的上限數字取常數,不在模板寫死
            "per_window": announce_email.EMAIL_ANNOUNCEMENTS_PER_WINDOW}


def _form_time_to_iso(value: str | None) -> str | None:
    """把 `datetime-local` 的值(不帶時區)補上表單宣告的位移。

    參數: value — 例 `2026-08-30T02:00`(可為 None / 空字串)
    回傳: 例 `2026-08-30T02:00+08:00`;沒給則 None
    副作用: 無

    🔴 **這裡是「補上宣告的時區」,不是「猜時區」。**
       頁面上明寫這兩個欄位是台北時間(見 `announcement_new.html`),
       所以補位移是把使用者已知的事寫成機器讀得懂的形式。
       ⚠ 對照 `parse_aware_datetime`:它拒收不帶時區的輸入,因為**API 的呼叫方
       可能在任何時區,我方無從得知**。兩者不衝突 —— 差別在「有沒有告知」。
    ⚠ 格式錯的值**原封往下丟**,讓 `parse_aware_datetime` 去回一致的 400
       —— 在這裡先擋一次會多出一種訊息不同的錯誤。
    """
    if not value or not value.strip():
        return None
    # 位移由 `FORM_TZ` 算出,不寫死字面 "+08:00" —— 兩個地方寫同一件事的話,
    # 改了一個而忘記另一個不會有錯誤訊息,只會差幾小時。
    offset = datetime(2000, 1, 1, tzinfo=FORM_TZ).strftime("%z")   # "+0800"
    return f"{value.strip()}{offset[:3]}:{offset[3:]}"


def _uuid_or_none(value: str | None) -> str | None:
    """表單的送出代碼 → 標準寫法的 UUID 字串;不是 UUID 就 None。"""
    try:
        return str(uuid.UUID(value)) if value else None
    except ValueError:
        return None


def build_announcements_router(*, settings) -> APIRouter:
    """建立公告路由。

    參數: settings — Settings 快照(T35d:SMTP 設定與對外網址)
    回傳: APIRouter(呼叫方負責加 `/inbox` 前綴)
    副作用: 無(只組 router)
    """
    router = APIRouter(prefix="/api/v1", tags=["announcements"])
    mail = _mail_of(settings)

    @router.post(
        "/announcements", status_code=201,
        responses={409: {"description": "勾寄 Email、且同一把 Idempotency-Key 已用過:不建第二則、不寄第二次;"
                                        "回 `{\"error\": \"duplicate_submit\", \"id\": 第一次那則的 id}`"}},
    )
    def publish(
        payload: PublishRequest,
        request: Request,
        background: BackgroundTasks,
        identity=Depends(require_capability(CAP_PUBLISH_ANNOUNCEMENT)),
        # T35e 複驗 F1:勾寄 Email 時必填(重試時沿用同一把);沒勾時不讀
        idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    ):
        """發布一則公告。

        能力: `publish_announcement`(**`reader` 沒有** —— DEC-16 條件 C1 的邊界)
        回傳: 201 `{"id": ...}`
        錯誤: 無此能力 → 403;值不合法 → 400
        副作用: INSERT 一列 `announcement`

        🔴 **所有驗證都在 INSERT 之前**。順序反過來(先寫再驗)的話,
           400 的回應旁邊已經留下一列公告,而下一個查詢就會把它端出來 ——
           而測試若只斷言狀態碼,那個實作是綠的
           (`test_reader_cannot_publish_and_writes_nothing` 因此要數列數)。

        🔴 `ends_at <= starts_at` 一律 400。不擋的話發布會回 201、資料也進去了,
           而那則公告**永遠不會出現** —— 發布者沒有任何線索知道
           自己按的按鈕沒有作用。
        """
        sub, _roles = identity
        # 🔴 與表單走**同一條**驗證+建立路徑(`_validate_and_create`)。
        #    各寫一份的話兩邊會漂移,而**漂移之後寬的那一邊贏**。
        try:
            announcement_id, run_id = _validate_and_create(
                author_sub=sub, title=payload.title, body=payload.body,
                audience=payload.audience,
                starts_at_raw=payload.starts_at, ends_at_raw=payload.ends_at,
                send_email=payload.send_email, mail=mail,
                submit_key=idempotency_key, key_hint=KEY_HINT_API,
            )
        except DuplicateSubmit as dup:
            # 🔴 409 而不是回放 201:回放的話呼叫方以為又發了一則。告訴他第一次那則是哪一則就好。
            log_event("announcement_duplicate_submit", sub=sub, announcement_id=str(dup.announcement_id))
            return JSONResponse({"error": "duplicate_submit", "id": str(dup.announcement_id)}, status_code=409)
        # log 只記 id、sub、事件類型 —— 🔴 標題與內容**不進 log**(本專案紅線)
        log_event("announcement_published", sub=sub, announcement_id=announcement_id)
        if run_id is None:
            return {"id": announcement_id}
        _schedule_delivery(background, request, settings=settings, mail=mail, run_id=run_id)
        # 「sending」= 已排進背景;結果看狀態頁(數字在寄完時寫回)
        return {"id": announcement_id, "email": "sending"}

    @router.get("/announcements/active")
    def active(identity=Depends(require_capability(CAP_READ_OWN))):
        """目前有效的公告,附**我**讀過沒。

        能力: `read_own`(核可範圍明列「看有效公告」)
        回傳: `{"items": [...], "unread": N}`
        副作用: 無(只讀)

        ⚠ `unread` 由同一次查詢的結果算出,**不另發一次 count 查詢**:
          兩個查詢會在兩個時間點跑,而清單與數字對不起來的畫面
          (「1 未讀」但清單裡每一則都已讀)看起來像資料庫壞掉。
        """
        sub, _roles = identity
        with session_scope() as session:
            rows = list_active_announcements(session, user_sub=sub)
            items = [serialize_announcement(a, read) for a, read in rows]
        return {"items": items, "unread": sum(1 for i in items if not i["is_read"])}

    @router.post("/announcements/{announcement_id}/read")
    def mark_read(
        announcement_id: str, identity=Depends(require_capability(CAP_READ_OWN))
    ):
        """標記**自己**讀過某則公告(冪等)。

        能力: `read_own`
        回傳: `{"id": ..., "read_at": ...}`
        錯誤: 公告不存在 → **404**
        副作用: 首次呼叫 INSERT 一列 `announcement_read`;第二次什麼都不做

        ⚠ 為什麼是 404,而訊息的同一種情況是 403:
          差別在**有沒有歸屬要保護**。訊息有(「這是不是你的」),
          回 404 會洩漏「這個 id 存在」;公告對所有人都可見,沒有歸屬,
          此時 403 反而會讓人以為是自己權限不足,查錯方向。

        🔴 寫入的 `user_sub` 一律是 token 的 `sub`,路徑與 body 都不參與。
        """
        sub, _roles = identity
        try:
            aid = uuid.UUID(announcement_id)
        except ValueError:
            raise NotFound("公告不存在")
        with session_scope() as session:
            row = mark_announcement_read(session, announcement_id=aid, user_sub=sub)
            if row is None:
                raise NotFound("公告不存在")
            read_at = iso_utc(row.read_at)
        log_event("announcement_read", sub=sub, announcement_id=str(aid))
        return {"id": str(aid), "read_at": read_at}

    return router



# 表單錯誤訊息用的欄位中文標籤。⚠ 只在**表單**這一層換 —— 見 `submit` 的註釋。
_FIELD_LABELS = {
    "title": "標題",
    "body": "內容",
    "starts_at": "生效時間",
    "ends_at": "失效時間",
    "audience": "收件範圍",
}


def _humanize(detail: str) -> str:
    """把驗證訊息裡的欄位名換成中文標籤。

    參數: detail — 例 `title 不得為空`
    回傳: 例 `標題 不得為空`
    副作用: 無
    ⚠ 只換**開頭**那個欄位名(訊息一律以欄位名開頭),避免把內容裡
      恰好同名的字一起換掉。
    """
    for name, label in _FIELD_LABELS.items():
        if detail.startswith(name):
            return label + detail[len(name):]
    return detail

def build_publish_page_router(*, settings) -> APIRouter:
    """公告發布頁(T09b):`GET` 表單 + `POST` 送出。

    參數: settings — Settings 快照(取 `base_path`)
    回傳: APIRouter(呼叫方負責加 `/inbox` 前綴)
    副作用: 無(只組 router)

    🔴 **與 API 分開成兩個 router 是刻意的:** API 在 `/api/v1` 之下、回 JSON、
       用 `Idempotency` 之類的機器語彙;這一頁回 HTML、有 CSRF、有可讀的錯誤訊息。
       混在一起的話「表單的 400」與「API 的 400」會被同一段程式處理,
       而其中一邊遲早會拿到不適合它的回應形狀。

    🔴 **這是本專案第一個 POST 表單,所以 CSRF 在這裡第一次成為必要。**
       在此之前所有 POST 都是 JSON API(跨站表單送不出 `application/json`)。
       `<form>` 一出現,任何網站都能指向我方端點。
    """
    router = APIRouter(tags=["announcements-ui"])
    # T08c:共用的模板環境(`taipei` 過濾器只在 app/templating.py 登記一次)
    templates = make_templates()
    # T35d:SMTP 設定在建 router 時檢查一次(設定是行程啟動時的快照,不會中途改變)
    mail = _mail_of(settings)

    def _render(request, *, sub: str, roles, form: dict, error: str | None, status: int = 200):
        """算繪表單。

        🔴 `form` 一律回填使用者剛才填的值。清空表單等於叫他重打一次,
           而公告內容通常是一段字 —— 那是「錯誤處理把事情弄得更糟」。
        """
        return templates.TemplateResponse(
            request=request,
            name="announcement_new.html",
            status_code=status,
            context={
                "base_path": settings.base_path,
                # T10b:改用共用的 `csrf_token_for`(與後台同一條路)
                "csrf_token": csrf_token_for(request),
                "form": form,
                "error": error,
                # 🔴 顯示本人的 `sub` 而非姓名(§4.2a L1、DI-3 未裁決)
                "sub": sub,
                # T35d:勾選框旁的人數與名冊同步時間(只有數字,沒有信箱)
                "email": _email_panel(mail),
                # T35e 複驗 F1:一次性送出代碼。每次算繪一個新的 —— 400 重新算繪時舊的那個沒被用掉,
                #   換新的也無妨;連點兩下、瀏覽器重送同一張表單則帶著同一個 → 只寄一次。
                #   ⚠ 按上一頁後瀏覽器若重新向伺服器要表單(本頁 no-store),那是新代碼 = 新的一次送出;
                #     這個情況不擋,由 D1 額度(每人每 24 小時 3 則)限住損害(T35e dev-log〈遺留〉)。
                "submit_key": str(uuid.uuid4()),
                # T08c:導覽列依能力顯示入口
                **nav_context(roles, active="publish"),
            },
            headers={"Cache-Control": "no-store"},
        )

    # 🔴 `send_email` 預設 False:勾選框預設不勾(計畫書 §3.1 ①)
    _EMPTY = {"title": "", "body": "", "starts_at": "", "ends_at": "", "send_email": False}

    @router.get("/announcements/new", include_in_schema=False, response_class=HTMLResponse)
    def new_form(
        request: Request,
        identity=Depends(require_capability(CAP_PUBLISH_ANNOUNCEMENT)),
    ):
        """發布表單。

        能力: `publish_announcement` —— **`reader` 得到 403,不是 200 空表單**。
        🔴 回 200 空表單的話,他填完送出才被拒,而白費的那次輸入不會回來。
        """
        sub, roles = identity
        return _render(request, sub=sub, roles=roles, form=dict(_EMPTY), error=None)

    @router.post("/announcements/new", include_in_schema=False)
    def submit(
        request: Request,
        background: BackgroundTasks,
        title: str = Form(""),
        body: str = Form(""),
        audience: str = Form(AUDIENCE_ALL),
        starts_at: str = Form(""),
        ends_at: str = Form(""),
        # T35d:勾選框送 `on`;沒勾(或停用)瀏覽器不送這個欄位。🔴 只有 `on` 算勾,其他值一律當沒勾
        send_email: str = Form(""),
        # T35e 複驗 F1:表單算繪時發的一次性代碼(hidden)。只在勾寄信時用
        submit_key: str = Form(""),
        _csrf=Depends(require_csrf),
        identity=Depends(require_capability(CAP_PUBLISH_ANNOUNCEMENT)),
    ):
        """送出表單。

        回傳: 成功 **303** 導回 `/inbox/`(讓他當場看到自己發的那則)
        錯誤: CSRF 不符 → **403**;值不合法 → **400 且重新算繪表單**
        副作用: 成功時 INSERT 一列 `announcement`

        🔴 **CSRF 先驗,而且驗在任何寫入之前。** 順序反過來的話,
           403 的回應旁邊那則公告已經廣播給全公司了。
        🔴 為什麼成功是 **303 而不是 200**:POST 之後留在 POST 的結果頁上,
           使用者按重新整理就會**再發一則**。303 讓瀏覽器改用 GET 重新載入。
        """
        sub, roles = identity
        # 🔴 CSRF 由 `Depends(require_csrf)` 在**進到這裡之前**驗完(T10b)。
        #    原本寫在這裡的手動比對已移除 —— 手寫的版本只保護了「有人想到的」
        #    那個表單,而角色後台那兩個從 T05 就沒有(見 T10b dev-log)。
        want_mail = send_email == "on"
        filled = {
            "title": title, "body": body,
            "starts_at": starts_at, "ends_at": ends_at,
            # 400 重新算繪時保留勾選:否則他改完時間再送,信就默默不寄了
            "send_email": want_mail,
        }
        try:
            announcement_id, run_id = _validate_and_create(
                author_sub=sub, title=title, body=body, audience=audience,
                starts_at_raw=_form_time_to_iso(starts_at),
                ends_at_raw=_form_time_to_iso(ends_at),
                send_email=want_mail, mail=mail,
                # 表單發的一定是 UUID;不是 UUID 就是被改過或壞了 → 當成沒帶(400,請他重新整理)
                submit_key=_uuid_or_none(submit_key), key_hint=KEY_HINT_FORM,
            )
        except DuplicateSubmit as dup:
            # 🔴 同一張表單送兩次(連點兩下、瀏覽器重送):不建第二則、不寄第二次,導到**第一次那則**的寄送狀態頁
            log_event("announcement_duplicate_submit", sub=sub, announcement_id=str(dup.announcement_id),
                      via="form")
            return RedirectResponse(f"{settings.base_path}/announcements/{dup.announcement_id}/email",
                                    status_code=303)
        except BadRequest as exc:
            # 🔴 具體訊息 + 回填已填的值。「發布失敗」四個字會讓使用者只能亂試。
            # ⚠ 共用的驗證函式用**欄位名**(`title` / `starts_at`)寫訊息 —— 那是給
            #   API 呼叫方看的。這一頁的讀者是人,所以在這裡換成欄位的中文標籤;
            #   不在共用函式裡改,否則 API 的錯誤訊息會變成人話而機器不好比對。
            return _render(request, sub=sub, roles=roles, form=filled,
                           error=_humanize(exc.detail), status=400)

        log_event("announcement_published", sub=sub, announcement_id=announcement_id,
                  via="form")
        if run_id is None:
            return RedirectResponse(f"{settings.base_path}/", status_code=303)
        _schedule_delivery(background, request, settings=settings, mail=mail, run_id=run_id)
        # 勾了寄信 → 導到寄送狀態頁(那裡寫著「寄送中,請稍後重新整理」)
        return RedirectResponse(f"{settings.base_path}/announcements/{announcement_id}/email",
                                status_code=303)

    @router.get("/announcements/{announcement_id}/email", include_in_schema=False,
                response_class=HTMLResponse)
    def email_status(
        request: Request,
        announcement_id: str,
        identity=Depends(require_capability(CAP_PUBLISH_ANNOUNCEMENT)),
    ):
        """公告 Email 的寄送狀態(計畫書 §3.1 ⑤)。

        能力: `publish_announcement`(`reader` 403)
        回傳: 200 HTML(`no-store`):狀態、收件人數、已寄 / 失敗 / 略過、開始與結束時間
        錯誤: id 不合法、這則公告沒寄過 Email → 404(公告本身對所有人可見,沒有歸屬要保護,同 `NotFound` 的說明)
        副作用: 無(只讀)

        🔴 只有數字:寄送紀錄表本來就不存收件人(計畫書 §3.4 ③),這一頁也不另外去名冊撈。
        ⚠ 不自動重新整理(零 JS 原則);寄送中時頁面寫「請稍後重新整理」。
        """
        sub, roles = identity
        try:
            aid = uuid.UUID(announcement_id)
        except ValueError:
            raise NotFound("找不到這則公告的寄送紀錄")
        with session_scope() as s:
            run = s.scalar(select(AnnouncementEmailRun).where(AnnouncementEmailRun.announcement_id == aid))
            if run is None:
                raise NotFound("找不到這則公告的寄送紀錄")
            ann = s.get(Announcement, aid)
            view = {
                "title": ann.title if ann is not None else "",
                "status": run.status, "recipients": run.recipients, "sent": run.sent,
                "failed": run.failed, "skipped": run.skipped,
                "started_at": run.started_at, "finished_at": run.finished_at,
            }
        return templates.TemplateResponse(
            request=request,
            name="announcement_email.html",
            context={
                "base_path": settings.base_path,
                "run": view,
                "scope_label": scope_label(),
                "sub": sub,
                **nav_context(roles, active="publish"),
            },
            headers={"Cache-Control": "no-store"},
        )

    return router
