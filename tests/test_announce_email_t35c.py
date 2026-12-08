# -*- coding: utf-8 -*-
"""T35c:寄信模組(收件人、Bcc 50 一封、寄送紀錄、啟動時標中斷)。

計畫:`docs/dev-logs/2026-12-04_T35c_寄信模組.md`(驗收 1–7)。
上位:`docs/plans/公告寄Email計畫書.md` v1.3 §3.2–§3.4、§3.8。

🔴 不連任何真的 SMTP:一律用本檔的 `FakeSMTP`(記下每一次 `sendmail` 的信封與原始位元組)。
🔴 測試資料全是虛構的人與 `example.com` 信箱(憲法第三條3)。
"""
from __future__ import annotations

import email
import email.policy
import smtplib
import uuid
from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)
FROM = "inbox-noreply@example.com"
HELO = "cats-inbox.example.com"
LINK = "https://catsapp.example.com/inbox/"
SETTINGS_LINK = "https://catsapp.example.com/inbox/settings"
ACTOR = "aaaaaaaa-0000-4000-8000-000000000001"


# ─────────────────────────────────────────────────────────────────────
# 假 SMTP
# ─────────────────────────────────────────────────────────────────────
class SmtpLog:
    """所有假連線共用的紀錄。calls = [(連線編號, from, [rcpt...], bytes), ...]"""

    def __init__(self, *, fail_calls=(), refuse=None, connect_error=None):
        self.calls = []
        self.connections = []            # (host, port, helo)
        self.closed = 0
        self.fail_calls = set(fail_calls)  # 第幾次 sendmail(從 1 起算)要丟例外
        self.refuse = refuse or {}       # 第幾次 sendmail → 拒收的位址清單
        self.connect_error = connect_error

    def factory(self, host, port, helo):
        if self.connect_error:
            raise self.connect_error
        self.connections.append((host, port, helo))
        return FakeSMTP(self, len(self.connections))


class FakeSMTP:
    def __init__(self, log: SmtpLog, conn_no: int):
        self.log, self.conn_no = log, conn_no

    def sendmail(self, from_addr, to_addrs, msg):
        self.log.calls.append((self.conn_no, from_addr, list(to_addrs), msg))
        n = len(self.log.calls)
        if n in self.log.fail_calls:
            # 🔴 錯誤訊息故意帶一個收件人位址:真的 SMTP 錯誤常這樣,log 不得照抄
            raise smtplib.SMTPServerDisconnected(f"lost while sending to {to_addrs[0]}")
        return {a: (550, b"no such user") for a in self.log.refuse.get(n, [])}

    def quit(self):
        self.log.closed += 1

    def close(self):
        self.log.closed += 1


def _mail(**over):
    from app.announce_email import MailConfig

    base = {"host": "relay.example.com", "port": 25, "from_addr": FROM, "helo": HELO}
    base.update(over)
    return MailConfig(**base)


def _person(db, sub, *, email="p@example.com", org=("/org/HY/rf",), enabled=True, present=True):
    from app.models import DirectoryPerson

    db.add(DirectoryPerson(sub=sub, username=sub[:4], org_paths=list(org), enabled=enabled, shared=False,
                           present=present, email=email, synced_at=NOW))


def _sub(i: int) -> str:
    return f"{i:08d}-0000-4000-8000-000000000000"


def _announcement(db, *, title="年終盤點通知", body="12/20 下午停機盤點。\n請提早存檔。"):
    from app.models import Announcement

    a = Announcement(id=uuid.uuid4(), author_sub=ACTOR, title=title, body=body, audience="all",
                     starts_at=NOW - timedelta(minutes=1), created_at=NOW)
    db.add(a)
    db.commit()
    return a.id


def _run(db, aid):
    from app.announce_email import start_run

    run_id = start_run(db, announcement_id=aid, actor_sub=ACTOR, now=NOW, submit_key=f"t35c-{aid}")
    db.commit()
    return run_id


def _deliver(run_id, log: SmtpLog, **kw):
    from app.announce_email import deliver

    return deliver(run_id, mail=kw.pop("mail", _mail()), link=LINK, settings_link=SETTINGS_LINK,
                   smtp_factory=log.factory, now=NOW, **kw)


def _row(db, run_id):
    from app.models import AnnouncementEmailRun

    db.expire_all()
    return db.get(AnnouncementEmailRun, run_id)


def _parse(raw: bytes):
    return email.message_from_bytes(raw, policy=email.policy.default)


# ═══════════════════════════════════════════════════════════════════
# 1. 部門範圍:路徑段比對(計畫書 §3.2 ④)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("paths,expected", [
    (["/org/CB"], True),
    (["/org/HY"], True),
    (["/org/CB/rf/lab1"], True),
    (["/org/HY/emc"], True),
    (["/org/AR/x", "/org/HY/rf"], True),      # 多部門,任一符合
    (["/org/AR"], False),
    (["/org/WB/x"], False),
    (["/org/XZ"], False),
    (["/org/CBX"], False),                     # 🔴 只是字首相同
    (["/org/CBX/rf"], False),
    (["/org/HYdro"], False),
    (["/org/cb"], False),                      # 大小寫不同就是不同部門(路徑是 Keycloak 群組名)
    (["/org"], False),
    (["/CB"], False),
    ([], False),
    (["", None, 3], False),
])
def test_in_email_scope(paths, expected):
    from app.announce_email import in_email_scope

    assert in_email_scope(paths) is expected


# ═══════════════════════════════════════════════════════════════════
# 2. 收件人(驗收 4)
# ═══════════════════════════════════════════════════════════════════
def test_select_recipients_rules(db_session):
    from app.announce_email import select_recipients
    from app.models import EmailOptout

    _person(db_session, _sub(1), email="ok-hy@example.com", org=("/org/HY/rf",))
    _person(db_session, _sub(2), email="ok-cb@example.com", org=("/org/CB",))
    _person(db_session, _sub(3), email="multi@example.com", org=("/org/AR/x", "/org/CB/y"))
    _person(db_session, _sub(4), email="disabled@example.com", enabled=False)
    _person(db_session, _sub(5), email="gone@example.com", present=False)
    _person(db_session, _sub(6), email=None)                                   # 沒有已驗證信箱 → 略過
    _person(db_session, _sub(7), email="optout@example.com")                   # 退訂 → 略過
    _person(db_session, _sub(8), email="ar@example.com", org=("/org/AR",))
    _person(db_session, _sub(9), email="wb@example.com", org=("/org/WB/x",))
    _person(db_session, _sub(10), email="xz@example.com", org=("/org/XZ",))
    _person(db_session, _sub(11), email="nodept@example.com", org=())
    _person(db_session, _sub(12), email="cbx@example.com", org=("/org/CBX",))
    _person(db_session, _sub(13), email="OK-HY@example.com", org=("/org/HY",))  # 與 1 同一個信箱(大小寫不同)
    db_session.add(EmailOptout(sub=_sub(7)))
    db_session.commit()

    r = select_recipients(db_session)
    assert sorted(a.lower() for a in r.addresses) == ["multi@example.com", "ok-cb@example.com", "ok-hy@example.com"]
    assert r.skipped == 2, "範圍內但沒有已驗證信箱(6)或已退訂(7)"


def test_select_recipients_never_filters_by_email_in_sql():
    """🔴 SQL 只以 enabled / present 篩;信箱與部門在 Python 判斷(T35b 源碼守門的延伸)。

    以 AST 看 `where` / `filter` / `filter_by` 的**參數**:選出信箱欄(SELECT)可以,拿它當條件不行。
    """
    import ast
    import inspect
    import textwrap

    from app import announce_email

    tree = ast.parse(textwrap.dedent(inspect.getsource(announce_email.select_recipients)))
    conditions = [ast.unparse(n) for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and getattr(n.func, "attr", None) in ("where", "filter", "filter_by")]
    assert conditions, "找不到任何 where —— 掃描壞了"
    for cond in conditions:
        call_args = cond.split(".where(", 1)[-1]
        for needle in ("email", "org_paths"):
            assert needle not in call_args, f"🔴 select_recipients 以 {needle} 當 SQL 條件:{call_args}"


# ═══════════════════════════════════════════════════════════════════
# 3. 一封信的形狀(驗收 1)
# ═══════════════════════════════════════════════════════════════════
def test_message_shape():
    from app.announce_email import build_message

    raw = build_message(mail=_mail(), title="年終盤點通知", body="12/20 停機。", link=LINK,
                        settings_link=SETTINGS_LINK)
    msg = _parse(raw)
    assert msg["From"] == FROM and "<" not in msg["From"], "🔴 From 帶了顯示名稱(Exchange 會靜默丟棄)"
    assert msg["To"] == FROM
    for header in ("Cc", "Bcc"):
        assert msg[header] is None, f"🔴 信頭有 {header}"
    assert msg["Subject"] == "[站內信公告] 年終盤點通知"
    assert not msg.is_multipart() and msg.get_content_type() == "text/plain"
    assert msg.get_content_charset() == "utf-8"
    text = msg.get_content()
    for part in ("年終盤點通知", "12/20 停機。", LINK, SETTINGS_LINK, "請勿直接回覆"):
        assert part in text, f"內文缺「{part}」"
    assert msg["Message-ID"] and msg["Date"]


@pytest.mark.parametrize("title", [
    "第一行\r\nBcc: evil@example.com",
    "第一行\nX-Injected: 1",
    "第一行\rX-Injected: 1",
    "第一行 第二行",
    "第一行\x0bX-Injected: 1",
])
def test_subject_never_contains_line_breaks(title):
    from app.announce_email import build_message

    raw = build_message(mail=_mail(), title=title, body="b", link=LINK, settings_link=SETTINGS_LINK)
    msg = _parse(raw)
    assert msg["Bcc"] is None and msg["X-Injected"] is None, "🔴 標題注入了信頭"
    assert "\n" not in msg["Subject"] and "\r" not in msg["Subject"]
    assert msg["Subject"].startswith("[站內信公告] 第一行")


def test_body_is_plain_text_even_if_it_looks_like_html():
    from app.announce_email import build_message

    msg = _parse(build_message(mail=_mail(), title="t", body="<b>粗體</b><script>x</script>", link=LINK,
                               settings_link=SETTINGS_LINK))
    assert msg.get_content_type() == "text/plain"
    assert "<b>粗體</b>" in msg.get_content(), "純文字原樣保留(收信端不解讀 HTML)"


# ═══════════════════════════════════════════════════════════════════
# 4. 寄送:分批、連線、失敗、拒收(驗收 2)
# ═══════════════════════════════════════════════════════════════════
def _people(db, n, *, start=100):
    for i in range(start, start + n):
        _person(db, _sub(i), email=f"user{i}@example.com")
    db.commit()


def test_batches_of_50_on_one_connection_recipients_only_in_envelope(db_session):
    from app.models import EMAIL_RUN_DONE

    _people(db_session, 120)
    aid = _announcement(db_session)
    run_id = _run(db_session, aid)
    log = SmtpLog()
    _deliver(run_id, log)

    assert [len(c[2]) for c in log.calls] == [50, 50, 20]
    assert len(log.connections) == 1 and log.connections[0] == ("relay.example.com", 25, HELO)
    assert {c[0] for c in log.calls} == {1}, "三封應共用同一條連線"
    assert all(c[1] == FROM for c in log.calls)
    everyone = {a for c in log.calls for a in c[2]}
    assert len(everyone) == 120
    for _conn, _frm, rcpts, raw in log.calls:
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        for a in rcpts:
            assert a not in text, "🔴 收件人位址出現在信的內容或信頭(其他人看得到)"
    row = _row(db_session, run_id)
    assert (row.status, row.recipients, row.sent, row.failed, row.skipped) == (EMAIL_RUN_DONE, 120, 120, 0, 0)
    assert row.finished_at is not None
    assert log.closed >= 1, "寄完要關連線"


def test_a_failed_batch_is_counted_not_retried_and_next_batch_reconnects(db_session):
    _people(db_session, 120)
    run_id = _run(db_session, _announcement(db_session))
    log = SmtpLog(fail_calls={2})
    _deliver(run_id, log)

    assert [len(c[2]) for c in log.calls] == [50, 50, 20], "🔴 失敗的那批被重寄了"
    assert [c[0] for c in log.calls] == [1, 1, 2], "失敗之後下一批應重開連線"
    row = _row(db_session, run_id)
    assert (row.sent, row.failed) == (70, 50)


def test_refused_recipients_count_as_failed(db_session):
    _people(db_session, 3)
    run_id = _run(db_session, _announcement(db_session))
    log = SmtpLog(refuse={1: ["user101@example.com"]})
    _deliver(run_id, log)
    row = _row(db_session, run_id)
    assert (row.recipients, row.sent, row.failed) == (3, 2, 1)


def test_relay_unreachable_marks_everyone_failed_and_finishes(db_session):
    from app.models import EMAIL_RUN_DONE

    _people(db_session, 60)
    run_id = _run(db_session, _announcement(db_session))
    log = SmtpLog(connect_error=OSError("connection refused"))
    _deliver(run_id, log)
    row = _row(db_session, run_id)
    assert (row.status, row.sent, row.failed) == (EMAIL_RUN_DONE, 0, 60)


def test_no_recipients_finishes_without_connecting(db_session):
    run_id = _run(db_session, _announcement(db_session))
    log = SmtpLog()
    _deliver(run_id, log)
    row = _row(db_session, run_id)
    assert log.connections == [] and (row.recipients, row.sent) == (0, 0)


# ═══════════════════════════════════════════════════════════════════
# 5. 一則最多寄一次(驗收 3)
# ═══════════════════════════════════════════════════════════════════
def test_second_start_run_is_refused(db_session):
    from app.announce_email import AlreadySent, start_run

    aid = _announcement(db_session)
    _run(db_session, aid)
    with pytest.raises(AlreadySent):
        start_run(db_session, announcement_id=aid, actor_sub=ACTOR, now=NOW, submit_key="another-key")
    db_session.rollback()


def test_deliver_twice_sends_once(db_session):
    _people(db_session, 3)
    run_id = _run(db_session, _announcement(db_session))
    log = SmtpLog()
    _deliver(run_id, log)
    _deliver(run_id, log)
    assert len(log.calls) == 1, "🔴 同一筆寄送紀錄寄了兩次"


# ═══════════════════════════════════════════════════════════════════
# 6. 啟動時標中斷(驗收 5)
# ═══════════════════════════════════════════════════════════════════
def test_mark_interrupted_only_touches_sending(db_session):
    from app.announce_email import mark_interrupted
    from app.models import EMAIL_RUN_DONE, EMAIL_RUN_INTERRUPTED, AnnouncementEmailRun

    a1, a2 = _announcement(db_session), _announcement(db_session)
    r1 = _run(db_session, a1)
    r2 = _run(db_session, a2)
    db_session.get(AnnouncementEmailRun, r2).status = EMAIL_RUN_DONE
    db_session.commit()

    assert mark_interrupted(db_session, now=NOW) == 1
    db_session.commit()
    assert _row(db_session, r1).status == EMAIL_RUN_INTERRUPTED and _row(db_session, r1).finished_at is not None
    assert _row(db_session, r2).status == EMAIL_RUN_DONE


def test_interrupted_run_is_not_delivered(db_session):
    from app.announce_email import mark_interrupted

    _people(db_session, 3)
    run_id = _run(db_session, _announcement(db_session))
    mark_interrupted(db_session, now=NOW)
    db_session.commit()
    log = SmtpLog()
    _deliver(run_id, log)
    assert log.calls == [], "🔴 中斷的紀錄被補寄(不存誰收到,補寄會讓人收兩封)"


def test_startup_marks_interrupted_and_survives_db_failure(monkeypatch, capsys):
    from app import main

    def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(main, "_mark_email_runs_interrupted", boom, raising=False)
    # 啟動流程本身不得因 DB 壞掉而失敗:直接呼叫啟動鉤子
    main.on_startup_email_check(now=NOW)
    out = capsys.readouterr().out
    assert "email_interrupt_check_failed" in out


# ═══════════════════════════════════════════════════════════════════
# 7. 設定檢查(驗收 6)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("over,reason", [
    ({"from_addr": "站內信 <inbox-noreply@example.com>"}, "from_not_bare"),
    ({"from_addr": "Inbox <inbox-noreply@example.com>"}, "from_not_bare"),
    ({"from_addr": "no-at-sign"}, "from_not_bare"),
    ({"from_addr": ""}, "missing"),
    ({"host": ""}, "missing"),
    ({"helo": ""}, "missing"),
    ({"helo": "catsapp.sporton.com.tw"}, "helo_forbidden"),
    ({"helo": "CATSAPP.sporton.com.tw"}, "helo_forbidden"),
    ({"helo": "localhost"}, "helo_not_fqdn"),
    ({"helo": "bad helo.example.com"}, "helo_not_fqdn"),
])
def test_mail_config_rejects(over, reason):
    from app.announce_email import mail_config

    env = {"host": "relay.example.com", "port": "25", "from_addr": FROM, "helo": HELO, **over}
    cfg, why = mail_config(**env)
    assert cfg is None and why == reason


def test_mail_config_accepts_and_parses_port():
    from app.announce_email import mail_config

    cfg, why = mail_config(host="relay.example.com", port="", from_addr=FROM, helo=HELO)
    assert why is None and cfg.port == 25 and cfg.from_addr == FROM
    cfg, why = mail_config(host="relay.example.com", port="x", from_addr=FROM, helo=HELO)
    assert cfg is None and why == "bad_port"


def test_settings_expose_smtp_variables_and_env_example_lists_them():
    from tests.conftest import ROOT

    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("INBOX_SMTP_HOST", "INBOX_SMTP_PORT", "INBOX_SMTP_FROM", "INBOX_SMTP_HELO"):
        assert f"{name}=" in text, f".env.example 缺 {name}"
    import re

    m = re.search(r"^INBOX_SMTP_HOST=(.*)$", text, re.M)
    assert m and m.group(1).strip() == "", "🔴 relay 位址不得寫進公開 repo"


# ═══════════════════════════════════════════════════════════════════
# 8. log(驗收 7)
# ═══════════════════════════════════════════════════════════════════
def test_log_has_numbers_only(db_session, capsys):
    import json

    _people(db_session, 60)
    aid = _announcement(db_session, title="機密標題XYZ", body="機密內文ABC")
    run_id = _run(db_session, aid)
    capsys.readouterr()
    _deliver(run_id, SmtpLog(fail_calls={1}))
    out = capsys.readouterr().out
    for secret in ("機密標題XYZ", "機密內文ABC", "@example.com", "lost while sending"):
        assert secret not in out, f"🔴 log 出現「{secret}」"
    events = {json.loads(x)["event"] for x in out.splitlines() if x.startswith("{")}
    assert {"announcement_email_started", "announcement_email_batch_failed", "announcement_email_done"} <= events
