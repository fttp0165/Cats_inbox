# -*- coding: utf-8 -*-
"""T50:對話頁左欄搜尋直接找人;完整頁的寫信頁併入對話(Q-20261209-1514-2 選 A)。

計畫段:`docs/dev-logs/2026-12-09_T50_左欄搜尋直接找人.md`(驗收 1–5)。
Benny 2026-12-09:「寫信改成對話」+「這邊可以直接搜尋使用者 點擊對話」(左欄搜「mandy」只回「找不到符合的對話」)。

🔴 「其他人」沿用 `direct.find_people`(收得到信的人、排除自己、≤ 20 筆):收件人條件只有一套。
🔴 `/t/to/{sub}` 對「沒有對話又收不到」的 sub 回 404 —— 不顯示姓名,否則任何 sender 能拿 sub 換姓名、探人是否離職。
🔴 浮動窗(`/dock/new`)不動。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re

from tests.test_direct import GONE, NOBODY, OFF, PEER, SELF_SUB, THIRD, _counts, _ready, _seed_thread


def _sidebar(html: str) -> str:
    m = re.search(r'<aside class="chat-side".*?</aside>', html, re.S)
    return m.group(0) if m else ""


def _main(html: str) -> str:
    m = re.search(r'<section class="chat-main".*?</section>', html, re.S)
    return m.group(0) if m else ""


def _people_section(side: str) -> str:
    m = re.search(r'<section class="find-people".*?</section>', side, re.S)
    return m.group(0) if m else ""


def _search(http, token, q):
    return http.post("/inbox/t/", data={"csrf_token": token, "q": q}, follow_redirects=False)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1、2:左欄搜尋 = 對話 + 其他人
# ═══════════════════════════════════════════════════════════════════
def test_search_lists_people_without_thread_and_links_to_them(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    html = _search(http, tok, "u-peer").text
    people = _people_section(_sidebar(html))
    assert people, "左欄搜尋沒有「其他人」區"
    assert "其他人" in people
    assert f'href="/inbox/t/to/{PEER}"' in people, "點人要連到 /t/to/{sub}"
    assert "u-peer" in people


def test_search_does_not_list_a_person_twice(app_client, db_session):
    """已經有對話的人只出現在「對話」區。"""
    http, tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    side = _sidebar(_search(http, tok, "u-").text)
    assert f'href="/inbox/t/{tid}"' in side, "有對話的列在對話區"
    people = _people_section(side)
    assert f"/inbox/t/to/{PEER}" not in people, "🔴 同一人出現兩次"
    assert f"/inbox/t/to/{THIRD}" in people


def test_search_people_follow_recipient_rules(app_client, db_session):
    """停用、不在這一次名冊、自己 —— 都不列(同 `find_people` / `check_recipient`)。"""
    http, tok = _ready(app_client, db_session)
    people = _people_section(_sidebar(_search(http, tok, "u-").text))
    for sub in (GONE, OFF, SELF_SUB):
        assert f"/inbox/t/to/{sub}" not in people, sub


def test_reader_search_has_no_people_section(app_client, db_session):
    http, tok = _ready(app_client, db_session, sender=False)
    side = _sidebar(_search(http, tok, "u-peer").text)
    assert side and not _people_section(side), "reader 不能寄,不列其他人"


def test_search_hint_when_nobody_matches(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    side = _sidebar(_search(http, tok, "沒有這個人").text)
    assert "找不到" in side and "/inbox/t/to/" not in side


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:/t/to/{sub}
# ═══════════════════════════════════════════════════════════════════
def test_to_person_with_thread_redirects_to_it(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.get(f"/inbox/t/to/{PEER}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/inbox/t/{tid}", r.headers.get("location")


def test_to_person_without_thread_shows_empty_conversation_with_form(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    before = _counts(db_session)
    r = http.get(f"/inbox/t/to/{PEER}")
    assert r.status_code == 200
    main = _main(r.text)
    assert "u-peer" in main, "右欄標出對方"
    form = re.search(r'<form[^>]*action="/inbox/t/start".*?</form>', main, re.S)
    assert form, "右欄要有送出第一則的表單"
    assert f'name="recipient" value="{PEER}"' in form.group(0)
    assert re.search(r'name="csrf_token" value="[0-9a-f]{64}"', form.group(0))
    assert _sidebar(r.text), "左欄照常"
    assert _counts(db_session) == before, "🔴 只是打開,不得建立對話"


def test_to_unavailable_person_without_thread_is_404(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    for sub in (OFF, GONE, NOBODY, SELF_SUB, "not-a-uuid"):
        r = http.get(f"/inbox/t/to/{sub}")
        assert r.status_code == 404, (sub, r.status_code)
        assert "u-off" not in r.text and "u-gone" not in r.text, "🔴 404 頁不得帶出姓名 / 帳號"


def test_to_person_by_reader_is_403(app_client, db_session):
    http, _tok = _ready(app_client, db_session, sender=False)
    assert http.get(f"/inbox/t/to/{PEER}").status_code == 403


def test_start_from_empty_conversation_lands_in_thread(app_client, db_session):
    """驗收 5:送出第一則 → 進新對話,左欄有這一串。"""
    http, tok = _ready(app_client, db_session)
    r = http.post("/inbox/t/start", data={"csrf_token": tok, "recipient": PEER, "body": "第一則"},
                  follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert re.fullmatch(r"/inbox/t/[0-9a-f-]{36}", loc), loc
    assert f'href="{loc}"' in _sidebar(http.get(loc).text)


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:完整頁沒有寫信頁;窗照舊
# ═══════════════════════════════════════════════════════════════════
def test_full_page_has_no_compose_button(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    html = http.get("/inbox/t/").text
    assert "/inbox/t/new" not in html, "完整頁不該再連到寫信頁"
    assert "寫信" not in _sidebar(html), "左欄的「寫信」鈕應已拿掉"


def test_old_compose_url_redirects_to_list(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    r = http.get("/inbox/t/new", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/inbox/t/", r.headers.get("location")
    assert http.post("/inbox/t/new", data={"csrf_token": tok, "q": "u-peer"},
                     follow_redirects=False).status_code in (404, 405)


def test_dock_compose_still_works(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    assert http.get("/inbox/dock/new").status_code == 200
    found = http.post("/inbox/dock/new", data={"csrf_token": tok, "q": "u-peer"}).text
    assert f'value="{PEER}"' in found


# ═══════════════════════════════════════════════════════════════════
# T51(Q-20261209-1614):姓名在上、帳號在第二行
# ═══════════════════════════════════════════════════════════════════
def _named(db_session, sub, name_zh, name, org=None):
    from app.models import DirectoryPerson

    p = db_session.get(DirectoryPerson, sub)
    p.name_zh, p.name, p.org_label = name_zh, name, org
    db_session.commit()


def _head(html: str) -> str:
    m = re.search(r'<header class="page-head chat-head">.*?</header>', html, re.S)
    return m.group(0) if m else ""


def test_people_row_name_first_account_and_org_second_t51(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    _named(db_session, PEER, "林小明", "Ming Lin", "竹北 CB / 工程部")
    row = re.search(r'<a class="thread-row person-row".*?</a>', _search(http, tok, "u-peer").text, re.S).group(0)
    first = re.search(r'<span class="thread-peer">(.*?)</span>', row, re.S).group(1).strip()
    second = re.search(r'<span class="thread-preview">(.*?)</span>', row, re.S).group(1).strip()
    assert first == "林小明 Ming Lin", first
    assert "u-peer" in second and "竹北 CB / 工程部" in second, second
    assert "u-peer" not in first, "帳號移到第二行"


def test_people_row_without_name_shows_account_first_t51(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    row = re.search(r'<a class="thread-row person-row".*?</a>', _search(http, tok, "u-peer").text, re.S).group(0)
    first = re.search(r'<span class="thread-peer">(.*?)</span>', row, re.S).group(1).strip()
    assert first == "u-peer", first


def test_conversation_heads_name_then_account_t51(app_client, db_session):
    http, tok = _ready(app_client, db_session)
    _named(db_session, PEER, "林小明", "Ming Lin")
    head = _head(http.get(f"/inbox/t/to/{PEER}").text)
    assert re.search(r'<h1 class="page-title chat-peer">\s*林小明 Ming Lin\s*</h1>', head), head
    assert re.search(r'<p class="chat-account">\s*u-peer\s*</p>', head), head
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    head = _head(http.get(f"/inbox/t/{tid}").text)
    assert re.search(r'<h1 class="page-title chat-peer">\s*林小明 Ming Lin\s*</h1>', head), head
    assert re.search(r'<p class="chat-account">\s*u-peer\s*</p>', head), head


def test_conversation_head_without_name_has_no_second_line_t51(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    head = _head(http.get(f"/inbox/t/to/{PEER}").text)
    assert re.search(r'<h1 class="page-title chat-peer">\s*u-peer\s*</h1>', head), head
    assert "chat-account" not in head
