# -*- coding: utf-8 -*-
"""T39:管理員訊息查詢改版 —— 人 → 對談對象 → 對話(Q-20261209-1051 選 A)。

計畫:`docs/dev-logs/2026-12-09_T39_管理員訊息查詢改版.md`(驗收 1–8;9 是截圖)。
上位:憲法 A.3 唯一例外四條件;`docs/plans/管理員訊息查詢改版計畫書.md` v1.1。

🔴 改的是**入口與畫面**,不是規則:每一個「看到訊息資訊」的步驟(對談對象清單、對話紀錄、更早)
   都要帶事由、寫恰好一列稽核、只記 sub + 筆數進 log;~~只看名冊(使用者列表)的那一步零稽核~~
   T63 起使用者列表多了每人訊息數,也寫一列(view=people)。
🔴 每一支「被拒」的測試都同時斷言**零稽核列**(同 T16f)。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import _login
from tests.test_message_audit import (
    ADMIN2,
    ALICE,
    BOB,
    GONE,
    ME,
    _admin,
    _audits,
    _msg,
    _people,
    _shown_ids,
    _thread,
    _token,
)

CAROL = "77777777-8888-9999-aaaa-bbbbbbbbbbbb"
LIST = "/inbox/admin/messages"
USER = "/inbox/admin/messages/user"
THREAD = "/inbox/admin/messages/thread"
ADV = "/inbox/admin/messages/advanced"
REASON = "依法遵調查單 2026-009 查閱"
# T55:稽核的事由 = 伺服器自動寫的這一句(台北時間;帳號取名冊)
AUTO = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} 管理員 u-me 查閱$")


def _carol(db_session) -> None:
    from app.models import DirectoryPerson

    db_session.add(DirectoryPerson(sub=CAROL, username="carol", name_zh="卡蘿",
                                   org_label="新竹 / RF 測試部"))
    db_session.commit()


def _seed_conversations(db_session):
    """Alice ↔ Bob 三則、Alice ↔ Carol 一則、Bob ↔ Carol 一則(不相干)、Alice 系統通知一則。"""
    _carol(db_session)
    ab = _thread(db_session, ALICE, BOB)
    ac = _thread(db_session, ALICE, CAROL)
    bc = _thread(db_session, BOB, CAROL)
    m = {
        "ab1": _msg(db_session, to=BOB, frm=ALICE, subject="AB-1", body="BODY-AB-1", thread=ab, days_ago=5),
        "ab2": _msg(db_session, to=ALICE, frm=BOB, subject="AB-2", body="BODY-AB-2", thread=ab, days_ago=4),
        "ab3": _msg(db_session, to=BOB, frm=ALICE, subject="AB-3", body="BODY-AB-3", thread=ab, days_ago=1),
        "ac1": _msg(db_session, to=CAROL, frm=ALICE, subject="AC-1", body="BODY-AC-1", thread=ac, days_ago=3),
        "bc1": _msg(db_session, to=CAROL, frm=BOB, subject="BC-1", body="BODY-BC-1", thread=bc, days_ago=2),
        "sys": _msg(db_session, to=ALICE, subject="SYS-1", body="BODY-SYS-1", days_ago=6),
    }
    return m


def _f(tok, **kw) -> dict:
    data = {"csrf_token": tok}        # T55:不送 reason(伺服器自動寫)
    data.update(kw)
    return data


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:只有 admin;未登入 401
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("method,path", [
    ("post", LIST), ("post", USER), ("post", THREAD), ("get", ADV),
])
def test_everyone_but_admin_gets_403(app_client, db_session, method, path):
    from app.repo import grant_role

    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    for role in ("sender", "announcer"):
        grant_role(db_session, ME, role, granted_by="test")
    db_session.commit()
    _msg(db_session, to=ALICE, subject="SENTINEL-SUBJ")
    if method == "get":
        r = http.get(path)
    else:
        r = http.post(path, data=_f(_token(http), user=ALICE, peer=BOB))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert "SENTINEL-SUBJ" not in r.text
    assert _audits(db_session) == []


@pytest.mark.parametrize("path", [USER, THREAD, LIST])
def test_not_logged_in_is_401(app_client, db_session, path):
    http, _transport = app_client
    r = http.post(path, data={"reason": REASON, "user": ALICE, "peer": BOB},
                  headers={"accept": "application/json"})
    assert r.status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 驗收 7:使用者列表 —— 名冊 + 每人訊息數;T63 起每次開恰一列稽核(view=people)
# ═══════════════════════════════════════════════════════════════════
def test_people_list_shows_directory_without_any_message_info(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    m = _seed_conversations(db_session)
    r = http.get(LIST)
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store"
    for who in ("Alice", "愛麗絲", "bob", "carol", "卡蘿"):
        assert who in r.text
    for x in m.values():
        assert x.subject not in r.text and x.body not in r.text
    assert _shown_ids(r.text) == []
    # 一個 POST 表單:每一列一顆送出鈕(name="user" value=sub);T55 起沒有事由欄
    assert re.search(r'<form[^>]+method="post"[^>]+action="/inbox/admin/messages/user"', r.text)
    assert 'name="reason"' not in r.text
    assert f'name="user" value="{ALICE}"' in r.text
    # T63(Q-20261215-1910 選 A):多了每人訊息數 → 恰一列 people 稽核,不含任何訊息 id
    a = _audits(db_session)
    assert [x.criteria["view"] for x in a] == ["people"] and a[0].message_ids == []


def test_people_list_search_and_dept_filter(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _carol(db_session)
    r = http.get(LIST, params={"q": "愛麗"})
    assert f'value="{ALICE}"' in r.text and f'value="{CAROL}"' not in r.text
    r = http.get(LIST, params={"q": "CAROL"})                     # 帳號不分大小寫
    assert f'value="{CAROL}"' in r.text and f'value="{ALICE}"' not in r.text
    r = http.get(LIST, params={"dept": "新竹"})                   # 選上層含下層
    assert f'value="{CAROL}"' in r.text and f'value="{ALICE}"' not in r.text
    assert [x.criteria["view"] for x in _audits(db_session)] == ["people"] * 3      # T63:每次開各一列


def test_back_to_list_by_post_without_audit(app_client_bootstrap, db_session):
    """從對談對象頁「換一個人」:POST 回列表;T55 起送來的 reason 不回填(沒有欄位)。

    ⚠ 函式名沿用(T39);T63 起這一步寫一列 people 稽核,事由照樣是自動的、不是送來的那一句。
    """
    http, tok = _admin(app_client_bootstrap, db_session)
    r = http.post(LIST, data=_f(tok, reason="<b>REASON-PREFILL</b> 依法遵調查"), follow_redirects=False)
    assert r.status_code == 200 and "location" not in r.headers
    assert "REASON-PREFILL" not in r.text
    a = _audits(db_session)
    assert [x.criteria["view"] for x in a] == ["people"] and AUTO.match(a[0].reason)


def test_back_to_list_requires_csrf(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    r = http.post(LIST, data=_f("wrong"))
    assert r.status_code == 403 and r.json()["error"] == "csrf_failed"


def test_list_page_still_states_the_rules_and_links_advanced(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    page = http.get(LIST)
    for must in ("自動", "稽核", "所有管理員"):
        assert must in page.text
    assert f'href="{ADV}"' in page.text
    assert 'href="/inbox/admin/messages/audit"' in page.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 8:進階查詢 = 舊表單
# ═══════════════════════════════════════════════════════════════════
def test_advanced_is_the_old_form(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    page = http.get(ADV)
    assert page.status_code == 200 and page.headers.get("cache-control") == "no-store"
    assert re.search(r'<form[^>]+method="post"[^>]+action="/inbox/admin/messages/search"', page.text)
    for field in ("sender", "recipient", "keyword", "category", "date_from", "date_to"):
        assert f'name="{field}"' in page.text
    assert f'href="{LIST}"' in page.text
    assert _audits(db_session) == []


# T55:原「驗收 2:事由不合格 → 400」拿掉 —— 事由改由伺服器自動產生(Q-20261209-1636 A),
#      送來的 reason 一律忽略(見 tests/test_audit_auto_reason_t55.py)


def test_t60_people_list_recently_used_first(app_client_bootstrap, db_session):
    """T60(Q-20261210-1041 交辦):近期有使用站內信的人排在最上面,沒用過的排後面。

    「近期使用」= `last_seen_at` 與 `last_login_at` 較晚者;時間本身不顯示在頁面上。
    """
    from app.models import AppUser

    http, _tok = _admin(app_client_bootstrap, db_session)
    _carol(db_session)                                            # 只在名冊上:沒用過
    now = datetime.now(timezone.utc)
    db_session.add_all([
        AppUser(sub=ALICE, last_seen_at=now - timedelta(days=3)),
        AppUser(sub=BOB, last_seen_at=now - timedelta(days=9), last_login_at=now - timedelta(hours=1)),
    ])
    db_session.commit()

    def order(text: str, subs: tuple) -> list:
        return sorted(subs, key=lambda x: text.index(f'name="user" value="{x}"'))

    r = http.get(LIST)
    assert order(r.text, (ALICE, BOB, CAROL)) == [BOB, ALICE, CAROL]
    r = http.get(LIST, params={"q": "o"})                         # 搜尋後同一套順序:bob 在 carol 前
    assert order(r.text, (BOB, CAROL)) == [BOB, CAROL]
    assert "最後使用" not in r.text                               # 只改順序,不顯示時間
    assert all(x.criteria["view"] == "people" for x in _audits(db_session))   # T63:只有開列表的稽核


@pytest.mark.parametrize("path,over,code", [
    (USER, {"user": ""}, "bad_request"),
    (USER, {"user": "nobody-here"}, "unknown_person"),
    (THREAD, {"peer": ""}, "bad_request"),
    (THREAD, {"peer": "nobody-here"}, "unknown_person"),
    (THREAD, {"user": "nobody-here"}, "unknown_person"),
    (THREAD, {"before": "not-a-uuid"}, "bad_request"),
])
def test_bad_people_or_cursor_is_400_with_zero_audit(app_client_bootstrap, db_session, path, over, code):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    data = _f(tok, user=ALICE, peer=BOB)
    data.update(over)
    r = http.post(path, data=data)
    assert r.status_code == 400 and r.json()["error"] == code, r.text
    assert _audits(db_session) == []


def test_cursor_from_another_conversation_is_400(app_client_bootstrap, db_session):
    """游標必須是**這段對話**裡的一則;拿別段對話的 id 來 → 400(否則等於用游標去探別人的時間點)。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    m = _seed_conversations(db_session)
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB, before=str(m["bc1"].id)))
    assert r.status_code == 400 and r.json()["error"] == "bad_request"
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB, before=str(uuid.uuid4())))
    assert r.status_code == 400
    assert _audits(db_session) == []


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:CSRF、速率上限
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("path", [USER, THREAD])
def test_wrong_csrf_is_403_without_audit(app_client_bootstrap, db_session, path):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    r = http.post(path, data=_f("wrong", user=ALICE, peer=BOB))
    assert r.status_code == 403 and r.json()["error"] == "csrf_failed"
    assert _audits(db_session) == []


def test_new_steps_share_the_hourly_quota(app_client_bootstrap, db_session):
    from tests.test_abuse_controls import _seed_audits

    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    _seed_audits(db_session, 29)
    assert http.post(USER, data=_f(tok, user=ALICE)).status_code == 200, "第 30 次還可以"
    n = len(_audits(db_session))
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB), headers={"accept": "application/json"})
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert len(_audits(db_session)) == n


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:對談對象清單 —— 一列稽核
# ═══════════════════════════════════════════════════════════════════
def test_partners_lists_people_counts_and_system_row(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    m = _seed_conversations(db_session)
    r = http.post(USER, data=_f(tok, user="alice"), follow_redirects=False)   # 帳號也可以
    assert r.status_code == 200 and "location" not in r.headers
    assert r.headers.get("cache-control") == "no-store"
    text = r.text
    # 對象:Bob(3 則,最近)、Carol(1 則);系統通知 1 則
    assert re.search(r'data-peer="' + BOB + r'"[^>]*data-count="3"', text)
    assert re.search(r'data-peer="' + CAROL + r'"[^>]*data-count="1"', text)
    assert re.search(r'data-peer="system"[^>]*data-count="1"', text)
    assert text.index(f'data-peer="{BOB}"') < text.index(f'data-peer="{CAROL}"'), "最近往來的在上"
    # 這一頁只有對象,沒有任何訊息內容
    for x in m.values():
        assert x.body not in text and x.subject not in text
    assert _shown_ids(text) == []
    # T55:下一步的按鈕不帶事由(伺服器每一步自動寫)
    assert 'name="reason"' not in text
    assert re.search(r'<form[^>]+method="post"[^>]+action="/inbox/admin/messages/thread"', text)

    rows = _audits(db_session)
    assert len(rows) == 1
    a = rows[0]
    assert a.actor_sub == ME and AUTO.match(a.reason), a.reason
    assert a.criteria == {"view": "partners", "user": ALICE}
    assert a.message_ids == []
    assert a.result_count == 3, "對象數(含系統通知那一列)"


def test_partners_of_someone_with_no_messages_is_still_audited(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    r = http.post(USER, data=_f(tok, user=ADMIN2))
    assert r.status_code == 200
    rows = _audits(db_session)
    assert len(rows) == 1 and rows[0].result_count == 0


def test_partners_by_raw_sub_for_people_no_longer_in_directory(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, GONE, ALICE)
    _msg(db_session, to=ALICE, frm=GONE, subject="離職者寄的", thread=t)
    r = http.post(USER, data=_f(tok, user=GONE))
    assert r.status_code == 200
    assert re.search(r'data-peer="' + ALICE + r'"[^>]*data-count="1"', r.text)


# ═══════════════════════════════════════════════════════════════════
# 驗收 3、4:對話紀錄 —— 只有這兩人、舊到新、一列稽核與畫面一致
# ═══════════════════════════════════════════════════════════════════
def test_thread_shows_only_these_two_oldest_first_and_audits(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    m = _seed_conversations(db_session)
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB), follow_redirects=False)
    assert r.status_code == 200 and "location" not in r.headers
    assert r.headers.get("cache-control") == "no-store"
    shown = _shown_ids(r.text)
    assert shown == [str(m["ab1"].id), str(m["ab2"].id), str(m["ab3"].id)], "舊到新,只有 Alice ↔ Bob"
    for k in ("ac1", "bc1", "sys"):
        assert m[k].body not in r.text
    assert "BODY-AB-2" in r.text
    rows = _audits(db_session)
    assert len(rows) == 1
    a = rows[0]
    assert a.criteria == {"view": "thread", "user": ALICE, "peer": BOB, "before": None}
    assert a.message_ids == shown and a.result_count == 3
    # 可以回到對談對象清單(帶事由的 POST)
    assert re.search(r'<form[^>]+method="post"[^>]+action="/inbox/admin/messages/user"', r.text)


def test_thread_with_system_peer_shows_system_notifications(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    m = _seed_conversations(db_session)
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer="system"))
    assert r.status_code == 200
    assert _shown_ids(r.text) == [str(m["sys"].id)]
    assert _audits(db_session)[0].criteria == {"view": "thread", "user": ALICE, "peer": "system", "before": None}


def test_thread_escapes_content(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, ALICE, BOB)
    _msg(db_session, to=BOB, frm=ALICE, subject="x", body="<script>alert(1)</script>", thread=t)
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB))
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text


def test_older_pages_have_no_gaps_or_duplicates(app_client_bootstrap, db_session):
    """120 則、其中 10 則同一時刻:三頁(50 + 50 + 20)拼起來 = 全部、不重複;每一頁一列稽核。"""
    from app.models import Message

    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, ALICE, BOB)
    base = datetime.now(timezone.utc) - timedelta(days=2)
    same = base + timedelta(minutes=60)
    for i in range(120):
        frm, to = (ALICE, BOB) if i % 2 else (BOB, ALICE)
        at = same if 55 <= i < 65 else base + timedelta(minutes=i)
        db_session.add(Message(id=uuid.uuid4(), recipient_sub=to, sender_sub=frm, category="direct",
                               subject=f"S{i}", body=f"B{i}", thread_id=t.id, created_at=at))
    db_session.commit()

    seen: list[str] = []
    before = ""
    pages = 0
    while True:
        data = _f(tok, user=ALICE, peer=BOB)
        if before:
            data["before"] = before
        r = http.post(THREAD, data=data)
        assert r.status_code == 200, r.text[:300]
        ids = _shown_ids(r.text)
        pages += 1
        assert len(ids) <= 50
        seen = ids + seen                       # 新的一頁是更早的,接在前面
        m = re.search(r'name="before" value="([0-9a-f-]{36})"', r.text)
        if not m:
            break
        assert m.group(1) == ids[0], "游標 = 本頁最舊那則"
        before = m.group(1)
        assert pages < 5
    assert pages == 3
    assert len(seen) == 120 and len(set(seen)) == 120, "🔴 換頁有重複或漏掉"
    rows = _audits(db_session)
    assert len(rows) == 3
    assert rows[1].criteria["before"] and rows[2].criteria["before"]
    assert [len(r.message_ids) for r in rows] == [50, 50, 20]


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:log
# ═══════════════════════════════════════════════════════════════════
def test_nothing_about_the_steps_reaches_the_logs(app_client_bootstrap, db_session, capsys):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, ALICE, BOB)
    _msg(db_session, to=BOB, frm=ALICE, subject="SUBJ-SENTINEL-39", body="BODY-SENTINEL-39", thread=t)
    capsys.readouterr()
    assert http.post(USER, data=_f(tok, user="alice")).status_code == 200
    r = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB))
    assert r.status_code == 200 and "BODY-SENTINEL-39" in r.text
    http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB, before="not-a-uuid"))   # 失敗路徑
    http.post(LIST, data=_f(tok))
    out = capsys.readouterr()
    text = out.out + out.err
    for s in ("SENTINEL-39", "alice", "Alice", ALICE, BOB, "愛麗絲", "鮑伯", "u-me", "查閱"):
        assert s not in text, f"🔴 {s!r} 進了 log"
    logs = [json.loads(x) for x in out.out.splitlines() if x.startswith("{")]
    q = [x for x in logs if x.get("event") == "messages_queried"]
    assert len(q) == 3                  # 對談對象 + 對話 + T63 起「換一個人」回列表也算一次
    for e in q:
        assert set(e) - {"event", "ts", "level"} == {"sub", "result_count"}, e
        assert e["sub"] == ME


# ═══════════════════════════════════════════════════════════════════
# 稽核檢視:三種形狀寫成看得懂的字,不含內容
# ═══════════════════════════════════════════════════════════════════
def test_audit_page_describes_each_view(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    http.post(USER, data=_f(tok, user=ALICE))
    http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB))
    http.post(THREAD, data=_f(tok, user=ALICE, peer="system"))
    page = http.get("/inbox/admin/messages/audit")
    assert page.status_code == 200
    t = page.text
    assert "看了 Alice · 愛麗絲 的對談對象" in t
    assert "看了 Alice · 愛麗絲 與 bob · 鮑伯 的對話" in t
    assert "看了 Alice · 愛麗絲 的系統通知" in t
    assert "BODY-AB" not in t and "AB-1" not in t


# ═══════════════════════════════════════════════════════════════════
# 驗收 9:真的瀏覽器走一遍(1280px)—— 事由只打一次,三步都帶著送出
#   設 `T39_SHOT_DIR=<目錄>` 時另存三張截圖(dev-log 用);沒設就只驗流程。
# ═══════════════════════════════════════════════════════════════════
def test_browser_walks_people_partners_thread(live, browser, db_session):
    import os

    from app.repo import grant_role
    from tests.test_chat_layout_t36 import _browser_login

    origin, authz = live
    _people(db_session)
    _seed_conversations(db_session)
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    _browser_login(page, origin, authz)                      # 首登建本地列
    # 「站內信更新了」視窗會擋住按鈕(T34);標成看過這一版
    import app as app_pkg
    from app.whats_new import SEEN_COOKIE

    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    grant_role(db_session, ME, "admin", granted_by="test")
    db_session.commit()
    shots = os.environ.get("T39_SHOT_DIR")

    page.goto(f"{origin}/inbox/admin/messages")
    assert page.title().startswith("訊息查詢")
    assert page.locator("#reason").count() == 0, "T55:沒有事由欄"
    if shots:
        page.screenshot(path=f"{shots}/t39_1_people.png", full_page=True)
    page.click(f'button[name="user"][value="{ALICE}"]')
    page.wait_for_load_state("load")
    assert page.locator(f'tr[data-peer="{BOB}"]').count() == 1
    if shots:
        page.screenshot(path=f"{shots}/t39_2_partners.png", full_page=True)
    page.click(f'tr[data-peer="{BOB}"] button[name="peer"]')
    page.wait_for_load_state("load")
    assert page.locator("li.bubble").count() == 3
    assert "BODY-AB-2" in page.content()
    if shots:
        page.screenshot(path=f"{shots}/t39_3_thread.png", full_page=True)
    ctx.close()
    rows = _audits(db_session)
    assert [r.criteria.get("view") for r in rows] == ["people", "partners", "thread"]   # T63:列表那一步也記
    assert all(AUTO.match(r.reason) for r in rows), "T55:每一步的事由都是自動寫的"


try:
    from tests.test_dock_browser import browser, live  # noqa: E402,F401
except pytest.skip.Exception:  # 沒有 playwright 套件
    @pytest.fixture()
    def live():
        pytest.skip("playwright 未安裝")

    @pytest.fixture()
    def browser():
        pytest.skip("playwright 未安裝")
