# -*- coding: utf-8 -*-
"""T52:對話裡自己送出的最後一則下方顯示「已讀」(Q-20261209-1624-1 選 A;憲法 A.1 v1.21)。

計畫段:`docs/dev-logs/2026-12-09_T52_已讀顯示.md`(驗收 1–4)。
依據是收件人開啟對話時寫的 `message.read_at`;只標最後一則、只在那一則是我送的時候。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re

from tests.test_direct import PEER, SELF_SUB, _ready, _seed_thread

READ = '<p class="bubble-read">已讀</p>'


def _peer_opens(db_session, tid):
    """對方(收件人)開啟對話 —— 走資料層同一支 `open_thread`,寫 `read_at`。"""
    from app import direct

    direct.open_thread(db_session, thread_id=tid, sub=PEER)
    db_session.commit()


def _say(db_session, tid, sender, body):
    from app import direct

    direct.send_in_thread(db_session, thread_id=tid, sender_sub=sender, body=body)
    db_session.commit()


def _pages(http, tid):
    """窗(`/dock/t/{id}`)與完整頁的對話區(feed)。"""
    return [http.get(f"/inbox/dock/t/{tid}").text, http.get(f"/inbox/dock/t/{tid}/feed").text]


def _last_bubble(html):
    bubbles = re.findall(r'<li class="bubble.*?</li>', html, re.S)
    return bubbles[-1] if bubbles else ""


def test_read_shows_under_my_last_message_after_peer_opens(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER, "第一則")
    _say(db_session, tid, SELF_SUB, "第二則")
    _peer_opens(db_session, tid)
    for html in _pages(http, tid):
        assert html.count(READ) == 1, "「已讀」只標一次"
        last = _last_bubble(html)
        assert "第二則" in last and READ in last, "標在我最後一則下方"


def test_no_read_before_peer_opens(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER, "還沒讀")
    for html in _pages(http, tid):
        assert "bubble-read" not in html
    # 🔴 我自己開對話不算對方讀了
    for html in _pages(http, tid):
        assert "bubble-read" not in html


def test_no_read_when_last_message_is_peers(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER, "我先說")
    _peer_opens(db_session, tid)
    _say(db_session, tid, PEER, "對方回了")
    for html in _pages(http, tid):
        assert "bubble-read" not in html, "最後一則是對方的,不標"


def test_full_page_feed_iframe_carries_read(app_client, db_session):
    """完整頁對話區是 iframe;已讀要出現在 feed(每 5 秒重載),不在外框。"""
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER, "看完了嗎")
    _peer_opens(db_session, tid)
    assert READ in http.get(f"/inbox/dock/t/{tid}/feed").text
