# -*- coding: utf-8 -*-
"""T65:「圖片」鈕移到文字框上方(Q-20261216-1332 交辦)。

計畫:`docs/dev-logs/2026-12-16_T65_圖片鈕移到檢查新訊息旁.md`(驗收 1–4)。
窗:`[檢查新訊息] [圖片]` 同一列在文字框上方;完整頁(沒有「檢查新訊息」,T37)那一列只有圖片鈕。
"""
from __future__ import annotations

import re

import pytest

from tests.test_direct import PEER, SELF_SUB, _grant, _people, _ready, _seed_thread


def _form(html: str) -> str:
    m = re.search(r'<form class="reply-form".*?</form>', html, re.S)
    assert m, "要有回覆表單"
    return m.group(0)


def _tools_before_textarea(form: str) -> str:
    """回覆表單裡、文字框之前的那一段。"""
    head = form.split("<textarea", 1)[0]
    # 之後只能隔著那個視覺隱藏的「回覆內容」label(給讀屏用),不能隔著別的東西
    m = re.search(r'<div class="reply-tools">.*?</div>\s*(<label class="form-label visually-hidden"[^>]*>[^<]*</label>\s*)?$',
                  head, re.S)
    assert m, "文字框正上方要有 .reply-tools 那一列"
    return m.group(0)


# 驗收 1–2(窗)
def test_dock_image_button_sits_with_check_new_above_textarea(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="hi")
    form = _form(http.get(f"/inbox/dock/t/{tid}").text)
    tools = _tools_before_textarea(form)
    assert 'class="reply-image"' in tools and 'type="file"' in tools
    assert "檢查新訊息" in tools
    assert tools.index("檢查新訊息") < tools.index('class="reply-image"'), "圖片鈕在「檢查新訊息」右邊"
    actions = form.split('class="form-actions"', 1)[1]
    assert "reply-image" not in actions, "送出列不再放圖片鈕"


# 驗收 1(完整頁)
def test_full_page_image_button_above_textarea_without_check_new(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="hi")
    form = _form(http.get(f"/inbox/t/{tid}").text)
    tools = _tools_before_textarea(form)
    assert 'class="reply-image"' in tools
    assert "檢查新訊息" not in tools                       # T37:完整頁對話區自己會更新
    assert "reply-image" not in form.split('class="form-actions"', 1)[1]


# 驗收 2:沒有回覆表單時,「檢查新訊息」照舊出現
def test_dock_check_new_still_shown_without_reply_form(app_client, db_session):
    from app.models import DirectoryPerson

    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="hi")
    db_session.get(DirectoryPerson, PEER).enabled = False      # 對方收不到 → 沒有回覆表單
    db_session.commit()
    r = http.get(f"/inbox/dock/t/{tid}")
    assert '<form class="reply-form"' not in r.text
    assert "檢查新訊息" in r.text


# 驗收 3:Chromium 窗 360px
def test_browser_dock_360_image_button_on_check_new_row(live, browser, db_session):
    import os

    import app as app_pkg
    from app.whats_new import SEEN_COOKIE
    from tests.test_chat_layout_t36 import _browser_login

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="排版測試")
    ctx = browser.new_context(viewport={"width": 360, "height": 640})
    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/dock/t/{tid}")
    img = page.query_selector(".reply-form .reply-image").bounding_box()
    chk = page.query_selector(".reply-form .reply-tools a").bounding_box()
    box = page.query_selector("#reply-body").bounding_box()
    assert img["y"] + img["height"] <= box["y"], "圖片鈕在文字框上方"
    assert abs((img["y"] + img["height"] / 2) - (chk["y"] + chk["height"] / 2)) <= 6, "與「檢查新訊息」同一列"
    assert img["x"] > chk["x"] + chk["width"], "在「檢查新訊息」右邊"
    assert img["x"] + img["width"] <= 360
    if shots := os.environ.get("T65_SHOT_DIR"):
        page.screenshot(path=f"{shots}/t65_dock_360.png")
        page.set_viewport_size({"width": 1280, "height": 800})
        page.goto(f"{origin}/inbox/t/{tid}")
        page.screenshot(path=f"{shots}/t65_full_1280.png")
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
