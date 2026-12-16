# -*- coding: utf-8 -*-
"""T62:對話文字欄直接貼圖(Q-20261215-1854 選 A)。

計畫:`docs/dev-logs/2026-12-15_T62_文字欄貼圖.md`(驗收 1–4)。
做法:Chromium 裡以 `ClipboardEvent('paste', {clipboardData})` 模擬 Ctrl+V(headless 拿不到系統剪貼簿;
      事件物件與真的貼上相同,`chat.js` 看到的是同一個 `clipboardData.files`)。
🔴 後端不改:貼上的圖走同一個 `image` 欄位,照舊由伺服器重新編碼(T56 的測試涵蓋)。
"""
from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from tests.test_direct import PEER, SELF_SUB, _grant, _people, _seed_thread

# 在頁面裡造一張 PNG 並貼進 selector 那個欄位;回傳事件是否被攔(defaultPrevented)
_PASTE_IMAGE = """([sel, b64]) => {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const dt = new DataTransfer();
  dt.items.add(new File([bytes], 'image.png', {type: 'image/png'}));
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  document.querySelector(sel).dispatchEvent(ev);
  return ev.defaultPrevented;
}"""
_PASTE_TEXT = """(sel) => {
  const dt = new DataTransfer();
  dt.setData('text/plain', '只是文字');
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  document.querySelector(sel).dispatchEvent(ev);
  return ev.defaultPrevented;
}"""


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (30, 160, 90)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _images(db_session) -> int:
    from sqlalchemy import func, select

    from app.models import MessageImage

    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(MessageImage))


def _open(live, browser, db_session, width):
    import app as app_pkg
    from app.whats_new import SEEN_COOKIE
    from tests.test_chat_layout_t36 import _browser_login

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="貼圖測試")
    ctx = browser.new_context(viewport={"width": width, "height": 800})
    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    return origin, tid, ctx, page


@pytest.mark.parametrize("where,width", [("dock/t", 360), ("t", 1280)])
def test_paste_image_into_text_box_then_enter_sends_it(live, browser, db_session, where, width):
    origin, tid, ctx, page = _open(live, browser, db_session, width)
    page.goto(f"{origin}/inbox/{where}/{tid}")
    assert page.evaluate(_PASTE_IMAGE, ["#reply-body", _png_b64()]) is True, "貼圖要攔下(不把檔名貼成文字)"
    assert page.evaluate("document.querySelector('.reply-form input[type=file]').files.length") == 1
    assert "已貼上圖片" in page.inner_text(".reply-image")
    assert page.input_value("#reply-body") == ""
    page.focus("#reply-body")
    with page.expect_navigation():                       # 送出 → 303 → 同一串(等這次轉頁完成再查資料庫)
        page.keyboard.press("Enter")
    assert _images(db_session) == 1
    ctx.close()


def test_pasting_text_is_left_alone(live, browser, db_session):
    origin, tid, ctx, page = _open(live, browser, db_session, 360)
    page.goto(f"{origin}/inbox/dock/t/{tid}")
    assert page.evaluate(_PASTE_TEXT, "#reply-body") is False, "純文字照常貼(不攔)"
    assert page.evaluate("document.querySelector('.reply-form input[type=file]').files.length") == 0
    ctx.close()


def test_paste_image_where_there_is_no_image_field_does_nothing(live, browser, db_session):
    from tests.test_direct import THIRD

    origin, _tid, ctx, page = _open(live, browser, db_session, 360)
    page.goto(f"{origin}/inbox/dock/t/to/{THIRD}")          # 第一則表單:沒有圖片欄位
    assert page.evaluate(_PASTE_IMAGE, ["#reply-body", _png_b64()]) is False
    ctx.close()


try:
    from tests.test_dock_browser import browser, live  # noqa: E402,F401
except pytest.skip.Exception:  # 沒有 playwright 套件
    @pytest.fixture()
    def live():
        pytest.skip("playwright 未安裝")

    @pytest.fixture()
    def browser():
        pytest.skip("playwright 未安裝")


# ═══════════════════════════════════════════════════════════════════
# T64(Q-20261216-1315 交辦):回覆框提示可以貼圖;沒有圖片欄位的第一則表單不提
# ═══════════════════════════════════════════════════════════════════
PASTE_HINT = "可直接貼上圖片(Ctrl+V)"


def test_t64_reply_box_hints_paste_only_where_image_field_exists(app_client, db_session):
    from tests.test_images_t57 import _ready

    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="hi")
    for path in (f"/inbox/t/{tid}", f"/inbox/dock/t/{tid}"):
        r = http.get(path)
        assert r.status_code == 200, path
        assert f'placeholder="純文字,最多 2000 字;{PASTE_HINT}"' in r.text, path
    for path in ("/inbox/t/new", "/inbox/dock/new"):
        r = http.get(path)
        assert r.status_code == 200, path
        assert PASTE_HINT not in r.text, path            # 第一則沒有圖片欄位,貼圖不做事(T62 驗收 3)
