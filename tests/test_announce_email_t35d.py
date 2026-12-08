# -*- coding: utf-8 -*-
"""T35d:發布頁勾選「同時寄 Email」+ 寄送狀態頁 + 設定頁的部門範圍。

計畫:`docs/dev-logs/2026-12-04_T35d_發布頁勾選寄Email.md`(驗收 1–7)。
上位:`docs/plans/公告寄Email計畫書.md` v1.3 §3.1、§3.4、§3.7。

🔴 不連任何真的 SMTP:`app.state.smtp_factory` 注入假的(與 T35c 同一個 `SmtpLog`)。
🔴 測試資料全是虛構的人與 `example.com` 信箱(憲法第三條3)。
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import _build_app, _login
from tests.test_announce_email_t35c import SmtpLog

SELF_SUB = "11111111-2222-3333-4444-555555555555"   # 替身簽出的 sub
NEW = "/inbox/announcements/new"
API = "/inbox/api/v1/announcements"
FROM = "inbox-noreply@example.com"
HELO = "cats-inbox.example.com"
MAIL_ENV = {"INBOX_SMTP_HOST": "relay.example.com", "INBOX_SMTP_FROM": FROM, "INBOX_SMTP_HELO": HELO}


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ─────────────────────────────────────────────────────────────────────
# fixture
# ─────────────────────────────────────────────────────────────────────
def _close(http):
    import app.config as config

    config.get_settings.cache_clear()


@pytest.fixture()
def mail_client(idp, clock, monkeypatch, db_session, sqlite_url):
    """SMTP 已設定的 app + 假 SMTP。回傳 (http, transport, smtp_log)。"""
    http, transport = _build_app(idp, clock, monkeypatch, sqlite_url, **MAIL_ENV)
    log = SmtpLog()
    http.app.state.smtp_factory = log.factory
    yield http, transport, log
    _close(http)


@pytest.fixture()
def nomail_client(idp, clock, monkeypatch, db_session, sqlite_url):
    """SMTP **沒**設定的 app(三個變數都空)。假 SMTP 照樣掛著,用來證明零呼叫。"""
    for k in MAIL_ENV:
        monkeypatch.delenv(k, raising=False)
    http, transport = _build_app(idp, clock, monkeypatch, sqlite_url)
    log = SmtpLog()
    http.app.state.smtp_factory = log.factory
    yield http, transport, log
    _close(http)


def _grant(db_session, sub: str, role: str) -> None:
    from app.models import AppUser
    from app.repo import grant_role

    if db_session.get(AppUser, sub) is None:
        db_session.add(AppUser(sub=sub, is_active=True))
        db_session.flush()
    grant_role(db_session, sub, role, granted_by="test")
    db_session.commit()


def _announcer(http, transport, db_session):
    from app.authz import ROLE_ANNOUNCER

    _login(http, transport)
    _grant(db_session, SELF_SUB, ROLE_ANNOUNCER)


def _person(db_session, sub, *, email="x@example.com", org=("/org/HY/rf",), enabled=True, present=True):
    from app.models import DirectoryPerson

    db_session.add(DirectoryPerson(sub=sub, username=sub[:4], org_paths=list(org), enabled=enabled,
                                   shared=False, present=present, email=email, synced_at=_now()))


def _sync_run(db_session, *, at: datetime) -> None:
    from app.models import DirectorySyncRun

    db_session.add(DirectorySyncRun(synced_at=at, actor_sub=SELF_SUB, total=0, added=0, disabled=0,
                                    changed=0, gone=0))


def _sub(i: int) -> str:
    return f"{i:08d}-0000-4000-8000-0000000000aa"


def _seed_people(db_session):
    """CB、HY 各一人可寄;其餘全是反向(計畫書 §3.2)。回傳 (應收的信箱, 不應收的信箱)。"""
    from app.models import EmailOptout

    yes = {"cb@example.com": ("/org/CB/rf",), "hy@example.com": ("/org/HY",)}
    for i, (addr, org) in enumerate(yes.items(), start=1):
        _person(db_session, _sub(i), email=addr, org=org)
    no = {
        "disabled@example.com": {"enabled": False},
        "gone@example.com": {"present": False},
        "optout@example.com": {},
        "ar@example.com": {"org": ("/org/AR/x",)},
        "wb@example.com": {"org": ("/org/WB",)},
        "xz@example.com": {"org": ("/org/XZ/y",)},
        "nodept@example.com": {"org": ()},
        "cbx@example.com": {"org": ("/org/CBX/rf",)},
    }
    for i, (addr, kw) in enumerate(no.items(), start=10):
        _person(db_session, _sub(i), email=addr, **kw)
        if addr.startswith("optout"):
            db_session.add(EmailOptout(sub=_sub(i)))
    _person(db_session, _sub(30), email=None, org=("/org/HY/rf",))   # 名冊上沒有已驗證信箱
    _sync_run(db_session, at=_now() - timedelta(hours=1))
    db_session.commit()
    return set(yes), set(no)


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "表單裡沒有 csrf_token"
    return m.group(1)


def _submit(http, *, send_email: bool, **fields):
    data = {"title": "年終盤點", "body": "12/20 下午停機。", "audience": "all",
            "starts_at": "", "ends_at": "", **fields}
    if send_email:
        data["send_email"] = "on"
    html = http.get(NEW).text
    data["csrf_token"] = _csrf(html)
    # T35e 複驗 F1:表單帶一次性送出代碼。每次呼叫都重新取一張表單 → 每次都是新的一次送出
    data["submit_key"] = re.search(r'name="submit_key"\s+value="([^"]+)"', html).group(1)
    return http.post(NEW, data=data, follow_redirects=False)


def _count(db_session, model) -> int:
    from sqlalchemy import func, select

    db_session.expire_all()
    return int(db_session.scalar(select(func.count()).select_from(model)) or 0)


def _runs(db_session):
    from app.models import AnnouncementEmailRun

    db_session.expire_all()
    return db_session.query(AnnouncementEmailRun).all()


def _envelope(log: SmtpLog) -> set[str]:
    return {a for _c, _f, rcpts, _raw in log.calls for a in rcpts}


def _form_time(dt: datetime) -> str:
    """UTC → 表單的台北時間字串(`datetime-local`)。"""
    return dt.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M")


# ═══════════════════════════════════════════════════════════════════
# 1. 預設不勾:行為與現在相同(驗收 1)
# ═══════════════════════════════════════════════════════════════════
def test_unticked_publishes_without_mail(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)

    r = _submit(http, send_email=False)
    assert r.status_code == 303 and r.headers["location"] == "/inbox/"
    assert _count(db_session, Announcement) == 1
    assert _runs(db_session) == [] and log.calls == [] and log.connections == []


def test_checkbox_is_unticked_by_default(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    html = http.get(NEW).text
    box = re.search(r"<input[^>]*name=\"send_email\"[^>]*>", html)
    assert box, "發布頁沒有 send_email 勾選框"
    assert "checked" not in box.group(0), "🔴 勾選框預設必須不勾(計畫書 §3.1 ①)"
    assert "disabled" not in box.group(0)


# ═══════════════════════════════════════════════════════════════════
# 2. 勾選 → 寄送紀錄 + 背景寄 + 狀態頁(驗收 2、4)
# ═══════════════════════════════════════════════════════════════════
def test_ticked_sends_only_to_cb_hy_and_redirects_to_status(mail_client, db_session):
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, no = _seed_people(db_session)

    r = _submit(http, send_email=True)
    assert r.status_code == 303, r.text[:300]
    runs = _runs(db_session)
    assert len(runs) == 1
    aid = str(runs[0].announcement_id)
    assert r.headers["location"] == f"/inbox/announcements/{aid}/email"

    sent_to = _envelope(log)
    assert sent_to == yes, f"信封收件人不對:{sorted(sent_to)}"
    assert not (sent_to & no), f"🔴 寄給了不該寄的人:{sorted(sent_to & no)}"
    run = runs[0]
    assert (run.status, run.recipients, run.sent, run.failed) == ("done", 2, 2, 0)
    # 範圍內沒寄的:退訂 1 + 沒有已驗證信箱 1(停用、消失、範圍外不算「略過」)
    assert run.skipped == 2
    assert run.actor_sub == SELF_SUB


def test_status_page_shows_numbers(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    loc = _submit(http, send_email=True).headers["location"]

    r = http.get(loc)
    assert r.status_code == 200
    assert 'data-status="done"' in r.text
    assert 'data-sent="2"' in r.text and 'data-failed="0"' in r.text and 'data-skipped="2"' in r.text
    assert "no-store" in r.headers.get("cache-control", "")
    # 🔴 狀態頁不列任何收件人(表裡本來就沒有,頁面也不能從別處撈)
    for addr in ("cb@example.com", "hy@example.com"):
        assert addr not in r.text


def test_status_page_interrupted_wording(mail_client, db_session):
    from app.models import AnnouncementEmailRun

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    loc = _submit(http, send_email=True).headers["location"]
    run = _runs(db_session)[0]
    db_session.get(AnnouncementEmailRun, run.id).status = "interrupted"
    db_session.commit()
    r = http.get(loc)
    assert 'data-status="interrupted"' in r.text and "中斷" in r.text


def test_status_page_requires_announcer(mail_client, db_session):
    from app.authz import ROLE_ANNOUNCER
    from app.repo import set_role_enabled

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    loc = _submit(http, send_email=True).headers["location"]
    set_role_enabled(db_session, SELF_SUB, ROLE_ANNOUNCER, enabled=False)
    db_session.commit()
    assert http.get(loc).status_code == 403


@pytest.mark.parametrize("tail", ["not-a-uuid", str(uuid.uuid4())])
def test_status_page_404_for_unknown(mail_client, db_session, tail):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    assert http.get(f"/inbox/announcements/{tail}/email").status_code == 404


def test_status_page_404_when_announcement_was_not_mailed(mail_client, db_session):
    from app.models import Announcement

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _submit(http, send_email=False)
    db_session.expire_all()
    aid = db_session.query(Announcement).one().id
    assert http.get(f"/inbox/announcements/{aid}/email").status_code == 404


def test_status_page_401_when_logged_out(mail_client):
    http, _transport, _log = mail_client
    assert http.get(f"/inbox/announcements/{uuid.uuid4()}/email").status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 3. 兩種 400:都在 INSERT 之前(驗收 3)
# ═══════════════════════════════════════════════════════════════════
def test_scheduled_plus_mail_is_400_and_writes_nothing(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = _submit(http, send_email=True, starts_at=_form_time(_now() + timedelta(days=1)))
    assert r.status_code == 400
    assert "排程" in r.text
    assert _count(db_session, Announcement) == 0 and _runs(db_session) == [] and log.calls == []
    # 重新算繪時保留勾選(不讓他以為「沒勾」)
    box = re.search(r"<input[^>]*name=\"send_email\"[^>]*>", r.text).group(0)
    assert "checked" in box


def test_scheduled_without_mail_still_works(mail_client, db_session):
    from app.models import Announcement

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    r = _submit(http, send_email=False, starts_at=_form_time(_now() + timedelta(days=1)))
    assert r.status_code == 303
    assert _count(db_session, Announcement) == 1


def test_mail_not_configured_is_400_and_writes_nothing(nomail_client, db_session):
    from app.models import Announcement

    http, transport, log = nomail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = _submit(http, send_email=True)
    assert r.status_code == 400 and "Email 未設定" in r.text
    assert _count(db_session, Announcement) == 0 and _runs(db_session) == [] and log.calls == []


def test_checkbox_disabled_when_not_configured(nomail_client, db_session):
    http, transport, _log = nomail_client
    _announcer(http, transport, db_session)
    html = http.get(NEW).text
    box = re.search(r"<input[^>]*name=\"send_email\"[^>]*>", html).group(0)
    assert "disabled" in box
    assert "Email 未設定" in html


def test_api_send_email(mail_client, db_session):
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    yes, _no = _seed_people(db_session)
    r = http.post(API, json={"title": "t", "body": "b", "send_email": True}, headers={"Idempotency-Key": "t35d-1"})
    assert r.status_code == 201, r.text
    assert r.json().get("email") == "sending"
    assert _envelope(log) == yes


def test_api_default_does_not_mail(mail_client, db_session):
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = http.post(API, json={"title": "t", "body": "b"})
    assert r.status_code == 201 and "email" not in r.json()
    assert _runs(db_session) == [] and log.calls == []


def test_api_scheduled_plus_mail_is_400(mail_client, db_session):
    from app.models import Announcement

    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    starts = (_now() + timedelta(hours=2)).isoformat()
    r = http.post(API, json={"title": "t", "body": "b", "starts_at": starts, "send_email": True})
    assert r.status_code == 400
    assert _count(db_session, Announcement) == 0 and log.calls == []


def test_api_not_configured_is_400(nomail_client, db_session):
    from app.models import Announcement

    http, transport, log = nomail_client
    _announcer(http, transport, db_session)
    r = http.post(API, json={"title": "t", "body": "b", "send_email": True})
    assert r.status_code == 400
    assert _count(db_session, Announcement) == 0 and log.calls == []


def test_api_send_email_must_be_boolean(mail_client, db_session):
    """`"false"`、`"yes"` 這種字串不得被當成「要寄」—— 只有真正的 true 才寄。"""
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    r = http.post(API, json={"title": "t", "body": "b", "send_email": "yes"})
    assert r.status_code in (400, 422)
    assert _runs(db_session) == [] and log.calls == []


def test_reader_cannot_send_mail_via_api(mail_client, db_session):
    http, transport, log = mail_client
    _login(http, transport)
    _seed_people(db_session)
    r = http.post(API, json={"title": "t", "body": "b", "send_email": True})
    assert r.status_code == 403
    assert _runs(db_session) == [] and log.calls == []


# ═══════════════════════════════════════════════════════════════════
# 4. 發布頁的人數與同步時間(驗收 6)
# ═══════════════════════════════════════════════════════════════════
def test_form_shows_recipient_count_and_sync_time(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    html = http.get(NEW).text
    assert 'data-recipients="2"' in html
    assert "天沒同步" not in html
    assert "收不回來" in html


def test_form_warns_when_directory_is_stale(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _person(db_session, _sub(1), email="cb@example.com", org=("/org/CB",))
    _sync_run(db_session, at=_now() - timedelta(days=9, hours=1))
    db_session.commit()
    html = http.get(NEW).text
    assert "名冊已 9 天沒同步" in html


def test_form_says_never_synced(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    html = http.get(NEW).text
    assert "名冊從未同步" in html and 'data-recipients="0"' in html


def test_form_never_lists_addresses(mail_client, db_session):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    html = http.get(NEW).text
    assert "@example.com" not in html, "🔴 發布頁只顯示人數,不顯示任何信箱"


# ═══════════════════════════════════════════════════════════════════
# 5. 一則公告最多寄一次
# ═══════════════════════════════════════════════════════════════════
def test_one_announcement_one_mailing(mail_client, db_session):
    """表單送兩次 = 兩則公告、兩次寄送;同一則不會寄第二次(UNIQUE 由 T35c 釘住)。"""
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    _submit(http, send_email=True)
    _submit(http, send_email=True)
    runs = _runs(db_session)
    assert len(runs) == 2 and len({r.announcement_id for r in runs}) == 2
    assert len(log.calls) == 2


# ═══════════════════════════════════════════════════════════════════
# 6. 設定頁:本人部門在不在範圍(驗收 7)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("org,state", [
    (("/org/HY/rf",), "in"),
    (("/org/CB",), "in"),
    (("/org/AR/x",), "out"),
    (("/org/CBX",), "out"),
    ((), "out"),
])
def test_settings_shows_own_scope(mail_client, db_session, org, state):
    http, transport, _log = mail_client
    _login(http, transport)
    _person(db_session, SELF_SUB, email="me@example.com", org=org)
    db_session.commit()
    html = http.get("/inbox/settings").text
    assert f'data-scope="{state}"' in html
    if state == "out":
        assert "不在寄送範圍" in html


def test_settings_scope_unknown_when_not_in_directory(mail_client, db_session):
    http, transport, _log = mail_client
    _login(http, transport)
    assert 'data-scope="unknown"' in http.get("/inbox/settings").text


# ═══════════════════════════════════════════════════════════════════
# 7. log:只有 id 與數字
# ═══════════════════════════════════════════════════════════════════
def test_publish_with_mail_logs_no_address_or_content(mail_client, db_session, capsys):
    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    capsys.readouterr()
    _submit(http, send_email=True, title="機密主旨XYZ", body="機密內文QQQ")
    out = capsys.readouterr()
    text = out.out + out.err
    assert "announcement_email_done" in text
    for leak in ("@example.com", "機密主旨XYZ", "機密內文QQQ"):
        assert leak not in text, f"🔴 log 出現了 {leak}"


# ═══════════════════════════════════════════════════════════════════
# 8. 背景工作的最後一道防線、勾選值、寄送中字樣
# ═══════════════════════════════════════════════════════════════════
def test_background_crash_marks_interrupted_and_logs_type_only(mail_client, db_session, capsys, monkeypatch):
    """組信階段丟例外(訊息帶信箱與標題)→ 那一列標 `interrupted`,log 只有例外類別名。"""
    import app.announce_email as ae

    def boom(**_kw):
        raise ValueError("cb@example.com 機密主旨XYZ")

    monkeypatch.setattr(ae, "build_message", boom)
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    capsys.readouterr()
    r = _submit(http, send_email=True, title="機密主旨XYZ")
    assert r.status_code == 303
    run = _runs(db_session)[0]
    assert run.status == "interrupted" and run.finished_at is not None
    assert log.calls == []
    out = capsys.readouterr()
    text = out.out + out.err
    assert '"event": "announcement_email_crashed"' in text and '"error": "ValueError"' in text
    for leak in ("@example.com", "機密主旨XYZ"):
        assert leak not in text, f"🔴 log 出現了 {leak}"


@pytest.mark.parametrize("value", ["yes", "1", "true", "ON"])
def test_form_only_on_counts_as_ticked(mail_client, db_session, value):
    """勾選框只送 `on`;其他值一律當沒勾(不寄、照舊導回收件匣)。"""
    http, transport, log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    data = {"title": "t", "body": "b", "audience": "all", "send_email": value,
            "csrf_token": _csrf(http.get(NEW).text)}
    r = http.post(NEW, data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/inbox/"
    assert _runs(db_session) == [] and log.calls == []


def test_status_page_sending_wording(mail_client, db_session):
    from app.models import AnnouncementEmailRun

    http, transport, _log = mail_client
    _announcer(http, transport, db_session)
    _seed_people(db_session)
    loc = _submit(http, send_email=True).headers["location"]
    run = db_session.get(AnnouncementEmailRun, _runs(db_session)[0].id)
    run.status, run.finished_at = "sending", None
    db_session.commit()
    html = http.get(loc).text
    assert 'data-status="sending"' in html and "重新整理" in html
