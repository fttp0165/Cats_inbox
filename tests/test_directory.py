# -*- coding: utf-8 -*-
"""T26:管理員所有人列表(平台名冊同步)。

計畫:`docs/plans/管理員所有人列表計畫書.md` §3、§5。
名冊來源是 portal-admin `GET /v1/s2s/directory`(契約 §11.10 使用者代辦):
按鈕 → step-up(`openid directory:read`)→ 以**操作者本人**的新 access token 取名冊 → 預覽 → 確認寫入。

🔴 測試資料全是虛構的人(憲法第三條3);UUID 也是。
"""
from __future__ import annotations

import re
import urllib.parse

import pytest

from tests.conftest import _login

HTML = {"Accept": "text/html,application/xhtml+xml"}
SELF_SUB = "11111111-2222-3333-4444-555555555555"     # bootstrap 管理員(替身簽出的 sub)
OTHER_SUB = "22222222-3333-4444-5555-666666666666"
P_NEW = "33333333-4444-5555-6666-777777777777"        # 名冊裡、沒登入過
P_SHARED = "44444444-5555-6666-7777-888888888888"     # 共用帳號
P_LEFT = "55555555-6666-7777-8888-999999999999"       # 已停用(離職)
DIRECTORY_URL = "http://portal-admin:8080/v1/s2s/directory"


def _payload(*, without: tuple[str, ...] = (), rename: dict | None = None) -> dict:
    """虛構的平台名冊(形狀照 portal 手冊 §4)。"""
    users = [
        {"sub": SELF_SUB, "username": "0001", "name_zh": "陳管理", "name": "Admin Chen",
         "employee_no": "0001", "org_paths": ["/org/HY/rf"], "enabled": True, "shared": False, "email": ""},
        {"sub": P_NEW, "username": "9001", "name_zh": "王測試", "name": "Test Wang",
         "employee_no": "9001", "org_paths": ["/org/HY/rf"], "enabled": True, "shared": False, "email": "x@example.com"},
        {"sub": P_SHARED, "username": "rf-lab", "name_zh": "", "name": "",
         "employee_no": "", "org_paths": ["/org/HY/rf"], "enabled": True, "shared": True, "email": ""},
        {"sub": P_LEFT, "username": "9002", "name_zh": "林離職", "name": "Left Lin",
         "employee_no": "9002", "org_paths": [], "enabled": False, "shared": False, "email": ""},
    ]
    users = [u for u in users if u["sub"] not in without]
    for u in users:
        if rename and u["sub"] in rename:
            u["name_zh"] = rename[u["sub"]]
    return {
        "generated_at": "2026-12-03T04:00:00+00:00",
        "org": [
            {"path": "/org/HY", "code": "HY", "name": "新竹", "retired": False, "order": 0},
            {"path": "/org/HY/rf", "code": "rf", "name": "RF 測試部", "retired": False, "order": 0},
        ],
        "users": users,
    }


def _csrf(http, path="/inbox/admin/users") -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', http.get(path).text)
    assert m, f"{path} 沒有 csrf_token"
    return m.group(1)


def _admin(app_client_bootstrap):
    http, transport = app_client_bootstrap
    _login(http, transport)
    return http, transport


def _start_sync(http, transport, clock, *, extra_form: dict | None = None):
    """按「從平台同步」→ 回傳 (授權 URL 的 query, 303 回應)。"""
    clock.advance(10)     # 讓 step-up 換到的 token 與登入時那張**不同**(兩者都以時鐘命名)
    data = {"csrf_token": _csrf(http), **(extra_form or {})}
    r = http.post("/inbox/admin/directory/sync", data=data, follow_redirects=False)
    assert r.status_code == 303, (r.status_code, r.text[:200])
    return urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query), r


def _callback(http, transport, q, *, headers=None):
    transport.next_nonce = q["nonce"][0]
    return http.get("/inbox/oidc/callback/", params={"code": "step-up-code", "state": q["state"][0]},
                    headers=headers or {}, follow_redirects=False)


def _sync_to_preview(http, transport, clock, payload):
    transport.directory_payload = payload
    q, _ = _start_sync(http, transport, clock)
    r = _callback(http, transport, q)
    assert r.status_code == 303, (r.status_code, r.text[:300])
    assert r.headers["location"].endswith("/inbox/admin/directory/preview"), r.headers["location"]
    return http.get("/inbox/admin/directory/preview")


def _count(html: str, kind: str) -> int:
    m = re.search(rf'data-kind="{kind}">(\d+)<', html)
    assert m, f"預覽頁沒有 {kind} 的數字"
    return int(m.group(1))


def _commit(http):
    return http.post("/inbox/admin/directory/commit",
                     data={"csrf_token": _csrf(http, "/inbox/admin/directory/preview")}, follow_redirects=False)


def _people(db_session):
    from app.models import DirectoryPerson

    db_session.expire_all()
    return {p.sub: p for p in db_session.query(DirectoryPerson).all()}


# ═══════════════════════════════════════════════════════════════════
# 1. 權限:三個端點都要 manage_roles(計畫書 §3.5-1)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("method,path", [
    ("post", "/inbox/admin/directory/sync"),
    ("get", "/inbox/admin/directory/preview"),
    ("post", "/inbox/admin/directory/commit"),
])
def test_reader_gets_403_forbidden(app_client, method, path):
    """reader 打三個端點一律 403 `forbidden`(不是 CSRF 的 403 —— 能力檢查在前)。"""
    http, transport = app_client
    _login(http, transport)
    r = getattr(http, method)(path, follow_redirects=False)
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}, (r.status_code, r.text[:200])
    assert transport.directory_calls == []


# ═══════════════════════════════════════════════════════════════════
# 2. step-up 的 scope(§3.5-2)
# ═══════════════════════════════════════════════════════════════════
def test_step_up_asks_directory_scope_but_normal_login_does_not(app_client_bootstrap, clock):
    http, transport = app_client_bootstrap
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    normal = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    assert normal["scope"] == ["openid"], f"🔴 一般登入不得帶 directory:read:{normal['scope']}"
    _login(http, transport)
    q, _ = _start_sync(http, transport, clock)
    assert q["scope"] == ["openid directory:read"], q["scope"]
    assert q["code_challenge_method"] == ["S256"] and q["nonce"] and q["state"]


# ═══════════════════════════════════════════════════════════════════
# 3. 換人 → 拒絕、不呼叫名冊(§3.5-3)
# ═══════════════════════════════════════════════════════════════════
def test_step_up_by_another_person_is_rejected_without_calling_directory(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    transport.directory_payload = _payload()
    q, _ = _start_sync(http, transport, clock)
    transport.id_token_extra = {"sub": OTHER_SUB}
    r = _callback(http, transport, q, headers=HTML)
    assert r.status_code == 400, r.status_code
    assert "沒有寫入任何資料" in r.text
    assert transport.directory_calls == [], "🔴 換了人還去取名冊"
    assert _people(db_session) == {}
    # 原本的 session 不受影響(沒有被換成別人)
    transport.id_token_extra = None
    assert http.get("/inbox/me").json()["sub"] == SELF_SUB


# ═══════════════════════════════════════════════════════════════════
# 4. portal 失敗 → 零寫入(§3.5-4;手冊 §5:半份名冊比沒有更糟)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("status,error", [(502, None), (401, None), (500, None), (200, TimeoutError("模擬逾時"))])
def test_portal_failure_writes_nothing(app_client_bootstrap, clock, db_session, status, error):
    from app.models import DirectorySyncRun

    http, transport = _admin(app_client_bootstrap)
    transport.directory_status = status
    transport.directory_error = error
    q, _ = _start_sync(http, transport, clock)
    r = _callback(http, transport, q, headers=HTML)
    assert r.status_code == 502, r.status_code
    assert "平台名冊暫時取不到" in r.text and "沒有寫入任何資料" in r.text
    assert _people(db_session) == {}
    assert db_session.query(DirectorySyncRun).count() == 0
    assert http.get("/inbox/admin/directory/preview", follow_redirects=False).status_code == 404


def test_malformed_payload_writes_nothing(app_client_bootstrap, clock, db_session):
    """200 但形狀不對(沒有 `users`)→ 同樣不寫入。"""
    http, transport = _admin(app_client_bootstrap)
    transport.directory_payload = {"generated_at": None, "org": []}
    q, _ = _start_sync(http, transport, clock)
    r = _callback(http, transport, q, headers=HTML)
    assert r.status_code == 502 and _people(db_session) == {}


# ═══════════════════════════════════════════════════════════════════
# 5. 預覽 → 寫入 → 所有人列表(§3.1、§3.3)
# ═══════════════════════════════════════════════════════════════════
def test_preview_counts_then_commit_shows_everyone(app_client_bootstrap, clock, db_session):
    from app.models import DirectorySyncRun

    http, transport = _admin(app_client_bootstrap)
    preview = _sync_to_preview(http, transport, clock, _payload())
    assert preview.status_code == 200
    assert (_count(preview.text, "total"), _count(preview.text, "added"), _count(preview.text, "shared")) == (4, 4, 1)
    assert "王測試" in preview.text
    assert _people(db_session) == {}, "🔴 預覽階段就寫入了"

    r = _commit(http)
    assert r.status_code == 303 and r.headers["location"].endswith("/inbox/admin/users"), r.headers.get("location")
    people = _people(db_session)
    assert set(people) == {SELF_SUB, P_NEW, P_SHARED, P_LEFT}
    assert people[P_NEW].org_label == "新竹 / RF 測試部"
    assert people[P_SHARED].shared and not people[P_LEFT].enabled
    run = db_session.query(DirectorySyncRun).one()
    assert (run.actor_sub, run.total, run.added) == (SELF_SUB, 4, 4)

    html = http.get("/inbox/admin/users").text
    for text in ("王測試", "9001", "新竹 / RF 測試部", "共用帳號", "已停用", "未登入過"):
        assert text in html, f"所有人列表沒有「{text}」"
    # 預覽用過即丟
    assert http.get("/inbox/admin/directory/preview", follow_redirects=False).status_code == 404


def test_second_sync_is_idempotent_and_marks_people_gone_not_deleted(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)

    again = _sync_to_preview(http, transport, clock, _payload())
    assert (_count(again.text, "added"), _count(again.text, "changed"), _count(again.text, "gone")) == (0, 0, 0)

    changed = _sync_to_preview(http, transport, clock, _payload(without=(P_LEFT,), rename={P_NEW: "王改名"}))
    assert (_count(changed.text, "changed"), _count(changed.text, "gone")) == (1, 1)
    _commit(http)
    people = _people(db_session)
    assert P_LEFT in people and people[P_LEFT].present is False, "🔴 名冊裡消失的人被刪掉了(歷史訊息要對得回是誰)"
    assert people[P_NEW].name_zh == "王改名"


def test_filter_never_logged_in(app_client_bootstrap, clock):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    html = http.get("/inbox/admin/users", params={"show": "never"}).text
    assert "王測試" in html and "陳管理" not in html, "「未登入過」篩選沒有生效"


# ═══════════════════════════════════════════════════════════════════
# 6. token 不落地、不進 log;名冊網址不可改寫(§3.5-4、5、6)
# ═══════════════════════════════════════════════════════════════════
def test_step_up_token_is_used_once_and_never_kept(app_client_bootstrap, clock, capsys):
    http, transport = _admin(app_client_bootstrap)
    store = http.app.state.session_store
    before = [s.access_token for s in store._sessions.values()]
    capsys.readouterr()

    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)

    (url, token), = transport.directory_calls
    assert url == DIRECTORY_URL
    assert token not in before, "名冊用的應是 step-up 換到的新 token,不是登入那張"
    assert [s.access_token for s in store._sessions.values()] == before, "🔴 step-up 把登入 session 的 token 換掉了"
    out = capsys.readouterr().out
    assert token not in out, "🔴 step-up token 進了 log"
    for name in ("王測試", "陳管理", "Test Wang", "9001"):
        assert name not in out, f"🔴 名冊內容「{name}」進了 log"
    assert '"event": "directory_synced"' in out


def test_directory_url_cannot_be_overridden_by_the_request(app_client_bootstrap, clock):
    http, transport = _admin(app_client_bootstrap)
    transport.directory_payload = _payload()
    q, _ = _start_sync(http, transport, clock, extra_form={"url": "http://evil.example/steal"})
    _callback(http, transport, q)
    assert [u for u, _ in transport.directory_calls] == [DIRECTORY_URL]


def test_commit_requires_csrf(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    r = http.post("/inbox/admin/directory/commit", data={}, follow_redirects=False)
    assert r.status_code == 403 and _people(db_session) == {}


def test_preview_expires_after_ten_minutes(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    token = _csrf(http, "/inbox/admin/directory/preview")
    clock.advance(601)
    transport.refresh_fails = False
    r = http.post("/inbox/admin/directory/commit", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 404 and _people(db_session) == {}


# ═══════════════════════════════════════════════════════════════════
# 7. 對未登入的人先派角色(§3.4;Benny 2026-12-03 核可 ①②)
# ═══════════════════════════════════════════════════════════════════
def _grant(http, sub, role, enabled="1"):
    return http.post("/inbox/admin/users/roles", follow_redirects=False,
                     data={"csrf_token": _csrf(http), "sub": sub, "role": role, "enabled": enabled})


def test_pre_grant_to_someone_who_never_logged_in(app_client_bootstrap, clock, db_session):
    from app.models import AppUser

    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    r = _grant(http, P_NEW, "announcer")
    assert r.status_code == 303, (r.status_code, r.text[:200])
    db_session.expire_all()
    user = db_session.get(AppUser, P_NEW)
    assert user is not None and user.last_login_at is None
    assert user.active_roles() == ["announcer"]

    # 對方第一次登入:自動授的 reader 照給,先派的 announcer 還在
    # T16b 起:P_NEW 在名冊上、啟用、非共用 → 首登也自動拿到 sender(契約 §6 ③ v4.20「預設全員可寄」)。
    #   ⚠ 本斷言原為 ["announcer", "reader"],寫在那條政策之前;改的是預期值,不是放水(dev-log T16b)。
    transport.id_token_extra = {"sub": P_NEW}
    _login(http, transport)
    db_session.expire_all()
    assert db_session.get(AppUser, P_NEW).active_roles() == ["announcer", "reader", "sender"]


def test_pre_grant_refuses_disabled_person(app_client_bootstrap, clock, db_session):
    from app.models import AppUser

    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    r = _grant(http, P_LEFT, "reader")
    assert r.status_code == 400 and r.json() == {"error": "person_disabled"}, r.text[:200]
    db_session.expire_all()
    assert db_session.get(AppUser, P_LEFT) is None


@pytest.mark.parametrize("role", ["admin", "announcer"])
def test_shared_account_cannot_hold_admin_or_announcer(app_client_bootstrap, clock, db_session, role):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    r = _grant(http, P_SHARED, role)
    assert r.status_code == 400 and r.json() == {"error": "shared_account_not_allowed"}, r.text[:200]


def test_shared_account_can_still_get_reader(app_client_bootstrap, clock, db_session):
    from app.models import AppUser

    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    assert _grant(http, P_SHARED, "reader").status_code == 303
    db_session.expire_all()
    assert db_session.get(AppUser, P_SHARED).active_roles() == ["reader"]


def test_shared_account_buttons_are_not_offered(app_client_bootstrap, clock):
    """畫面上就不給共用帳號 admin / announcer 的「啟用」按鈕(後端仍擋,見上一支)。"""
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    html = http.get("/inbox/admin/users").text
    for role in ("admin", "announcer"):
        assert f"啟用 {role}({P_SHARED})" not in html, f"共用帳號仍有 {role} 的啟用按鈕"


# ═══════════════════════════════════════════════════════════════════
# 8. 名冊不參與授權(§3.2;契約 §4.2.2 身分只認 sub)
# ═══════════════════════════════════════════════════════════════════
def test_directory_never_read_in_authz_path():
    from tests.conftest import ROOT

    for rel in ("app/authz.py", "app/deps.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for needle in ("DirectoryPerson", "directory_person", "app.directory"):
            assert needle not in text, f"🔴 {rel} 觸及名冊({needle}):授權只看本地角色"
