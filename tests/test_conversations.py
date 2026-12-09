# -*- coding: utf-8 -*-
"""T16c(上):完整頁的對話列表與對話內容 + 收件匣的「開啟對話」+ 姓名剔除不可見字元。

計畫:`docs/dev-logs/2026-12-03_T16c_對話頁與浮動訊息窗.md`(驗收 1–4)。
上位:`docs/plans/人對人站內信計畫書.md` v1.3 §3.3;憲法 v1.12 A.3(讀取範圍、寄信頁告知)。

浮動窗、分路徑 CSP、靜默登入、`dock.css` 在 `tests/test_dock.py`。
🔴 被拒的情況同時斷言**零寫入**(沿 T16a 的做法):只看狀態碼的話,「先標已讀再丟 404」會全綠。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from tests.conftest import _login
from tests.test_direct import (
    OFF,
    PEER,
    SELF_SUB,
    THIRD,
    _counts,
    _grant,
    _people,
    _ready,
    _seed_thread,
    _token,
)

ME = SELF_SUB


# ─────────────────────────────────────────────────────────────────────
# 共用工具
# ─────────────────────────────────────────────────────────────────────
def _set_time(db_session, thread_id, when: datetime) -> None:
    """把一串對話裡所有訊息的時間改成 `when`(控制「最後一則時間」的排序)。"""
    from sqlalchemy import update

    from app.models import Message

    db_session.execute(update(Message).where(Message.thread_id == thread_id).values(created_at=when))
    db_session.commit()


def _system_message(db_session, *, read: bool = False):
    from app.repo import create_message

    m = create_message(db_session, recipient_sub=ME, subject="系統主旨", body="系統內文", source_app="test")
    m.is_read = read
    db_session.commit()
    return m


def _announcement(db_session, *, title="公告標題"):
    from app.repo import create_announcement

    now = datetime.now(timezone.utc)
    a = create_announcement(db_session, author_sub=PEER, title=title, body="公告內文",
                            starts_at=now - timedelta(hours=1), ends_at=None)
    db_session.commit()
    return a


def _mids(html: str) -> list[str]:
    return re.findall(r'data-mid="([0-9a-f-]{36})"', html)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:對話列表
# ═══════════════════════════════════════════════════════════════════
def test_thread_list_unread_first_with_peer_label_and_preview(app_client, db_session):
    """未讀的串在上(即使比較舊);對方以名冊帳號標示;最後一則主旨,我寄的加「你:」。"""
    http, _tok = _ready(app_client, db_session)
    t_unread = _seed_thread(db_session, PEER, ME, body="對方寄來的舊訊息")
    t_mine = _seed_thread(db_session, ME, THIRD, body="我寄出的新訊息")
    now = datetime.now(timezone.utc)
    _set_time(db_session, t_unread, now - timedelta(hours=2))
    _set_time(db_session, t_mine, now - timedelta(minutes=1))

    r = http.get("/inbox/t/")
    assert r.status_code == 200, r.text[:300]
    html = r.text
    i_unread = html.find(f'/inbox/t/{t_unread}"')
    i_mine = html.find(f'/inbox/t/{t_mine}"')
    assert i_unread != -1 and i_mine != -1, "兩串都要列出並連到 /inbox/t/{id}"
    assert i_unread < i_mine, "🔴 未讀的串要在上(即使最後一則比較舊)"
    assert "u-peer" in html and "u-third" in html, "對方以名冊帳號標示"
    assert "對方寄來的舊訊息" in html
    assert "你:我寄出的新訊息" in html, "我寄的最後一則加「你:」"
    assert 'data-unread="1"' in html, "未讀數"


def test_thread_list_hides_hidden_threads(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, ME, PEER, body="要藏起來的")
    r = http.post(f"/inbox/t/{tid}/hide", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    html = http.get("/inbox/t/").text
    assert f"/inbox/t/{tid}" not in html
    assert "要藏起來的" not in html


def test_thread_list_notification_row_counts_non_direct_and_announcements(app_client, db_session):
    """「通知 N 則未讀」= 未讀的**非私訊**訊息 + 有效且未讀的公告(私訊未讀不算進這一列)。"""
    http, _tok = _ready(app_client, db_session)
    _system_message(db_session)                 # +1
    _system_message(db_session, read=True)      # 已讀,不算
    _seed_thread(db_session, PEER, ME)          # 私訊未讀:不算進「通知」
    _announcement(db_session)                   # +1
    html = http.get("/inbox/t/").text
    assert 'data-notify-count="2"' in html, re.findall(r'data-notify-count="\d+"', html)
    assert 'href="/inbox/"' in html, "通知那一列連到收件匣"


def test_thread_list_visible_to_reader_and_401_when_logged_out(app_client, db_session):
    """`reader` 看得到自己的對話;未登入 401(完整頁**不**靜默登入,那只屬於窗)。"""
    http, transport = app_client
    r = http.get("/inbox/t/", follow_redirects=False)
    assert r.status_code == 401
    _login(http, transport)
    _people(db_session)
    _seed_thread(db_session, PEER, ME)
    r = http.get("/inbox/t/")
    assert r.status_code == 200
    assert "u-peer" in r.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:對話內容
# ═══════════════════════════════════════════════════════════════════
def test_thread_page_old_to_new_and_marks_only_mine_read(app_client, db_session):
    """舊 → 新;開啟只把**寄給我的**標已讀,我寄出的那幾則(對方的未讀)不動。"""
    from sqlalchemy import select

    from app import direct
    from app.models import Message

    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME, body="第一則")
    direct.send_in_thread(db_session, thread_id=tid, sender_sub=ME, body="第二則")
    db_session.commit()
    rows = list(db_session.scalars(select(Message).where(Message.thread_id == tid)))
    base = datetime.now(timezone.utc) - timedelta(minutes=10)
    for m in rows:
        m.created_at = base if m.body == "第一則" else base + timedelta(minutes=1)
    db_session.commit()
    first = next(m.id for m in rows if m.body == "第一則")
    second = next(m.id for m in rows if m.body == "第二則")

    r = http.get(f"/inbox/t/{tid}")
    assert r.status_code == 200, r.text[:300]
    # T37:完整頁的訊息在 iframe(`/inbox/dock/t/{id}/feed`)裡;順序改在 feed 上驗(同一件事,換位置)
    feed = http.get(f"/inbox/dock/t/{tid}/feed")
    assert _mids(feed.text) == [str(first), str(second)], "舊 → 新"
    db_session.expire_all()
    got = {m.id: m.is_read for m in db_session.scalars(select(Message).where(Message.thread_id == tid))}
    assert got[first] is True, "寄給我的 → 已讀"
    assert got[second] is False, "🔴 我寄出的是對方的未讀,開啟的人不是收件人"


def test_thread_page_404_for_non_participant_and_garbage_id_with_zero_writes(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, THIRD, body="別人的對話")
    before = _counts(db_session)
    for path in (f"/inbox/t/{tid}", "/inbox/t/not-a-uuid", "/inbox/t/00000000-0000-0000-0000-000000000000"):
        r = http.get(path, headers={"Accept": "text/html"})
        assert r.status_code == 404, f"{path} → {r.status_code}"
        assert "別人的對話" not in r.text
    assert _counts(db_session) == before, "🔴 非參與者開啟不得標已讀"


def test_thread_page_reply_form_notice_check_link_and_hide(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME)
    html = http.get(f"/inbox/t/{tid}").text
    assert f'action="/inbox/t/{tid}/send"' in html, "回覆表單"
    # T49(Q-20261209-1514-1 選 A,憲法 v1.20 A.3 ③):寄信處不再常駐提示;告知改由上線公告與「最新消息」
    assert "依程序查閱" not in html and "不是加密通訊" not in html, "T49:回覆框上方的提示應已拿掉"
    # T37 起完整頁不再有「檢查新訊息」:對話區是每 5 秒自己更新的 iframe(窗裡仍有那個連結,test_dock 驗)
    assert re.search(rf'<iframe class="chat-feed" src="/inbox/dock/t/{tid}/feed\?since=\d+&amp;seen=[0-9a-f-]{{36}}#latest"', html), \
        "對話區 = 自動更新的 iframe"
    assert f'action="/inbox/t/{tid}/hide"' in html, "隱藏按鈕"
    assert 'name="csrf_token"' in html


def test_thread_page_no_reply_form_when_peer_cannot_receive_and_no_rejection_log(app_client, db_session, capsys):
    """對方停用 → 舊對話仍可讀,但沒有回覆表單;顯示與 400 同一句;**零 `recipient_rejected` log**。"""
    from app.models import DirectoryPerson

    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME, body="停用前寄的")
    db_session.get(DirectoryPerson, PEER).enabled = False
    db_session.commit()
    capsys.readouterr()

    html = http.get(f"/inbox/t/{tid}").text
    # T37:訊息內容在 feed(iframe)裡
    assert "停用前寄的" in http.get(f"/inbox/dock/t/{tid}/feed").text, "舊對話仍可讀"
    assert f"/inbox/t/{tid}/send" not in html, "收不到的人不顯示回覆表單"
    assert "對方目前無法接收站內信" in html
    for word in ("停用", "離職", "名冊"):
        assert word not in html.split("對方目前無法接收站內信")[1][:80], "不說是哪一種情況"
    events = [json.loads(ln).get("event") for ln in capsys.readouterr().out.splitlines() if ln.startswith("{")]
    assert "recipient_rejected" not in events, "🔴 開頁面不是寄信,不得記一筆「被拒」"


def test_thread_page_reader_has_no_reply_form(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    tid = _seed_thread(db_session, PEER, ME)
    html = http.get(f"/inbox/t/{tid}").text
    assert f"/inbox/t/{tid}/send" not in html, "reader 沒有 send_message,顯示表單 = 點下去 403"
    assert f'action="/inbox/t/{tid}/hide"' in html, "隱藏是整理自己的列表,reader 可以"


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:姓名剔除不可見字元(三處)
# ═══════════════════════════════════════════════════════════════════
def test_names_strip_bidi_and_zero_width_in_list_thread_and_inbox(app_client, db_session):
    from app.models import DirectoryPerson

    http, _tok = _ready(app_client, db_session)
    p = db_session.get(DirectoryPerson, PEER)
    p.name_zh = "王‮小​明"
    p.username = "u-⁦peer"
    db_session.commit()
    tid = _seed_thread(db_session, PEER, ME)
    for path in ("/inbox/t/", f"/inbox/t/{tid}", f"/inbox/dock/t/{tid}/feed", "/inbox/"):
        html = http.get(path).text
        assert "王小明" in html, f"{path} 沒有顯示剔除後的姓名"
        assert "u-peer" in html, f"{path} 沒有顯示剔除後的帳號"
        for ch in ("‮", "​", "⁦"):
            assert ch not in html, f"🔴 {path} 含不可見字元 U+{ord(ch):04X}"


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:收件匣「開啟對話」+ 導覽列「對話」
# ═══════════════════════════════════════════════════════════════════
def test_inbox_direct_message_links_to_its_thread_and_nav_has_threads(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, ME)
    html = http.get("/inbox/").text
    assert f'href="/inbox/t/{tid}"' in html, "私訊卡片要有「開啟對話」"
    assert re.search(r'href="/inbox/t/"[^>]*>.*?對話', html, re.S), "導覽列「對話」"


def test_inbox_system_message_has_no_thread_link(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _system_message(db_session)
    html = http.get("/inbox/").text
    assert not re.search(r'href="/inbox/t/[0-9a-f-]{36}"', html), "系統通知沒有對話"


def test_admin_query_disclosure_stays_in_whats_new_t49():
    """T49:頁面上的提示拿掉了,但告知沒有消失 —— 「最新消息」那一則照留(憲法 v1.20 A.3 ③ 的公告告知)。"""
    from app import whats_new

    notes = [n for rel in whats_new.RELEASES for n in rel.notes]
    assert any("管理員可依程序查閱訊息" in n.text for n in notes), "🔴 告知從最新消息裡消失了"
