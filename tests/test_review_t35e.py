# -*- coding: utf-8 -*-
"""T35e:公告寄 Email 獨立安全複驗的修正(F1–F8、D1)。

計畫與處置表:`docs/dev-logs/2026-12-04_T35e_安全複驗與發v0.3.0.md`〈複驗回來後的處置〉。
每一支都對應處置表的一列;F9(`0006` 降版不鎖表)不修,理由寫在處置表。

🔴 不連任何真的 SMTP:假 SMTP 與 T35c / T35d 同一個 `SmtpLog`。
🔴 測試資料全是虛構的人與 `example.com` 信箱(憲法第三條3)。
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_announce_email_t35c import SmtpLog
from tests.test_announce_email_t35d import (  # noqa: F401 —— mail_client 是 fixture
    API,
    NEW,
    SELF_SUB,
    _announcer,
    _count,
    _csrf,
    _envelope,
    _grant,
    _now,
    _person,
    _runs,
    _seed_people,
    mail_client,
)

REPO = Path(__file__).resolve().parent.parent
FROM = "inbox-noreply@example.com"
HELO = "cats-inbox.example.com"

pg = pytest.mark.skipif(
    not os.getenv("INBOX_TEST_DB_URL"),
    reason="需要真的 PostgreSQL:設 INBOX_TEST_DB_URL 後才跑(見 tests/pg_local.sh)",
)


def _s(i: int) -> str:
    return f"{i:08d}-0000-4000-8000-0000000000ee"


def _key(html: str) -> str:
    m = re.search(r'name="submit_key"\s+value="([^"]+)"', html)
    assert m, "表單裡沒有 submit_key"
    return m.group(1)


def _form(http, **over):
    """取一張發布表單,回傳(要送出的欄位)。勾寄信、帶 CSRF 與送出代碼。"""
    html = http.get(NEW).text
    data = {"title": "年終盤點", "body": "12/20 下午停機。", "audience": "all",
            "starts_at": "", "ends_at": "", "send_email": "on",
            "csrf_token": _csrf(html), "submit_key": _key(html)}
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


def _api(http, *, key: str | None = "k-1", **payload):
    body = {"title": "年終盤點", "body": "12/20 下午停機。", "send_email": True, **payload}
    headers = {} if key is None else {"Idempotency-Key": key}
    return http.post(API, json=body, headers=headers)


def _per_address(log: SmtpLog) -> dict[str, int]:
    seen: dict[str, int] = {}
    for _c, _f, rcpts, _raw in log.calls:
        for a in rcpts:
            seen[a] = seen.get(a, 0) + 1
    return seen


# ═══════════════════════════════════════════════════════════════════
# F7:`.env` 值檢查
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("port", ["²", "١٢", "２５", "25 ", "0", "65536", "-1"])
def test_f7_odd_port_is_bad_port_not_crash(port):
    """`"²".isdigit()` 是 True 而 `int("²")` 丟 ValueError —— 建 app 時炸,整個服務起不來。"""
    from app.announce_email import mail_config

    cfg, why = mail_config(host="relay.example.com", port=port, from_addr=FROM, helo=HELO)
    if port == "25 ":       # 頭尾空白照舊去掉,是合法值
        assert why is None and cfg.port == 25
    else:
        assert (cfg, why) == (None, "bad_port")


@pytest.mark.parametrize("addr", [
    "a,b@example.com", "a;b@example.com", "a@example.com,b@example.com", "站內信@example.com",
    "noreply@例子.com", "noreply@localhost", "noreply@example", "a(b)@example.com", "a:b@example.com",
    "a[b]@example.com", "a\\b@example.com", "noreply@example..com",
])
def test_f7_from_must_be_ascii_local_at_fqdn(addr):
    from app.announce_email import mail_config

    cfg, why = mail_config(host="relay.example.com", port="25", from_addr=addr, helo=HELO)
    assert (cfg, why) == (None, "from_not_bare"), addr


def test_f7_good_from_still_passes():
    from app.announce_email import mail_config

    cfg, why = mail_config(host="relay.example.com", port="25",
                           from_addr="first.last+inbox@mail.example.com", helo=HELO)
    assert why is None and cfg.from_addr == "first.last+inbox@mail.example.com"


def test_f7_startup_survives_config_check_crash(monkeypatch, capsys):
    """啟動時的設定檢查若丟例外,不得讓服務起不來(只 log 類別名)。"""
    from app import announce_email, main

    def boom(**_kw):
        raise ValueError("secret-relay.internal 不該進 log")

    monkeypatch.setattr(main, "_mark_email_runs_interrupted", lambda _now: 0, raising=False)
    monkeypatch.setattr(announce_email, "mail_config", boom)
    main.on_startup_email_check(now=_now())
    out = capsys.readouterr().out
    assert '"email_config"' in out and "ValueError" in out
    assert "secret-relay" not in out


# ═══════════════════════════════════════════════════════════════════
# F4:SMTP DATA 一律 CRLF
# ═══════════════════════════════════════════════════════════════════
def test_f4_message_bytes_use_crlf_only():
    from email import message_from_bytes, policy

    from app.announce_email import MailConfig, build_message

    mail = MailConfig(host="h", port=25, from_addr=FROM, helo=HELO)
    raw = build_message(mail=mail, title="年終盤點", body="12/20 下午停機。\n.\n第二行",
                        link="https://x.example.com/inbox/", settings_link="https://x.example.com/inbox/settings")
    assert re.search(rb"(?<!\r)\n", raw) is None, "🔴 有不帶 CR 的 LF(RFC 5321 要求 CRLF)"
    assert b"\r\n\r\n" in raw, "信頭與內文之間要有空行"
    msg = message_from_bytes(raw, policy=policy.default)
    assert msg["Subject"].startswith("[站內信公告] ") and msg["From"] == FROM
    assert "第二行" in msg.get_content()


# ═══════════════════════════════════════════════════════════════════
# F3:非 ASCII 與會被改寫的字元不收
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("addr", [
    "用戶@example.com", "user@例子.com", "a<b@example.com", "a>b@example.com", "a(b)@example.com",
    "a[b]@example.com", "a,b@example.com", "a;b@example.com", "a:b@example.com", '"a"@example.com',
    "a\\b@example.com", "é@example.com",
])
def test_f3_verified_email_rejects_non_ascii_and_specials(addr):
    from app.directory import _verified_email

    assert _verified_email({"email": addr, "email_verified": True}) is None, addr


def test_f3_ordinary_addresses_still_pass():
    from app.directory import _verified_email

    for addr in ("first.last+tag@sub.example.com", "o'brien@example.com", "a_b-c@example.co"):
        assert _verified_email({"email": addr, "email_verified": True}) == addr


def test_f3_bad_address_already_in_db_is_skipped_not_mailed(db_session):
    """縱深:資料庫裡若已經有壞位址(修正前同步進來的),選收件人時照樣略過,不讓它毒到整批。"""
    from app.announce_email import select_recipients

    _person(db_session, _s(1), email="ok1@example.com", org=("/org/CB",))
    _person(db_session, _s(2), email="用戶@example.com", org=("/org/CB",))
    _person(db_session, _s(3), email="ok2@example.com", org=("/org/CB",))
    db_session.commit()
    r = select_recipients(db_session)
    assert r.addresses == ("ok1@example.com", "ok2@example.com") and r.skipped == 1


# ═══════════════════════════════════════════════════════════════════
# F6:兩個 sub 掛同一個信箱,一個退訂 → 那個信箱不寄
# ═══════════════════════════════════════════════════════════════════
def test_f6_optout_wins_over_shared_address(db_session):
    from app.announce_email import select_recipients
    from app.models import EmailOptout

    _person(db_session, _s(1), email="Same@example.com", org=("/org/CB",))
    _person(db_session, _s(2), email="same@example.com", org=("/org/CB",))
    _person(db_session, _s(3), email="other@example.com", org=("/org/HY",))
    db_session.add(EmailOptout(sub=_s(1)))
    db_session.commit()
    r = select_recipients(db_session)
    assert r.addresses == ("other@example.com",), "🔴 退訂的人的信箱經由另一個 sub 照收"
    assert r.skipped == 2


# ═══════════════════════════════════════════════════════════════════
# F2:退不了訂的人不寄(`reader` 停用、本地帳號停用)
# ═══════════════════════════════════════════════════════════════════
def test_f2_people_who_cannot_opt_out_are_not_mailed(db_session):
    from app.announce_email import select_recipients
    from app.authz import ROLE_ANNOUNCER, ROLE_READER
    from app.models import AppUser
    from app.repo import create_user_for_pre_grant, set_role_enabled

    _person(db_session, _s(1), email="never@example.com", org=("/org/CB",))        # 沒登入過 → 寄
    _person(db_session, _s(2), email="reader@example.com", org=("/org/CB",))       # reader 啟用 → 寄
    _person(db_session, _s(3), email="readeroff@example.com", org=("/org/CB",))    # reader 停用 → 不寄
    _person(db_session, _s(4), email="inactive@example.com", org=("/org/HY",))     # 本地帳號停用 → 不寄
    _person(db_session, _s(5), email="pregrant@example.com", org=("/org/HY",))     # 先派角色、沒登入過 → 寄
    db_session.commit()
    _grant(db_session, _s(2), ROLE_READER)
    _grant(db_session, _s(3), ROLE_READER)
    set_role_enabled(db_session, _s(3), ROLE_READER, enabled=False)
    db_session.add(AppUser(sub=_s(4), is_active=False))
    create_user_for_pre_grant(db_session, _s(5))
    db_session.commit()
    _grant(db_session, _s(5), ROLE_ANNOUNCER)

    r = select_recipients(db_session)
    assert set(r.addresses) == {"never@example.com", "reader@example.com", "pregrant@example.com"}
    assert r.skipped == 2


def test_f2_end_to_end_reader_disabled_gets_no_mail(mail_client, db_session):
    from app.authz import ROLE_READER
    from app.repo import set_role_enabled
    from tests.test_announce_email_t35d import _sub

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, _no = _seed_people(db_session)
    off = "cb@example.com"
    cb_sub = _sub(1)        # `_seed_people` 裡 CB 那個人;把他的 reader 停掉
    _grant(db_session, cb_sub, ROLE_READER)
    set_role_enabled(db_session, cb_sub, ROLE_READER, enabled=False)
    db_session.commit()
    r = http.post(NEW, data=_form(http), follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    assert _envelope(log) == yes - {off}


# ═══════════════════════════════════════════════════════════════════
# F5:已經失效的公告不寄
# ═══════════════════════════════════════════════════════════════════
def test_f5_expired_window_with_mail_is_400_and_writes_nothing(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = _api(http, starts_at="2020-01-01T00:00:00+00:00", ends_at="2020-01-02T00:00:00+00:00")
    assert r.status_code == 400 and r.json()["error"] == "expired_email", r.text
    assert _count(db_session, Announcement) == 0 and _runs(db_session) == [] and log.calls == []


def test_f5_expired_window_without_mail_is_unchanged(mail_client, db_session):
    """沒勾寄信:照舊收下(T09 的行為不動;站內看不到是發布人自己的事)。"""
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    r = _api(http, key=None, send_email=False,
             starts_at="2020-01-01T00:00:00+00:00", ends_at="2020-01-02T00:00:00+00:00")
    assert r.status_code == 201, r.text


def test_f5_form_expired_window_is_400(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = http.post(NEW, data=_form(http, starts_at="2020-01-01T08:00", ends_at="2020-01-02T08:00"),
                  follow_redirects=False)
    assert r.status_code == 400 and "失效" in r.text
    assert _count(db_session, Announcement) == 0 and log.calls == []


# ═══════════════════════════════════════════════════════════════════
# F8:收尾只在 `sending` 時改狀態;單一 worker 寫死
# ═══════════════════════════════════════════════════════════════════
def test_f8_final_write_does_not_overwrite_interrupted(db_session):
    from app.announce_email import MailConfig, deliver, start_run
    from app.models import EMAIL_RUN_INTERRUPTED, Announcement, AnnouncementEmailRun

    for i in range(3):
        _person(db_session, _s(i + 1), email=f"p{i}@example.com", org=("/org/CB",))
    ann = Announcement(author_sub=SELF_SUB, title="t", body="b", audience="all", starts_at=_now())
    db_session.add(ann)
    db_session.flush()
    run_id = start_run(db_session, announcement_id=ann.id, actor_sub=SELF_SUB, now=_now(), submit_key="f8")
    db_session.commit()

    class Interrupting(SmtpLog):
        """寄到一半,別的行程把這筆標成中斷(多 worker 時啟動鉤子會這樣做)。"""

        def factory(self, host, port, helo):
            from app.db import session_scope
            from app.models import AnnouncementEmailRun as Run

            with session_scope() as s:
                s.get(Run, run_id).status = EMAIL_RUN_INTERRUPTED
            return super().factory(host, port, helo)

    log = Interrupting()
    deliver(run_id, mail=MailConfig(host="h", port=25, from_addr=FROM, helo=HELO),
            link="https://x.example.com/", settings_link="https://x.example.com/s", smtp_factory=log.factory)
    db_session.expire_all()
    run = db_session.get(AnnouncementEmailRun, run_id)
    assert run.status == EMAIL_RUN_INTERRUPTED, "🔴 收尾把別人標的 interrupted 覆寫成 done"
    assert (run.sent, run.failed) == (3, 0), "數字是事實,照樣寫回"


def test_f8_dockerfile_pins_single_worker():
    text = (REPO / "Dockerfile").read_text(encoding="utf-8")
    cmd = [ln for ln in text.splitlines() if ln.startswith("CMD ")]
    assert len(cmd) == 1
    assert '"--workers", "1"' in cmd[0], "🔴 沒寫死單一 worker:WEB_CONCURRENCY 會讓啟動鉤子把別人的寄送標中斷"


# ═══════════════════════════════════════════════════════════════════
# D1:每位發布人每 24 小時最多 3 則寄信公告
# ═══════════════════════════════════════════════════════════════════
def test_d1_fourth_mailing_in_24h_is_400(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    for i in range(3):
        assert _api(http, key=f"d1-{i}").status_code == 201
    calls = len(log.calls)
    r = _api(http, key="d1-3")
    assert r.status_code == 400 and r.json()["error"] == "email_rate_limited", r.text
    assert _count(db_session, Announcement) == 3 and len(_runs(db_session)) == 3
    assert len(log.calls) == calls, "🔴 超過額度還寄了"
    # 不勾寄信的公告不受限
    assert _api(http, key=None, send_email=False).status_code == 201


def test_d1_old_runs_and_other_people_do_not_count(mail_client, db_session):
    from app.announce_email import start_run
    from app.models import Announcement

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    old = _now() - timedelta(hours=25)
    for i in range(3):
        a = Announcement(author_sub=SELF_SUB, title="舊", body="b", audience="all", starts_at=old)
        db_session.add(a)
        db_session.flush()
        start_run(db_session, announcement_id=a.id, actor_sub=SELF_SUB, now=old, submit_key=f"old-{i}")
        b = Announcement(author_sub=_s(9), title="別人", body="b", audience="all", starts_at=_now())
        db_session.add(b)
        db_session.flush()
        start_run(db_session, announcement_id=b.id, actor_sub=_s(9), now=_now(), submit_key=f"other-{i}")
    db_session.commit()
    assert _api(http, key="d1-new").status_code == 201, "25 小時前的與別人的不算在我的額度裡"


def test_d1_form_shows_rate_limit_message(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    for i in range(3):
        assert http.post(NEW, data=_form(http), follow_redirects=False).status_code == 303
    r = http.post(NEW, data=_form(http), follow_redirects=False)
    assert r.status_code == 400 and "24 小時" in r.text


@pg
def test_d1_quota_check_serializes_per_actor_on_postgres(alembic_cfg, pg_engine):
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    from app.announce_email import check_email_quota

    command.upgrade(alembic_cfg, "head")
    a, b = _s(1), _s(2)
    with Session(pg_engine) as s1, Session(pg_engine) as s2:
        check_email_quota(s1, actor_sub=a, now=_now())          # s1 沒結束 → 鎖還在
        s2.execute(text("SET LOCAL lock_timeout = '300ms'"))
        check_email_quota(s2, actor_sub=b, now=_now())          # 別人不受影響
        with pytest.raises(OperationalError):
            check_email_quota(s2, actor_sub=a, now=_now())      # 🔴 同一個人要等 s1
        s2.rollback()
        s1.rollback()


# ═══════════════════════════════════════════════════════════════════
# F1:重送不寄第二次
# ═══════════════════════════════════════════════════════════════════
def test_f1_form_carries_a_fresh_submit_key(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    k1, k2 = _key(http.get(NEW).text), _key(http.get(NEW).text)
    assert k1 != k2
    uuid.UUID(k1)


def test_f1_double_submit_sends_once(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, _no = _seed_people(db_session)
    data = _form(http)
    r1 = http.post(NEW, data=data, follow_redirects=False)
    r2 = http.post(NEW, data=data, follow_redirects=False)      # 同一張表單再送一次(連點兩下)
    assert r1.status_code == r2.status_code == 303
    assert r1.headers["location"] == r2.headers["location"], "第二次要導到第一次那則的狀態頁"
    assert r1.headers["location"].endswith("/email")
    assert _count(db_session, Announcement) == 1, "🔴 重送長出第二則公告"
    assert len(_runs(db_session)) == 1
    assert _per_address(log) == {a: 1 for a in yes}, "🔴 每人收到不只一封"


def test_f1_form_without_submit_key_is_400(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    for bad in (None, "", "not-a-uuid"):
        r = http.post(NEW, data=_form(http, submit_key=bad), follow_redirects=False)
        assert r.status_code == 400, bad
    assert _count(db_session, Announcement) == 0 and log.calls == []


def test_f1_form_without_mail_ignores_submit_key(mail_client, db_session):
    """沒勾寄信:行為與 0.2.0 相同(送出代碼只管寄信)。"""
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    r = http.post(NEW, data=_form(http, send_email=None, submit_key=None), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/inbox/"


def test_f1_api_requires_idempotency_key_when_mailing(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    for key in (None, "", "a\tb", "a b", "x" * 129):
        r = _api(http, key=key)
        assert r.status_code == 400, (key, r.text)
    assert _count(db_session, Announcement) == 0 and log.calls == []


def test_f1_api_same_key_twice_is_409_and_sends_once(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, _no = _seed_people(db_session)
    r1 = _api(http, key="evt-42")
    r2 = _api(http, key="evt-42")
    assert r1.status_code == 201 and r2.status_code == 409, r2.text
    assert r2.json() == {"error": "duplicate_submit", "id": r1.json()["id"]}, "409 要告訴呼叫方第一次那則是哪一則"
    assert _count(db_session, Announcement) == 1 and len(_runs(db_session)) == 1
    assert _per_address(log) == {a: 1 for a in yes}


def test_f1_race_after_precheck_still_sends_once(mail_client, db_session, monkeypatch):
    """兩個請求都通過了事前檢查(PostgreSQL 上會被鎖排隊;這裡模擬漏網)→ UNIQUE 擋下、整筆回滾。"""
    from app import announce_email
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, _no = _seed_people(db_session)
    assert _api(http, key="race").status_code == 201
    real = announce_email.find_submission
    calls = {"n": 0}

    def blind_first(session, **kw):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(session, **kw)

    monkeypatch.setattr(announce_email, "find_submission", blind_first)
    r = _api(http, key="race")
    assert r.status_code == 409, r.text
    assert _count(db_session, Announcement) == 1, "🔴 UNIQUE 撞到後公告沒有回滾"
    assert _per_address(log) == {a: 1 for a in yes}


@pg
def test_f1_submit_key_unique_per_actor_in_pg(alembic_cfg, pg_engine):
    from alembic import command
    from sqlalchemy import text

    from tests.test_schema import _insert_announcement_sql

    sql = ("INSERT INTO announcement_email_run (announcement_id, actor_sub, status, started_at, submit_key) "
           "VALUES (CAST(:aid AS uuid), :a, 'sending', now(), :k)")
    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        conn.execute(text(sql), {"aid": _insert_announcement_sql(conn), "a": _s(1), "k": "same"})
        conn.execute(text(sql), {"aid": _insert_announcement_sql(conn), "a": _s(2), "k": "same"})  # 別人可以
    with pytest.raises(Exception, match="submit_key"):
        with pg_engine.begin() as conn:
            conn.execute(text(sql), {"aid": _insert_announcement_sql(conn), "a": _s(1), "k": "same"})
    with pytest.raises(Exception, match="submit_key"):
        with pg_engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO announcement_email_run (announcement_id, actor_sub, status, started_at) "
                "VALUES (CAST(:aid AS uuid), :a, 'sending', now())"),
                {"aid": _insert_announcement_sql(conn), "a": _s(1)})          # NOT NULL
