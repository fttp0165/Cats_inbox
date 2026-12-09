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


def _page(browser, origin, *, host=HOST_PAGE, scale=1):
    ctx = browser.new_context(device_scale_factor=scale)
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
    badge.wait_for_selector(".badge-num")
    assert badge.inner_text(".badge-num").strip() == "2", "系統 1 + 私訊 1"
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


def test_toggle_is_round_icon_with_badge_on_top_right_corner(live, browser, db_session):
    """T39 驗收 1–3(Q-20261209-1315):開關是紫色圓形圖示,未讀數徽章在圓的右上角。

    🔴 嵌入片段一字不改(用的是同一份 HOST_PAGE)—— 外觀全由 dock.css 決定,
       各 App 不必跟著改;片段裡的「訊息」兩字只是視覺上隱藏,讀屏軟體讀 `aria-label`。
    ⚠ 只驗桌面寬度(憲法 A.1 v1.15 不做手機版)。
    """
    from app.repo import create_message

    origin, authz = live
    _people(db_session)
    create_message(db_session, recipient_sub=ME, subject="系統主旨", body="系統內文", source_app="test")
    db_session.commit()

    import os
    shot = os.environ.get("T39_SHOT_DIR")      # 截圖給人對照原圖(只在本機設定時存,2 倍解析度)
    ctx, page, _seen = _page(browser, origin, scale=2 if shot else 1)
    page.set_viewport_size({"width": 1280, "height": 800})
    authz.logged_in = True
    page.goto(f"{origin}/host.html")
    badge = _wait_frame(page, BADGE, "/inbox/dock/badge")
    badge.wait_for_selector(".badge-num")

    summary = page.locator("details.inbox-dock > summary")
    s = summary.bounding_box()
    assert abs(s["width"] - 52) < 1 and abs(s["height"] - 52) < 1, f"開關是 52×52:{s}"
    style = summary.evaluate("""el => { const c = getComputedStyle(el);
        return {bg: c.backgroundColor, radius: c.borderTopLeftRadius, fs: c.fontSize}; }""")
    assert style["bg"] == "rgb(118, 53, 234)", style
    assert style["radius"] == "50%", style
    assert style["fs"] == "0px", "「訊息」兩字視覺上隱藏"
    assert summary.get_attribute("aria-label") == "站內信"

    # 徽章:紅色數字膠囊的右緣貼著圓的外接方框右緣、上緣高出圓的頂端(照圖上的紅點位置)
    num = badge.locator(".badge-num").bounding_box()      # ⚠ Playwright 對 iframe 內元素回傳的已是主頁座標
    num_right, num_top = num["x"] + num["width"], num["y"]
    assert abs(num_right - (s["x"] + s["width"])) <= 6, f"徽章右緣貼齊圓的右緣:{num_right} vs {s}"
    assert num_top < s["y"] + 4, f"徽章上緣在圓的頂端附近或更高:{num_top} vs {s}"
    assert num_top + num["height"] < s["y"] + s["height"] / 2, "徽章在上半部"
    bg = badge.evaluate("() => [getComputedStyle(document.documentElement).backgroundColor,"
                        " getComputedStyle(document.body).backgroundColor]")
    assert bg == ["rgba(0, 0, 0, 0)"] * 2, f"🔴 徽章 iframe 要透明,否則是一塊方塊疊在圓上:{bg}"

    # 點了照樣展開 / 收合
    summary.click()
    _wait_frame(page, PANEL, "/inbox/dock/")
    assert page.locator(PANEL).is_visible()
    if shot:
        page.screenshot(path=f"{shot}/t39_open.png")
    summary.click()
    assert not page.locator(PANEL).is_visible()
    if shot:
        page.screenshot(path=f"{shot}/t39_closed.png", clip={"x": s["x"] - 40, "y": s["y"] - 40,
                                                            "width": s["width"] + 60, "height": s["height"] + 60})
    ctx.close()
