# -*- coding: utf-8 -*-
"""T25:紅線測試補牙(第一批)—— 拿掉保護就要紅。

緣由(稽核 MUT 面向):在頂端做 106 個單點突變,**46 個存活**(全套照樣綠)。
本檔補四類;每一支都以突變驗證過「拿掉那個保護 → 這裡紅」(對照表見 T25 dev-log)。

⚠ 這些測試在現行程式上**本來就綠** —— 它們守的是已經正確的行為。它們的「紅」由突變證明,
  不是由先寫測試再寫程式證明(第三條4:純補守門,安全網的意義在於下一次有人改壞時會紅)。
"""
from __future__ import annotations

import ast
import urllib.parse
from pathlib import Path

from tests.conftest import ROOT, _login

SELF_SUB = "11111111-2222-3333-4444-555555555555"
OTHER_SUB = "22222222-3333-4444-5555-666666666666"


# ═══════════════════════════════════════════════════════════════════
# 1. cookie 四屬性(契約 §4.10 同源義務)—— M30–M33
# ═══════════════════════════════════════════════════════════════════
def _set_cookie_attrs(response, name: str) -> dict[str, str]:
    """把某個 cookie 的 Set-Cookie 屬性解析成 {小寫屬性名: 值}。"""
    for raw in response.headers.get_list("set-cookie"):
        if raw.startswith(f"{name}="):
            attrs = {}
            for part in raw.split(";")[1:]:
                k, _, v = part.strip().partition("=")
                attrs[k.lower()] = v
            return attrs
    raise AssertionError(f"回應沒有設定 {name}:{response.headers.get_list('set-cookie')}")


def _assert_cookie_hardened(attrs: dict, name: str):
    assert "httponly" in attrs, f"🔴 {name} 少了 HttpOnly(同源任一 App 的 XSS 就讀得到)"
    assert "secure" in attrs, f"🔴 {name} 少了 Secure"
    assert attrs.get("samesite", "").lower() == "lax", f"🔴 {name} 的 SameSite 不是 Lax:{attrs.get('samesite')!r}"
    assert attrs.get("path") == "/inbox/", f"🔴 {name} 的 Path 不是 /inbox/(同站約十個 App 共用一個 origin):{attrs.get('path')!r}"


def test_login_transaction_cookie_is_hardened(app_client):
    http, _ = app_client
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    _assert_cookie_hardened(_set_cookie_attrs(r, "inbox_oidc_tx"), "inbox_oidc_tx")


def test_session_cookie_is_hardened(app_client):
    http, transport = app_client
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    transport.next_nonce = q["nonce"][0]
    r = http.get("/inbox/oidc/callback/", params={"code": "a-valid-code", "state": q["state"][0]},
                 follow_redirects=False)
    assert r.status_code == 302
    _assert_cookie_hardened(_set_cookie_attrs(r, "inbox_session"), "inbox_session")


# ═══════════════════════════════════════════════════════════════════
# 2. nonce —— M07、M08
# ═══════════════════════════════════════════════════════════════════
def test_id_token_with_wrong_nonce_creates_no_session(app_client):
    """id_token 的 nonce 與這次登入交易不符 → 登入失敗、不建 session(重放 / 注入防護)。"""
    http, transport = app_client
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    transport.next_nonce = "a-nonce-from-some-other-login"
    r = http.get("/inbox/oidc/callback/", params={"code": "a-valid-code", "state": q["state"][0]},
                 follow_redirects=False)
    assert r.status_code in (400, 401), f"🔴 nonce 不符卻登入成功:{r.status_code}"
    assert not any(c.startswith("inbox_session=") for c in r.headers.get_list("set-cookie")), "🔴 nonce 不符卻設了 session cookie"
    assert http.get("/inbox/me").status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 3. 授權 —— M64、M73、M67
# ═══════════════════════════════════════════════════════════════════
def test_capability_table_is_exactly_this():
    """能力表**逐鍵精確相等**。

    🔴 `reader` 恰為 `{read_own}`:多任何一項,DI-2 的核可基礎(僅自我範圍讀取)就不成立 ——
       階段二「名冊不得掛在 reader 上」靠的也是這一支。
    🔴 `admin` 不含 `read_own`:含了的話「單獨停用 reader」對管理員失效(DI-2 條件②)。
    """
    from app.authz import ROLE_CAPABILITIES

    assert {r: set(c) for r, c in ROLE_CAPABILITIES.items()} == {
        "reader": {"read_own"},
        "sender": {"send_message"},
        "announcer": {"publish_announcement"},
        # T16f:憲法 v1.12 A.3 唯一例外 —— 只掛 admin
        "admin": {"manage_roles", "manage_sources", "audit_messages"},
    }


def test_bootstrap_list_grants_admin_only_to_listed_sub(app_client_bootstrap, db_session):
    """bootstrap 清單只有 SELF_SUB;另一個人登入**不得**拿到 admin(清單非空 ≠ 人人有份)。"""
    from app.models import AppUser

    http, transport = app_client_bootstrap
    transport.id_token_extra = {"sub": OTHER_SUB}
    _login(http, transport)
    db_session.expire_all()
    other = db_session.get(AppUser, OTHER_SUB)
    assert other is not None, "前置:另一個人應已首登建號"
    assert "admin" not in other.active_roles(), f"🔴 不在 bootstrap 清單的人拿到了 admin:{other.active_roles()}"


def test_inactive_user_has_no_roles(db_session):
    """`is_active=False` 的本地帳號一律零角色,不論角色列是否仍啟用。"""
    from app.models import AppUser
    from app.repo import grant_role

    db_session.add(AppUser(sub=OTHER_SUB, is_active=False))
    db_session.flush()
    grant_role(db_session, OTHER_SUB, "reader", granted_by="test")
    grant_role(db_session, OTHER_SUB, "admin", granted_by="test")
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(AppUser, OTHER_SUB).active_roles() == [], "🔴 停用的帳號仍有角色"


# ═══════════════════════════════════════════════════════════════════
# 4. log —— M121–M123、M127–M129
# ═══════════════════════════════════════════════════════════════════
# 🔴 `log_event` 的關鍵字參數**白名單**。每一個都逐一審過:只有 id、sub、事件屬性、狀態,
#    沒有任何內容或憑證。新增一個名字要先回答「它會不會是使用者寫的字、或是一把鑰匙?」
#    再加進來 —— 不在清單上就紅,而不是等稽核來發現。
_ALLOWED_LOG_FIELDS = {
    "actor", "actor_sub", "announcement_id", "announcements", "azp", "cleared",
    "code_challenge_method", "detail", "enabled", "error", "had_sid", "message_id", "messages",
    "method", "ms", "path", "reason", "recipient_sub", "redirect_uri", "removed", "replayed",
    "role", "scope", "status", "sub", "target", "via",
    # T26:名冊同步的**數字**(計畫書 §3.5-6)。姓名、帳號、部門一律不得進 log。
    "total", "added", "disabled", "changed", "gone",
    # T16a:人對人對話串的 id(與 message_id 同類;主旨、內文一律不得進 log)
    "thread_id",
    # T16b:名冊寫入時補授 sender 的**人數**
    "granted",
    # T16f:訊息查詢的**筆數**。🔴 條件、事由、關鍵字、查到的內容一律不得進 log(A.3 例外條件 ②)
    "result_count",
    # T16c:靜默登入的 `prompt`(值固定 `none`,不是使用者輸入)
    "prompt",
    # T17:名冊寫入時停用共用帳號 `sender` 的**人數**(與 `granted` 同類;複驗 #1)
    "revoked",
    # T35b:公告 Email 收 / 不收的選擇(值只有 `on` / `off`,端點先驗過才記)。🔴 信箱一律不得進 log
    "want",
    # T35c:寄公告 Email 的**數字**(收件人數、已寄、失敗、略過、這一批的人數)。🔴 信箱、標題、內文、例外訊息不得進 log
    "recipients", "sent", "failed", "skipped", "size", "count",
    # T35d:寄送紀錄的 id(整數,與 announcement_id 同類)
    "run_id",
    # T56:重新編碼後圖片的**位元組數**(整數)。🔴 檔名、格式以外的中繼資料、內容一律不得進 log;
    #      被拒的上傳用既有的 `error` 記錯誤代碼(`bad_image` / `image_too_large`),不另開欄位
    "byte_size",
}
# 🔴 參數**值**也不得取用這些屬性 —— 白名單擋得住新名字,擋不住 `reason=msg.subject` 這種借名。
_FORBIDDEN_ATTRS = {
    "subject", "body", "title", "display_name", "name", "name_zh", "username",
    "access_token", "refresh_token", "id_token", "client_secret", "csrf_token", "code_verifier",
    # T35b:信箱(名冊副本)—— 契約 §4.2.2「應用程式 log 不記人員資料」,本專案落點是 log 只記 sub
    "email",
}
# 同理,不得直接傳入這些變數名(callback 的授權碼叫 `code`、表單送來的 token 叫 `csrf_token`…)
_FORBIDDEN_NAMES = {"code", "title", "subject", "body", "csrf_token", "token", "refresh_token", "id_token", "access",
                    "email", "addr"}   # T35b:信箱


def _log_calls():
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                if name == "log_event":
                    yield path.relative_to(ROOT).as_posix(), node


def test_log_event_fields_are_whitelisted():
    calls = list(_log_calls())
    assert len(calls) >= 20, f"只找到 {len(calls)} 個 log_event 呼叫 —— 掃描可能壞了"
    bad = [f"{p}:{n.lineno} {kw.arg}" for p, n in calls for kw in n.keywords
           if kw.arg not in _ALLOWED_LOG_FIELDS]
    assert not bad, f"🔴 log_event 出現白名單以外的欄位(先確認它不是內容或憑證,再加進清單):{bad}"


def test_log_event_values_never_touch_content_or_credentials():
    bad = []
    for p, n in _log_calls():
        for kw in n.keywords:
            for sub in ast.walk(kw.value):
                if isinstance(sub, ast.Attribute) and sub.attr in _FORBIDDEN_ATTRS:
                    bad.append(f"{p}:{n.lineno} {kw.arg}=…{sub.attr}")
                if isinstance(sub, ast.Name) and sub.id in _FORBIDDEN_NAMES:
                    bad.append(f"{p}:{n.lineno} {kw.arg}={sub.id}")
    assert not bad, f"🔴 log_event 的值取用了內容或憑證:{bad}"
