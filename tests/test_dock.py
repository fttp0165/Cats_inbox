# -*- coding: utf-8 -*-
"""T16c(下):浮動訊息窗 `/inbox/dock/*` —— 分路徑 CSP、窗內頁面、靜默登入、徽章、`dock.css`。

計畫:`docs/dev-logs/2026-12-03_T16c_對話頁與浮動訊息窗.md`(驗收 5–12;13 是瀏覽器實測)。
上位:`docs/plans/人對人站內信計畫書.md` v1.3 §3.4、§3.5;驗收 §6 第 11–13 條。

🔴 這一組測試守的是「**被嵌入**」這件事的邊界:只有 `/inbox/dock/` 可以被嵌入、窗內沒有
   破壞性入口、登入畫面絕不出現在 iframe 裡。三者失守時,畫面上全都看不出來。
"""
from __future__ import annotations

import re
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.conftest import _login
from tests.test_conversations import _announcement, _system_message
from tests.test_direct import PEER, SELF_SUB, THIRD, _grant, _people, _ready, _seed_thread, _token

ROOT = Path(__file__).resolve().parent.parent
ME = SELF_SUB
HTML = {"Accept": "text/html"}
FORBIDDEN_IN_DOCK = ("/inbox/logout", "/inbox/admin", "/inbox/announcements/new")


def _frame_ancestors(r) -> str:
    csp = r.headers.get("content-security-policy", "")
    m = re.search(r"frame-ancestors ([^;]+)", csp)
    assert m, f"CSP 沒有 frame-ancestors:{csp!r}"
    return m.group(1).strip()


def _set_cookies(r) -> list[str]:
    return r.headers.get_list("set-cookie")


def _cookie_line(r, name: str) -> str | None:
    return next((c for c in _set_cookies(r) if c.startswith(f"{name}=")), None)


def _q(location: str) -> dict:
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(location).query).items()}


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:只有 /inbox/dock/ 可以被嵌入
# ═══════════════════════════════════════════════════════════════════
def test_only_dock_paths_allow_framing_across_all_html_routes(app_client_bootstrap, db_session):
    """列舉**所有** GET 路由(帶路徑參數的以隨機 UUID 代入):回 HTML 者,
    `/inbox/dock/` 開頭 → `'self'`,其餘一律 `'none'`。

    🔴 用意是涵蓋未來的新頁面:新的後台頁不會因為放在錯的地方就變得可被嵌入。
    """
    from tests.conftest import iter_routes

    http, transport = app_client_bootstrap
    _people(db_session)
    checked = {"self": [], "none": []}
    for path, methods, _ep in iter_routes(http.app):
        if "GET" not in methods or "/assets" in path:
            continue
        concrete = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        _login(http, transport)          # 列舉會打到登出;每一支前重新登入(同 test_security)
        r = http.get(concrete, headers=HTML, follow_redirects=False)
        if "text/html" not in r.headers.get("content-type", ""):
            continue
        want = "'self'" if concrete.startswith("/inbox/dock/") else "'none'"
        assert _frame_ancestors(r) == want, f"🔴 {concrete} 的 frame-ancestors 應為 {want}"
        checked["self" if want == "'self'" else "none"].append(concrete)
    for must in ("/inbox/dock/", "/inbox/dock/badge", "/inbox/dock/new"):
        assert must in checked["self"], f"{must} 沒有被列舉到:{checked['self']}"
    for must in ("/inbox/", "/inbox/t/", "/inbox/admin/users", "/inbox/admin/messages"):
        assert must in checked["none"], f"{must} 沒有被列舉到"


@pytest.mark.parametrize("path,want", [
    ("/inbox/dock/no-such-page", "'self'"),      # 窗內 404 也要看得到(否則一片空白)
    ("/inbox/dock", "'none'"),                   # 沒有斜線:不是窗
    ("/inbox/dockyard/", "'none'"),              # 前綴相同但不是窗
    ("/inbox/no-such-page", "'none'"),
])
def test_frame_ancestors_prefix_is_exact(app_client, path, want):
    """看**這個路徑自己的**回應(不跟轉址:`/inbox/dock` 會被轉到 `/inbox/dock/`,轉址本身仍是 'none')。"""
    http, transport = app_client
    _login(http, transport)
    assert _frame_ancestors(http.get(path, headers=HTML, follow_redirects=False)) == want


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:窗內沒有破壞性入口;離開窗一律 target="_top"
# ═══════════════════════════════════════════════════════════════════
def test_dock_pages_have_no_logout_admin_or_publish_links(app_client_bootstrap, db_session):
    """用 bootstrap 管理員(導覽列若出現就會有全部入口)打窗內每一種頁面。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    _people(db_session)
    _grant(db_session, "sender")       # 名冊在登入之後才建,自動授 sender 沒有發生;直接授
    tid = _seed_thread(db_session, PEER, ME)
    tok = _token(http)
    pages = {
        "列表": http.get("/inbox/dock/"),
        "對話": http.get(f"/inbox/dock/t/{tid}"),
        "找人": http.get("/inbox/dock/new"),
        "找人結果": http.post("/inbox/dock/new", data={"csrf_token": tok, "q": "u-"}),
        "404": http.get(f"/inbox/dock/t/{uuid.uuid4()}", headers=HTML),
        "400": http.post(f"/inbox/dock/t/{tid}/send", data={"csrf_token": tok, "body": ""}, headers=HTML),
    }
    for name, r in pages.items():
        assert "text/html" in r.headers.get("content-type", ""), f"{name}:{r.status_code}"
        for bad in FORBIDDEN_IN_DOCK:
            assert bad not in r.text, f"🔴 窗內「{name}」出現 {bad}"
        assert "app-nav" not in r.text, f"窗內「{name}」不得算出完整導覽列"
        assert "whats-new" not in r.text, f"窗內「{name}」不得跳更新說明"
    assert re.search(r'href="/inbox/t/"[^>]*target="_top"|target="_top"[^>]*href="/inbox/t/"', pages["列表"].text), \
        "「在完整頁面開啟」要 target=_top"
    assert re.search(r'href="/inbox/"[^>]*target="_top"|target="_top"[^>]*href="/inbox/"', pages["列表"].text), \
        "通知那一列連到收件匣,要 target=_top"
    assert pages["404"].status_code == 404 and pages["400"].status_code == 400


def test_dock_thread_page_links_stay_in_dock(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME)
    lst = http.get("/inbox/dock/").text
    assert f'href="/inbox/dock/t/{tid}"' in lst, "窗內列表連到窗內對話"
    html = http.get(f"/inbox/dock/t/{tid}").text
    assert f'action="/inbox/dock/t/{tid}/send"' in html, "窗內回覆留在窗內"
    assert "依程序查閱" not in html, "T49:窗內回覆框的提示應已拿掉(憲法 v1.20 A.3 ③)"
    assert f"/inbox/t/{tid}/hide" not in html, "窗內不放隱藏(計畫段範圍)"


# ═══════════════════════════════════════════════════════════════════
# 驗收 7:窗內的寫入留在窗內
# ═══════════════════════════════════════════════════════════════════
def test_dock_send_redirects_back_into_dock(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME)
    r = http.post(f"/inbox/dock/t/{tid}/send", data={"csrf_token": tok, "body": "窗內回覆"},
                  follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/inbox/dock/t/{tid}"


def test_dock_find_and_start_stay_in_dock(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    html = http.get("/inbox/dock/new").text
    assert 'action="/inbox/dock/new"' in html
    found = http.post("/inbox/dock/new", data={"csrf_token": tok, "q": "u-peer"}).text
    assert 'action="/inbox/dock/start"' in found
    assert "依程序查閱" not in found, "T49:窗內找人頁的提示應已拿掉"
    r = http.post("/inbox/dock/start", data={"csrf_token": tok, "recipient": PEER, "body": "嗨"},
                  follow_redirects=False)
    assert r.status_code == 303
    assert re.fullmatch(r"/inbox/dock/t/[0-9a-f-]{36}", r.headers["location"]), r.headers["location"]


def test_dock_find_requires_send_message(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    r = http.get("/inbox/dock/new", headers=HTML)
    assert r.status_code == 403
    for bad in FORBIDDEN_IN_DOCK:
        assert bad not in r.text


def test_dock_thread_404_for_non_participant(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, THIRD, body="別人的對話")
    r = http.get(f"/inbox/dock/t/{tid}", headers=HTML)
    assert r.status_code == 404
    assert "別人的對話" not in r.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 8–10:窗內靜默登入
# ═══════════════════════════════════════════════════════════════════
def _silent_start(http, path="/inbox/dock/"):
    r = http.get(path, headers=HTML, follow_redirects=False)
    assert r.status_code == 302, f"{path} 沒有 session 應 302 去靜默登入,實得 {r.status_code}"
    return r


def test_dock_without_session_goes_silent_login_with_prompt_none(app_client, capsys):
    http, _transport = app_client
    r = _silent_start(http)
    loc = r.headers["location"]
    assert loc.startswith("https://catsapp.sporton.com.tw/auth/realms/sporton/protocol/openid-connect/auth?")
    q = _q(loc)
    assert q.get("prompt") == "none", "🔴 窗內只能靜默登入:帳密表單不得出現在 iframe 裡"
    assert q.get("scope") == "openid"
    assert q["state"].startswith("s.")
    # T17 複驗 #4:交易 cookie 依 state 分槽(`inbox_oidc_tx_silent_<state 雜湊>`),同時開兩個窗才不會互相踢掉。
    #   ⚠ 原斷言寫死單一名稱 `inbox_oidc_tx_silent`;改的是預期的名稱,「另一個 cookie、不碰一般登入的」不變。
    from app.silent_login import tx_cookie_name

    assert _cookie_line(r, tx_cookie_name(q["state"])), "靜默登入的交易要另一個 cookie(依 state 分槽)"
    assert _cookie_line(r, "inbox_oidc_tx") is None, "🔴 不得覆蓋一般登入的交易 cookie"
    out = capsys.readouterr().out
    assert '"prompt": "none"' in out or '"prompt":"none"' in out


def test_silent_login_does_not_clobber_a_top_level_login(app_client):
    """A 分頁按了登入(停在 IdP)→ B 分頁的徽章觸發靜默登入 → A 分頁登入照樣完成。"""
    http, transport = app_client
    r = http.get("/inbox/oidc/login", follow_redirects=False)
    top = _q(r.headers["location"])
    _silent_start(http, "/inbox/dock/badge")
    transport.next_nonce = top["nonce"]
    r = http.get("/inbox/oidc/callback/", params={"code": "a-valid-code", "state": top["state"]},
                 follow_redirects=False)
    assert r.status_code == 302, r.text[:300]
    assert _cookie_line(r, "inbox_session"), "一般登入要建立 session"


def test_silent_login_required_sets_quiet_cookie_and_returns_to_dock(app_client):
    http, _transport = app_client
    r = _silent_start(http, "/inbox/dock/badge")
    state = _q(r.headers["location"])["state"]
    r = http.get("/inbox/oidc/callback/", params={"error": "login_required", "state": state},
                 headers=HTML, follow_redirects=False)
    assert r.status_code == 302, f"🔴 callback 不得在窗內算繪錯誤頁(frame-ancestors 'none' = 空白):{r.status_code}"
    assert r.headers["location"] == "/inbox/dock/badge"
    quiet = _cookie_line(r, "inbox_dock_quiet")
    assert quiet, "要種安靜 cookie"
    assert "Max-Age=300" in quiet and "Path=/inbox/dock/" in quiet, quiet
    assert _cookie_line(r, "inbox_session") is None

    # 之後:窗內「請先登入」、不再轉址;徽章空白、不再轉址
    r = http.get("/inbox/dock/", headers=HTML, follow_redirects=False)
    assert r.status_code == 401
    assert "請先登入" in r.text
    assert re.search(r'href="/inbox/oidc/login"[^>]*target="_top"|target="_top"[^>]*href="/inbox/oidc/login"', r.text)
    for bad in FORBIDDEN_IN_DOCK:
        assert bad not in r.text
    r = http.get("/inbox/dock/badge", headers=HTML, follow_redirects=False)
    assert r.status_code == 401
    assert not re.search(r"\d", re.sub(r"<[^>]+>|<!--.*?-->", "", r.text, flags=re.S).replace("\n", "")), \
        "徽章沒登入要空白"


@pytest.mark.parametrize("error", ["interaction_required", "consent_required", "access_denied"])
def test_any_idp_error_on_silent_login_is_quiet(app_client, error):
    http, _transport = app_client
    state = _q(_silent_start(http).headers["location"])["state"]
    r = http.get("/inbox/oidc/callback/", params={"error": error, "state": state},
                 headers=HTML, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/inbox/dock/"
    assert _cookie_line(r, "inbox_dock_quiet")


def test_silent_callback_without_transaction_is_quiet_not_error_page(app_client):
    """交易不見了(cookie 過期、重放)但 state 是靜默前綴 → 一樣安靜回窗內。"""
    http, _transport = app_client
    r = http.get("/inbox/oidc/callback/", params={"error": "login_required", "state": "s.forged"},
                 headers=HTML, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/inbox/dock/"
    r = http.get("/inbox/oidc/callback/", params={"code": "x", "state": "s.forged"},
                 headers=HTML, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/inbox/dock/"
    assert _cookie_line(r, "inbox_session") is None


def test_silent_login_success_returns_to_original_dock_path(app_client, db_session):
    http, transport = app_client
    _people(db_session)
    tid = _seed_thread(db_session, PEER, ME)
    r = _silent_start(http, f"/inbox/dock/t/{tid}")
    q = _q(r.headers["location"])
    transport.next_nonce = q["nonce"]
    r = http.get("/inbox/oidc/callback/",
                 params={"code": "a-valid-code", "state": q["state"], "next": "https://evil.example/"},
                 follow_redirects=False)
    assert r.status_code == 302, r.text[:300]
    assert r.headers["location"] == f"/inbox/dock/t/{tid}", "回到原本的窗內路徑,不是落地頁、不聽網址的 next"
    assert _cookie_line(r, "inbox_session")
    assert http.get(f"/inbox/dock/t/{tid}").status_code == 200


def test_dock_post_without_session_shows_login_hint_without_redirect(app_client, db_session):
    http, _transport = app_client
    r = http.post(f"/inbox/dock/t/{uuid.uuid4()}/send", data={"body": "x"}, headers=HTML,
                  follow_redirects=False)
    assert r.status_code == 401
    assert "請先登入" in r.text
    assert _cookie_line(r, "inbox_oidc_tx_silent") is None


def test_full_pages_never_silent_login(app_client):
    http, _transport = app_client
    for path in ("/inbox/", "/inbox/t/", "/inbox/admin/users"):
        r = http.get(path, headers=HTML, follow_redirects=False)
        assert r.status_code == 401, f"{path} → {r.status_code}"
        assert _cookie_line(r, "inbox_oidc_tx_silent") is None


# ═══════════════════════════════════════════════════════════════════
# 驗收 11:徽章
# ═══════════════════════════════════════════════════════════════════
def _badge_number(html: str) -> str:
    """徽章的未讀數。T41(Q-20261209-1151)起畫面上不再顯示數字(只有紅點),
    數字改放在圖示的 `data-count`;0 一律回 ""(與原本「留白」同義,下面兩支測試的意圖不變)。"""
    m = re.search(r'class="dock-icon"[^>]*data-count="(\d+)"', html)
    return m.group(1) if m and m.group(1) != "0" else ""


def test_badge_counts_system_direct_and_unread_announcements(app_client, db_session):
    from app.repo import mark_announcement_read

    http, _tok = _ready(app_client, db_session)
    _system_message(db_session)                 # +1
    _system_message(db_session, read=True)      # 不算
    _seed_thread(db_session, PEER, ME)          # 私訊 +1
    _announcement(db_session)                   # +1
    seen = _announcement(db_session, title="讀過的")
    mark_announcement_read(db_session, announcement_id=seen.id, user_sub=ME)
    db_session.commit()
    r = http.get("/inbox/dock/badge")
    assert r.status_code == 200
    assert _badge_number(r.text) == "3"


def test_badge_blank_when_zero_and_does_not_mark_anything_read(app_client, db_session):
    from sqlalchemy import func, select

    from app.models import Message

    http, _tok = _ready(app_client, db_session)
    assert _badge_number(http.get("/inbox/dock/badge").text) == ""
    _seed_thread(db_session, PEER, ME)
    http.get("/inbox/dock/badge")
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Message).where(Message.is_read.is_(True))) == 0


def test_dock_list_header_repeats_the_unread_total(app_client, db_session):
    """徽章 iframe 對讀屏軟體隱藏(aria-hidden),數字要在面板標題再讀一次(計畫書 §3.4 ⑦)。"""
    http, _tok = _ready(app_client, db_session)
    _system_message(db_session)
    _seed_thread(db_session, PEER, ME)
    html = http.get("/inbox/dock/").text
    assert 'data-unread-total="2"' in html


# ═══════════════════════════════════════════════════════════════════
# 驗收 12:dock.css
# ═══════════════════════════════════════════════════════════════════
def _selectors(css: str) -> list[str]:
    """回傳所有規則的選擇器(展開 `@media` / `@supports`;略過註解)。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out: list[str] = []

    def walk(text: str) -> None:
        i = 0
        while i < len(text):
            j = text.find("{", i)
            if j == -1:
                return
            prelude = text[i:j].strip()
            depth, k = 1, j + 1
            while k < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[k], 0)
                k += 1
            body = text[j + 1:k - 1]
            if prelude.startswith("@media") or prelude.startswith("@supports"):
                walk(body)
            elif prelude.startswith("@"):
                out.append(prelude)          # @font-face 之類:讓守門判它不合格
            else:
                out.extend(s.strip() for s in prelude.split(",") if s.strip())
            i = k

    walk(css)
    return out


def test_dock_css_is_served_and_every_selector_is_namespaced(app_client):
    path = ROOT / "app" / "static" / "assets" / "dock.css"
    assert path.exists(), "dock.css 要在 StaticFiles 掛載的目錄底下"
    css = path.read_text(encoding="utf-8")
    sels = _selectors(css)
    assert len(sels) >= 5, sels
    bad = [s for s in sels if not re.match(r"\.inbox-dock(?![\w])|\.inbox-dock-", s)]
    assert not bad, f"🔴 dock.css 會被載進別人的頁面,選擇器一律以 .inbox-dock 開頭:{bad}"
    code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)      # 檔頭註解會提到這兩個字,只看規則本身
    assert "@import" not in code and "url(" not in code, "不得載入任何外部資源"
    assert "@media print" in css and "max-width: 599px" in css

    http, _t = app_client
    r = http.get("/inbox/assets/dock.css")
    assert r.status_code == 200 and "text/css" in r.headers["content-type"]


def test_selector_guard_catches_an_unscoped_rule():
    """反向:守門自己要抓得到一條沒加前綴的規則(含 `@media` 裡面的)。"""
    sels = _selectors(".inbox-dock{a:b} @media print{ summary{c:d} } .inbox-dock-panel, details{e:f}")
    bad = [s for s in sels if not re.match(r"\.inbox-dock(?![\w])|\.inbox-dock-", s)]
    assert bad == ["summary", "details"]


def test_dock_templates_extend_the_dock_layout_which_has_no_exits():
    """`app/templates/dock/` 每一頁一律 extends `layout/dock.html`;那個版面本身沒有導覽列、登出、後台、更新說明。

    🔴 與 `test_ui_design.py::test_page_templates_extend_the_shared_layout` 對稱:那一支管頂層頁面一律
       extends 完整版面;窗的頁面放在子目錄,不受它管 —— 所以要有自己這一支,否則新加的窗內頁可以
       extends 完整版面而沒有任何測試會紅(窗內就出現登出與後台)。
    """
    tpl = ROOT / "app" / "templates"
    pages = sorted((tpl / "dock").glob("*.html"))
    assert len(pages) >= 5, pages
    bad = [p.name for p in pages if '{% extends "layout/dock.html" %}' not in p.read_text(encoding="utf-8")]
    assert not bad, f"窗內頁面沒有 extends 窗版面:{bad}"
    layout = (tpl / "layout" / "dock.html").read_text(encoding="utf-8")
    code = re.sub(r"\{#.*?#\}", "", layout, flags=re.S)
    for bad_word in ("/logout", "/admin", "/announcements", "app-nav", "whats_new", "<script"):
        assert bad_word not in code, f"🔴 窗版面含 {bad_word}"
