# -*- coding: utf-8 -*-
"""T36:對話頁兩欄版面(左:搜尋 + 對話列表;右:對話)。

計畫段:`docs/dev-logs/2026-12-04_T36_對話頁兩欄版面.md`(驗收 1–6)。
Benny 2026-12-04:「增加好友對話列表與搜尋列」+ LINE 桌面版截圖「像這樣」。

🔴 搜尋只比對**對方的帳號 / 姓名**,不比對訊息內文(憲法 A.1:MVP 不做全文檢索)。
🔴 查詢字串以 POST 送出:不進 URL、不進 log(與 T16b 找人同一條理由)。
🔴 浮動窗(`/dock/…`)不動:它是嵌在別的 App 上的小框,沒有兩欄的寬度。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_direct import (
    PEER,
    SELF_SUB,
    THIRD,
    _grant,
    _people,
    _ready,
    _seed_thread,
    _token,
)
from tests.conftest import _login


def _name(db_session, sub: str, *, name_zh: str | None = None, name: str | None = None) -> None:
    """替名冊上的人補中文名 / 英文名(`_people` 只給帳號)。"""
    from app.models import DirectoryPerson

    p = db_session.get(DirectoryPerson, sub)
    p.name_zh, p.name = name_zh, name
    db_session.commit()


def _two_threads(db_session):
    """我與 PEER(林小明)一串、與 THIRD 一串;回傳 (與 PEER 的 id, 與 THIRD 的 id)。"""
    _name(db_session, PEER, name_zh="林小明", name="Ming Lin")
    a = _seed_thread(db_session, PEER, SELF_SUB, body="午餐吃什麼")
    b = _seed_thread(db_session, THIRD, SELF_SUB, body="報告寄了嗎 KEYWORD-IN-BODY")
    return str(a), str(b)


def _sidebar(html: str) -> str:
    """左欄那一段(`<aside class="chat-side"…</aside>`);沒有就回空字串。"""
    m = re.search(r'<aside class="chat-side".*?</aside>', html, re.S)
    return m.group(0) if m else ""


def _main(html: str) -> str:
    m = re.search(r'<section class="chat-main".*?</section>', html, re.S)
    return m.group(0) if m else ""


def _search(http, token, q):
    return http.post("/inbox/t/", data={"csrf_token": token, "q": q}, follow_redirects=False)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:同一頁兩欄,目前那段反白
# ═══════════════════════════════════════════════════════════════════
def test_thread_page_has_sidebar_listing_every_thread_and_marks_current(app_client, db_session):
    http, _token_ = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    html = http.get(f"/inbox/t/{a}").text
    side, main = _sidebar(html), _main(html)
    assert side, "對話頁要有左欄"
    assert f'href="/inbox/t/{a}"' in side and f'href="/inbox/t/{b}"' in side, "左欄列出所有對話"
    cur = re.findall(r'<a class="thread-row[^"]*"[^>]*>', side)
    current = [x for x in cur if 'aria-current="page"' in x]
    assert len(current) == 1 and f'/inbox/t/{a}' in current[0] and "is-current" in current[0]
    # T37:右欄的訊息在 iframe(`/inbox/dock/t/{id}/feed`)裡 —— 驗「右欄嵌的是這段對話」,內容改在 feed 上驗
    assert f'<iframe class="chat-feed" src="/inbox/dock/t/{a}/feed?' in main, "右欄是這段對話"
    assert "午餐吃什麼" in http.get(f"/inbox/dock/t/{a}/feed").text
    assert 'class="chat"' in html and 'data-chat-view="thread"' in html


def test_list_page_has_sidebar_and_an_empty_main_prompt(app_client, db_session):
    http, _ = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    html = http.get("/inbox/t/").text
    side, main = _sidebar(html), _main(html)
    assert f'href="/inbox/t/{a}"' in side and f'href="/inbox/t/{b}"' in side
    assert 'aria-current="page"' not in side, "列表頁沒有「目前這段」"
    assert "選一段對話" in main
    assert 'data-chat-view="list"' in html


def test_sidebar_keeps_unread_counts_and_hides_hidden_threads(app_client, db_session):
    from app import direct

    http, token = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    direct.hide_thread(db_session, thread_id=b, sub=SELF_SUB)
    db_session.commit()
    side = _sidebar(http.get(f"/inbox/t/{a}").text)
    assert f'/inbox/t/{b}"' not in side, "隱藏的不列"
    # 打開 a 會把 a 標已讀;另開一串未讀的看徽章
    c = _seed_thread(db_session, "u-x" and PEER, SELF_SUB, body="同一串的第二則")  # 同兩人沿用同一串 a
    assert str(c) == a
    side = _sidebar(http.get("/inbox/t/").text)
    assert 'data-unread="1"' in side and "thread-unread" in side


def test_sidebar_search_offers_finding_people_only_to_senders(app_client, db_session):
    """T50(Q-20261209-1514-2):「寫信」鈕拿掉,找人併進搜尋 —— 只有 sender 的搜尋框寫「找人」。"""
    http, _ = _ready(app_client, db_session, sender=False)
    _grant(db_session, "reader")
    a, _b = _two_threads(db_session)
    side = _sidebar(http.get(f"/inbox/t/{a}").text)
    assert "/inbox/t/new" not in side and "找人" not in side, "reader 不能寄,不提找人"
    _grant(db_session, "sender")
    side = _sidebar(http.get(f"/inbox/t/{a}").text)
    assert "/inbox/t/new" not in side, "T50:左欄不再有寫信鈕"
    assert "搜尋對話或找人" in side


def test_avatar_is_first_char_of_chinese_name_else_account(app_client, db_session):
    http, _ = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    side = _sidebar(http.get("/inbox/t/").text)
    avatars = dict(re.findall(r'href="/inbox/t/([0-9a-f-]+)"[^>]*>\s*<span class="thread-avatar"[^>]*>([^<]*)</span>', side))
    assert avatars[a] == "林", "有中文名 → 中文名第一個字"
    assert avatars[b] == "U", "沒有姓名 → 帳號第一個字(大寫)"


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:搜尋只比對對方帳號 / 姓名
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("q", ["林小", "ming", "U-PEER"])
def test_search_matches_account_or_names_case_insensitively(app_client, db_session, q):
    http, token = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    r = _search(http, token, q)
    assert r.status_code == 200, r.text[:300]
    side = _sidebar(r.text)
    assert f'/inbox/t/{a}"' in side and f'/inbox/t/{b}"' not in side


def test_search_does_not_look_into_message_bodies(app_client, db_session):
    """🔴 憲法 A.1:MVP 不做全文檢索 —— 內文裡有、名字裡沒有的不列。"""
    http, token = _ready(app_client, db_session)
    _a, b = _two_threads(db_session)
    side = _sidebar(_search(http, token, "KEYWORD-IN-BODY").text)
    assert f'/inbox/t/{b}"' not in side
    assert "找不到符合的對話" in side


def test_search_without_match_says_so_and_offers_clear_link(app_client, db_session):
    http, token = _ready(app_client, db_session)
    _two_threads(db_session)
    side = _sidebar(_search(http, token, "沒有這個人").text)
    assert "找不到符合的對話" in side
    assert re.search(r'<a [^>]*href="/inbox/t/"[^>]*>清除', side), "清除搜尋 = 回完整列表"


def test_empty_search_lists_everything(app_client, db_session):
    http, token = _ready(app_client, db_session)
    a, b = _two_threads(db_session)
    side = _sidebar(_search(http, token, "   ").text)
    assert f'/inbox/t/{a}"' in side and f'/inbox/t/{b}"' in side
    assert "找不到符合的對話" not in side


def test_search_box_keeps_query_escaped(app_client, db_session):
    http, token = _ready(app_client, db_session)
    _two_threads(db_session)
    html = _search(http, token, '"><b>x').text
    assert '"><b>x' not in html, "🔴 查詢字串回填到輸入框要跳脫"
    assert 'value="&#34;&gt;&lt;b&gt;x"' in html or 'value="&quot;&gt;&lt;b&gt;x"' in html


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:查詢不進 URL 與 log;CSRF、長度、字元、能力
# ═══════════════════════════════════════════════════════════════════
def test_search_form_posts_and_query_never_reaches_url_or_logs(app_client, db_session, capsys):
    http, token = _ready(app_client, db_session)
    a, _b = _two_threads(db_session)
    side = _sidebar(http.get(f"/inbox/t/{a}").text)
    form = re.search(r'<form class="chat-search"[^>]*>', side)
    assert form and 'method="post"' in form.group(0) and 'action="/inbox/t/"' in form.group(0)
    assert 'name="csrf_token"' in side and 'name="q"' in side
    capsys.readouterr()
    r = _search(http, token, "林小明QQ")
    assert "林小明QQ" not in str(r.url)
    out = capsys.readouterr().out
    assert "林小明QQ" not in out, "🔴 查詢字串進了 log"


def test_search_requires_csrf(app_client, db_session):
    http, _token_ = _ready(app_client, db_session)
    r = http.post("/inbox/t/", data={"q": "林"}, follow_redirects=False)
    assert r.status_code == 403


@pytest.mark.parametrize("q", ["x" * 65, "a\x00b", "a\u200bb"])
def test_search_rejects_bad_query(app_client, db_session, q):
    http, token = _ready(app_client, db_session)
    assert _search(http, token, q).status_code == 400


def test_reader_can_search_own_threads(app_client, db_session):
    http, _ = _ready(app_client, db_session, sender=False)
    _grant(db_session, "reader")
    a, _b = _two_threads(db_session)
    r = _search(http, _token(http), "林")
    assert r.status_code == 200 and f'/inbox/t/{a}"' in _sidebar(r.text)


def test_search_without_read_own_is_403(app_client, db_session):
    """沒有任何角色(待開通)→ 403;不得因為是「搜尋」就放行。"""
    from sqlalchemy import update

    from app.models import UserRole

    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    db_session.execute(update(UserRole).where(UserRole.sub == SELF_SUB).values(enabled=False))
    db_session.commit()
    r = _search(http, _token(http), "林")
    assert r.status_code == 403


def test_search_only_sees_my_own_threads(app_client, db_session):
    """別人之間的對話,名字再符合也不列(只看自己是參與者的)。"""
    http, token = _ready(app_client, db_session)
    _name(db_session, PEER, name_zh="林小明")
    other = _seed_thread(db_session, PEER, THIRD, body="他們兩個的事")
    side = _sidebar(_search(http, token, "林").text)
    assert f'/inbox/t/{other}"' not in side


# ═══════════════════════════════════════════════════════════════════
# 驗收 5(伺服器端那一半):完整頁的對話區是可捲動的 iframe,只有完整頁
#   T37(2026-12-05)起由 `.chat-scroll` 改為 iframe(`tests/test_feed_t37.py` 驗細節)
# ═══════════════════════════════════════════════════════════════════
def test_conversation_area_is_feed_iframe_on_full_page_only(app_client, db_session):
    http, _ = _ready(app_client, db_session)
    a, _b = _two_threads(db_session)
    full = http.get(f"/inbox/t/{a}").text
    assert re.search(rf'<iframe class="chat-feed" src="/inbox/dock/t/{a}/feed\?', full)
    dock = http.get(f"/inbox/dock/t/{a}").text
    assert "chat-feed" not in dock and "<iframe" not in dock


def test_css_has_two_pane_and_feed_rules(app_client):
    """T37 起對話區是 iframe(開在最底靠 feed 的 `#latest`),不再用 `column-reverse` 捲動容器。"""
    http, _ = app_client
    css = http.get("/inbox/assets/app.css").text
    assert ".chat-side" in css and ".chat-main" in css
    assert re.search(r"\.chat-feed\s*\{", css), "iframe 填滿右欄"


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:浮動窗輸出不變
# ═══════════════════════════════════════════════════════════════════
def test_dock_list_and_thread_have_no_sidebar_search_or_avatar(app_client, db_session):
    """窗沒有兩欄、對話列沒有頭像字與反白。

    ⚠ T61(Q-20261215-1833 交辦、Q-20261215-1834 選 A)起**窗的列表**有自己的搜尋欄(`dock-search`)與人名頭像:
      原本「`/dock/` 不得出現 `name="q"`、`thread-avatar`」是 T36「窗不改版」的決定,Benny 要改,改成驗新的邊界 ——
      窗仍然沒有左欄(`chat-side` / `chat-search`)、對話列沒有頭像字與 `aria-current`;**窗的對話頁**照舊沒有搜尋。
    """
    http, _ = _ready(app_client, db_session)
    a, _b = _two_threads(db_session)
    for path in ("/inbox/dock/", f"/inbox/dock/t/{a}"):
        html = http.get(path).text
        for marker in ("chat-side", "chat-search", "aria-current"):
            assert marker not in html, f"{path} 出現了 {marker}:窗沒有兩欄"
        rows = re.findall(r'<a class="thread-row(?! person-row)[^"]*".*?</a>', html, re.S)
        assert all("thread-avatar" not in r for r in rows), "窗的對話列沒有頭像字"
    thread = http.get(f"/inbox/dock/t/{a}").text
    assert 'name="q"' not in thread and "dock-search" not in thread, "窗的對話頁沒有搜尋"


def test_dock_search_endpoint_exists_since_t61(app_client, db_session):
    """⚠ T36 原為 `test_dock_has_no_search_endpoint`(`POST /dock/` → 405);T61 起窗也能搜尋,改驗它存在且要 CSRF。"""
    http, token = _ready(app_client, db_session)
    assert http.post("/inbox/dock/", data={"csrf_token": token, "q": "林"}, follow_redirects=False).status_code == 200
    assert http.post("/inbox/dock/", data={"csrf_token": "x", "q": "林"}, follow_redirects=False).status_code == 403


# ═══════════════════════════════════════════════════════════════════
# 列表時間:今天 HH:MM、今年 MM-DD、更早 YYYY-MM-DD(台北時間)
# ═══════════════════════════════════════════════════════════════════
def test_chat_time_is_compact_in_taipei():
    from app.templating import chat_time

    now = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)            # 台北 14:00
    assert chat_time(datetime(2026, 12, 4, 5, 5, tzinfo=timezone.utc), now=now) == "13:05"
    assert chat_time(datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc), now=now) == "00:30", \
        "UTC 12-03 16:30 = 台北 12-04 00:30,是「今天」"
    assert chat_time(datetime(2026, 12, 3, 15, 59, tzinfo=timezone.utc), now=now) == "12-03"
    assert chat_time(datetime(2025, 12, 31, 1, 0, tzinfo=timezone.utc), now=now) == "2025-12-31"
    assert chat_time(None, now=now) == "—"
    assert chat_time(datetime(2026, 12, 4, 5, 5), now=now) == "13:05", "naive 視為 UTC(同 taipei)"


def test_sidebar_uses_compact_time(app_client, db_session):
    http, _ = _ready(app_client, db_session)
    _two_threads(db_session)
    side = _sidebar(http.get("/inbox/t/").text)
    times = re.findall(r'<span class="thread-time">([^<]*)</span>', side)
    assert times and all(re.fullmatch(r"\d\d:\d\d|\d\d-\d\d|\d{4}-\d\d-\d\d", t) for t in times), times


# ═══════════════════════════════════════════════════════════════════
# 驗收 4、5:Chromium 實測(沒有 Chromium 的環境 skip,同 test_dock_browser)
# ═══════════════════════════════════════════════════════════════════
def _browser_login(page, origin, authz):
    authz.logged_in = True
    page.goto(f"{origin}/inbox/oidc/login")
    page.wait_for_load_state("load")


def _visible(page, selector: str) -> bool:
    el = page.query_selector(selector)
    return bool(el) and el.is_visible()


def test_browser_two_panes_on_wide_and_single_pane_on_narrow(live, browser, db_session):
    from tests.test_dock_browser import _page  # noqa: F401  (確保 fixture 模組載入)

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="寬窄測試")

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/t/{tid}")
    assert _visible(page, "aside.chat-side") and _visible(page, "section.chat-main"), "寬螢幕兩欄都在"
    side = page.query_selector("aside.chat-side").bounding_box()
    main = page.query_selector("section.chat-main").bounding_box()
    assert side["x"] + side["width"] <= main["x"] + 1, "左欄在右欄左邊(同一列)"
    # 2026-12-04 截圖實測:22rem 的左欄裡「搜尋」按鈕被擠成兩行(搜/尋),輸入框跟著被撐高。
    # 按鈕與輸入框同高 = 按鈕沒折行
    q = page.query_selector("#chat-q").bounding_box()
    btn = page.query_selector("form.chat-search button").bounding_box()
    assert btn["height"] <= q["height"] + 1 and q["height"] < 40, \
        f"搜尋按鈕不折行、輸入框不被撐高(按鈕 {btn['height']}px、輸入框 {q['height']}px)"
    ctx.close()

    ctx = browser.new_context(viewport={"width": 390, "height": 800})
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/t/{tid}")
    assert not _visible(page, "aside.chat-side") and _visible(page, "section.chat-main"), \
        "窄螢幕的對話頁只見對話"
    page.goto(f"{origin}/inbox/t/")
    assert _visible(page, "aside.chat-side") and not _visible(page, "section.chat-main"), \
        "窄螢幕的列表頁只見列表"
    ctx.close()


def test_browser_conversation_opens_scrolled_to_latest(live, browser, db_session):
    from app import direct

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="第 0 則")
    for i in range(1, 40):
        who, to = (PEER, SELF_SUB) if i % 2 else (SELF_SUB, PEER)
        direct.send_in_thread(db_session, thread_id=tid, sender_sub=who, body=f"第 {i} 則\n第二行")
    db_session.commit()

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/t/{tid}")
    page.wait_for_timeout(300)
    # T37:對話在 iframe 裡(feed 靠 #latest 開在最底);量 iframe 文件自己的座標
    frame = next(f for f in page.frames if "/feed" in f.url)
    vh = frame.evaluate("innerHeight")
    last = frame.evaluate("document.querySelector('ol.conversation > li:last-child').getBoundingClientRect().toJSON()")
    first = frame.evaluate("document.querySelector('ol.conversation > li:first-child').getBoundingClientRect().toJSON()")
    assert 0 <= last["top"] and last["bottom"] <= vh + 1, "最新一則在可見範圍內"
    assert first["top"] < 0, "最舊的在上面、要往上捲才看得到"
    assert _visible(page, "form.reply-form textarea"), "輸入框在畫面上,不用捲到頁尾"
    ctx.close()


# 讓 `live` / `browser` fixture 可在本檔使用(定義在 test_dock_browser;pytest 不跨檔共用 fixture)
try:
    from tests.test_dock_browser import browser, live  # noqa: E402,F401
except pytest.skip.Exception:  # 沒有 playwright 套件:兩支 Chromium 測試一併 skip
    @pytest.fixture()
    def live():
        pytest.skip("playwright 未安裝")

    @pytest.fixture()
    def browser():
        pytest.skip("playwright 未安裝")
