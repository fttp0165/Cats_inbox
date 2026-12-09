# -*- coding: utf-8 -*-
"""T41:浮動訊息鈕改成圓形圖示(Q-20261209-1151)。

計畫:`docs/dev-logs/2026-12-09_T41_浮動訊息鈕改圖示.md`。
無未讀 = 深藍底白泡泡、無提示點;有未讀 = 紫羅蘭底白泡泡、右上角白框紅點(參考圖只有紅點,不顯示數字)。

🔴 圖示畫在徽章 iframe 裡:主頁面的 `<summary>` 拿不到未讀狀態(嵌入片段零 JS、一字不改),
   只有 `/inbox/dock/badge` 知道未讀數。顏色由伺服器決定,換頁時更新(不輪詢,憲法 A.1)。
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_conversations import _system_message
from app.silent_login import QUIET_COOKIE
from tests.test_direct import PEER, SELF_SUB as ME, _ready, _seed_thread
from tests.test_dock import _selectors

ROOT = Path(__file__).resolve().parent.parent
NAVY = "#1e3a8a"
VIOLET = "#7636ea"


def _icon(html: str) -> re.Match | None:
    """徽章頁裡的圖示 <svg>(沒有就是留白)。"""
    return re.search(r'<svg[^>]*class="dock-icon[^"]*"[^>]*>.*?</svg>', html, re.S)


def test_no_unread_is_navy_bubble_without_dot(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    html = http.get("/inbox/dock/badge").text
    icon = _icon(html)
    assert icon, "能讀的人:0 則未讀也要有圖示(深藍)"
    svg = icon.group(0)
    assert 'data-state="read"' in svg and 'data-count="0"' in svg
    assert NAVY in svg and VIOLET not in svg
    assert "dock-icon-dot" not in svg, "無未讀:沒有提示點"
    assert "dock-icon-bubble" in svg


def test_unread_is_violet_with_white_ringed_red_dot_and_no_number(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _system_message(db_session)
    _seed_thread(db_session, PEER, ME)
    html = http.get("/inbox/dock/badge").text
    icon = _icon(html)
    assert icon
    svg = icon.group(0)
    assert 'data-state="unread"' in svg and 'data-count="2"' in svg
    assert VIOLET in svg and NAVY not in svg
    dot = re.search(r'<circle[^>]*class="dock-icon-dot"[^>]*>', svg)
    assert dot and 'stroke="#ffffff"' in dot.group(0), "右上角白框紅點"
    # 參考圖只有紅點:畫面上不出現數字(數字只在 data-count,給測試與除錯)
    visible = re.sub(r"<[^>]+>", "", html)
    assert not re.search(r"\d", visible), f"徽章頁不顯示數字:{visible!r}"


def test_pending_user_badge_is_blank(app_client, db_session):
    from app.repo import set_role_enabled

    http, _tok = _ready(app_client, db_session, sender=False)
    set_role_enabled(db_session, ME, "reader", enabled=False)
    db_session.commit()
    r = http.get("/inbox/dock/badge")
    assert r.status_code == 200
    assert _icon(r.text) is None, "待開通:留白(主頁面那顆鈕露出「訊息」兩個字)"


def test_logged_out_badge_is_blank(app_client):
    http, _transport = app_client
    # 沒有 session 且在安靜期內(靜默登入剛失敗過)→ 401 留白
    http.cookies.set(QUIET_COOKIE, "1")
    r = http.get("/inbox/dock/badge", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 401
    assert _icon(r.text) is None


def test_dock_css_turns_the_pill_into_a_56px_circle():
    css = (ROOT / "app/static/assets/dock.css").read_text(encoding="utf-8")
    assert all(s.startswith(".inbox-dock") for s in _selectors(css)), "選擇器照舊以 .inbox-dock 開頭"
    code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    assert "url(" not in code and "@import" not in code

    def block(sel: str) -> str:
        m = re.search(re.escape(sel) + r"\s*\{([^}]*)\}", code)
        assert m, f"找不到 {sel}"
        return m.group(1)

    summary = block(".inbox-dock > summary")
    for want in ("width: 56px", "height: 56px", "border-radius: 50%", f"background: {NAVY}",
                 "color: #ffffff", "justify-content: center"):
        assert want in summary, f"summary 缺 {want}"
    badge = block(".inbox-dock-badge")
    for want in ("width: 56px", "height: 56px", "position: absolute"):
        assert want in badge, f"徽章 iframe 缺 {want}"
    assert "border-radius" not in badge, "徽章 iframe 不得切圓角:紅點在方框右上角、超出圓"
    # 後備字「訊息」:徽章留白時露在深藍圓上(白字置中),不能整個看不見
    assert "font-size: 0" not in summary


def test_badge_template_has_no_script_or_style_attribute():
    tpl = (ROOT / "app/templates/dock/badge.html").read_text(encoding="utf-8")
    assert "<script" not in tpl and "style=" not in tpl, "嚴格 CSP:零 script、零 style= 屬性"


def test_badge_page_root_is_transparent_too():
    """`app.css` 的 `html { background: var(--bg) }` 會把徽章 iframe 塗成灰色方塊(T41 Chromium 截圖發現):
    待開通留白時蓋掉底下的鈕,有圖示時圓外露出灰角。根元素必須跟 body 一起透明。"""
    css = (ROOT / "app/static/assets/app.css").read_text(encoding="utf-8")
    assert re.search(r":root:has\(> body\.dock-badge-body\)\s*\{\s*background:\s*transparent", css)
