# -*- coding: utf-8 -*-
"""T16b:找人(成員列表)+ 自動授 `sender`(首登、名冊寫入)+ `INBOX_AUTO_GRANT_SENDER`。

計畫:`docs/dev-logs/2026-12-03_T16b_找人與自動授sender.md`(驗收 1–11)。
上位:`docs/plans/人對人站內信計畫書.md` v1.1 §3.2 (1)(2)(5)、§3.3;契約 §6 ③(v4.20)。

🔴 「預設全員可寄」是 portal **得單方撤回**的核可(契約 §6 ③)。本檔同時釘住三件事:
   符合條件的人拿得到、不符合的人拿不到、停用過的人**不會被任何自動路徑補回**。
   少了第三件,後台的「停用 sender」在下一次登入就失效,而畫面上一切正常。
"""
from __future__ import annotations

import json
import re

import pytest

from tests.conftest import _build_app, _login
from tests.test_directory import (
    P_LEFT,
    P_NEW,
    P_SHARED,
    SELF_SUB,
    _commit,
    _payload,
    _sync_to_preview,
)

ME = SELF_SUB                                       # 測試替身簽出的 sub
GONE = "66666666-7777-8888-9999-aaaaaaaaaaaa"


# ─────────────────────────────────────────────────────────────────────
# 共用工具
# ─────────────────────────────────────────────────────────────────────
def _person(session, sub, **kw):
    from app.models import DirectoryPerson

    session.add(DirectoryPerson(sub=sub, **{"username": sub[:4], **kw}))
    session.commit()


def _roles(session, sub=ME) -> dict:
    """{角色: (enabled, granted_by)}"""
    from sqlalchemy import select

    from app.models import UserRole

    session.expire_all()
    return {r.role: (r.enabled, r.granted_by)
            for r in session.scalars(select(UserRole).where(UserRole.sub == sub))}


def _token(http) -> str:
    from app.session import SESSION_COOKIE

    store = http.app.state.session_store
    return store.csrf_token(store.unseal(http.cookies.get(SESSION_COOKIE)))


@pytest.fixture()
def app_client_sender_off(idp, clock, monkeypatch, db_session, sqlite_url):
    """`INBOX_AUTO_GRANT_SENDER=0`(portal 撤回五條件 ③ 時的設定)。"""
    client, transport = _build_app(idp, clock, monkeypatch, sqlite_url, INBOX_AUTO_GRANT_SENDER="0")
    yield client, transport
    import app.config as config

    config.get_settings.cache_clear()


@pytest.fixture()
def admin_sender_off(idp, clock, monkeypatch, db_session, sqlite_url):
    """bootstrap 管理員 + `INBOX_AUTO_GRANT_SENDER=0`。"""
    client, transport = _build_app(idp, clock, monkeypatch, sqlite_url, INBOX_AUTO_GRANT_SENDER="0",
                                   INBOX_BOOTSTRAP_ADMIN_SUBS=ME)
    yield client, transport
    import app.config as config

    config.get_settings.cache_clear()


# ═══════════════════════════════════════════════════════════════════
# 驗收 1–2:首登自動授 sender(只在符合條件時)
# ═══════════════════════════════════════════════════════════════════
def test_first_login_grants_sender_when_directory_qualifies(app_client, db_session):
    _person(db_session, ME)
    http, transport = app_client
    _login(http, transport)
    assert _roles(db_session) == {"reader": (True, "auto"), "sender": (True, "auto_sender")}


@pytest.mark.parametrize("case", ["no_directory", "shared", "disabled", "absent"])
def test_first_login_gives_only_reader_when_not_qualified(app_client, db_session, case):
    """名冊沒同步過 / 共用帳號 / 平台停用 / 這一次同步沒看到 → 只有 `reader`。"""
    if case == "shared":
        _person(db_session, ME, shared=True)
    elif case == "disabled":
        _person(db_session, ME, enabled=False)
    elif case == "absent":
        _person(db_session, ME, present=False)
    http, transport = app_client
    _login(http, transport)
    assert _roles(db_session) == {"reader": (True, "auto")}


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:停用過的不補回(五條件 (2))
# ═══════════════════════════════════════════════════════════════════
def test_disabled_sender_is_not_regranted_on_login(app_client, db_session):
    from app.repo import set_role_enabled

    _person(db_session, ME)
    http, transport = app_client
    _login(http, transport)
    set_role_enabled(db_session, ME, "sender", enabled=False)
    db_session.commit()
    _login(http, transport)
    assert _roles(db_session)["sender"] == (False, "auto_sender"), "🔴 停用的 sender 被再登入補回"


def test_disabled_sender_is_not_regranted_by_directory_commit(app_client_bootstrap, clock, db_session, capsys):
    """停用的列不復活,而且 `granted` 不把他算進去(數字要等於「真的新授了幾個人」)。"""
    from app.repo import set_role_enabled

    http, transport = app_client_bootstrap
    _login(http, transport)
    _sync_to_preview(http, transport, clock, _payload())
    assert _commit(http).status_code == 303
    assert _roles(db_session)["sender"] == (True, "auto_sender"), "前置:第一次寫入補授了 sender"
    set_role_enabled(db_session, ME, "sender", enabled=False)
    db_session.commit()

    _sync_to_preview(http, transport, clock, _payload())
    capsys.readouterr()
    assert _commit(http).status_code == 303
    assert _roles(db_session)["sender"] == (False, "auto_sender"), "🔴 停用的 sender 被名冊寫入補回"
    synced = [json.loads(x) for x in capsys.readouterr().out.splitlines()
              if x.startswith("{") and '"directory_synced"' in x]
    assert synced[0]["granted"] == 0, "🔴 已有(停用的)sender 列的人被算進補授人數"


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:名冊寫入補授(只對已有本地列、符合條件、沒有 sender 列的人)
# ═══════════════════════════════════════════════════════════════════
def test_directory_commit_backfills_sender_for_logged_in_people(app_client_bootstrap, clock, db_session, capsys):
    """已登入過的管理員(符合條件)補授;名冊裡沒登入過的人不建列;共用帳號不授。"""
    from app.models import AppUser

    # 共用帳號曾登入過(有本地列)→ 仍不授
    db_session.add(AppUser(sub=P_SHARED, is_active=True))
    db_session.commit()

    http, transport = app_client_bootstrap
    _login(http, transport)
    assert "sender" not in _roles(db_session), "前置:名冊沒同步過,首登沒有 sender"

    _sync_to_preview(http, transport, clock, _payload())
    capsys.readouterr()
    assert _commit(http).status_code == 303

    assert _roles(db_session)["sender"] == (True, "auto_sender")
    assert _roles(db_session, P_SHARED) == {}, "🔴 共用帳號被補授 sender"
    assert _roles(db_session, P_NEW) == {}, "🔴 沒登入過的人被建了角色列"
    assert _roles(db_session, P_LEFT) == {}

    logs = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    synced = [x for x in logs if x["event"] == "directory_synced"]
    assert len(synced) == 1 and synced[0]["granted"] == 1


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:開關關閉 → 兩個時點都不授;已授的不收回
# ═══════════════════════════════════════════════════════════════════
def test_switch_off_grants_nothing_on_login(app_client_sender_off, db_session):
    _person(db_session, ME)
    http, transport = app_client_sender_off
    _login(http, transport)
    assert _roles(db_session) == {"reader": (True, "auto")}


def test_switch_off_grants_nothing_on_directory_commit(admin_sender_off, clock, db_session, capsys):
    http, transport = admin_sender_off
    _login(http, transport)
    _sync_to_preview(http, transport, clock, _payload())
    capsys.readouterr()
    assert _commit(http).status_code == 303
    assert "sender" not in _roles(db_session)
    synced = [json.loads(x) for x in capsys.readouterr().out.splitlines()
              if x.startswith("{") and '"directory_synced"' in x]
    assert synced[0]["granted"] == 0


def test_switch_off_does_not_revoke_existing_sender(app_client_sender_off, db_session):
    from app.repo import grant_role

    _person(db_session, ME)
    grant_role(db_session, ME, "sender", granted_by="auto_sender")
    db_session.commit()
    http, transport = app_client_sender_off
    _login(http, transport)
    assert _roles(db_session)["sender"] == (True, "auto_sender")


def test_admin_page_shows_sender_switch_on(app_client_bootstrap, db_session):
    http, transport = app_client_bootstrap
    _login(http, transport)
    assert "自動授 sender:開啟" in http.get("/inbox/admin/users").text


def test_admin_page_shows_sender_switch_off(admin_sender_off, db_session):
    http, transport = admin_sender_off
    _login(http, transport)
    assert "自動授 sender:關閉" in http.get("/inbox/admin/users").text


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:reader 打找人 → 403;reader 的能力精確等於 {read_own}
# ═══════════════════════════════════════════════════════════════════
def test_reader_capabilities_are_exactly_read_own():
    from app.authz import capabilities_of

    assert capabilities_of({"reader"}) == frozenset({"read_own"})


def test_reader_cannot_open_find_people(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    assert http.get("/inbox/dock/new").status_code == 403
    r = http.post("/inbox/dock/new", data={"csrf_token": _token(http), "q": "王"}, follow_redirects=False)
    assert r.status_code == 403


# ═══════════════════════════════════════════════════════════════════
# 驗收 7–9:找人
# ═══════════════════════════════════════════════════════════════════
PEOPLE = [
    # sub, username, name_zh, name, 其他
    ("a1000000-0000-0000-0000-000000000001", "1001", "王小明", "Ming Wang", {}),
    ("a1000000-0000-0000-0000-000000000002", "1002", "王大華", "Hua Wang", {}),
    ("a1000000-0000-0000-0000-000000000003", "1003", "林停用", "Off Lin", {"enabled": False}),
    ("a1000000-0000-0000-0000-000000000004", "1004", "陳離開", "Gone Chen", {"present": False}),
    ("a1000000-0000-0000-0000-000000000005", "rf-lab", None, None, {"shared": True}),
    ("a1000000-0000-0000-0000-000000000006", "1006", "百分%號", "Under_Score", {}),
    ("a1000000-0000-0000-0000-000000000007", "1007", "趙‮反向​", "Evil⁦Name", {}),
    ("a1000000-0000-0000-0000-000000000008", "1008", "<script>x</script>", "Tag Wang", {}),
]


def _sender(app_client, db_session):
    """登入成一個名冊上符合條件的人(自動拿到 sender),並放好名冊。"""
    from app.models import DirectoryPerson

    _person(db_session, ME, name_zh="我自己", name="Me Wang")
    for sub, user, zh, en, kw in PEOPLE:
        db_session.add(DirectoryPerson(sub=sub, username=user, name_zh=zh, name=en, org_label="RF 測試部", **kw))
    db_session.commit()
    http, transport = app_client
    _login(http, transport)
    return http


def _find(http, q):
    # T50:完整頁的寫信頁拿掉;找人(同一個 `find_people`、同一份 partial)留在窗的 `/dock/new`
    return http.post("/inbox/dock/new", data={"csrf_token": _token(http), "q": q}, follow_redirects=False)


def _subs_in(html: str) -> list[str]:
    return re.findall(r'name="recipient" value="([0-9a-f-]{36})"', html)


def test_get_find_page_has_search_form_and_no_privacy_notice_t49(app_client, db_session):
    http = _sender(app_client, db_session)
    r = http.get("/inbox/dock/new")
    assert r.status_code == 200
    assert 'method="post"' in r.text and 'name="q"' in r.text
    assert "依程序查閱" not in r.text, "T49:寫信頁的提示應已拿掉(憲法 v1.20 A.3 ③)"
    assert _subs_in(r.text) == [], "GET 不列任何人(不把整份名冊倒出來)"


def test_find_matches_username_and_both_names_case_insensitive(app_client, db_session):
    http = _sender(app_client, db_session)
    assert set(_subs_in(_find(http, "王").text)) == {PEOPLE[0][0], PEOPLE[1][0]}
    assert _subs_in(_find(http, "wang").text) == [PEOPLE[0][0], PEOPLE[1][0], PEOPLE[7][0]], "依帳號排序"
    assert _subs_in(_find(http, "1002").text) == [PEOPLE[1][0]]


def test_find_excludes_self_disabled_absent_but_lists_shared(app_client, db_session):
    http = _sender(app_client, db_session)
    found = set(_subs_in(_find(http, "1").text)) | set(_subs_in(_find(http, "rf").text))
    assert ME not in set(_subs_in(_find(http, "Me Wang").text)), "🔴 列出自己"
    assert PEOPLE[2][0] not in found, "🔴 列出已停用的人"
    assert PEOPLE[3][0] not in found, "🔴 列出不在名冊上的人"
    assert PEOPLE[4][0] in found, "共用帳號可以收,要列出"


def test_like_wildcards_are_literal(app_client, db_session):
    http = _sender(app_client, db_session)
    assert _subs_in(_find(http, "%").text) == [PEOPLE[5][0]], "🔴 % 被當成萬用字元(會列出全部人)"
    assert _subs_in(_find(http, "_").text) == [PEOPLE[5][0]], "🔴 _ 被當成萬用字元"


def test_at_most_20_results_with_hint(app_client, db_session):
    from app.models import DirectoryPerson

    http = _sender(app_client, db_session)
    for i in range(25):
        db_session.add(DirectoryPerson(sub=f"b2000000-0000-0000-0000-{i:012d}", username=f"zz{i:02d}", name_zh="同名"))
    db_session.commit()
    r = _find(http, "同名")
    assert len(_subs_in(r.text)) == 20
    assert "只顯示前 20 筆" in r.text


@pytest.mark.parametrize("q", ["", "   "])
def test_blank_query_lists_nobody(app_client, db_session, q):
    http = _sender(app_client, db_session)
    r = _find(http, q)
    assert r.status_code == 200
    assert _subs_in(r.text) == []


@pytest.mark.parametrize("q,code", [("字" * 65, "field_too_long"), ("王\x00", "invalid_characters"),
                                    ("王‮", "invalid_characters")])
def test_bad_query_is_400(app_client, db_session, q, code):
    http = _sender(app_client, db_session)
    r = http.post("/inbox/dock/new", data={"csrf_token": _token(http), "q": q},
                  headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (400, {"error": code})


def test_results_strip_invisible_chars_and_escape_html(app_client, db_session):
    http = _sender(app_client, db_session)
    html = _find(http, "1007").text
    assert "趙反向" in html and "EvilName" in html
    for ch in ("‮", "​", "⁦"):
        assert ch not in html, f"🔴 名冊值裡的不可見字元 U+{ord(ch):04X} 被原樣輸出"
    html = _find(http, "1008").text
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html


def test_each_result_has_a_compose_form_to_start(app_client, db_session):
    http = _sender(app_client, db_session)
    html = _find(http, "1001").text
    form = html.split('action="/inbox/dock/start"', 1)[1].split("</form>", 1)[0]
    assert f'name="recipient" value="{PEOPLE[0][0]}"' in form
    assert 'name="csrf_token" value="' + _token(http) + '"' in form
    assert 'name="body"' in form and 'maxlength="2000"' in form
    # 帳號永遠與姓名並列(計畫書 §3.3)
    assert "1001" in html and "王小明" in html and "Ming Wang" in html


def test_compose_from_results_reaches_start(app_client, db_session):
    """結果頁的表單送出去 = T16a 的開對話(端到端:找人 → 寫第一則)。"""
    http = _sender(app_client, db_session)
    r = http.post("/inbox/t/start", data={"csrf_token": _token(http), "recipient": PEOPLE[0][0], "body": "你好"},
                  follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/inbox/t/")


def test_query_never_reaches_logs_or_urls(app_client, db_session, capsys):
    """🔴 查詢字串(可能是一個人名)不進 log、不進任何 URL(計畫書 §3.3、§3.6)。"""
    http = _sender(app_client, db_session)
    capsys.readouterr()
    r = _find(http, "XYZZY哨兵")
    out = capsys.readouterr().out
    assert "XYZZY" not in out, "🔴 找人的查詢字串進了 log"
    assert r.status_code == 200 and "XYZZY" not in r.headers.get("location", "")
    assert "XYZZY" not in str(r.url)


# ═══════════════════════════════════════════════════════════════════
# 驗收 10:導覽列「寫信」只給有 send_message 的人
# ═══════════════════════════════════════════════════════════════════
def test_nav_shows_compose_only_with_sender(app_client, db_session):
    """T40(Q-20261209-1139)起寫信的入口是對話頁左欄的「寫信」鈕;T50(Q-20261209-1514-2)起再併進左欄搜尋。
    需求改了兩次,「只有 sender 看得到找人」這條規則不變。"""
    http = _sender(app_client, db_session)
    assert "搜尋對話或找人" in http.get("/inbox/t/").text


def test_nav_hides_compose_from_reader(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    assert 'href="/inbox/t/new"' not in http.get("/inbox/").text
    assert 'href="/inbox/t/new"' not in http.get("/inbox/t/").text
