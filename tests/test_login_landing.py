# -*- coding: utf-8 -*-
"""T18:登入完成後依能力導向,不再落在 `/inbox/me` 的 JSON。

緣由:稽核 4 個面向各自找到(UXF-01、A11Y-01、SAS-02、UXS-01,驗證後 🔴 高);
Benny 2026-12-02 在正式站 `0.1.4` 登入後看到的就是一行 JSON。

導向依**登入當下的本地角色**,順序即優先序:
  read_own → /inbox/ ;manage_roles → /inbox/admin/users ;
  publish_announcement → /inbox/announcements/new ;都沒有 → /inbox/pending

⚠ 後三條要逐一測,是因為 `admin` 刻意不含 `read_own`(app/authz.py):
  只有 admin 的人若被導到 /pending,會看到錯的「你的帳號尚未開通」。
"""
from __future__ import annotations

import urllib.parse

SELF_SUB = "11111111-2222-3333-4444-555555555555"   # 替身簽出的 sub


def _callback_location(http, transport) -> str:
    """走 login → callback,回傳 callback 的 302 Location(不跟隨)。"""
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    assert r.status_code == 302, f"login 應 302,實得 {r.status_code}"
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    transport.next_nonce = q["nonce"][0]
    r = http.get("/inbox/oidc/callback/", params={"code": "a-valid-code", "state": q["state"][0]},
                 follow_redirects=False)
    assert r.status_code == 302, f"callback 應 302,實得 {r.status_code} {r.text[:200]}"
    return r.headers["location"]


def _only_role(db_session, role: str) -> None:
    """讓 SELF_SUB 只剩指定的一個啟用角色(先登入一次建號,再直接改庫)。"""
    from app.repo import grant_role

    grant_role(db_session, SELF_SUB, role, granted_by="test")
    db_session.commit()


def test_reader_lands_on_inbox(app_client):
    """一般同事(首登自動授 reader)→ 收件匣,而且是 HTML 頁,不是 JSON。"""
    http, transport = app_client
    loc = _callback_location(http, transport)
    assert loc == "/inbox/", f"reader 登入後應導向 /inbox/,實得 {loc}"
    page = http.get(loc)
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html"), page.headers["content-type"]


def test_zero_role_lands_on_pending(app_client_no_autogrant):
    """零角色(自動授 reader 關閉 / 被停用)→ 待開通頁,那一頁會顯示本人 sub(契約 §4.3)。"""
    http, transport = app_client_no_autogrant
    loc = _callback_location(http, transport)
    assert loc == "/inbox/pending", f"零角色應導向 /inbox/pending,實得 {loc}"


def test_admin_only_lands_on_admin_users(app_client_no_autogrant, db_session):
    """只有 admin(沒有 reader)→ 角色後台,不是「尚未開通」。"""
    http, transport = app_client_no_autogrant
    _callback_location(http, transport)          # 第一次登入:建號,零角色
    _only_role(db_session, "admin")
    loc = _callback_location(http, transport)     # 第二次登入:依當下角色導向
    assert loc == "/inbox/admin/users", f"只有 admin 應導向角色後台,實得 {loc}"


def test_announcer_only_lands_on_publish(app_client_no_autogrant, db_session):
    """只有 announcer → 發布公告頁。"""
    http, transport = app_client_no_autogrant
    _callback_location(http, transport)
    _only_role(db_session, "announcer")
    loc = _callback_location(http, transport)
    assert loc == "/inbox/announcements/new", f"只有 announcer 應導向發布頁,實得 {loc}"


def test_me_probe_still_returns_json(app_client):
    """`/me` 保留作探針(T04 起的除錯入口),行為不變。"""
    http, transport = app_client
    _callback_location(http, transport)
    r = http.get("/inbox/me")
    assert r.status_code == 200
    assert r.json()["sub"] == SELF_SUB
