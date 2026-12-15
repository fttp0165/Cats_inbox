# -*- coding: utf-8 -*-
"""管理員訊息查詢(T16f;憲法 v1.12 A.3 **唯一例外**;M6 計畫書 v1.2 §3.7)。

用途: 讓 `admin` 依程序查任何人的訊息(含私訊內文),每一次查詢都留下改不掉的紀錄。
副作用: `search_and_record` 寫一列稽核(只新增);其餘函式只讀。

🔴 本專案**唯一**能讀別人訊息的路徑。四條件(A.3)在本檔的落點:
   ① ~~事由必填~~ 事由由系統自動記錄(T55,憲法 v1.22)、逐次寫稽核、稽核只增不改 —— `auto_reason`、`record_query`;
      本檔(與整個 `app/`)沒有任何改 / 刪稽核表的程式碼,源碼守門釘住;PG 觸發器再擋一次(`0005`)。
   ② 條件、事由、內容不進 log —— 本檔只 log `messages_queried`(sub + 筆數);驗證失敗的錯誤訊息不回彈原值。
   ③ 公告告知 —— 不在程式裡(T17 發版檢查);寄信頁的固定提示在 T16b。
   ④ 只掛 `admin` —— `app/authz.py` 的能力表,路由以 `require_capability(CAP_AUDIT_MESSAGES)` 擋。
🔴 「先寫稽核、再給結果」:`search_and_record` 在**同一個交易**裡查詢並 flush 稽核列,
   flush 失敗就拋出、交易回滾,呼叫端拿不到結果 —— 「看到了卻沒留紀錄」不可能發生。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
import uuid
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.direct import (
    _INVISIBLE,
    RateLimited,
    _like_escape,
    image_ids_for,
    lock_quota,
    strip_invisible,
    validate_query,
)
from app.models import (
    AUDIT_REASON_MAX,
    CATEGORY_DIRECT,
    CATEGORY_SYSTEM,
    DirectoryPerson,
    Message,
    MessageImage,
    MessageQueryAudit,
)
from app.oidc import log_event
from app.validation import _CONTROL_CHARS, BadRequest, NotFound

RESULT_LIMIT = 50            # 畫面最多幾則(超過 → 請縮小條件)
SPAN_MAX_DAYS = 93           # 期間最長幾天(含頭含尾)
REASON_MIN = 10
REASON_MAX = AUDIT_REASON_MAX
PERSON_MAX = 128             # 寄件人 / 收件人欄位(帳號或 sub)
AUDIT_LIST_LIMIT = 200       # 稽核檢視最多列幾筆
QUERIES_PER_HOUR = 30        # T16d:每位管理員滾動一小時內**成功的**查詢次數上限
QUERY_WINDOW = timedelta(hours=1)
CATEGORIES = {"all": "全部", CATEGORY_SYSTEM: "系統通知", CATEGORY_DIRECT: "私訊"}

# 🔴 期間以**台北日期**解讀(與公告表單、畫面時間一致);台灣無日光節約,固定 +08:00(同 templating.TAIPEI)
_TAIPEI = timezone(timedelta(hours=8))
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass(frozen=True)
class Criteria:
    """一次查詢的條件(已驗證)。`*_raw` 是表單原樣(去頭尾空白),寫進稽核。"""

    reason: str
    sender_raw: str
    recipient_raw: str
    keyword: str
    category: str
    date_from: date
    date_to: date


def auto_reason(session: Session, actor_sub: str, now: datetime | None = None) -> str:
    """T55:由伺服器產生這次查詢的事由 ——「YYYY-MM-DD HH:MM 管理員 <帳號> 查閱」(台北時間)。

    參數: actor_sub — 查詢者(取自 token);now — 測試用,預設現在
    回傳: 事由字串(必定通過 `validate_reason`)
    為什麼(Q-20261209-1636 選 A;憲法 A.3 ① v1.22):管理員不再打字,稽核仍逐次留下誰、何時。
    🔴 表單的 `reason` 一律不採信 —— 稽核上的字不能由被稽核的人決定(同 `sender_sub` 只取 token)。
    🔴 帳號取名冊 `username`;去掉看不見與控制字元,空了就用 `sub`(共用 / 未同步名冊的人)。
       帳號寫進稽核表可以(契約 v4.0 §4.2),但**不得進 log**(A.3 ②):呼叫端只 log sub + 筆數。
    """
    when = (now or datetime.now(timezone.utc)).astimezone(_TAIPEI).strftime("%Y-%m-%d %H:%M")
    username = session.scalar(select(DirectoryPerson.username).where(DirectoryPerson.sub == actor_sub))
    # 換行、tab 也併成一個空白:稽核頁一列一行
    account = " ".join(_CONTROL_CHARS.sub("", strip_invisible(username or "")).split()) or actor_sub
    # 帳號極長時截斷,整句仍在 REASON_MAX 之內(稽核欄位長度)
    head, tail = f"{when} 管理員 ", " 查閱"
    account = account[: REASON_MAX - len(head) - len(tail)]
    return validate_reason(f"{head}{account}{tail}")


def validate_reason(text: str | None) -> str:
    """事由:去頭尾空白後最多 200 字、**看得到的字**至少 10 個;控制字元、看不見的字 → 400。

    🔴 錯誤訊息不回彈原值。
    🔴 下限數「非空白字」(T17 複驗 #3):原本數 `len`,「一 二 三 四 五」靠空白就湊得到 10;
       看不見的字(韓文填充字、U+2060 …)另由 `_INVISIBLE` 拒收 —— 兩者都會讓稽核列上的事由是空的。
    """
    t = (text or "").strip()
    if sum(1 for ch in t if not ch.isspace()) < REASON_MIN:
        raise BadRequest("reason_required", f"事由必填,至少 {REASON_MIN} 字")
    if len(t) > REASON_MAX:
        raise BadRequest("reason_too_long", f"事由最多 {REASON_MAX} 字")
    if _CONTROL_CHARS.search(t) or _INVISIBLE.search(t):
        raise BadRequest("invalid_characters", "事由含不允許的字元")
    return t


def _person_field(text: str | None) -> str:
    """寄件人 / 收件人欄位:去頭尾空白;空白回空字串;控制 / 不可見字元、超長 → 400。"""
    t = (text or "").strip()
    if not t:
        return ""
    if _CONTROL_CHARS.search(t) or _INVISIBLE.search(t):
        raise BadRequest("invalid_characters", "欄位含不允許的字元")
    if len(t) > PERSON_MAX:
        raise BadRequest("field_too_long", f"欄位超過 {PERSON_MAX} 字")
    return t


def _parse_day(text: str | None) -> date:
    t = (text or "").strip()
    if not t:
        raise BadRequest("period_required", "期間必填(起、迄)")
    if not _DATE.match(t):
        raise BadRequest("period_invalid", "日期格式應為 YYYY-MM-DD")
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise BadRequest("period_invalid", "日期不存在") from None


def validate_criteria(*, reason, sender, recipient, keyword, category, date_from, date_to) -> Criteria:
    """驗證整張表單。任何一項不合格 → 400,**不查詢、不寫稽核**(驗收 2)。

    順序:事由 → 期間 → 類別 → 三個條件。事由放第一:沒有事由的查詢連條件都不該被看。
    """
    r = validate_reason(reason)
    d1, d2 = _parse_day(date_from), _parse_day(date_to)
    if d2 < d1:
        raise BadRequest("period_invalid", "迄日不能早於起日")
    if (d2 - d1).days + 1 > SPAN_MAX_DAYS:
        raise BadRequest("period_too_long", f"期間最長 {SPAN_MAX_DAYS} 天")
    cat = (category or "all").strip()
    if cat not in CATEGORIES:
        raise BadRequest("bad_request", "類別不正確")
    s, rc = _person_field(sender), _person_field(recipient)
    kw = validate_query(keyword)            # 同 T16b 找人:≤ 64 字、拒控制 / 不可見字元
    # 🔴 三個條件至少一項:不提供「某段期間全部倒出來」(計畫書 §3.7)
    if not (s or rc or kw):
        raise BadRequest("criteria_required", "寄件人、收件人、關鍵字至少填一項")
    return Criteria(reason=r, sender_raw=s, recipient_raw=rc, keyword=kw, category=cat,
                    date_from=d1, date_to=d2)


def resolve_person(session: Session, raw: str) -> str | None:
    """帳號或 sub → sub。空字串 → None(不限)。

    依序:名冊 `username` 完全相符(不分大小寫)→ 該人的 sub;否則形狀是 UUID → 原樣當 sub
    (已離開名冊的人,舊訊息仍要查得到);都不是 → 400 `unknown_person`。
    ⚠ 同帳號多列(理論上不會)時取 sub 排序第一個 —— 帳號會改名、不可當鍵(手冊 §4.2),
      所以畫面上永遠同時顯示 sub,稽核也記換算後的 sub。
    """
    if not raw:
        return None
    sub = session.scalar(
        select(DirectoryPerson.sub)
        .where(func.lower(DirectoryPerson.username) == raw.lower())
        .order_by(DirectoryPerson.sub).limit(1))
    if sub:
        return sub
    if _UUID.match(raw):
        return raw.lower()
    raise BadRequest("unknown_person", "名冊查無此帳號;已離開名冊的人請以 sub 查詢")


def _bounds(c: Criteria) -> tuple[datetime, datetime]:
    """台北日期 [起 00:00, 迄+1 00:00) → UTC。"""
    start = datetime.combine(c.date_from, time.min, tzinfo=_TAIPEI)
    end = datetime.combine(c.date_to + timedelta(days=1), time.min, tzinfo=_TAIPEI)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _labels(session: Session, subs: set[str]) -> dict[str, dict]:
    """sub → {username, name_zh}(名冊沒有就只有 sub)。只用於顯示。"""
    if not subs:
        return {}
    rows = session.execute(
        select(DirectoryPerson.sub, DirectoryPerson.username, DirectoryPerson.name_zh,
               DirectoryPerson.org_label, DirectoryPerson.enabled)
        .where(DirectoryPerson.sub.in_(subs))).all()
    # T39:多帶部門與停用狀態(對談對象清單要顯示);只用於顯示,不當鍵、不做授權判斷
    return {r.sub: {"username": strip_invisible(r.username or ""),
                    "name_zh": strip_invisible(r.name_zh or ""),
                    "org_label": strip_invisible(r.org_label or ""),
                    "enabled": r.enabled is not False} for r in rows}


def record_query(session: Session, *, actor_sub: str, reason: str, criteria: dict,
                 shown_ids: list[str], result_count: int | None = None) -> MessageQueryAudit:
    """寫一列稽核並 flush。🔴 本函式是 `app/` 裡**唯一**構造 `MessageQueryAudit` 的地方(源碼守門)。

    參數: reason — 已驗證的事由;criteria — 這次查詢的條件(JSON;三種形狀見 `search_and_record`、
          `partners_and_record`、`thread_and_record`);shown_ids — 畫面上出現的訊息 id(依畫面順序);
          result_count — 預設 = `len(shown_ids)`;對談對象清單那一步傳「列出幾個對象」(T39)
    副作用: INSERT 一列 `message_query_audit`(flush;失敗就拋出,呼叫端拿不到結果)
    ⚠ T39 起改收 `criteria` dict(原本收 `Criteria` 物件):三種查詢共用同一個構造點,源碼守門不必放寬。
    """
    row = MessageQueryAudit(
        actor_sub=actor_sub,
        queried_at=datetime.now(timezone.utc),
        reason=reason,
        criteria=dict(criteria),
        result_count=len(shown_ids) if result_count is None else result_count,
        message_ids=list(shown_ids),
    )
    session.add(row)
    session.flush()
    return row


def check_query_rate(session: Session, *, actor_sub: str) -> None:
    """T16d:這位管理員近一小時**成功的**查詢已達 `QUERIES_PER_HOUR` → 429。

    錯誤: RateLimited(429);寫一行 log `rate_limited`(`sub` + `reason="message_queries"`)
    副作用: 讀稽核表(計數)

    為什麼要有上限:這是本專案唯一能讀別人私訊的路徑。事由與稽核管的是「事後查得到」;
    上限管的是「一個被盜用的管理員 session 在一小時內倒出大量私訊」(30 次 × 50 則)。
    為什麼數稽核表:稽核列本來就逐次寫 —— 不必另開計數表,重啟也不歸零;
    被拒的查詢(400 / 429)沒有稽核列,所以**不佔額度**(與寄信額度 T16a 同一個規則)。
    ⚠ 是對 A.3 例外的**收緊**;計畫書 §3.7 v1.5 回寫。
    """
    lock_quota(session, kind="message_query", sub=actor_sub)   # 🔴 先取鎖再數(T17 複驗 #2)
    since = datetime.now(timezone.utc) - QUERY_WINDOW
    # ⚠ 寫成 `func.count(MessageQueryAudit.id)` 而不是 `.select_from(MessageQueryAudit)`:
    #   源碼守門(`test_no_code_path_updates_or_deletes_the_audit_table`)只准這張表以欄位或 `select()` 的第一個參數出現
    # T63:開人員列表(`view=people`)的稽核列**不算**額度 —— 它只揭露「每人幾則」,不揭露跟誰、內容;
    #   若算進去,管理員來回「換一個人」幾次就查不了真正的對話。條件查詢的 criteria 沒有 view 鍵(→ NULL),
    #   所以要寫成「NULL 或不是 people」,只寫 `!=` 會把條件查詢漏算(SQL 的 NULL != 'people' 是 NULL)。
    view = MessageQueryAudit.criteria["view"].as_string()
    done = session.scalar(
        select(func.count(MessageQueryAudit.id))
        .where(MessageQueryAudit.actor_sub == actor_sub, MessageQueryAudit.queried_at >= since,
               or_(view.is_(None), view != VIEW_PEOPLE)))
    if done >= QUERIES_PER_HOUR:
        # 🔴 只記 sub 與固定代碼;條件、事由不進 log(A.3 例外條件 ②)
        log_event("rate_limited", sub=actor_sub, reason="message_queries")
        raise RateLimited("查詢太頻繁(每小時最多 30 次),請稍後再試", text_key="query_rate_limited")


def search_and_record(session: Session, *, actor_sub: str, c: Criteria) -> tuple[list[dict], bool]:
    """查詢 + 寫稽核(同一個交易)。

    回傳: (results, more) —— results 新到舊、最多 50 則;more=True 表示還有更多(請縮小條件)
    副作用: INSERT 一列稽核;log `messages_queried`(sub + 筆數)
    錯誤: 429 `rate_limited`(近一小時已滿 30 次,T16d)→ 400 `unknown_person`(寄件人 / 收件人換算不到)
          —— 兩者都**不查、不寫稽核**
    """
    check_query_rate(session, actor_sub=actor_sub)
    sender_sub = resolve_person(session, c.sender_raw)
    recipient_sub = resolve_person(session, c.recipient_raw)
    start, end = _bounds(c)

    q = select(Message).where(Message.created_at >= start, Message.created_at < end)
    if sender_sub:
        q = q.where(Message.sender_sub == sender_sub)
    if recipient_sub:
        q = q.where(Message.recipient_sub == recipient_sub)
    if c.category != "all":
        q = q.where(Message.category == c.category)
    if c.keyword:
        pattern = f"%{_like_escape(c.keyword.lower())}%"
        q = q.where(or_(func.lower(Message.subject).like(pattern, escape="\\"),
                        func.lower(Message.body).like(pattern, escape="\\")))
    # 🔴 不看 hidden_at、不看參與者是否停用:隱藏只影響當事人自己的列表,查詢要查得到(計畫書 §3.7)
    rows = list(session.scalars(q.order_by(Message.created_at.desc(), Message.id.desc())
                                .limit(RESULT_LIMIT + 1)))
    more = len(rows) > RESULT_LIMIT
    rows = rows[:RESULT_LIMIT]

    shown = [str(m.id) for m in rows]
    record_query(session, actor_sub=actor_sub, reason=c.reason, shown_ids=shown, criteria={
        "sender": c.sender_raw, "sender_sub": sender_sub,
        "recipient": c.recipient_raw, "recipient_sub": recipient_sub,
        "keyword": c.keyword, "category": c.category,
        "date_from": c.date_from.isoformat(), "date_to": c.date_to.isoformat(),
    })

    labels = _labels(session, {m.recipient_sub for m in rows} | {m.sender_sub for m in rows if m.sender_sub})
    results = [{
        "id": str(m.id),
        "created_at": m.created_at,
        "category": m.category,
        "category_label": CATEGORIES.get(m.category, m.category),
        "sender_sub": m.sender_sub,
        "sender": labels.get(m.sender_sub) if m.sender_sub else None,
        "source_app": m.source_app,
        "recipient_sub": m.recipient_sub,
        "recipient": labels.get(m.recipient_sub),
        "subject": m.subject,
        "body": m.body,
    } for m in rows]
    # 🔴 只記 sub 與筆數(A.3 例外條件 ②)
    log_event("messages_queried", sub=actor_sub, result_count=len(shown))
    return results, more


# ═══════════════════════════════════════════════════════════════════════
# T39:人 → 對談對象 → 對話(Q-20261209-1051;計畫書 `docs/plans/管理員訊息查詢改版計畫書.md` v1.1)
# ═══════════════════════════════════════════════════════════════════════
PEER_SYSTEM = "system"       # 對談對象清單裡「系統通知」那一列的值(不會與 sub 撞:sub 是 UUID / 識別字)


def _required_person(text: str | None) -> str:
    """使用者 / 對談對象欄位:必填(空白 → 400 `bad_request`),其餘規則同寄件人欄位。"""
    t = _person_field(text)
    if not t:
        raise BadRequest("bad_request", "請選一個人")
    return t


def validate_step(*, reason, user, peer=None, before=None, need_peer: bool = False):
    """驗證 T39 一個步驟的表單(不碰資料庫)。任何一項不合格 → 400,**不查、不寫稽核**。

    回傳: (reason, user_raw, peer_raw, before_uuid | None)
    順序:事由 → 人 → 游標(同 `validate_criteria`:沒有事由的查詢連條件都不該被看)。
    """
    r = validate_reason(reason)
    u = _required_person(user)
    p = _required_person(peer) if need_peer else None
    cursor = None
    if need_peer and (before or "").strip():
        try:
            cursor = uuid.UUID((before or "").strip())
        except ValueError:
            raise BadRequest("bad_request", "游標不正確") from None
    return r, u, p, cursor


def _resolve_required(session: Session, raw: str) -> str:
    """`resolve_person` 的必填版(呼叫前已驗過非空)。"""
    sub = resolve_person(session, raw)
    assert sub is not None          # _required_person 已擋掉空字串
    return sub


def _conversation(user: str, peer: str):
    """兩人之間的私訊(雙向),或 `peer=system` 時此人收到的系統通知。公告不算(全員看得到)。"""
    if peer == PEER_SYSTEM:
        return and_(Message.category == CATEGORY_SYSTEM, Message.recipient_sub == user)
    return and_(Message.category == CATEGORY_DIRECT,
                or_(and_(Message.sender_sub == user, Message.recipient_sub == peer),
                    and_(Message.sender_sub == peer, Message.recipient_sub == user)))


def partners_and_record(session: Session, *, actor_sub: str, reason: str, user_raw: str) -> tuple[str, list[dict]]:
    """對談對象清單 + 寫稽核(同一個交易)。

    回傳: (user_sub, rows) —— rows 依最後往來時間新到舊;最後一列是「系統通知」(有才列)。
          每列 {"peer", "label", "count", "last_at"};**不含任何主旨或內文**
    副作用: INSERT 一列稽核(`criteria={"view":"partners","user":sub}`、`message_ids=[]`、
            `result_count`=列出幾個對象);log `messages_queried`(sub + 筆數)
    錯誤: 429(速率)→ 400 `unknown_person` —— 都**不查、不寫稽核**

    🔴 這一步也算一次查詢:它揭露了「誰跟誰有往來」(計畫書 §2)。
    """
    check_query_rate(session, actor_sub=actor_sub)
    user = _resolve_required(session, user_raw)

    # 對方 = 這則私訊裡不是 user 的那一邊
    other = case((Message.sender_sub == user, Message.recipient_sub), else_=Message.sender_sub).label("peer")
    last_at = func.max(Message.created_at).label("last_at")
    pairs = session.execute(
        select(other, func.count(Message.id).label("n"), last_at)
        .where(Message.category == CATEGORY_DIRECT,
               or_(Message.sender_sub == user, Message.recipient_sub == user))
        .group_by(other)
        .order_by(last_at.desc(), other)).all()
    sys_n, sys_at = session.execute(
        select(func.count(Message.id), func.max(Message.created_at))
        .where(Message.category == CATEGORY_SYSTEM, Message.recipient_sub == user)).one()

    labels = _labels(session, {p.peer for p in pairs} | {user})
    rows = [{"peer": p.peer, "label": labels.get(p.peer), "count": int(p.n), "last_at": p.last_at}
            for p in pairs]
    if sys_n:
        rows.append({"peer": PEER_SYSTEM, "label": None, "count": int(sys_n), "last_at": sys_at})

    # 🔴 先寫稽核、再回結果(flush 失敗就拋出,呼叫端拿不到 rows)
    record_query(session, actor_sub=actor_sub, reason=reason, shown_ids=[], result_count=len(rows),
                 criteria={"view": "partners", "user": user})
    log_event("messages_queried", sub=actor_sub, result_count=len(rows))
    return user, rows


VIEW_PEOPLE = "people"      # T63:人員列表那一種稽核列的 criteria.view


def people_counts_and_record(session: Session, *, actor_sub: str, reason: str, subs: list[str],
                             q: str, dept: str) -> dict[str, int]:
    """人員列表的「訊息數」+ 寫稽核(同一個交易;T63,Q-20261215-1910 選 A)。

    參數: subs — 列表上**這一次**列出的人(已依找人 / 部門篩過);q、dept — 名冊條件(只進稽核表)
    回傳: {sub: 則數};則數 = 此人收到的所有訊息(私訊 + 系統通知)+ 此人寄出的私訊。
          公告不算(不是逐人一列,全員看得到);沒有訊息的人不在 dict 裡(呼叫端當 0)
    副作用: INSERT 一列稽核(`criteria={"view":"people","q","dept"}`、`message_ids=[]`、
            `result_count`=列出幾人);log `messages_queried`(sub + 筆數)
    🔴 **不檢查、也不佔**每小時額度(`check_query_rate` 排除 view=people):只揭露則數。
    🔴 先寫稽核、再回結果;q、dept 可能是人名,只進稽核表,不進 log(A.3 ②)。
    ⚠ 兩個 GROUP BY 一次算整張表(不是每人一個查詢);名冊幾百人、訊息逐人一列,走既有的收件人索引。
    """
    counts: dict[str, int] = {}
    if subs:
        wanted = list(set(subs))
        for col, extra in ((Message.recipient_sub, None),
                           (Message.sender_sub, Message.category == CATEGORY_DIRECT)):
            stmt = select(col, func.count(Message.id)).where(col.in_(wanted))
            if extra is not None:
                stmt = stmt.where(extra)
            for who, n in session.execute(stmt.group_by(col)).all():
                counts[who] = counts.get(who, 0) + int(n)
    record_query(session, actor_sub=actor_sub, reason=reason, shown_ids=[], result_count=len(subs),
                 criteria={"view": VIEW_PEOPLE, "q": q, "dept": dept})
    log_event("messages_queried", sub=actor_sub, result_count=len(subs))
    return counts


def thread_and_record(session: Session, *, actor_sub: str, reason: str, user_raw: str, peer_raw: str,
                      before: uuid.UUID | None) -> dict:
    """兩人之間的對話(或此人的系統通知)一頁 + 寫稽核(同一個交易)。

    回傳: {"user", "peer", "messages"(舊到新,最多 50), "older"(還有更早的 → True), "labels"}
    副作用: INSERT 一列稽核(`criteria={"view":"thread","user","peer","before"}`、`message_ids`=這一頁);
            log `messages_queried`(sub + 筆數)
    錯誤: 429 → 400 `unknown_person` → 400 `bad_request`(游標不屬於這段對話)—— 都**不查內容、不寫稽核**

    🔴 游標 = 上一頁最舊那則的 id;以 (created_at, id) 嚴格小於它往前翻 —— 同一時刻的多則以 id 決勝
       (與 `open_thread` 同一個排序鍵),所以換頁不重複、不漏。
    🔴 游標必須屬於**這段對話**:否則等於拿任意 id 去探別人訊息的時間點。
    """
    check_query_rate(session, actor_sub=actor_sub)
    user = _resolve_required(session, user_raw)
    peer = PEER_SYSTEM if peer_raw == PEER_SYSTEM else _resolve_required(session, peer_raw)
    cond = _conversation(user, peer)

    q = select(Message).where(cond)
    if before is not None:
        anchor = session.execute(
            select(Message.created_at, Message.id).where(cond, Message.id == before)).first()
        if anchor is None:
            raise BadRequest("bad_request", "游標不正確")
        q = q.where(or_(Message.created_at < anchor.created_at,
                        and_(Message.created_at == anchor.created_at, Message.id < anchor.id)))
    newest = list(session.scalars(q.order_by(Message.created_at.desc(), Message.id.desc())
                                  .limit(RESULT_LIMIT + 1)))
    older = len(newest) > RESULT_LIMIT
    page = list(reversed(newest[:RESULT_LIMIT]))          # 舊 → 新(與對話頁一致)
    shown = [str(m.id) for m in page]

    # 🔴 先寫稽核、再回結果
    record_query(session, actor_sub=actor_sub, reason=reason, shown_ids=shown,
                 criteria={"view": "thread", "user": user, "peer": peer,
                           "before": str(before) if before else None})
    log_event("messages_queried", sub=actor_sub, result_count=len(shown))

    subs = {user} | ({peer} if peer != PEER_SYSTEM else set())
    labels = _labels(session, subs)
    images = image_ids_for(session, shown)            # T57:有圖的那幾則 → 圖片 id(只取 id)
    messages = [{
        "id": str(m.id), "created_at": m.created_at, "sender_sub": m.sender_sub,
        "image_id": images.get(str(m.id)),
        "source_app": m.source_app, "recipient_sub": m.recipient_sub,
        "subject": m.subject, "body": m.body,
        "mine": m.sender_sub == user,              # 畫面上以「此人」為視角:他寄出的靠右
    } for m in page]
    return {"user": user, "peer": peer, "messages": messages, "older": older, "labels": labels}


# T57:管理員取圖的有效期 = 圖片回應的快取期(`Cache-Control: max-age=86400`)。
#      查過之後 24 小時內重新整理、往回翻都看得到;超過就要再查一次(再記一列稽核)。
AUDITED_IMAGE_WINDOW = timedelta(hours=24)


def audited_image(session: Session, *, actor_sub: str, image_id, now: datetime | None = None) -> MessageImage:
    """管理員取一張對話圖片(T57;計畫書 §2.4;憲法 A.3 管理員查詢例外)。

    回傳: MessageImage
    副作用: 無 —— 🔴 **不另寫稽核**:看到那一則時(對話紀錄頁)已經記過 `message_ids`,看圖是同一件事。
    錯誤: 404 —— id 格式不對、不存在、或**這位管理員近 24 小時的稽核列裡沒有那一則**
    🔴 只認**自己的**稽核列(`actor_sub == 我`):別的管理員查過,不等於我查過。
    🔴 不能拿 id 直接撈:沒有對應的稽核列就沒有圖 —— 例外的節制(只增不改的稽核)才涵蓋得到每一張圖。
    ⚠ `now` 預設真實時間,與 `record_query` 寫 `queried_at`、`check_query_rate` 算額度用同一個時鐘
      (用 app 的 clock 會與稽核列的時間對不上)。
    """
    from app.direct import parse_image_id

    iid = parse_image_id(image_id)
    img = session.get(MessageImage, iid)
    if img is None:
        raise NotFound("找不到這張圖片")
    mid = str(img.message_id)
    audits = session.scalars(
        select(MessageQueryAudit.message_ids)
        .where(MessageQueryAudit.actor_sub == actor_sub,
               MessageQueryAudit.queried_at > (now or datetime.now(timezone.utc)) - AUDITED_IMAGE_WINDOW))
    # ⚠ `message_ids` 是 JSON 陣列(跨 PG / 測試環境不用 JSON 運算子),在 Python 比對;
    #   每位管理員每小時最多 30 次查詢,24 小時內最多 720 列,不會大
    if not any(mid in (ids or []) for ids in audits):
        raise NotFound("找不到這張圖片")
    return img


def list_audit(session: Session) -> tuple[list[dict], bool]:
    """稽核檢視:新到舊,最多 200 筆。**不含內文**(只有條件、事由與筆數)。

    回傳: (rows, more)。rows 是 dict(不是 ORM 物件:讀出來就斷開,不留可被改寫的實體)。
    """
    audits = list(session.scalars(
        select(MessageQueryAudit).order_by(MessageQueryAudit.queried_at.desc(), MessageQueryAudit.id.desc())
        .limit(AUDIT_LIST_LIMIT + 1)))
    more = len(audits) > AUDIT_LIST_LIMIT
    audits = audits[:AUDIT_LIST_LIMIT]
    # T39:對談對象 / 對話兩種形狀要顯示「看了誰」—— 把條件裡的 user / peer 也換成名冊標籤
    subs = {a.actor_sub for a in audits}
    for a in audits:
        c = a.criteria or {}
        subs.update(v for k in ("user", "peer") if isinstance(v := c.get(k), str) and v != PEER_SYSTEM)
    labels = _labels(session, subs)
    out = []
    for a in audits:
        c = dict(a.criteria or {})
        out.append({
            "queried_at": a.queried_at,
            "actor_sub": a.actor_sub,
            "actor": labels.get(a.actor_sub),
            "reason": a.reason,
            "criteria": c,
            "view": c.get("view") or "search",
            "user_label": labels.get(c.get("user")) if isinstance(c.get("user"), str) else None,
            "peer_label": labels.get(c.get("peer")) if isinstance(c.get("peer"), str) else None,
            "result_count": a.result_count,
        })
    session.expunge_all()
    return out, more
