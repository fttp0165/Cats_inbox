# -*- coding: utf-8 -*-
"""T19:錯誤頁不再是死路(計畫書 U2)。

🔴 狀態碼與 API 契約一律不變 —— 只換瀏覽器看到的 body。
   `tests/test_ui_finish.py::test_non_browser_and_api_still_get_json` 守住 API 那一側。
"""
from __future__ import annotations

import re
import urllib.parse

from tests.conftest import _login

HTML = {"Accept": "text/html,application/xhtml+xml"}
SELF_SUB = "11111111-2222-3333-4444-555555555555"


def _main(html: str) -> str:
    """頁面主區塊(不含導覽列 —— 導覽列右上角本來就有登入連結,不能拿它來算)。"""
    return html.split("<main", 1)[1].split("</main>", 1)[0]


def _assert_page(r, status: int, text: str):
    assert r.status_code == status, (r.status_code, r.text[:200])
    assert "text/html" in r.headers["content-type"], f"瀏覽器拿到的不是 HTML:{r.headers['content-type']}"
    assert '{"error"' not in r.text and '{"detail"' not in r.text, r.text[:200]
    assert text in r.text, f"頁面沒有「{text}」:{_main(r.text)[:300]}"


# ═══════════════════════════════════════════════════════════════════
# 1. 登入過期
# ═══════════════════════════════════════════════════════════════════
def test_session_expired_page_says_so_and_offers_login(app_client, clock):
    """IdP session 逾時(續期失敗)→ 401 頁寫「登入已過期」,主區塊有登入按鈕(原本叫人「稍後再試」)。"""
    http, transport = app_client
    _login(http, transport)
    transport.refresh_fails = True
    clock.advance(301)
    r = http.get("/inbox/", headers=HTML)
    _assert_page(r, 401, "登入已過期")
    assert 'href="/inbox/oidc/login"' in _main(r.text), "主區塊沒有登入按鈕"
    assert "稍後再試" not in _main(r.text)


# ═══════════════════════════════════════════════════════════════════
# 2. 登入 callback 的失敗
# ═══════════════════════════════════════════════════════════════════
def test_callback_idp_error_is_a_page_for_browsers(app_client):
    """在 Keycloak 按取消(`error=access_denied`)→ 400 頁,有「重新登入」;不是一行英文 JSON。"""
    http, _ = app_client
    r = http.get("/inbox/oidc/callback/", params={"error": "access_denied"}, headers=HTML)
    _assert_page(r, 400, "登入沒有完成")
    assert 'href="/inbox/oidc/login"' in _main(r.text)


def test_callback_replay_is_a_page_for_browsers(app_client):
    """按上一頁 / 重新整理 callback(交易已用掉)→ 400 頁,同樣給「重新登入」。"""
    http, transport = app_client
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    transport.next_nonce = q["nonce"][0]
    params = {"code": "a-valid-code", "state": q["state"][0]}
    assert http.get("/inbox/oidc/callback/", params=params, follow_redirects=False).status_code == 302
    r = http.get("/inbox/oidc/callback/", params=params, headers=HTML, follow_redirects=False)
    _assert_page(r, 400, "登入沒有完成")


def test_callback_errors_stay_json_for_non_browsers(app_client):
    """反向:非瀏覽器呼叫方(沒有 Accept text/html)照舊拿 JSON 與原本的錯誤代碼。"""
    http, _ = app_client
    r = http.get("/inbox/oidc/callback/", params={"error": "access_denied"})
    assert r.status_code == 400 and r.json() == {"error": "access_denied"}, r.text


# ═══════════════════════════════════════════════════════════════════
# 3. 400 / 405 / 422 對瀏覽器也是頁面
# ═══════════════════════════════════════════════════════════════════
def _admin_csrf(http) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', http.get("/inbox/admin/users").text)
    assert m
    return m.group(1)


def test_cannot_disable_own_admin_is_a_readable_page(app_client_bootstrap):
    """T20 的防呆對瀏覽器要說人話,不是 `{"error":"cannot_disable_own_admin"}`。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    r = http.post("/inbox/admin/users/roles", headers=HTML, follow_redirects=False,
                  data={"csrf_token": _admin_csrf(http), "sub": SELF_SUB, "role": "admin", "enabled": "0"})
    _assert_page(r, 400, "不能停用自己的管理員角色")


def test_purge_without_confirmation_is_a_readable_page(app_client_bootstrap):
    http, transport = app_client_bootstrap
    _login(http, transport)
    r = http.post("/inbox/admin/users/purge-display-names", headers=HTML, follow_redirects=False,
                  data={"csrf_token": _admin_csrf(http), "sub": ""})
    _assert_page(r, 400, "確認清除所有人")


def test_405_is_a_page_for_browsers(app_client):
    """用瀏覽器打只收 POST 的網址(例如從歷史紀錄點回)→ 405 頁,不是 JSON。"""
    http, transport = app_client
    _login(http, transport)
    r = http.get("/inbox/read/all", headers=HTML)
    _assert_page(r, 405, "這個網址不能直接開啟")


def test_422_is_a_page_for_browsers(app_client_bootstrap):
    """表單缺欄位(422)→ 頁面;非瀏覽器照舊是 FastAPI 的 `{"detail": [...]}`。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    token = _admin_csrf(http)
    r = http.post("/inbox/admin/users/roles", headers=HTML, follow_redirects=False,
                  data={"csrf_token": token, "sub": SELF_SUB})        # 少了 role 與 enabled
    _assert_page(r, 422, "送出的內容不完整")
    r = http.post("/inbox/admin/users/roles", follow_redirects=False, data={"csrf_token": token, "sub": SELF_SUB})
    assert r.status_code == 422 and "detail" in r.json(), r.text


# ═══════════════════════════════════════════════════════════════════
# 4. 待開通頁依角色說不同的話
# ═══════════════════════════════════════════════════════════════════
def test_pending_page_for_an_opened_user_does_not_say_not_opened(app_client):
    """已開通(reader)的人點「查看我的識別碼」→ 不得看到「你的帳號尚未開通」,而是目前有哪些功能。"""
    http, transport = app_client
    _login(http, transport)
    html = _main(http.get("/inbox/pending").text)
    assert "尚未開通" not in html, "🔴 已開通的人被告知「尚未開通」"
    assert "已開通" in html and "讀取自己的訊息" in html, html[:400]
    assert SELF_SUB in html, "識別碼仍要顯示(契約 §4.3)"


def test_pending_page_for_a_zero_role_user(app_client_no_autogrant):
    http, transport = app_client_no_autogrant
    _login(http, transport)
    html = _main(http.get("/inbox/pending").text)
    assert "尚未開通" in html and SELF_SUB in html


def test_pending_page_for_a_disabled_user(app_client, db_session):
    """角色全被停用的人 → 「已被停用」,不是「尚未開通」(他知道自己用過,說未開通是錯的)。"""
    from app.repo import set_role_enabled

    http, transport = app_client
    _login(http, transport)
    set_role_enabled(db_session, SELF_SUB, "reader", enabled=False)
    db_session.commit()
    html = _main(http.get("/inbox/pending").text)
    assert "已被停用" in html and "尚未開通" not in html, html[:400]
