# -*- coding: utf-8 -*-
"""人對人站內信的資料層(T16a;M6 計畫書 v1.1 §3.1–§3.3)。

用途: 開對話、寄信、開啟對話(標已讀)、對自己隱藏、列出我的對話;收件人驗證與速率上限。
      完整頁(`/inbox/t/…`)與浮動窗(`/inbox/dock/…`,T16c)共用這一組函式 ——
      規則只寫一次,兩個入口才不會一邊有檢查、一邊沒有。
副作用: 讀寫 `thread`、`thread_participant`、`message`(各函式的 docstring 寫明);寫 log(只有 id 與 sub)。

🔴 **寄件人一律由呼叫端從 token 取得後傳入**(本專案紅線「`sender_sub` 一律取 token」);
   本模組不從任何 request 欄位讀身分。端點那一側由 AST 守門釘住(`tests/test_direct.py`)。
🔴 **讀取範圍:只有參與者**(憲法 v1.12 A.3)。非參與者、id 格式不對、不存在 → 一律 `NotFound`(404),
   不讓人用狀態碼探出某個對話串存在;唯一例外是管理員訊息查詢(T16f),不走本模組。
🔴 內文與主旨**不進 log**;log 只記 id、sub、事件類型(本專案紅線)。
"""
from __future__ import annotations

import re
import sys
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    CATEGORY_DIRECT,
    THREAD_KIND_DIRECT,
    AppUser,
    DirectoryPerson,
    Message,
    MessageImage,
    Thread,
    ThreadParticipant,
)
from app.oidc import OidcError, log_event
from app.validation import BadRequest, NotFound, require_text

# ── 上限(計畫書 §3.2 (3)、§3.3)────────────────────────────────────
BODY_MAX = 2000              # 內文字數上限(1 對 1 對話,不是公告)
SUBJECT_MAX = 60             # 主旨 = 內文第一行的前 60 字
NEW_THREADS_PER_HOUR = 10    # 每人每小時最多開幾個**新**對話
MESSAGES_PER_HOUR = 60       # 每人每小時最多寄幾則訊息(開對話的第一則也算)
CONVERSATION_LIMIT = 50      # 開啟對話時回傳最後幾則
RATE_WINDOW = timedelta(hours=1)
IMAGES_PER_DAY = 50          # T56:每人近 24 小時最多寄幾張圖片(計畫書 §8 ⑤)
IMAGE_WINDOW = timedelta(hours=24)
IMAGE_ONLY_SUBJECT = "〔圖片〕"  # 只有圖片、沒有字的訊息,主旨(列表預覽)寫這個

# 看不見的字(T17 複驗 #3 擴大;原本只列雙向控制 U+202A–202E、U+2066–2069 與零寬 U+200B–200D、U+FEFF)。
# 🔴 同事可控的文字會顯示給另一個人看;雙向字元能讓 `exe.txt` 顯示成 `txt.exe`、
#    讓一段話看起來是另一段(Trojan Source,CVE-2021-42574)—— 優化計畫書 §5.3 ⑧。
# 🔴 原本的黑名單漏了 LRM / RLM / ALM(U+200E、200F、061C)、U+2060–2064、標籤字元(U+E0020–E007F)、
#    soft hyphen …… 而且「事由至少 10 字」可以用 10 個韓文填充字(U+3164)湊滿 —— 稽核列上看到的是一片空白。
#    改成:Unicode 類別 **`Cf`(格式字元)全部**,外加幾個類別不是 `Cf` 但畫面上是空白的字。
#    清單由執行環境的 `unicodedata` 算出(不手抄):Python 升版帶來新的 `Cf` 會自動擋,
#    `tests/test_review_t17.py::test_every_format_character_is_treated_as_invisible` 盯著。
# ⚠ 代價:emoji 的 ZWJ 組合(👨‍👩‍👧)與需要 ZWNJ 的文字會被拒 —— 原本就拒(U+200D 在舊清單裡),不是新的限制。
_BLANK_LOOKING = (
    0x115F, 0x1160, 0x3164, 0xFFA0,   # 韓文填充字(Lo)
    0x2800,                           # 點字空白(So)
    0x2028, 0x2029,                   # 行 / 段分隔(Zl / Zp):不是一般換行,複製貼上時會讓顯示錯行
)


def _invisible_pattern() -> re.Pattern[str]:
    """把所有 `Cf` 與 `_BLANK_LOOKING` 編成一個字元類別(啟動時算一次,約 0.15 秒)。"""
    cps = {c for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c)) == "Cf"}
    cps.update(_BLANK_LOOKING)
    return re.compile("[" + "".join(re.escape(chr(c)) for c in sorted(cps)) + "]")


_INVISIBLE = _invisible_pattern()


class RecipientNotAvailable(BadRequest):
    """收件人不能收 → **400 `recipient_not_available`**。

    🔴 自己 / 已停用 / 這一次同步沒看到 / 名冊沒有 —— **一律同一個回應,一個字都不差**。
       回應若說「此人已停用」,寄信表單就成了「查某人離職了沒」的工具。
       哪一種情況只進 log 的 `reason`(給維運查),不回給呼叫方。
    """

    def __init__(self) -> None:
        super().__init__("recipient_not_available", "對方目前無法接收站內信")


class RateLimited(OidcError):
    """太頻繁 → **429 `rate_limited`**(五條件 3;T16d 起訊息查詢也用)。

    參數: message — 給人看的那一句(預設是寄信的;訊息查詢傳自己的,不能讓管理員看到「寄送太頻繁」)
          text_key — 錯誤頁文案的鍵(`app/main.py` 的 `_ERROR_TEXT`);None = 依錯誤代碼(寄信的文案)
    ⚠ 錯誤代碼兩者都是 `rate_limited`(API 呼叫端只需要知道「太頻繁」);分開的是**給人看的文案**。
    """

    def __init__(self, message: str = "寄送太頻繁,請稍後再試", *, text_key: str | None = None) -> None:
        super().__init__(429, "rate_limited", message)
        self.text_key = text_key


# ═══════════════════════════════════════════════════════════════════════
# 純函式
# ═══════════════════════════════════════════════════════════════════════
def pair_key(a: str, b: str) -> str:
    """兩個 sub 排序後以 `:` 連接 —— 不管誰先開,同兩人得到同一個鍵。"""
    return ":".join(sorted((a, b)))


def strip_invisible(text: str | None) -> str:
    """剔除看不見的字(`_INVISIBLE`;T16c 顯示**姓名**時用;姓名來自平台名冊,不能拒收只能剔除)。"""
    return _INVISIBLE.sub("", text or "")


def validate_body(body: str | None) -> str:
    """內文:純文字、去頭尾空白後 1–2000 字;C0 控制字元與看不見的字(`_INVISIBLE`)一律拒收。

    回傳: 去過頭尾空白的內文
    錯誤: BadRequest(400)—— `empty_field` / `field_too_long` / `invalid_characters`

    ⚠ 內文用**拒收**而不是剔除:剔除會讓寄件人以為送出的就是他打的那段字,
      而收件人看到的是另一段;拒收至少讓寄件人知道有東西不對。
    """
    text = require_text(body, field="body", max_length=BODY_MAX)
    if _INVISIBLE.search(text):
        raise BadRequest("invalid_characters", "body 含不允許的不可見字元")
    return text


def subject_from_body(body: str) -> str:
    """人對人訊息的主旨 = 內文第一個非空行的前 60 字(超過加「…」)。

    理由(T16a 計畫段設計 3):`message.subject` 非空,而收件匣列表顯示主旨;
    固定字串(例「私訊」)會讓每一則看起來都一樣。
    """
    first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    if len(first) > SUBJECT_MAX:
        return first[:SUBJECT_MAX] + "…"
    return first


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_thread_id(value) -> uuid.UUID:
    """對話串 id:格式不對 = 不存在 → 404(不是 422;格式錯與不存在不該分得出來)。"""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise NotFound("找不到這個對話") from None


# ═══════════════════════════════════════════════════════════════════════
# 檢查
# ═══════════════════════════════════════════════════════════════════════
def check_recipient(session: Session, *, sender_sub: str, recipient_sub: str | None) -> str:
    """收件人能不能收(開對話與回覆共用;T16b 找人也用同一套條件)。

    參數: sender_sub — 寄件人(token 的 sub);recipient_sub — 表單送來的收件人 sub
    回傳: 收件人 sub
    副作用: 不能收時寫一行 log `recipient_rejected`(`sub` + `reason`;**不記收件人欄位的原值** ——
            那是使用者可以亂打的字串,可能是一個人名)
    錯誤: RecipientNotAvailable(400,四種情況同一個回應)

    條件:名冊裡有、`enabled`、`present`、不是自己。🔴 共用帳號**可以收**(不能寄是 T16b 的事)。
    """
    reason = _recipient_problem(session, sender_sub=sender_sub, recipient_sub=recipient_sub)
    if reason:
        log_event("recipient_rejected", sub=sender_sub, reason=reason)
        raise RecipientNotAvailable()
    return recipient_sub


def _recipient_problem(session: Session, *, sender_sub: str, recipient_sub: str | None) -> str | None:
    """收件人收不到的原因代碼(`unknown` / `self` / `disabled` / `absent`),收得到回 None。

    副作用: 無(只讀;**不寫 log**)
    T16c 抽出:對話頁要先知道「還能不能回覆」才決定顯不顯示表單,而那不是一次寄信 ——
    直接呼叫 `check_recipient` 會在每次開頁面時記一筆假的 `recipient_rejected`。
    條件只寫在這裡一處,寄信與顯示共用。
    """
    if not recipient_sub or len(recipient_sub) > 64:
        return "unknown"
    if recipient_sub == sender_sub:
        return "self"
    person = session.get(DirectoryPerson, recipient_sub)
    if person is None:
        return "unknown"
    if not person.enabled:
        return "disabled"
    if not person.present:
        return "absent"
    return None


def can_receive(session: Session, *, sender_sub: str, recipient_sub: str | None) -> bool:
    """對方現在收得到我的信嗎(T16c 對話頁決定顯不顯示回覆表單)。不寫 log。"""
    return _recipient_problem(session, sender_sub=sender_sub, recipient_sub=recipient_sub) is None


def lock_quota(session: Session, *, kind: str, sub: str) -> None:
    """額度計數前,取「這個人、這一種額度」的交易鎖(PostgreSQL);其他資料庫不做事。

    參數: kind — `send` / `message_query`;sub — 數誰的額度
    副作用: PostgreSQL 上 `pg_advisory_xact_lock`,**交易結束(commit / rollback)自動放掉**
    🔴 修 T17 複驗 #2:額度是「先數、再寫」,中間沒有鎖。同一個人同時送 N 個請求,每一個都數到同一個數字、
       全部通過 —— 每小時 10 個新對話的上限用 40 個並發請求就繞過了。
       計數與寫入在同一個交易裡(`session_scope`),所以鎖放掉時那一筆已經寫進去,下一個請求數得到它。
    ⚠ 鍵 = `hashtext('cats-inbox:<kind>:<sub>')`(32 位元):不同人撞到同一個鍵只會讓兩人互等,不會放行。
    ⚠ 只鎖**同一個人**:不同的人互不等待;同一個人的請求排隊 —— 一個人本來就不會同時寄很多封。
    ⚠ SQLite(只用在測試)不取鎖:它沒有這個函式。並發行為只在真 PostgreSQL 上測
      (`tests/test_review_t17.py::test_rate_check_serializes_per_sub_on_postgres`)。
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"cats-inbox:{kind}:{sub}"})


def _check_rate(session: Session, *, sub: str, new_thread: bool) -> None:
    """近一小時的額度(五條件 3)。**以資料庫計數** —— 重啟不歸零,多個容器也算同一份。

    錯誤: RateLimited(429);寫一行 log `rate_limited`(`sub` + `reason`)
    ⚠ 只數**已寫入的列**:被拒的嘗試(400 / 429)不佔額度。
    🔴 先取鎖再數(`lock_quota`,T17 複驗 #2)。
    """
    lock_quota(session, kind="send", sub=sub)
    since = _now() - RATE_WINDOW
    if new_thread:
        opened = session.scalar(
            select(func.count()).select_from(Thread)
            .where(Thread.created_by_sub == sub, Thread.created_at > since))
        if opened >= NEW_THREADS_PER_HOUR:
            log_event("rate_limited", sub=sub, reason="new_threads")
            raise RateLimited()
    sent = session.scalar(
        select(func.count()).select_from(Message)
        .where(Message.sender_sub == sub, Message.created_at > since))
    if sent >= MESSAGES_PER_HOUR:
        log_event("rate_limited", sub=sub, reason="messages")
        raise RateLimited()


def _check_image_quota(session: Session, *, sub: str) -> None:
    """近 24 小時本人寄出的圖片 ≥ 50 → 429(T56;計畫書 §8 ⑤)。

    錯誤: RateLimited(429);寫一行 log `rate_limited`(`sub` + `reason=images`)
    🔴 先取鎖再數(同 `_check_rate`,T17 複驗 #2);鎖的種類與訊息額度分開,不互相排隊。
    ⚠ 只數已寫入的列:被拒的上傳(400 / 429)不佔額度。
    """
    lock_quota(session, kind="image", sub=sub)
    since = _now() - IMAGE_WINDOW
    sent = session.scalar(
        select(func.count()).select_from(MessageImage)
        .join(Message, Message.id == MessageImage.message_id)
        .where(Message.sender_sub == sub, Message.created_at > since))
    if sent >= IMAGES_PER_DAY:
        log_event("rate_limited", sub=sub, reason="images")
        raise RateLimited("圖片傳太多了,請明天再試", text_key="image_rate_limited")


def _thread_for(session: Session, *, thread_id, sub: str) -> Thread:
    """取一串**我參與的**對話;不是參與者一律 404。

    🔴 查詢條件同時帶 thread_id **與** 參與者 sub(同 `repo.mark_message_read` 的理由):
       先查出來再比對的寫法多一條「查到了但忘記比對」的路徑。
    """
    tid = _parse_thread_id(thread_id)
    thread = session.scalar(
        select(Thread).join(ThreadParticipant, ThreadParticipant.thread_id == Thread.id)
        .where(Thread.id == tid, ThreadParticipant.sub == sub))
    if thread is None:
        raise NotFound("找不到這個對話")
    return thread


def _other_sub(session: Session, *, thread: Thread, sub: str) -> str:
    """1 對 1 對話裡的另一個人。"""
    return session.scalar(
        select(ThreadParticipant.sub)
        .where(ThreadParticipant.thread_id == thread.id, ThreadParticipant.sub != sub))


def peer_of(session: Session, *, thread: Thread, sub: str) -> str:
    """1 對 1 對話裡的另一個人(T16c 對話頁用;呼叫方必須已經以 `open_thread` 確認 `sub` 是參與者)。"""
    return _other_sub(session, thread=thread, sub=sub)


# ═══════════════════════════════════════════════════════════════════════
# 寫入
# ═══════════════════════════════════════════════════════════════════════
def _append(session: Session, *, thread: Thread, sender_sub: str, recipient_sub: str, body: str,
            image=None) -> Message:
    """寫一則訊息,並讓兩邊的對話都重新出現在列表上。

    副作用: INSERT 一列 `message`;UPDATE 兩列 `thread_participant.hidden_at = NULL`
    🔴 `source_app`、`action_url` 一律空 —— 人對人訊息不接受連結(五條件 3;資料庫 CHECK 再擋一次)。
    🔴 一律經 `repo.create_message`:那是 `Message` 唯一的構造點
       (`tests/test_security.py::test_message_is_only_constructed_in_repo_create_message`)——
       多開一條寫入路徑,「`action_url` 一律驗過」就只剩一句話。
    """
    from app.repo import create_message

    msg = create_message(
        session, recipient_sub=recipient_sub, sender_sub=sender_sub, category=CATEGORY_DIRECT,
        subject=subject_from_body(body) if body else IMAGE_ONLY_SUBJECT, body=body,
        action_url=None, source_app=None, thread_id=thread.id,
        body_may_be_empty=image is not None,
    )
    if image is not None:
        # T56:圖片與訊息同一個交易 —— 任何一邊失敗,兩邊都不寫(計畫書 §2.2)
        session.flush()
        session.add(MessageImage(message_id=msg.id, content_type=image.content_type, data=image.data,
                                 byte_size=len(image.data), width=image.width, height=image.height))
    # 計畫書 §3.1:隱藏只影響本人列表,新訊息到就回來(兩邊都清:寄件人自己隱藏過也一樣)
    session.execute(
        update(ThreadParticipant)
        .where(ThreadParticipant.thread_id == thread.id, ThreadParticipant.hidden_at.is_not(None))
        .values(hidden_at=None))
    session.flush()
    return msg


def start_thread(session: Session, *, sender_sub: str, recipient_sub: str | None,
                 body: str | None) -> tuple[Thread, Message]:
    """對某人開對話(已有就沿用同一串)+ 第一則訊息。

    參數: sender_sub — **token 的 sub**;recipient_sub — 表單送來的收件人;body — 內文
    回傳: (Thread, Message)
    副作用: 可能 INSERT `thread` 一列 + `thread_participant` 兩列;INSERT `message` 一列;寫 log
    錯誤: 內文不合法 400 → 收件人不能收 400 → 超過額度 429(依此順序;任何一項不過都**零寫入**)

    🔴 驗證全部在任何 `session.add` **之前**(同 `repo.create_message` 的理由)。
    ⚠ 並發的兩個「開對話」:第二個撞 `pair_key` 唯一鍵 → 退回 savepoint 改用已存在的那一串,
      不讓使用者看到 500(兩人同時點對方是真的會發生的事)。
    """
    text = validate_body(body)
    recipient = check_recipient(session, sender_sub=sender_sub, recipient_sub=recipient_sub)
    key = pair_key(sender_sub, recipient)
    thread = session.scalar(select(Thread).where(Thread.pair_key == key))
    _check_rate(session, sub=sender_sub, new_thread=thread is None)

    created = False
    if thread is None:
        try:
            with session.begin_nested():
                thread = Thread(kind=THREAD_KIND_DIRECT, pair_key=key, created_by_sub=sender_sub,
                                created_at=_now())
                session.add(thread)
                session.flush()
                now = _now()
                session.add_all([
                    ThreadParticipant(thread_id=thread.id, sub=sender_sub, joined_at=now),
                    ThreadParticipant(thread_id=thread.id, sub=recipient, joined_at=now),
                ])
                session.flush()
            created = True
        except IntegrityError:
            thread = session.scalar(select(Thread).where(Thread.pair_key == key))
            if thread is None:   # 唯一鍵以外的完整性錯誤:不吞
                raise

    msg = _append(session, thread=thread, sender_sub=sender_sub, recipient_sub=recipient, body=text)
    if created:
        log_event("thread_started", thread_id=str(thread.id), sub=sender_sub, recipient_sub=recipient)
    else:
        log_event("message_sent", thread_id=str(thread.id), sub=sender_sub, recipient_sub=recipient)
    return thread, msg


def send_in_thread(session: Session, *, thread_id, sender_sub: str, body: str | None,
                   image_raw: bytes | None = None) -> Message:
    """在既有對話裡寄一則。

    參數: thread_id — 路徑上的 id(字串或 UUID);sender_sub — **token 的 sub**;body — 內文
    回傳: Message
    副作用: INSERT `message` 一列;清兩邊的 `hidden_at`;寫 log `message_sent`
    錯誤: 不是參與者 404 → 內文 400 → 對方已不能收 400(舊對話仍可讀,但不能再寄)→ 額度 429
    🔴 404 判在**最前面**:非參與者連「內文不合法」都不該看到 —— 那會告訴他這串存在。
    """
    thread = _thread_for(session, thread_id=thread_id, sub=sender_sub)
    # T56:附了圖片時內文可以空白(只傳圖);沒附圖照舊必填
    text = "" if (image_raw is not None and not (body or "").strip()) else validate_body(body)
    image = None
    if image_raw is not None:
        from app.images import ImageRejected, reencode

        try:
            image = reencode(image_raw)
        except ImageRejected as e:
            # 🔴 log 只有 sub 與錯誤代碼:不記檔名、尺寸、格式或任何位元組
            log_event("image_rejected", sub=sender_sub, error=e.code)
            raise
    other = _other_sub(session, thread=thread, sub=sender_sub)
    recipient = check_recipient(session, sender_sub=sender_sub, recipient_sub=other)
    _check_rate(session, sub=sender_sub, new_thread=False)
    if image is not None:
        _check_image_quota(session, sub=sender_sub)
    msg = _append(session, thread=thread, sender_sub=sender_sub, recipient_sub=recipient, body=text,
                  image=image)
    log_event("message_sent", thread_id=str(thread.id), sub=sender_sub, recipient_sub=recipient)
    if image is not None:
        log_event("image_stored", sub=sender_sub, message_id=str(msg.id), byte_size=len(image.data))
    return msg


def open_thread(session: Session, *, thread_id, sub: str,
                limit: int = CONVERSATION_LIMIT) -> tuple[Thread, list[Message]]:
    """開啟一串對話:回傳最後 `limit` 則(舊 → 新),並把**寄給我的**標已讀。

    副作用: UPDATE 寄給 `sub` 且未讀的那幾列(`is_read`、`read_at`)
    錯誤: 不是參與者 → NotFound(404),零寫入
    🔴 只標 `recipient_sub == sub` 的列:我寄出的那幾則是**對方的**未讀,開啟的人不是收件人。
    """
    thread = _thread_for(session, thread_id=thread_id, sub=sub)
    newest = list(session.scalars(
        select(Message).where(Message.thread_id == thread.id)
        .order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)))
    session.execute(
        update(Message)
        .where(Message.thread_id == thread.id, Message.recipient_sub == sub, Message.is_read.is_(False))
        .values(is_read=True, read_at=_now()))
    session.flush()
    return thread, list(reversed(newest))


def hide_thread(session: Session, *, thread_id, sub: str) -> None:
    """只對自己隱藏一串對話(對方不受影響;新訊息到就回來)。

    副作用: UPDATE 一列 `thread_participant.hidden_at`;寫 log `thread_hidden`
    錯誤: 不是參與者 → NotFound(404),零寫入
    """
    thread = _thread_for(session, thread_id=thread_id, sub=sub)
    session.execute(
        update(ThreadParticipant)
        .where(ThreadParticipant.thread_id == thread.id, ThreadParticipant.sub == sub)
        .values(hidden_at=_now()))
    session.flush()
    log_event("thread_hidden", thread_id=str(thread.id), sub=sub)


# ═══════════════════════════════════════════════════════════════════════
# 讀取
# ═══════════════════════════════════════════════════════════════════════
def list_threads(session: Session, *, sub: str) -> list[dict]:
    """我的對話列表(隱藏的不列):最近有訊息的在上。

    回傳: [{"id", "other_sub", "last_at", "unread"}, ...]
    副作用: 無(只讀)
    ⚠ 主旨與內文不在這裡回傳 —— T16c 的列表要顯示最後一則時另外取,
      讓「列表」這個常被呼叫的查詢不碰內文欄位。
    """
    me = select(ThreadParticipant.thread_id).where(
        ThreadParticipant.sub == sub, ThreadParticipant.hidden_at.is_(None)).subquery()
    last_at = func.max(Message.created_at).label("last_at")
    unread = func.sum(
        case((and_(Message.recipient_sub == sub, Message.is_read.is_(False)), 1), else_=0)).label("unread")
    rows = session.execute(
        select(Message.thread_id, last_at, unread)
        .where(Message.thread_id.in_(select(me.c.thread_id)))
        .group_by(Message.thread_id)
        .order_by(last_at.desc())).all()
    out = []
    for tid, at, n in rows:
        other = session.scalar(
            select(ThreadParticipant.sub)
            .where(ThreadParticipant.thread_id == tid, ThreadParticipant.sub != sub))
        out.append({"id": tid, "other_sub": other, "last_at": at, "unread": int(n or 0)})
    return out



DEPT_LIMIT = 30              # T61:窗裡「同部門」最多列幾人
ORG_SEPARATOR = "、"          # 名冊 `org_label` 多個部門的分隔(`app/models.py::DirectoryPerson`)


def _orgs(label: str | None) -> set[str]:
    """`org_label` → 部門字串集合(去前後空白、丟空字串)。"""
    return {x.strip() for x in (label or "").split(ORG_SEPARATOR) if x.strip()}


def same_department(session: Session, *, sub: str, exclude=(), limit: int = DEPT_LIMIT) -> list[dict]:
    """T61:與我同部門、收得到信的人(Q-20261215-1834 選 A)。

    參數: sub — 我(取自 token);exclude — 不列的 sub(已有對話的人);limit — 最多幾人
    回傳: [{"sub", "username", "name_zh", "name", "org", "display_name"}, ...](同 `find_people` 的形狀)
    副作用: 無(只讀名冊與 `app_user` 的兩個時間)
    規則:
      - 「同部門」= 名冊 `org_label` 以「、」切開後,與我**任一個部門字串完全相同**
        (「新竹 / RF 測試部」與「新竹 / RF 測試部二」不同部門;不做前綴比對,免得一層大部門把整個處都列出來)。
      - 條件同 `find_people`:`enabled`、`present`、不是自己。
      - 排序同 T60:`last_seen_at` / `last_login_at` 較晚者由新到舊,沒用過的排後面,再依帳號。
    🔴 我不在名冊或沒有部門 → 空串列(不退回列全名冊)。
    🔴 名冊值剔除不可見字元(`strip_invisible`),同 `find_people`。
    """
    me = session.get(DirectoryPerson, sub)
    mine = _orgs(me.org_label if me else None)
    if not mine:
        return []
    # 先以 LIKE 縮小範圍(任一個部門字串出現在 org_label 裡),再在 Python 以完整字串比對
    like_any = [DirectoryPerson.org_label.like(f"%{_like_escape(o)}%", escape="\\") for o in mine]
    cond = like_any[0]
    for c in like_any[1:]:
        cond = cond | c
    skip = set(exclude) | {sub}
    rows = session.execute(
        select(DirectoryPerson, AppUser.last_seen_at, AppUser.last_login_at)
        .outerjoin(AppUser, AppUser.sub == DirectoryPerson.sub)
        .where(DirectoryPerson.enabled.is_(True), DirectoryPerson.present.is_(True), cond)
        .order_by(DirectoryPerson.username, DirectoryPerson.sub)).all()
    picked = [(p, seen, login) for p, seen, login in rows
              if p.sub not in skip and _orgs(p.org_label) & mine]

    def last_used(item):
        ts = [t for t in item[1:] if t is not None]
        return max(_aware(t) for t in ts) if ts else None

    used = sorted((x for x in picked if last_used(x) is not None), key=last_used, reverse=True)
    ordered = used + [x for x in picked if last_used(x) is None]
    return [{
        "sub": p.sub,
        "username": strip_invisible(p.username),
        "name_zh": strip_invisible(p.name_zh),
        "name": strip_invisible(p.name),
        "org": strip_invisible(p.org_label),
        "display_name": display_names(p.name_zh, p.name),
    } for p, _s, _l in ordered[:limit]]


def _aware(t: datetime) -> datetime:
    """SQLite(測試)讀回的時間沒有時區;一律視為 UTC,才能與 PostgreSQL 的值互相比較。"""
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def image_ids_for(session: Session, message_ids) -> dict[str, str]:
    """`{message_id: image_id}`(皆為 str):這幾則裡有圖片的那幾則(T57 泡泡顯示用)。

    副作用: 無(只讀;一次 `IN` 查詢,只取 id —— 🔴 不把圖片位元組讀進來,泡泡只需要網址)
    """
    ids = [uuid.UUID(str(m)) for m in message_ids]
    if not ids:
        return {}
    rows = session.execute(select(MessageImage.message_id, MessageImage.id)
                           .where(MessageImage.message_id.in_(ids))).all()
    return {str(mid): str(iid) for mid, iid in rows}


def parse_image_id(value) -> uuid.UUID:
    """圖片 id:格式不對 = 不存在 → 404(同 `_parse_thread_id`:不讓人用狀態碼分辨)。"""
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise NotFound("找不到這張圖片") from None


def thread_image(session: Session, *, thread_id, image_id, sub: str) -> MessageImage:
    """參與者取一張對話圖片(T57;計畫書 §2.3)。

    參數: thread_id、image_id — 網址上的值(未驗格式);sub — 呼叫者(取自 token)
    回傳: MessageImage
    副作用: 無 —— 🔴 **不標已讀**:圖片是 `<img>` 自動載入的,不代表人看到了那一則
            (標已讀只在 `open_thread`,也就是對話真的被打開時)。
    錯誤: 404 —— 不是參與者、圖不屬於網址上這一串、id 格式不對或不存在,**全部同一個 404**
    🔴 先 `_thread_for`(條件同時帶 thread_id 與參與者 sub),再以 `Message.thread_id == 這一串` 取圖:
       「圖屬於這一串」與「我在這一串」兩件事都寫在查詢條件裡,沒有「查到了但忘記比對」的路徑。
    """
    thread = _thread_for(session, thread_id=thread_id, sub=sub)
    iid = parse_image_id(image_id)
    img = session.scalar(
        select(MessageImage).join(Message, Message.id == MessageImage.message_id)
        .where(MessageImage.id == iid, Message.thread_id == thread.id))
    if img is None:
        raise NotFound("找不到這張圖片")
    return img


def last_messages(session: Session, *, thread_ids) -> dict:
    """每一串的最後一則:`{thread_id: {"subject", "sender_sub"}}`(T16c 對話列表的預覽)。

    副作用: 無(只讀;一次查詢,不逐串查)
    🔴 只取**主旨**(內文第一行的前 60 字,寄信時就算好),不取內文 —— 維持「列表不碰內文」。
    ⚠ 同一時間的兩則以 `id` 決勝,與 `open_thread` 的排序一致(列表的預覽與點進去看到的最後一則相同)。
    """
    ids = list(thread_ids)
    if not ids:
        return {}
    rows = session.execute(
        select(Message.thread_id, Message.subject, Message.sender_sub)
        .where(Message.thread_id.in_(ids))
        .order_by(Message.thread_id, Message.created_at.desc(), Message.id.desc())).all()
    out: dict = {}
    for tid, subject, sender in rows:
        out.setdefault(tid, {"subject": subject, "sender_sub": sender})
    return out


def person_labels(session: Session, subs) -> dict[str, str]:
    """`{sub: "帳號 · 中文名 English"}`,取自平台名冊,**剔除不可見字元**(T16c;計畫書 §3.3)。

    參數: subs — 要標示的 sub 集合
    回傳: dict;名冊查不到、或帳號空白的 sub 不在裡面(呼叫方退回顯示完整 `sub`)
    副作用: 一次 SELECT `directory_person`(`IN` 查詢)
    🔴 **只認平台名冊**(T28 同一個理由):姓名本人可在 Keycloak 自改,帳號不行;
       沒有帳號並列的標示可以冒充別人,所以帳號空白的列不給標示。
    🔴 剔除雙向控制與零寬字元:名冊的值是平台的資料,不能拒收,只能在顯示前剔除 ——
       否則一個名字可以在畫面上顯示成另一個名字(優化計畫書 §5.3 ⑧)。
    """
    from app.templating import account_label

    wanted = {s for s in subs if s}
    if not wanted:
        return {}
    out = {}
    for p in session.scalars(select(DirectoryPerson).where(DirectoryPerson.sub.in_(wanted))):
        username = strip_invisible(p.username).strip()
        if not username:
            continue
        out[p.sub] = account_label(username, strip_invisible(p.name_zh) or None,
                                   strip_invisible(p.name) or None, p.sub)
    return out


ACTIVE_WINDOW_SECONDS = 300      # T53:5 分鐘內有請求 → 亮燈(憲法 A.1 v1.21)


def recently_active(session: Session, subs, now_epoch: float) -> set[str]:
    """T53:回傳 `subs` 裡 5 分鐘內用過站內信的人(依 `app_user.last_seen_at`)。

    參數: subs — 要判定的 sub(對話對象、「其他人」);now_epoch — `app.state.clock()`
    回傳: set[str](要亮橘燈的 sub)
    副作用: 無(只讀)
    🔴 這是「最近有動作」,不是「現在在線」:沒有輪詢、沒有離線事件;燈最多晚 1 分鐘亮(寫入節流)。
    """
    wanted = {x for x in subs if x}
    if not wanted:
        return set()
    since = datetime.fromtimestamp(now_epoch - ACTIVE_WINDOW_SECONDS, tz=timezone.utc)
    return set(session.scalars(
        select(AppUser.sub).where(AppUser.sub.in_(wanted), AppUser.last_seen_at >= since)))


def display_names(name_zh: str | None, name: str | None) -> str:
    """「中文名 English」(T51);兩者相同只印一次、都沒有回空字串。

    ⚠ 與 `app/templating.py::account_label` 的姓名部分同一個規則(那裡是「帳號 · 姓名」整串)。
    """
    names = [n for n in (strip_invisible(name_zh).strip(), strip_invisible(name).strip()) if n]
    if len(names) == 2 and names[0] == names[1]:
        names = names[:1]
    return " ".join(names)


def person_heading(session: Session, sub: str) -> dict:
    """對話標題的兩行(T51,Q-20261209-1614):`{"name": 大標, "account": 第二行}`。

    回傳: 有姓名 → 大標 = 「中文名 English」、第二行 = 帳號;沒有姓名 → 大標 = 帳號、第二行空;
          名冊查不到或帳號空白 → 大標 = `sub`、第二行空(與 `person_labels` 同一條規則)
    🔴 帳號**仍然顯示**(計畫書 §3.3「帳號永遠並列」:同名同姓、姓名可自改,靠帳號分),只是換到第二行。
    🔴 值一律剔除不可見字元(同 `person_labels`)。
    """
    p = session.get(DirectoryPerson, sub) if sub else None
    username = strip_invisible(p.username).strip() if p is not None else ""
    if not username:
        return {"name": sub, "account": ""}
    name = display_names(p.name_zh, p.name)
    return {"name": name, "account": username} if name else {"name": username, "account": ""}


# ═══════════════════════════════════════════════════════════════════════
# T16b:自動授 `sender`(五條件 (1)(2)(5))與找人
# ═══════════════════════════════════════════════════════════════════════
FIND_LIMIT = 20          # 找人一次最多列幾筆(不把整份名冊倒出來)
FIND_QUERY_MAX = 64      # 查詢字串上限(帳號 / 姓名子字串,不是全文檢索)
AUTO_SENDER_GRANTED_BY = "auto_sender"


def qualifies_for_auto_sender(person: DirectoryPerson | None) -> bool:
    """名冊上的這個人能不能**自動**拿到 `sender`。

    條件:名冊有、`enabled`、`present`、不是共用帳號。
    ⚠ 計畫書 §3.2 (5) 寫「名冊裡有此人、`enabled` 且 `shared=false`」;本函式**多要求 `present`**
      (T16b 計畫段設計 1):這一次同步沒看到的人多半已離職,收不到的人(T16a 收件人驗證)也不該自動能寄。
    🔴 共用帳號不授:一個 `sub` 背後不只一個人,寄出去的訊息認不出是誰寫的(契約 §6 ③「共用帳號不可寄」)。
    """
    return bool(person and person.enabled and person.present and not person.shared)


def grant_auto_sender_if_qualified(session: Session, sub: str) -> bool:
    """登入時:符合條件就授 `sender`(`granted_by=auto_sender`)。

    回傳: 這一次是否**新增**了一列
    副作用: 可能 INSERT 一列 `user_role`
    🔴 有列(含**已停用**的列)就不動 —— 後台停用的 sender 不會被下一次登入補回(五條件 (2))。
       這個語意來自 `repo.grant_role`,這裡先查一次只是為了回傳「有沒有新增」。
    """
    from app.authz import ROLE_SENDER
    from app.models import UserRole
    from app.repo import grant_role

    if not qualifies_for_auto_sender(session.get(DirectoryPerson, sub)):
        return False
    if session.scalar(select(UserRole).where(UserRole.sub == sub, UserRole.role == ROLE_SENDER)) is not None:
        return False
    grant_role(session, sub, ROLE_SENDER, granted_by=AUTO_SENDER_GRANTED_BY)
    return True


def revoke_sender_from_shared(session: Session, *, sub: str | None = None) -> list[str]:
    """名冊上是**共用帳號**、卻有**啟用中** `sender` 的人 → 停用那一列。

    參數: sub — 給值只看這一個人(登入時);None 看全部(名冊寫入後)
    回傳: 這一次停用了哪些 sub
    副作用: UPDATE `user_role.enabled = false`(每人一列);每停一列寫一行 log `role_auto_disabled`
    🔴 修 T17 複驗 #1「共用帳號只收不寄」沒有落實:自動授 `sender` 只看**授的當下**;
       之後名冊把他標成共用,沒有任何東西收回(後台逐人按鈕也授得出去,0.1.8 起就可以)。
       這裡是自動授 `sender` 的另一半:**名冊說是共用 → 角色列就不得是啟用的 `sender`**。
    🔴 改的是角色列,不是在授權時讀名冊 —— 授權只看本地角色(計畫書 §3.2;
       `tests/test_directory.py::test_directory_never_read_in_authz_path` 守著)。角色列說實話,
       後台列表、導覽列的「寫信」、每一支寄信路由的 403 就全部跟著對。
    ⚠ **停用,不刪除**:列留著,`grant_role` 與自動補授就不會把它長回來(與五條件 (2) 同一個機制);
      日後名冊不再標他共用,要由管理員明確重新啟用。
    ⚠ 不受 `INBOX_AUTO_GRANT_SENDER` 影響:關掉的是「自動給」,不是「共用帳號不可寄」。
    """
    from app.authz import ROLE_SENDER
    from app.models import UserRole

    stmt = (select(UserRole)
            .join(DirectoryPerson, DirectoryPerson.sub == UserRole.sub)
            .where(UserRole.role == ROLE_SENDER, UserRole.enabled.is_(True),
                   DirectoryPerson.shared.is_(True))
            .order_by(UserRole.sub))
    if sub is not None:
        stmt = stmt.where(UserRole.sub == sub)
    revoked = []
    for row in session.scalars(stmt).all():
        row.enabled = False
        revoked.append(row.sub)
        log_event("role_auto_disabled", sub=row.sub, role=ROLE_SENDER, reason="shared_account")
    session.flush()
    return revoked


def backfill_auto_sender(session: Session) -> int:
    """名冊寫入之後:對**已有本地列**、符合條件、且**沒有任何 `sender` 列**的人補授。

    回傳: 補授人數
    副作用: INSERT `user_role`(每人一列)
    ⚠ 只看已有本地列(`app_user`)的人:沒登入過的人等他第一次登入時由 `ensure_user_on_login` 授 ——
      這裡替名冊上兩百人建列,等於替從沒用過本服務的人建身分(計畫書 §3.2 (5)「對已登入過……的人補授」)。
    🔴 「沒有任何 sender 列」包括**停用的列**:停用過的人不補回(五條件 (2))。
    """
    from app.authz import ROLE_SENDER
    from app.models import AppUser, UserRole
    from app.repo import grant_role

    has_sender = select(UserRole.sub).where(UserRole.role == ROLE_SENDER)
    candidates = session.scalars(
        select(DirectoryPerson)
        .join(AppUser, AppUser.sub == DirectoryPerson.sub)
        .where(DirectoryPerson.sub.not_in(has_sender))
        .order_by(DirectoryPerson.sub)).all()
    n = 0
    for person in candidates:
        if qualifies_for_auto_sender(person):
            grant_role(session, person.sub, ROLE_SENDER, granted_by=AUTO_SENDER_GRANTED_BY)
            n += 1
    session.flush()
    return n


def validate_query(q: str | None) -> str:
    """找人的查詢字串:去頭尾空白;空白回空字串(=不查);超過 64 字、控制字元、不可見字元 → 400。

    🔴 查詢字串可能是一個人名:**不進 log**、不進 URL(以 POST 送出;計畫書 §3.3)。
       錯誤訊息也不回彈原值(`BadRequest` 的慣例)。
    """
    from app.validation import _CONTROL_CHARS

    text = (q or "").strip()
    if not text:
        return ""
    if _CONTROL_CHARS.search(text) or _INVISIBLE.search(text):
        raise BadRequest("invalid_characters", "查詢含不允許的字元")
    if len(text) > FIND_QUERY_MAX:
        raise BadRequest("field_too_long", f"查詢超過 {FIND_QUERY_MAX} 字")
    return text


def _like_escape(text: str) -> str:
    """LIKE 跳脫:`%`、`_`、`\\` 當一般字元(不跳脫的話查 `%` 會列出整份名冊)。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def find_people(session: Session, *, sender_sub: str, query: str) -> tuple[list[dict], bool]:
    """以帳號 / 中文名 / 英文名的子字串(不分大小寫)找收得到信的人。

    參數: sender_sub — 查的人(排除自己);query — **已過 `validate_query`** 的字串
    回傳: ([{"sub", "username", "name_zh", "name", "org"}, ...](依帳號排序,≤ 20), 是否還有更多)
    副作用: 無(只讀)
    條件與 `check_recipient` 一致:`enabled`、`present`、不是自己;共用帳號列出(它可以收)。
    🔴 名冊的值**剔除**不可見字元後才回傳(那是平台的資料,不能拒收;`strip_invisible`)。
    """
    if not query:
        return [], False
    pattern = f"%{_like_escape(query.lower())}%"
    rows = session.scalars(
        select(DirectoryPerson)
        .where(DirectoryPerson.enabled.is_(True), DirectoryPerson.present.is_(True),
               DirectoryPerson.sub != sender_sub)
        .where(func.lower(DirectoryPerson.username).like(pattern, escape="\\")
               | func.lower(func.coalesce(DirectoryPerson.name_zh, "")).like(pattern, escape="\\")
               | func.lower(func.coalesce(DirectoryPerson.name, "")).like(pattern, escape="\\"))
        .order_by(DirectoryPerson.username, DirectoryPerson.sub)
        .limit(FIND_LIMIT + 1)).all()
    people = [{
        "sub": p.sub,
        "username": strip_invisible(p.username),
        "name_zh": strip_invisible(p.name_zh),
        "name": strip_invisible(p.name),
        "org": strip_invisible(p.org_label),
        "display_name": display_names(p.name_zh, p.name),   # T51:「其他人」第一行
    } for p in rows[:FIND_LIMIT]]
    return people, len(rows) > FIND_LIMIT
