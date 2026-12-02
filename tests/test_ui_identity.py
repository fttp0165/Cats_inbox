# -*- coding: utf-8 -*-
"""T08e:頁尾「登入身分」顯示帳號與中英文名(取代 `sub`)。

依據:portal 契約 **v4.0 §4.2**(2026-09-30)——姓名、帳號在平台內可以存、
可以顯示在任何需登入的頁面。它取代 §4.2a 對「存、傳、顯示」的限制,
而本 repo 的頁尾與三支「全站零人名」測試寫於那之前。

🔴 v4.0 **沒有**放寬的(§4.2.2「仍然不可以」),本檔逐條釘:
   - 身分只認 `sub`:完整 `sub` 仍在頁尾(`title`),回報問題時要用它;
   - 授權不看人員資料:三個新欄位不得出現在授權路徑(源碼檢查);
   - 應用程式 log 只記 `sub`(§4.2.4):登入流程的 log 不得含帳號與姓名。
"""
from __future__ import annotations

import ast
import html as htmllib
import re

from tests.conftest import ROOT, _login

SELF_SUB = "11111111-2222-3333-4444-555555555555"   # 替身簽出的 sub


def _footer(page: str) -> str:
    """頁尾那一段的 HTML(從共用版面的 `<footer class="app-footer">` 起)。"""
    parts = page.split('<footer class="app-footer">', 1)
    assert len(parts) == 2, "頁面沒有共用版面的頁尾"
    return parts[1].split("</footer>", 1)[0]


def _identity_text(page: str) -> str:
    """頁尾「登入身分」那一行,去掉標籤、正規化空白後的純文字。"""
    m = re.search(r'<span class="app-identity"[^>]*>(.*?)</span>\s*(?=<span class="app-footer-brand")',
                  _footer(page), re.S)
    assert m, "頁尾沒有 `app-identity` 這一格"
    text = re.sub(r"<[^>]+>", "", m.group(1))
    return " ".join(htmllib.unescape(text).split())


def _login_with(app_client, *, extra=None, omit=()):
    """以指定的 id_token claim 登入,回傳 http client。"""
    http, transport = app_client
    transport.id_token_extra = extra
    transport.id_token_omit = tuple(omit)
    _login(http, transport)
    return http


# ═══════════════════════════════════════════════════════════════════
# 1. 顯示什麼(四種 token 形狀)
# ═══════════════════════════════════════════════════════════════════
def test_footer_shows_username_and_both_names(app_client, db_session):
    """三者都有:`帳號 · 中文名 English name`。"""
    http = _login_with(app_client, extra={
        "preferred_username": "tlin", "name_zh": "林測試", "name": "Test Lin",
    })
    page = http.get("/inbox/").text
    assert _identity_text(page) == "登入身分:tlin · 林測試 Test Lin", _identity_text(page)


def test_footer_without_name_zh_shows_username_and_name(app_client, db_session):
    """沒有 `name_zh`(現況:portal 尚未在本 client 掛 mapper)→ 略過,不印空白或 None。"""
    http = _login_with(app_client)   # 替身預設:preferred_username=tester、name=測試 使用者、無 name_zh
    text = _identity_text(http.get("/inbox/").text)
    assert text == "登入身分:tester · 測試 使用者", text
    assert "None" not in text


def test_footer_with_only_username(app_client, db_session):
    """只有帳號:不得留下孤零零的分隔點。"""
    http = _login_with(app_client, omit=("name", "given_name", "family_name"))
    text = _identity_text(http.get("/inbox/").text)
    assert text == "登入身分:tester", text


def test_footer_falls_back_to_sub_without_display_claims(app_client, db_session):
    """帳號與姓名都沒有 → 退回 `sub`(舊行為),不得顯示空的「登入身分:」。"""
    http = _login_with(app_client, omit=("preferred_username", "name", "given_name", "family_name"))
    text = _identity_text(http.get("/inbox/").text)
    assert text == f"登入身分:{SELF_SUB}", text


def test_footer_keeps_full_sub_in_title(app_client, db_session):
    """🔴 §4.2.2 第 2 條「身分只認 `sub`」:顯示名稱取代畫面上的 `sub`,但完整 `sub` 仍在 `title`。

    回報問題、請管理員開通時要的是 `sub`;同名同姓、共用帳號(一個 `sub` 背後 50 人)都讓
    名字無法當身分鍵。拿掉它的話,使用者要回報問題時畫面上找不到任何可以給管理員的東西。
    """
    http = _login_with(app_client, extra={"name_zh": "林測試"})
    footer = _footer(http.get("/inbox/").text)
    assert f'title="{SELF_SUB}"' in footer, "頁尾的登入身分沒有在 title 帶完整 sub"


def test_footer_identity_on_every_logged_in_page(app_client_bootstrap, db_session):
    """共用版面的每一頁都顯示同一個身分(context processor,不靠各 router 記得傳)。

    🔴 D07 記過:來源後台是另一條分支加的頁,逐頁清單的守門根本沒去看它。
       本檔用 bootstrap admin 打**所有**會渲染共用版面的頁。
    """
    http, transport = app_client_bootstrap
    transport.id_token_extra = {"preferred_username": "tlin", "name_zh": "林測試", "name": "Test Lin"}
    _login(http, transport)
    pages = ["/inbox/admin/users", "/inbox/admin/sources"]
    for path in pages:
        r = http.get(path)
        assert r.status_code == 200, f"{path} → {r.status_code}"
        assert _identity_text(r.text) == "登入身分:tlin · 林測試 Test Lin", f"{path}:{_identity_text(r.text)}"


# ═══════════════════════════════════════════════════════════════════
# 2. 安全(v4.0 沒有放寬的那幾條)
# ═══════════════════════════════════════════════════════════════════
def test_footer_escapes_names(app_client, db_session):
    """姓名是 IdP 管理員填的字串,不是我方能保證的內容 → 輸出一律跳脫。"""
    evil = '<script>alert("x")</script>'
    http = _login_with(app_client, extra={"name": evil, "name_zh": "<img src=x onerror=1>"})
    footer = _footer(http.get("/inbox/").text)
    assert "<script>" not in footer and "<img" not in footer, "🔴 頁尾輸出了未跳脫的姓名"
    assert "&lt;script&gt;" in footer, "姓名應以跳脫後的形式出現"


def test_login_log_has_no_username_or_names(app_client, db_session, capsys):
    """🔴 契約 §4.2.4:應用程式 log 只記 `sub`,不記人員資料(v4.0 未放寬)。"""
    capsys.readouterr()
    http = _login_with(app_client, extra={
        "preferred_username": "tlin-unique", "name_zh": "林獨特", "name": "Unique Lin",
    })
    http.get("/inbox/")
    out = capsys.readouterr().out
    for value in ("tlin-unique", "林獨特", "Unique Lin"):
        assert value not in out, f"🔴 log 出現了人員資料 {value!r}"


def test_identity_fields_never_read_in_authz_path():
    """🔴 §4.2.2 第 5 條「授權不看人員資料」:授權路徑不得觸及這三個欄位(源碼檢查)。

    比照 `test_display_name_never_read_in_authz_path`:行為測試只證明「這條路現在沒讀」,
    源碼檢查證明「沒有任何一條路讀得到」。範圍:`app/authz.py` 全檔 +
    `app/deps.py::current_identity`(授權拿角色的唯一入口)。
    """
    banned = {"username", "name_zh"}

    def attrs(node) -> list[str]:
        return [n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)]

    authz = ast.parse((ROOT / "app/authz.py").read_text(encoding="utf-8"))
    hits = [a for a in attrs(authz) if a in banned or a == "name"]
    deps = ast.parse((ROOT / "app/deps.py").read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(deps) if isinstance(n, ast.FunctionDef) and n.name == "current_identity")
    hits += [a for a in attrs(fn) if a in banned or a == "name"]
    assert not hits, f"🔴 授權路徑觸及了人員資料欄位:{hits}"
