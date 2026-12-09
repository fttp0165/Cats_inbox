# -*- coding: utf-8 -*-
"""T54:對話按 Enter 送出 —— 站內信第一支 JavaScript(Q-20261209-1635-2 選 A)。

計畫段:`docs/dev-logs/2026-12-09_T54_Enter送出.md`(驗收 1–3)。
🔴 CSP 用 `script-src 'nonce-…'`,**不用 'self'**:統一入口單一 hostname,同源上還有別的 App。
🔴 只有對話輸入框所在的頁面載入腳本;其他頁照舊零 `<script>`。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re

import pytest

from tests.test_direct import PEER, SELF_SUB, _ready, _seed_thread

SCRIPT = re.compile(r'<script src="/inbox/assets/chat\.js" nonce="([^"]+)" defer></script>')


def _script_src(csp: str) -> str:
    m = re.search(r"script-src ([^;]+)", csp)
    return m.group(1).strip() if m else ""


def _check_page(r):
    assert r.status_code == 200, r.status_code
    html = r.text
    assert re.search(r"<textarea[^>]*data-enter-send", html), "對話輸入框要帶 data-enter-send"
    scripts = SCRIPT.findall(html)
    assert len(scripts) == 1, f"chat.js 要載入恰好一次:{scripts}"
    src = _script_src(r.headers["content-security-policy"])
    assert src == f"'nonce-{scripts[0]}'", f"🔴 script-src 只能是這次的 nonce:{src!r}"
    assert "Shift+Enter" in html, "輸入框旁要說明怎麼換行"


def test_full_thread_page(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER)
    _check_page(http.get(f"/inbox/t/{tid}"))


def test_empty_conversation_page(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _check_page(http.get(f"/inbox/t/to/{PEER}"))


def test_dock_thread_page(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER)
    _check_page(http.get(f"/inbox/dock/t/{tid}"))


def test_dock_find_people_page(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    r = http.post("/inbox/dock/new", data={"csrf_token": tok, "q": "u-peer"})
    if r.status_code in (303, 302):
        r = http.get(r.headers["location"])
    _check_page(r)


def test_script_file_is_served_and_minimal(app_client):
    http, _transport = app_client
    r = http.get("/inbox/assets/chat.js")
    assert r.status_code == 200
    js = r.text
    assert "data-enter-send" in js and "isComposing" in js and "shiftKey" in js
    for bad in ("eval(", "innerHTML", "fetch(", "XMLHttpRequest", "http://", "https://"):
        assert bad not in js, f"🔴 chat.js 不該有 {bad}"


@pytest.mark.parametrize("path", ["/inbox/", "/inbox/announcements/new"])
def test_other_pages_stay_script_free(app_client, db_session, path):
    from tests.test_direct import _grant

    http, _tok = _ready(app_client, db_session)
    _grant(db_session, "announcer")
    r = http.get(path)
    assert r.status_code == 200
    assert "<script" not in r.text
    assert "data-enter-send" not in r.text, "公告不套 Enter 送出(常要換行)"
