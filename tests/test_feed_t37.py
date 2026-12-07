# -*- coding: utf-8 -*-
"""T37:完整對話頁的對話區自動更新(A 案,零 JS);T38 起每 5 秒(原 20 秒,Q-20261207-1453)。

計畫段:`docs/dev-logs/2026-12-05_T37_對話區自動更新.md`(驗收 1–6);
規格:`docs/plans/人對人站內信計畫書.md` v1.6 §3.4 ⑦;憲法 A.1 v1.16。

🔴 refresh 的網址**不得帶 #**:Chromium 實測,帶 # 的 refresh 只是頁內跳轉、不會重新載入。
🔴 refresh 網址裡的值一律是伺服器算出來的(`since` 取整數、`seen` 取資料庫裡的 id),
   不回填使用者傳來的字串 —— 那是 `<meta refresh>` 的 url,回填等於讓人指定跳轉目的地。
🔴 15 分鐘沒有操作即停(憲法 A.1 v1.16 的條件):閒置登出最多只晚 15 分鐘。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import html as html_mod
import re
import uuid

import pytest

from tests.conftest import _login
from tests.test_direct import (
    PEER,
    SELF_SUB,
    THIRD,
    _counts,
    _grant,
    _people,
    _ready,
    _seed_thread,
)

REFRESH = re.compile(r'<meta http-equiv="refresh" content="([^"]*)">')


def _mids(text: str) -> list[str]:
    return re.findall(r'data-mid="([0-9a-f-]{36})"', text)


def _refresh(text: str):
    """回傳 (秒數, url);沒有 `<meta refresh>` 回 None。"""
    m = REFRESH.search(text)
    if not m:
        return None
    secs, _, url = html_mod.unescape(m.group(1)).partition(";url=")
    return int(secs), url


def _now(http) -> int:
    return int(http.app.state.clock())


def _feed(http, tid, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    return http.get(f"/inbox/dock/t/{tid}/feed" + (f"?{q}" if q else ""), headers={"Accept": "text/html"})


def _thread_with_two(db_session):
    """PEER 寄給我一則、我回一則;回傳 (tid, 最舊 id, 最新 id)。"""
    from app import direct

    tid = _seed_thread(db_session, PEER, SELF_SUB, body="第一則 FEED-OLD")
    direct.send_in_thread(db_session, thread_id=tid, sender_sub=SELF_SUB, body="第二則 FEED-NEW")
    db_session.commit()
    _thread, msgs = direct.open_thread(db_session, thread_id=tid, sub=PEER)  # 用對方身分取,不動我的已讀
    db_session.rollback()
    return str(tid), str(msgs[0].id), str(msgs[-1].id)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:完整對話頁的對話區是 iframe;回覆框留在外層
# ═══════════════════════════════════════════════════════════════════
def test_full_thread_page_embeds_feed_iframe_and_keeps_reply_form_outside(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    page = http.get(f"/inbox/t/{tid}").text

    m = re.search(r'<iframe class="chat-feed" src="([^"]+)" title="([^"]+)"', page)
    assert m, "對話區是 iframe"
    src = html_mod.unescape(m.group(1))
    assert re.fullmatch(rf"/inbox/dock/t/{tid}/feed\?since=\d+&seen={newest}#latest", src), src
    assert int(re.search(r"since=(\d+)", src).group(1)) == _now(http), "since = 外層頁算繪的時間"
    assert "自動更新" in m.group(2), "iframe 的 title 說明這一塊會自己更新(螢幕報讀)"
    assert _mids(page) == [], "外層頁不再列訊息泡泡(不然會有兩份)"
    # ⚠ 只看右欄:左欄的對話列表本來就有最後一則的預覽(T36「你:第二則 FEED-NEW」)
    main = re.search(r'<section class="chat-main".*?</section>', page, re.S).group(0)
    assert "FEED-OLD" not in main and "FEED-NEW" not in main
    assert f'action="/inbox/t/{tid}/send"' in page, "回覆框在外層:打的字不會因重新載入而消失"
    assert f'action="/inbox/t/{tid}/hide"' in page


def test_only_full_thread_page_may_frame_same_origin(app_client, db_session):
    """🔴 全站 CSP 是 `default-src 'none'`、原本沒有 `frame-src` —— 落回 'none',iframe 會被瀏覽器擋掉
    (畫面是一塊空白,伺服器零錯誤)。只在完整對話頁開 `frame-src 'self'`;其他頁明寫 'none'。"""
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    csp = http.get(f"/inbox/t/{tid}").headers["content-security-policy"]
    assert "frame-src 'self'" in csp, csp
    assert "frame-ancestors 'none'" in csp, "完整頁本身仍不可被嵌入"
    for path in ("/inbox/", "/inbox/t/", f"/inbox/dock/t/{tid}", f"/inbox/dock/t/{tid}/feed?since=0&seen={newest}"):
        other = http.get(path).headers["content-security-policy"]
        assert "frame-src 'none'" in other, f"{path}:{other}"


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:feed 本身
# ═══════════════════════════════════════════════════════════════════
def test_feed_lists_messages_and_refreshes_every_5s_to_same_url_without_fragment(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid, old, newest = _thread_with_two(db_session)
    now = _now(http)
    r = _feed(http, tid, since=now, seen=newest)
    assert r.status_code == 200, r.text[:300]
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"], "要嵌得進完整頁"
    assert _mids(r.text) == [old, newest], "舊 → 新"
    secs, url = _refresh(r.text)
    assert secs == 5, "T38:每 5 秒(Benny 2026-12-07「可以改成5秒嗎」)"
    assert "每 5 秒自動更新" in r.text, "畫面上寫的秒數與 refresh 一致"
    assert url == f"/inbox/dock/t/{tid}/feed?since={now}&seen={newest}", url
    assert "#" not in url, "🔴 帶 # 的 refresh 不會重新載入(Chromium 實測)"
    assert 'id="latest"' in r.text, "第一次載入靠 #latest 停在最底"
    assert re.search(rf'href="/inbox/dock/t/{tid}/feed\?since={now}&amp;seen={newest}&amp;paused=1#latest"',
                     r.text), "有「暫停自動更新」(WCAG 2.2.2)"


def test_feed_marks_messages_to_me_read(app_client, db_session):
    from sqlalchemy import select

    from app.models import Message

    http, _tok = _ready(app_client, db_session)
    tid, old, newest = _thread_with_two(db_session)
    _feed(http, tid, since=_now(http), seen=newest)
    db_session.expire_all()
    got = {str(m.id): m.is_read
           for m in db_session.scalars(select(Message).where(Message.thread_id == uuid.UUID(tid)))}
    assert got[old] is True, "寄給我的 → 已讀(畫面上看到了)"
    assert got[newest] is False, "我寄出的是對方的未讀"


@pytest.mark.parametrize("bad", ["not-a-uuid", "00000000-0000-0000-0000-000000000000", "OTHER"])
def test_feed_404_for_non_participant_and_bad_id_with_zero_writes(app_client, db_session, bad):
    http, _tok = _ready(app_client, db_session)
    other = str(_seed_thread(db_session, PEER, THIRD, body="別人的對話 SECRET-FEED"))
    target = other if bad == "OTHER" else bad
    before = _counts(db_session)
    r = _feed(http, target, since=_now(http))
    assert r.status_code == 404
    assert "SECRET-FEED" not in r.text
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"], "窗版錯誤頁(iframe 裡看得到)"
    assert _counts(db_session) == before, "🔴 非參與者不得標已讀"


def test_feed_without_read_own_is_403(app_client, db_session):
    from sqlalchemy import update

    from app.models import UserRole

    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    db_session.execute(update(UserRole).where(UserRole.sub == SELF_SUB).values(enabled=False))
    db_session.commit()
    assert _feed(http, tid, since=_now(http)).status_code == 403


def test_reader_can_read_feed(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="給 reader")
    r = _feed(http, tid, since=_now(http))
    assert r.status_code == 200 and "給 reader" in r.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:15 分鐘停、暫停
# ═══════════════════════════════════════════════════════════════════
def test_feed_stops_after_15_minutes_without_action(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    now = _now(http)
    assert _refresh(_feed(http, tid, since=now - 899, seen=newest).text), "14 分 59 秒:還在更新"
    r = _feed(http, tid, since=now - 901, seen=newest)
    assert r.status_code == 200
    assert _refresh(r.text) is None, "超過 15 分鐘:不再 refresh(閒置登出最多晚 15 分鐘)"
    assert "已停止自動更新" in r.text
    assert re.search(rf'<a[^>]*href="/inbox/t/{tid}"[^>]*target="_top"', r.text), \
        "「重新整理」開在整頁(完整頁 frame-ancestors 'none',在 iframe 裡是空白)"
    assert _mids(r.text), "停了仍顯示訊息"


@pytest.mark.parametrize("since", ["", "abc", "1.5", "-5", "FUTURE", "1;url=https://evil.example/"])
def test_feed_does_not_refresh_on_missing_garbage_or_future_since(app_client, db_session, since):
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    value = str(_now(http) + 120) if since == "FUTURE" else since
    r = _feed(http, tid, since=value, seen=newest)
    assert r.status_code == 200
    assert _refresh(r.text) is None, f"since={since!r} 不得當成有效的起點"
    assert "evil.example" not in r.text, "🔴 不回填使用者傳來的字串"


def test_feed_pause_and_resume(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    now = _now(http)
    r = _feed(http, tid, since=now, seen=newest, paused=1)
    assert _refresh(r.text) is None, "暫停 = 不 refresh"
    assert "已暫停自動更新" in r.text
    http.app.state.clock.advance(300)
    r = _feed(http, tid, since=now, seen=newest, paused=1)
    assert re.search(rf'href="/inbox/dock/t/{tid}/feed\?since={now + 300}&amp;seen={newest}#latest"', r.text), \
        "「繼續」以當下時間重新計時(按下去就是一個操作)"


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:有新訊息 → 立刻跳到最底
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("seen", ["OLD", "garbage", "", "00000000-0000-0000-0000-000000000000"])
def test_feed_with_newer_message_than_seen_jumps_to_bottom_now(app_client, db_session, seen):
    http, _tok = _ready(app_client, db_session)
    tid, old, newest = _thread_with_two(db_session)
    now = _now(http)
    r = _feed(http, tid, since=now, seen=old if seen == "OLD" else seen)
    secs, url = _refresh(r.text)
    assert secs == 0, "有新訊息:不等 5 秒"
    assert url == f"/inbox/dock/t/{tid}/feed?since={now}&seen={newest}#latest", \
        "跳到最底(網址的 seen 換成新的,所以是一次完整載入,#latest 生效)"
    assert "garbage" not in url


# ═══════════════════════════════════════════════════════════════════
# 紅線:內容不進 log
# ═══════════════════════════════════════════════════════════════════
def test_feed_writes_no_log_with_message_content(app_client, db_session, capsys):
    http, _tok = _ready(app_client, db_session)
    tid, _old, newest = _thread_with_two(db_session)
    capsys.readouterr()
    _feed(http, tid, since=_now(http), seen=newest)
    out = capsys.readouterr()
    assert "FEED-OLD" not in out.out + out.err and "FEED-NEW" not in out.out + out.err


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:窗不動
# ═══════════════════════════════════════════════════════════════════
def test_dock_thread_page_still_inline_without_iframe_or_refresh(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid, old, newest = _thread_with_two(db_session)
    r = http.get(f"/inbox/dock/t/{tid}")
    assert "<iframe" not in r.text and _refresh(r.text) is None, "窗不自動更新(嵌在每個 App 上)"
    assert _mids(r.text) == [old, newest]
    assert "檢查新訊息" in r.text


def test_feed_has_no_nav_logout_or_admin_links(app_client, db_session):
    """feed 用窗的版面:沒有導覽列、登出、後台(它被嵌在完整頁裡,不能出現第二條導覽列)。"""
    http, _tok = _ready(app_client, db_session)
    _grant(db_session, "admin")
    tid, _old, newest = _thread_with_two(db_session)
    text = _feed(http, tid, since=_now(http), seen=newest).text
    for marker in ("app-nav", "/inbox/logout", "/inbox/admin", "whats-new"):
        assert marker not in text, marker


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:Chromium 實測(秒數調成 1;沒有 Chromium 的環境 skip)
# ═══════════════════════════════════════════════════════════════════
def _browser_login(page, origin, authz):
    authz.logged_in = True
    page.goto(f"{origin}/inbox/oidc/login")
    page.wait_for_load_state("load")


def _feed_frame(page):
    return next(f for f in page.frames if "/feed" in f.url)


def test_browser_feed_keeps_reading_position_and_shows_new_message(live, browser, db_session, monkeypatch):
    from app import direct, routes_direct

    monkeypatch.setattr(routes_direct, "FEED_REFRESH_SECONDS", 1)
    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="第 0 則")
    for i in range(1, 40):
        who = PEER if i % 2 else SELF_SUB
        direct.send_in_thread(db_session, thread_id=tid, sender_sub=who, body=f"第 {i} 則\n第二行")
    db_session.commit()

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    feeds = []
    page.on("request", lambda req: feeds.append(req.url) if "/feed" in req.url else None)
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/t/{tid}")
    page.wait_for_timeout(300)
    frame = _feed_frame(page)
    bottom = frame.evaluate("document.scrollingElement.scrollHeight - innerHeight")
    assert bottom > 0 and frame.evaluate("scrollY") >= bottom - 2, "打開時停在最新一則"

    # ① 往上翻:refresh 之後位置不變
    frame.evaluate("scrollTo(0, 120)")
    loads = len(feeds)
    page.wait_for_timeout(1800)
    assert len(feeds) > loads, "真的重新載入了(伺服器有收到請求)"
    frame = _feed_frame(page)
    assert abs(frame.evaluate("scrollY") - 120) <= 2, "🔴 往上翻的位置在 refresh 後保留"

    # ② 對方送出 → 下一次 refresh 出現,而且在畫面內
    direct.send_in_thread(db_session, thread_id=tid, sender_sub=PEER, body="NEW-ARRIVAL")
    db_session.commit()
    page.wait_for_timeout(2500)
    frame = _feed_frame(page)
    last = frame.locator("ol.conversation > li:last-child")
    assert "NEW-ARRIVAL" in last.inner_text()
    box_top = frame.evaluate("document.querySelector('ol.conversation > li:last-child').getBoundingClientRect().top")
    assert 0 <= box_top < frame.evaluate("innerHeight"), "新訊息在 iframe 的可見範圍內"
    assert page.locator("form.reply-form textarea").is_visible(), "回覆框在外層、看得到"
    ctx.close()


# 讓 `live` / `browser` fixture 可在本檔使用(定義在 test_dock_browser;pytest 不跨檔共用 fixture)
try:
    from tests.test_dock_browser import browser, live  # noqa: E402,F401
except pytest.skip.Exception:  # 沒有 playwright 套件:Chromium 測試一併 skip
    # 🔴 根本原因(D12,2026-12-06):原本這裡只有 `pass` —— 沒有 playwright 的環境(CI)
    #    根本沒有 `live` / `browser` 這兩個 fixture,pytest 回的是 setup **ERROR**
    #    (`fixture 'live' not found`)而不是 skip,CI #151–#160 因此全紅。
    #    本機裝了 playwright 所以一直是綠的 —— 只看本機全套看不到這個錯。
    #    做法照 `test_chat_layout_t36.py`:補兩個佔位 fixture,沒有 playwright 時讓那支測試 skip。
    @pytest.fixture()
    def live():
        pytest.skip("playwright 未安裝")

    @pytest.fixture()
    def browser():
        pytest.skip("playwright 未安裝")
