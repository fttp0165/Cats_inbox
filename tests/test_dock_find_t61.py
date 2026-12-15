# -*- coding: utf-8 -*-
"""T61:浮動窗 —— 搜尋同仁 + 同部門列表(Q-20261215-1833 交辦、Q-20261215-1834 選 A)。

計畫:`docs/dev-logs/2026-12-15_T61_窗裡找同仁.md`(驗收 1–5)。
🔴 查詢字串可能是人名:以 POST 送出、不進 log(同 T50)。
🔴 「同部門」只列收得到信的人(enabled、present、不是自己),已有對話的不重複,最多 30 人。
🔴 測試名冊一律現造(第三條3)。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_direct import GONE, OFF, PEER, SELF_SUB, SHARED, THIRD, _ready, _seed_thread

RF = "新竹 / RF 測試部"
SALES = "台北 / 業務部"
LIST = "/inbox/dock/"


def _set(db_session, sub, **kw) -> None:
    from app.models import DirectoryPerson

    p = db_session.get(DirectoryPerson, sub)
    for k, v in kw.items():
        setattr(p, k, v)
    db_session.commit()


def _add(db_session, sub, username, **kw) -> None:
    from app.models import DirectoryPerson

    db_session.add(DirectoryPerson(sub=sub, username=username, **kw))
    db_session.commit()


def _seen(db_session, sub, minutes_ago) -> None:
    from app.models import AppUser

    u = db_session.get(AppUser, sub) or AppUser(sub=sub)
    u.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    db_session.add(u)
    db_session.commit()


def _org_setup(db_session):
    """我在 RF 與業務部兩個部門;PEER = RF、THIRD = 業務部、SHARED = RF;GONE / OFF 也在 RF(收不到);
    另一人在「新竹 / RF 測試部二」(字串不完全相同 → 不算)。"""
    _set(db_session, SELF_SUB, org_label=f"{RF}、{SALES}")
    _set(db_session, PEER, org_label=RF, name_zh="林小明", name="Ming Lin")
    _set(db_session, THIRD, org_label=SALES, name_zh="陳大文", name="David Chen")
    _set(db_session, SHARED, org_label=RF)
    _set(db_session, GONE, org_label=RF)
    _set(db_session, OFF, org_label=RF)
    _add(db_session, "99999999-0000-0000-0000-000000000001", "u-rf2", org_label="新竹 / RF 測試部二")


def _dept_subs(html: str) -> list[str]:
    m = re.search(r'<section class="find-people[^"]*" aria-label="同部門".*?</section>', html, re.S)
    return re.findall(r'href="/inbox/dock/t/to/([0-9a-f-]{36})"', m.group(0)) if m else []


def _people_subs(html: str) -> list[str]:
    m = re.search(r'<section class="find-people[^"]*" aria-label="其他人".*?</section>', html, re.S)
    return re.findall(r'href="/inbox/dock/t/to/([0-9a-f-]{36})"', m.group(0)) if m else []


def _search(http, token, q):
    return http.post(LIST, data={"csrf_token": token, "q": q}, follow_redirects=False)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:搜尋欄
# ═══════════════════════════════════════════════════════════════════
def test_dock_list_has_search_form(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    html = http.get(LIST).text
    assert re.search(r'<form[^>]+class="dock-search"[^>]+method="post"[^>]+action="/inbox/dock/"', html)
    assert 'name="q"' in html and 'name="csrf_token"' in html


@pytest.mark.parametrize("q", ["林小", "ming", "MING LIN", "u-pe"])
def test_search_finds_people_by_chinese_english_or_account(app_client, db_session, q):
    http, token = _ready(app_client, db_session)
    _org_setup(db_session)
    r = _search(http, token, q)
    assert r.status_code == 200
    assert _people_subs(r.text) == [PEER]
    assert "林小明" in r.text


def test_search_lists_existing_thread_not_person(app_client, db_session):
    http, token = _ready(app_client, db_session)
    _org_setup(db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="嗨")
    r = _search(http, token, "林小明")
    assert f'href="/inbox/dock/t/{tid}"' in r.text
    assert _people_subs(r.text) == []


def test_search_with_no_match_says_so_and_hides_department(app_client, db_session):
    http, token = _ready(app_client, db_session)
    _org_setup(db_session)
    r = _search(http, token, "查無此人xyz")
    assert "找不到" in r.text
    assert _dept_subs(r.text) == [], "搜尋中不列同部門"


def test_search_query_never_reaches_logs(app_client, db_session, capsys):
    http, token = _ready(app_client, db_session)
    _org_setup(db_session)
    capsys.readouterr()
    _search(http, token, "林小明")
    out = capsys.readouterr().out
    assert "林小明" not in out and "%E6%9E%97" not in out
    assert any(json.loads(x).get("method") == "POST" for x in out.splitlines() if x.startswith("{"))


def test_search_requires_csrf(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    assert http.post(LIST, data={"csrf_token": "bad", "q": "林"}, follow_redirects=False).status_code == 403


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:同部門
# ═══════════════════════════════════════════════════════════════════
def test_department_lists_only_receivable_people_in_my_departments(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _org_setup(db_session)
    subs = _dept_subs(http.get(LIST).text)
    assert set(subs) == {PEER, THIRD, SHARED}, "兩個部門都算;GONE / OFF / 自己 / 字串不同的部門都不列"


def test_department_recently_used_first_and_excludes_existing_threads(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _org_setup(db_session)
    _seen(db_session, SHARED, 3)
    _seen(db_session, THIRD, 60)
    assert _dept_subs(http.get(LIST).text) == [SHARED, THIRD, PEER]
    _seed_thread(db_session, SHARED, SELF_SUB)
    assert _dept_subs(http.get(LIST).text) == [THIRD, PEER], "已有對話的人只在對話列表"


def test_department_is_capped_at_30(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _org_setup(db_session)
    for i in range(40):
        _add(db_session, f"88888888-0000-0000-0000-{i:012d}", f"u-rf-{i:02d}", org_label=RF)
    assert len(_dept_subs(http.get(LIST).text)) == 30


def test_no_department_section_without_my_department(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    _set(db_session, PEER, org_label=RF)
    assert _dept_subs(http.get(LIST).text) == []


def test_reader_sees_no_department_and_no_people(app_client, db_session):
    http, token = _ready(app_client, db_session, sender=False)
    _org_setup(db_session)
    assert _dept_subs(http.get(LIST).text) == []
    assert _people_subs(_search(http, token, "林小明").text) == []


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:點人
# ═══════════════════════════════════════════════════════════════════
def test_to_person_with_existing_thread_redirects_inside_dock(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.get(f"/inbox/dock/t/to/{PEER}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/inbox/dock/t/{tid}"


def test_to_person_new_shows_first_message_form_in_dock(app_client, db_session):
    from tests.test_direct import _counts

    http, token = _ready(app_client, db_session)
    _org_setup(db_session)
    before = _counts(db_session)
    r = http.get(f"/inbox/dock/t/to/{THIRD}")
    assert r.status_code == 200
    assert re.search(r'<form[^>]+action="/inbox/dock/start"', r.text)
    assert f'name="recipient" value="{THIRD}"' in r.text and "陳大文" in r.text
    assert _counts(db_session) == before, "打開不建立對話"
    s = http.post("/inbox/dock/start", data={"csrf_token": token, "recipient": THIRD, "body": "你好"},
                  follow_redirects=False)
    assert s.status_code == 303 and s.headers["location"].startswith("/inbox/dock/t/")


@pytest.mark.parametrize("who", [OFF, GONE, SELF_SUB, "not-a-sub"])
def test_to_person_unreceivable_is_404(app_client, db_session, who):
    http, _tok = _ready(app_client, db_session)
    _org_setup(db_session)
    r = http.get(f"/inbox/dock/t/to/{who}")
    assert r.status_code == 404
    assert "u-off" not in r.text and "u-gone" not in r.text


def test_to_person_needs_send_right(app_client, db_session):
    http, _tok = _ready(app_client, db_session, sender=False)
    assert http.get(f"/inbox/dock/t/to/{PEER}").status_code == 403


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:Chromium 360px
# ═══════════════════════════════════════════════════════════════════
def test_browser_dock_search_and_department_fit_360(live, browser, db_session):
    import os

    import app as app_pkg
    from app.whats_new import SEEN_COOKIE
    from tests.test_chat_layout_t36 import _browser_login
    from tests.test_direct import _grant, _people

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    _org_setup(db_session)
    _seed_thread(db_session, SHARED, SELF_SUB, body="上週的報告")
    ctx = browser.new_context(viewport={"width": 360, "height": 640})
    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/dock/")
    shots = os.environ.get("T61_SHOT_DIR")
    if shots:
        page.screenshot(path=f"{shots}/t61_1_dock_list.png")
    rights = page.eval_on_selector_all(".dock-search, .find-people .thread-row",
                                       "els => els.map(e => e.getBoundingClientRect().right)")
    assert rights and max(rights) <= 360, rights
    page.fill(".dock-search input[name=q]", "david")
    page.keyboard.press("Enter")
    page.wait_for_load_state("load")
    assert "陳大文" in page.inner_text('.find-people[aria-label="其他人"]')
    if shots:
        page.screenshot(path=f"{shots}/t61_2_dock_search.png")
    page.click('.find-people[aria-label="其他人"] .thread-row')
    page.wait_for_load_state("load")
    assert page.locator('form[action="/inbox/dock/start"]').count() == 1
    if shots:
        page.screenshot(path=f"{shots}/t61_3_dock_new.png")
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
