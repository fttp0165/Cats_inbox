# -*- coding: utf-8 -*-
"""公告寄 Email(O5):寄送範圍、收件人、一封信的形狀、寄送紀錄。

計畫:`docs/plans/公告寄Email計畫書.md` v1.3(Benny 2026-12-04「照建議」+「寄信只寄CB 與HY」)。
T35b 放範圍常數;T35c 加收件人、信件、寄送(dev-log `2026-12-04_T35c_寄信模組.md`);T35d 接到發布頁。

副作用: `start_run()`、`deliver()`、`mark_interrupted()` 寫 `announcement_email_run`;`deliver()` 連 SMTP relay、寫 log。
        其餘函式是純計算。

🔴 本模組的紅線:
   ① **只寄已驗證的信箱**(名冊同步時就只存 `email_verified=true` 的,見 `app/directory.py::_verified_email`)。
   ② **信箱不是查詢條件**(契約 §4.2b 第 9 條):SQL 只以 `enabled` / `present` 篩,信箱與部門在 Python 判斷。
   ③ **收件人只在 SMTP 信封**,信頭沒有任何收件人;`From` 是裸位址(地雷①:有顯示名稱會被 Exchange 靜默丟棄)。
   ④ **一則公告最多寄一次**(`announcement_email_run.announcement_id` UNIQUE);失敗不重寄、中斷不補寄。
   ⑤ **log 只記 id 與數字**:不記信箱、標題、內文,也不記 SMTP 例外訊息(那裡常帶回收件人位址)。
   ⑥ 範圍寫成**程式常數、不放 `.env`**(計畫書 §3.2 ④):改範圍是政策變更,要留在 git 歷史裡。
"""
from __future__ import annotations

import re
import smtplib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    EMAIL_RUN_DONE,
    EMAIL_RUN_INTERRUPTED,
    EMAIL_RUN_SENDING,
    Announcement,
    AnnouncementEmailRun,
    DirectoryPerson,
    EmailOptout,
)

# 公告 Email 只寄給這兩個部門(含其下所有子部門)的人;站內公告照舊給全員。
# ⚠ 比對以**路徑段**為準:`/org/CB` 本身或 `/org/CB/` 開頭才算 —— `/org/CBX` 不算(`in_email_scope`)。
EMAIL_ORG_ROOTS: tuple[str, ...] = ("/org/CB", "/org/HY")

# 一封信的收件人上限(計畫書 §3.3):也是單封失敗的影響範圍
BATCH_SIZE = 50
SUBJECT_PREFIX = "[站內信公告] "
# 地雷②:HELO 不得是平台對外網域(portal 契約 v1.13 的教訓:平台網域不得當任何容器的名字)
FORBIDDEN_HELO = "catsapp.sporton.com.tw"
SMTP_TIMEOUT_SECONDS = 30
_FQDN = re.compile(r"^(?=.{4,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")


def scope_label() -> str:
    """給人看的範圍說明,例「CB、HY」(取路徑最後一段;設定頁與發布頁共用,不在模板裡寫死)。"""
    return "、".join(root.rsplit("/", 1)[-1] for root in EMAIL_ORG_ROOTS)


def in_email_scope(org_paths) -> bool:
    """這個人的部門在不在寄送範圍內。

    參數: org_paths — 名冊上的原始部門路徑清單(例 `["/org/HY/rf"]`)
    回傳: 任一路徑等於某個 root、或以 `root + "/"` 開頭 → True
    副作用: 無

    🔴 **以路徑段比對,不是字首比對**:`"/org/CBX".startswith("/org/CB")` 是 True —— 那是契約 §4.2a
       管轄比對記過的同一個坑。大小寫不同就是不同部門(路徑是 Keycloak 群組名)。
    """
    for path in org_paths or ():
        if not isinstance(path, str):
            continue
        for root in EMAIL_ORG_ROOTS:
            if path == root or path.startswith(root + "/"):
                return True
    return False


# ── 收件人 ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Recipients:
    """一次寄送的收件人。

    addresses — 去重後的信箱(大小寫不同視為同一個,保留第一次看到的寫法)
    skipped   — 在範圍內(啟用、在名冊、部門符合)但沒有已驗證信箱或已退訂的人數(狀態頁的「略過」)
    """

    addresses: tuple[str, ...]
    skipped: int


def select_recipients(db: Session) -> Recipients:
    """選出這一次要寄的人(計畫書 §3.2,全部成立才寄)。

    參數: db — Session
    回傳: Recipients
    副作用: 只讀資料庫

    🔴 SQL 只以 `enabled` / `present` 篩(紅線 ②);信箱、退訂、部門都在 Python 判斷。
       全公司名冊上千人,一次讀進來篩不是問題;而 SQL 裡出現以信箱為條件的查詢,源碼守門會紅。
    """
    rows = db.execute(
        select(DirectoryPerson.sub, DirectoryPerson.email, DirectoryPerson.org_paths)
        .where(DirectoryPerson.enabled.is_(True), DirectoryPerson.present.is_(True))
        .order_by(DirectoryPerson.sub)
    ).all()
    opted_out = set(db.scalars(select(EmailOptout.sub)))
    seen: set[str] = set()
    addresses: list[str] = []
    skipped = 0
    for sub, addr, paths in rows:
        if not in_email_scope(paths):
            continue
        if not addr or sub in opted_out:
            skipped += 1
            continue
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        addresses.append(addr)
    return Recipients(addresses=tuple(addresses), skipped=skipped)


# ── 一封信 ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class MailConfig:
    """寄信設定(來自 `.env`,經 `mail_config()` 檢查過)。"""

    host: str
    port: int
    from_addr: str
    helo: str


def mail_config(*, host: str | None, port: str | None, from_addr: str | None, helo: str | None):
    """檢查 `.env` 的四個值,組成 MailConfig。

    回傳: (MailConfig, None) 或 (None, 原因代碼)
          原因代碼:`missing` / `bad_port` / `from_not_bare` / `helo_not_fqdn` / `helo_forbidden`
    副作用: 無

    🔴 不通過就**不寄**(發布頁的勾選框停用、API 勾了回 400)—— 誠實標示紅線:不假裝寄了。
    ⚠ 原因代碼可以進 log;**值不行**(位址是內網資訊,FROM 是信箱)。
    """
    host, from_addr, helo = (host or "").strip(), (from_addr or "").strip(), (helo or "").strip()
    if not host or not from_addr or not helo:
        return None, "missing"
    port_text = (port or "").strip() or "25"
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        return None, "bad_port"
    # 地雷①:裸位址 —— 沒有顯示名稱(`<`、`>`)、沒有空白、恰好一個 @
    if any(c in from_addr for c in "<>\"' \t\r\n") or from_addr.count("@") != 1 or from_addr.startswith("@") \
            or from_addr.endswith("@"):
        return None, "from_not_bare"
    if helo.lower() == FORBIDDEN_HELO:
        return None, "helo_forbidden"
    if not _FQDN.match(helo):
        return None, "helo_not_fqdn"
    return MailConfig(host=host, port=int(port_text), from_addr=from_addr, helo=helo), None


def _one_line(text: str) -> str:
    """把所有換行類字元(`str.splitlines()` 認得的:\\r \\n \\v \\f \\x1c-\\x1e \\x85 \\u2028 \\u2029)換成空格。

    🔴 標頭注入的防線在這裡,不靠郵件程式庫丟例外(計畫書 §3.3;公告標題可以含換行)。
    """
    return " ".join(part for part in text.splitlines() if part is not None).strip()


def build_message(*, mail: MailConfig, title: str, body: str, link: str, settings_link: str) -> bytes:
    """組一封公告信(純文字)。

    參數: mail — 寄件設定;title / body — 公告原文;link — 站內信網址;settings_link — 退訂設定頁
    回傳: 要交給 `sendmail()` 的原始位元組
    副作用: 無

    🔴 信頭**沒有** To 以外的收件人欄位:收件人只在 SMTP 信封(`deliver()`),不設 `Bcc` 頭 ——
       不依賴 `send_message()` 自己剝掉 Bcc 這種隱性行為。To 填 From 自己(計畫書 §3.3)。
    🔴 只有 `text/plain`(本專案紅線:內容一律純文字);內文照原樣,收信端不解讀 HTML。
    """
    msg = EmailMessage()
    msg["From"] = mail.from_addr
    msg["To"] = mail.from_addr
    msg["Subject"] = SUBJECT_PREFIX + _one_line(title)
    msg["Date"] = format_datetime(datetime.now().astimezone())
    msg["Message-ID"] = make_msgid(domain=mail.helo)
    msg["Auto-Submitted"] = "auto-generated"     # RFC 3834:讓自動回覆(休假通知)不要回信
    text = "\n".join([
        title,
        "",
        body,
        "",
        "—",
        f"在站內信查看:{link}",
        f"不想收公告 Email:登入後到「設定」關閉({settings_link})。站內公告照常看得到。",
        "本信由系統寄出,請勿直接回覆。",
    ])
    msg.set_content(text, subtype="plain", charset="utf-8")
    return msg.as_bytes()


# ── 寄送紀錄 ──────────────────────────────────────────────────────────
class AlreadySent(Exception):
    """這則公告已經有寄送紀錄(一則最多寄一次)。"""


def start_run(db: Session, *, announcement_id, actor_sub: str, now: datetime) -> int:
    """開一筆寄送紀錄(`sending`)。在呼叫端的交易裡做,與公告同一次 commit。

    回傳: 寄送紀錄 id
    錯誤: AlreadySent —— 這則公告已經有紀錄(UNIQUE 撞到);🔴 呼叫端**不得**再寄
    副作用: INSERT 一列 `announcement_email_run`(以 SAVEPOINT 包住,撞 UNIQUE 不會弄壞外層交易)
    """
    run = AnnouncementEmailRun(announcement_id=announcement_id, actor_sub=actor_sub,
                               status=EMAIL_RUN_SENDING, started_at=now)
    try:
        with db.begin_nested():
            db.add(run)
            db.flush()
    except IntegrityError as exc:
        raise AlreadySent() from exc
    return run.id


def mark_interrupted(db: Session, *, now: datetime) -> int:
    """把 `sending` 的紀錄標成 `interrupted`(啟動時呼叫:上一個行程寄到一半就結束了)。

    回傳: 標記的筆數
    副作用: UPDATE `announcement_email_run`(只動 `sending` 列;由呼叫端 commit)
    🔴 **不補寄**:不存誰收到,補寄會讓已收到的人收兩封(計畫書 §3.4 ④)。
    """
    result = db.execute(
        update(AnnouncementEmailRun)
        .where(AnnouncementEmailRun.status == EMAIL_RUN_SENDING)
        .values(status=EMAIL_RUN_INTERRUPTED, finished_at=now)
    )
    return result.rowcount or 0


def _default_smtp_factory(host: str, port: int, helo: str):
    """真的連線(測試一律注入假的)。HELO 用設定值,不用容器名(地雷②)。"""
    return smtplib.SMTP(host, port, local_hostname=helo, timeout=SMTP_TIMEOUT_SECONDS)


def _close(conn) -> None:
    """盡力關連線;關不掉也不影響寄送結果(數字已經記好了)。"""
    try:
        conn.quit()
    except Exception:            # noqa: BLE001 —— 連線本來就壞了的時候 quit 也會丟
        try:
            conn.close()
        except Exception:        # noqa: BLE001
            pass


def deliver(run_id: int, *, mail: MailConfig, link: str, settings_link: str, smtp_factory=None,
            now: datetime | None = None) -> None:
    """寄一筆寄送紀錄(在背景執行;T35d 以 `BackgroundTasks` 呼叫)。

    參數: run_id — `start_run()` 的回傳;mail — 寄件設定;link / settings_link — 信裡的兩個網址;
          smtp_factory — `(host, port, helo) -> 連線`(測試注入);
          now — 完成時間(測試注入;沒給 = 寄完那一刻。T35d 由背景工作呼叫,排程當下的時間不是完成時間)
    回傳: 無
    副作用: 連 SMTP relay;UPDATE 那一列寄送紀錄;寫 log(只有 id 與數字)

    流程:
      1. 紀錄不是 `sending`(已寄完、已中斷)→ 什麼都不做(🔴 一筆紀錄最多寄一次)。
      2. 選收件人、組信(同一封內容寄每一批)。
      3. 每 `BATCH_SIZE` 人一封、共用一條連線。某一封丟例外 → 那一批全記失敗、關連線,
         下一批重開一條。🔴 **失敗的那批不重寄**(計畫書 §3.4 ②)。`sendmail()` 回的拒收清單算失敗。
      4. 寫回 recipients / sent / failed / skipped、`done`、finished_at。
    ⚠ relay 回 250 只代表 relay 收下,**不代表送達**;「已寄」= relay 收下的人數。
    """
    from app.db import session_scope
    from app.oidc import log_event

    factory = smtp_factory or _default_smtp_factory
    with session_scope() as s:
        run = s.get(AnnouncementEmailRun, run_id)
        if run is None or run.status != EMAIL_RUN_SENDING:
            return
        ann = s.get(Announcement, run.announcement_id)
        recips = select_recipients(s)
        raw = build_message(mail=mail, title=ann.title, body=ann.body, link=link, settings_link=settings_link)
        announcement_id = str(run.announcement_id)
        actor_sub = run.actor_sub
        run.recipients = len(recips.addresses)
        run.skipped = recips.skipped
    log_event("announcement_email_started", announcement_id=announcement_id, actor_sub=actor_sub,
              recipients=len(recips.addresses), skipped=recips.skipped)

    sent = failed = 0
    conn = None
    addresses = list(recips.addresses)
    for start in range(0, len(addresses), BATCH_SIZE):
        batch = addresses[start:start + BATCH_SIZE]
        try:
            if conn is None:
                conn = factory(mail.host, mail.port, mail.helo)
            refused = conn.sendmail(mail.from_addr, batch, raw) or {}
            failed += len(refused)
            sent += len(batch) - len(refused)
        except Exception as exc:            # noqa: BLE001 —— 任何一種失敗都只影響這一批
            failed += len(batch)
            # 🔴 只記例外**類別名**:SMTP 錯誤訊息常把收件人位址帶回來(紅線 ⑤)
            log_event("announcement_email_batch_failed", announcement_id=announcement_id,
                      size=len(batch), error=type(exc).__name__)
            if conn is not None:
                _close(conn)
            conn = None
    if conn is not None:
        _close(conn)

    with session_scope() as s:
        run = s.get(AnnouncementEmailRun, run_id)
        run.sent, run.failed = sent, failed
        run.status = EMAIL_RUN_DONE
        run.finished_at = now or datetime.now(timezone.utc)
    log_event("announcement_email_done", announcement_id=announcement_id, sent=sent, failed=failed)


def deliver_in_background(run_id: int, **kwargs) -> None:
    """`BackgroundTasks` 實際呼叫的入口:`deliver()` 外面包一層「出事也不洩漏、不卡在寄送中」。

    參數: 同 `deliver()`
    回傳: 無
    副作用: 同 `deliver()`;出例外時把那一列標成 `interrupted` 並 log `announcement_email_crashed`

    🔴 為什麼要包:背景工作丟出的例外由伺服器記下**完整訊息與追蹤**,而組信、讀資料庫的例外訊息
       可能帶著標題或信箱(紅線 ⑤)。這裡只記例外**類別名**。
    🔴 標 `interrupted` 而不是留在 `sending`:狀態頁才不會永遠顯示「寄送中」;
       已寄出的批次照樣不補寄(不知道誰收到了)。
    """
    from app.db import session_scope
    from app.oidc import log_event

    try:
        deliver(run_id, **kwargs)
    except Exception as exc:                # noqa: BLE001 —— 背景工作的最後一道防線
        log_event("announcement_email_crashed", run_id=run_id, error=type(exc).__name__)
        try:
            with session_scope() as s:
                s.execute(update(AnnouncementEmailRun)
                          .where(AnnouncementEmailRun.id == run_id,
                                 AnnouncementEmailRun.status == EMAIL_RUN_SENDING)
                          .values(status=EMAIL_RUN_INTERRUPTED, finished_at=datetime.now(timezone.utc)))
        except Exception as exc2:           # noqa: BLE001 —— 資料庫也壞了:啟動時的 mark_interrupted 會補
            log_event("announcement_email_crashed", run_id=run_id, error=type(exc2).__name__)
