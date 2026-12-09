# -*- coding: utf-8 -*-
"""T16c 驗收 13:浮動訊息窗在**真的瀏覽器**裡(Chromium,Playwright)。

計畫:`docs/dev-logs/2026-12-03_T16c_對話頁與浮動訊息窗.md`(驗收 13)。
上位:`docs/plans/人對人站內信計畫書.md` v1.3 §3.4 ③④⑥、§3.5。

為什麼要有這一支(其餘 T16c 測試都用 TestClient):
  TestClient 驗得到標頭與 HTML,驗不到**瀏覽器實際怎麼做** —— iframe 被 `frame-ancestors` 擋下時、
  `<details>` 收合時 lazy iframe 載不載、靜默登入在 iframe 裡跑完三次轉址之後 cookie 有沒有留下,
  這些在 TestClient 上全部「看起來沒問題」。

做法:本機 uvicorn 跑真的 app(IdP 換 token 仍用測試替身):
  ① 嵌入端主頁面 `/host.html` 由 Playwright 攔下回應(照計畫書 §3.5 的片段;主頁面自己的 CSP 只允許 `frame-src 'self'`);
  ② IdP 的授權端點換成**同一台伺服器上**的假端點 `/fake-idp/auth`:依 `logged_in` 直接轉址回 callback
     (帶 code 或 `error=login_required`)—— 🔴 它**從不**回一個表單;app 送來的請求有沒有 `prompt=none` 逐筆記下來。
     ⚠ 為什麼不用 Playwright 攔 IdP 網址:iframe 裡的請求是**轉址**過去的,而 Playwright 不攔轉址後的請求
       (實測:請求直接打到外網被擋)。同源假端點也更像正式站 —— Keycloak 與各 App 同一個 hostname(`/auth/`,D2″),
       所以嵌入端的 `frame-src 'self'` 涵蓋靜默登入的每一次轉址。

⚠ 只驗 Chromium(= Chrome / Edge)。本環境沒有 Firefox / Safari,那兩個在 dev-log〈遺留〉誠實標未驗。
⚠ 沒有 Playwright 或 Chromium 的環境(例如 CI)整檔 skip —— skip 不是綠燈,dev-log 記的是本機實跑結果。
"""
from __future__ import annotations

import re
import socket
import threading
import time
import urllib.parse

import pytest

pw = pytest.importorskip("playwright.sync_api")

from fastapi import Request  # noqa: E402  (模組層級:`from __future__ import annotations` 下 FastAPI 從模組 globals 解析註記)

from tests.conftest import _build_app  # noqa: E402
from tests.test_direct import PEER, SELF_SUB, _people, _seed_thread  # noqa: E402

ME = SELF_SUB
AUTHZ = "https://catsapp.sporton.com.tw/auth/realms/sporton/protocol/openid-connect/auth"

HOST_PAGE = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>某個 App</title>
<link rel="stylesheet" href="/inbox/assets/dock.css"></head>
<body><h1>某個 App 的頁面</h1><details><summary>主頁面自己的 details</summary>內容</details>
<link rel="stylesheet" href="/inbox/assets/dock.css">
<details class="inbox-dock">
  <summary aria-label="站內信">訊息<iframe class="inbox-dock-badge" src="/inbox/dock/badge"
           title="未讀數" tabindex="-1" aria-hidden="true"></iframe></summary>
  <iframe class="inbox-dock-panel" src="/inbox/dock/" loading="lazy" title="站內信"></iframe>
</details>
</body></html>"""

FULL_PAGE_HOST = """<!doctype html><html><head><meta charset="utf-8"><title>嵌完整頁</title></head>
<body><iframe id="full" src="/inbox/t/" title="完整頁"></iframe></body></html>"""

# 🔴 `frame-src` 也管 iframe 裡的**轉址**:靜默登入會經過 IdP 的授權端點。正式站 IdP 與各 App 同一個
#    hostname(`/auth/`,D2″),所以 `'self'` 就涵蓋;這裡的假 IdP 也在同一個 origin(見 `live`)。
HOST_CSP = "default-src 'none'; style-src 'self'; frame-src 'self'"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _FakeAuthorize:
    """假的 IdP 授權端點(同 origin):只會轉址回 callback,從不算繪表單。"""

    def __init__(self, transport):
        self.transport = transport
        self.logged_in = False
        self.calls: list[dict] = []

    def endpoint(self, request):
        from fastapi.responses import RedirectResponse

        q = dict(request.query_params)
        self.calls.append(q)
        back = q["redirect_uri"]
        if self.logged_in:
            self.transport.next_nonce = q["nonce"]
            params = {"code": "a-valid-code", "state": q["state"]}
        else:
            params = {"error": "login_required", "state": q["state"]}
        return RedirectResponse(f"{back}?{urllib.parse.urlencode(params)}", status_code=302)


@pytest.fixture()
def live(idp, clock, monkeypatch, db_session, sqlite_url):
    """本機起一個真的 uvicorn;回傳 (origin, 假授權端點)。"""
    import uvicorn

    port = _free_port()
    origin = f"http://127.0.0.1:{port}"
    client, transport = _build_app(idp, clock, monkeypatch, sqlite_url, INBOX_PUBLIC_BASE_URL=origin)
    authz = _FakeAuthorize(transport)

    def fake_auth(request: Request):
        return authz.endpoint(request)

    client.app.router.add_api_route("/fake-idp/auth", fake_auth, methods=["GET"])
    oidc = client.app.state.oidc
    real_url = oidc.authorization_url
    monkeypatch.setattr(oidc, "authorization_url",
                        lambda **kw: real_url(**kw).replace(AUTHZ, f"{origin}/fake-idp/auth"))
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not server.started:
        assert time.time() < deadline, "uvicorn 沒有起來"
        time.sleep(0.05)
    yield origin, authz
    server.should_exit = True
    t.join(timeout=5)
    import app.config as config

    config.get_settings.cache_clear()


# Python 套件的 Playwright 版本與機器上裝好的 Chromium 版本不一定對得上(開發用雲端環境就對不上):
# 預設路徑起不來時,改用環境變數 `PW_CHROMIUM` 或 `/opt/pw-browsers/chromium` 這個固定位置。
_FALLBACK_CHROMIUM = ("/opt/pw-browsers/chromium",)


@pytest.fixture()
def browser():
    import os

    with pw.sync_playwright() as p:
        b, errors = None, []
        candidates = [None, os.environ.get("PW_CHROMIUM"), *_FALLBACK_CHROMIUM]
        for exe in candidates:
            if exe is not None and not os.path.exists(exe):
                continue
            try:
                b = p.chromium.launch(**({"executable_path": exe} if exe else {}))
                break
            except Exception as exc:
                errors.append(str(exc).splitlines()[0])
        if b is None:                     # 沒有 Chromium 的環境(例如 CI)
            pytest.skip(f"Chromium 無法啟動:{errors}")
        yield b
        b.close()


def _page(browser, origin, *, host=HOST_PAGE):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.route(f"{origin}/host.html", lambda r: r.fulfill(
        status=200, body=host, content_type="text/html; charset=utf-8",
        headers={"Content-Security-Policy": HOST_CSP}))
    seen: list[str] = []
    page.on("request", lambda req: seen.append(req.url))
    return ctx, page, seen


def _wait_frame(page, selector: str, path: str, timeout=5.0):
    """等 `selector` 那個 iframe 載入到 `path`(以元素取 frame —— 用網址比對會把 `/inbox/dock/badge` 當成 `/inbox/dock/`)。"""
    deadline = time.time() + timeout
    frame = None
    while time.time() < deadline:
        el = page.query_selector(selector)
        frame = el.content_frame() if el else None
        if frame is not None and urllib.parse.urlparse(frame.url).path == path:
            try:
                frame.wait_for_load_state("load", timeout=2000)
                return frame
            except Exception:
                pass
        page.wait_for_timeout(50)
    raise AssertionError(f"{selector} 沒有載入到 {path}:{frame.url if frame else None}")


BADGE = "iframe.inbox-dock-badge"
PANEL = "iframe.inbox-dock-panel"


def test_logged_out_badge_blank_once_then_panel_says_login_without_retry(live, browser):
    origin, authz = live
    ctx, page, seen = _page(browser, origin)
    page.goto(f"{origin}/host.html")
    badge = _wait_frame(page, BADGE, "/inbox/dock/badge")
    assert re.sub(r"\s", "", badge.inner_text("body")) == "", "未登入:徽章留白"
    assert len(authz.calls) == 1, f"靜默登入只發生一次:{len(authz.calls)}"
    assert authz.calls[0].get("prompt") == "none", "🔴 窗內的授權請求必須帶 prompt=none"
    assert not any(u.rstrip("/").endswith("/inbox/dock") for u in seen), \
        "收合時面板 iframe 不應載入(Chromium:details 收合 + loading=lazy)"

    page.click("details.inbox-dock > summary")
    panel = _wait_frame(page, PANEL, "/inbox/dock/")
    text = panel.inner_text("body")
    assert "請先登入" in text, text[:200]
    assert len(authz.calls) == 1, "🔴 安靜期內不得再轉址去 IdP"
    link = panel.locator("a[href='/inbox/oidc/login']")
    assert link.get_attribute("target") == "_top", "登入連結開在整頁,不在 iframe 裡"
    assert page.url == f"{origin}/host.html", "主頁面沒有被帶走"
    ctx.close()


def test_logged_in_badge_counts_panel_lists_and_reply_stays_in_dock(live, browser, db_session):
    from app.repo import create_message, grant_role

    origin, authz = live
    _people(db_session)
    grant_role(db_session, ME, "sender", granted_by="test")
    tid = _seed_thread(db_session, PEER, ME, body="同事寄來的第一則")
    create_message(db_session, recipient_sub=ME, subject="系統主旨", body="系統內文", source_app="test")
    db_session.commit()

    ctx, page, _seen = _page(browser, origin)
    authz.logged_in = True
    page.goto(f"{origin}/host.html")
    badge = _wait_frame(page, BADGE, "/inbox/dock/badge")
    # T41:圖示不顯示數字(紅點),未讀數在 data-count
    badge.wait_for_selector("svg.dock-icon")
    assert badge.get_attribute("svg.dock-icon", "data-count") == "2", "系統 1 + 私訊 1"
    assert badge.get_attribute("svg.dock-icon", "data-state") == "unread"
    assert len(authz.calls) == 1 and authz.calls[0].get("prompt") == "none"

    page.click("details.inbox-dock > summary")
    panel = _wait_frame(page, PANEL, "/inbox/dock/")
    assert "u-peer" in panel.inner_text("body")
    assert len(authz.calls) == 1, "徽章已經靜默登入過,面板直接有 session"
    panel.click(f"a[href='/inbox/dock/t/{tid}']")
    panel.wait_for_url(f"**/inbox/dock/t/{tid}")
    assert "同事寄來的第一則" in panel.inner_text("body")
    panel.fill("textarea[name=body]", "窗內回覆一則")
    with panel.expect_navigation():          # 送出 → 303 → 同一個網址:等「導覽發生」,不是等網址相符
        panel.click("form.reply-form button[type=submit]")
    panel.wait_for_selector("li.bubble.is-mine")
    assert urllib.parse.urlparse(panel.url).path == f"/inbox/dock/t/{tid}"
    assert "窗內回覆一則" in panel.inner_text("body"), "回覆後仍在窗內,看得到剛寄的"
    assert page.url == f"{origin}/host.html", "主頁面沒有被帶走"
    full = panel.locator(f"a[href='/inbox/t/{tid}']")
    assert full.get_attribute("target") == "_top"
    ctx.close()


def test_full_page_is_blocked_when_framed(live, browser, db_session):
    """完整頁 `frame-ancestors 'none'`:被嵌入時瀏覽器擋下(內容不會出現在 iframe 裡)。"""
    origin, authz = live
    ctx, page, _seen = _page(browser, origin, host=FULL_PAGE_HOST)
    authz.logged_in = True
    page.goto(f"{origin}/host.html")
    page.wait_for_timeout(500)
    frame = page.frame_locator("#full")
    assert frame.locator("text=對話").count() == 0, "🔴 完整頁被嵌入時不得顯示內容"
    assert authz.calls == [], "完整頁不做靜默登入"
    ctx.close()


def test_t50_sidebar_search_finds_people_and_opens_empty_conversation(live, browser, db_session):
    """T50(Q-20261209-1514-2):左欄搜尋 → 「其他人」→ 點人 → 右欄空白對話 → 送出第一則 → 進到對話。

    Chromium 1280px(憲法 A.1:驗收只看桌面寬度)。設了 `T50_SHOT_DIR` 就存兩張截圖給人看。
    """
    import os

    from app.repo import grant_role

    from app.models import DirectoryPerson

    origin, authz = live
    _people(db_session)
    grant_role(db_session, ME, "sender", granted_by="test")
    # T51:有中文 / 英文名與部門的人 —— 驗「姓名在上、帳號在第二行」不被截斷
    p = db_session.get(DirectoryPerson, PEER)
    p.name_zh, p.name, p.org_label = "林小明", "Ming Lin", "竹北 CB / 工程部 / PM"
    db_session.commit()
    authz.logged_in = True
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(f"{origin}/inbox/oidc/login")
    page.goto(f"{origin}/inbox/t/")
    if page.locator("dialog.whats-new[open]").count():      # 第一次登入會跳「最新消息」,先按「知道了」
        with page.expect_navigation():
            page.click("dialog.whats-new form.whats-new-actions button[type=submit]")
        page.goto(f"{origin}/inbox/t/")
    assert page.locator("aside.chat-side a.btn-brand").count() == 0, "左欄不再有寫信鈕"
    page.fill("#chat-q", "u-peer")
    with page.expect_navigation():
        page.click("form.chat-search button[type=submit]")
    people = page.locator("section.find-people a.person-row")
    assert people.count() == 1 and "u-peer" in people.first.inner_text()
    peer_line = people.first.locator(".thread-peer")
    assert peer_line.inner_text().strip() == "林小明 Ming Lin"
    assert peer_line.evaluate("e => e.scrollWidth <= e.clientWidth"), "T51:姓名被截斷"
    shots = os.environ.get("T50_SHOT_DIR")
    if shots:
        page.screenshot(path=os.path.join(shots, "t50_search.png"))
    people.first.click()
    page.wait_for_url(f"**/inbox/t/to/{PEER}")
    assert page.locator("section.chat-main h1").inner_text().strip() == "林小明 Ming Lin"
    assert page.locator("section.chat-main p.chat-account").inner_text().strip() == "u-peer"
    if shots:
        page.screenshot(path=os.path.join(shots, "t50_empty_conversation.png"))
    page.fill("section.chat-main textarea[name=body]", "第一則")
    with page.expect_navigation():
        page.click("section.chat-main form.reply-form button[type=submit]")
    assert re.search(r"/inbox/t/[0-9a-f-]{36}$", page.url), page.url
    assert page.locator("aside.chat-side a.thread-row.is-current").count() == 1, "左欄出現這一串且反白"
    ctx.close()


def test_t54_enter_sends_shift_enter_breaks_line_and_ime_does_not_send(live, browser, db_session):
    """T54(Q-20261209-1635-2):Enter 送出、Shift+Enter 換行、輸入法選字中的 Enter 不送、空白不送。

    Chromium 1280px;走真的瀏覽器才驗得到 CSP nonce 真的放行了 chat.js(被擋的話 Enter 只會換行)。
    """
    from sqlalchemy import select

    from app.models import Message
    from app.repo import grant_role

    origin, authz = live
    _people(db_session)
    grant_role(db_session, ME, "sender", granted_by="test")
    db_session.commit()
    authz.logged_in = True
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.goto(f"{origin}/inbox/oidc/login")
    page.goto(f"{origin}/inbox/t/to/{PEER}")
    if page.locator("dialog.whats-new[open]").count():
        with page.expect_navigation():
            page.click("dialog.whats-new form.whats-new-actions button[type=submit]")
        page.goto(f"{origin}/inbox/t/to/{PEER}")
    box = page.locator("section.chat-main textarea[name=body]")
    url = page.url

    # 空白 + Enter:不送
    box.click()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert page.url == url and box.input_value() == ""

    # Shift+Enter:換行、不送
    box.type("第一行")
    page.keyboard.press("Shift+Enter")
    box.type("第二行")
    page.wait_for_timeout(300)
    assert page.url == url and box.input_value() == "第一行\n第二行"

    # 輸入法選字中的 Enter(isComposing):不送、不改字
    box.evaluate("""t => t.dispatchEvent(new KeyboardEvent('keydown',
        {key: 'Enter', bubbles: true, cancelable: true, isComposing: true}))""")
    page.wait_for_timeout(300)
    assert page.url == url and box.input_value() == "第一行\n第二行"

    # Enter:送出 → 進到新開的對話
    with page.expect_navigation():
        page.keyboard.press("Enter")
    assert re.search(r"/inbox/t/[0-9a-f-]{36}$", page.url), page.url
    db_session.expire_all()
    bodies = list(db_session.scalars(select(Message.body).where(Message.sender_sub == ME)))
    # 瀏覽器送表單時 textarea 的換行一律是 CRLF(HTML 規格;按「送出」鈕也一樣,不是 T54 造成的)
    assert [b.replace("\r\n", "\n") for b in bodies] == ["第一行\n第二行"], "🔴 送出的內容要保留 Shift+Enter 的換行"

    # 對話頁的回覆框同樣 Enter 送出
    reply = page.locator("section.chat-main textarea[name=body]")
    reply.click()
    reply.type("第二則")
    with page.expect_navigation():
        page.keyboard.press("Enter")
    db_session.expire_all()
    assert db_session.scalar(select(Message.id).where(Message.body == "第二則")) is not None
    assert not [e for e in errors if "Content Security Policy" in e], f"CSP 擋了東西:{errors}"
    ctx.close()


def test_t53_presence_dot_is_orange_and_visible(live, browser, db_session, clock):
    """T53(Q-20261209-1624-2):對方 5 分鐘內有活動 → 對話標題與左欄名字旁一顆**橘**點,看得到、沒被截掉。

    Chromium 1280px;設了 `T53_SHOT_DIR` 就存截圖給人看。
    """
    import os
    from datetime import datetime, timezone

    from app.models import AppUser, DirectoryPerson
    from app.repo import grant_role
    from tests.test_direct import _seed_thread

    origin, authz = live
    _people(db_session)
    grant_role(db_session, ME, "sender", granted_by="test")
    p = db_session.get(DirectoryPerson, PEER)
    p.name_zh, p.name = "林小明", "Ming Lin"
    u = db_session.get(AppUser, PEER) or AppUser(sub=PEER)
    u.last_seen_at = datetime.fromtimestamp(clock() - 60, tz=timezone.utc)
    db_session.add(u)
    db_session.commit()
    tid = _seed_thread(db_session, ME, PEER)
    authz.logged_in = True
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(f"{origin}/inbox/oidc/login")
    page.goto(f"{origin}/inbox/t/{tid}")
    if page.locator("dialog.whats-new[open]").count():
        with page.expect_navigation():
            page.click("dialog.whats-new form.whats-new-actions button[type=submit]")
        page.goto(f"{origin}/inbox/t/{tid}")
    for sel in ("section.chat-main h1 .presence-dot", "aside.chat-side a.thread-row .presence-dot"):
        dot = page.locator(sel)
        assert dot.count() == 1, sel
        assert dot.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(245, 158, 11)", "橘色,不是綠色"
        box = dot.bounding_box()
        assert box and box["width"] >= 8, f"{sel} 看不到"
    shots = os.environ.get("T53_SHOT_DIR")
    if shots:
        page.screenshot(path=os.path.join(shots, "t53_presence.png"))
    ctx.close()
