# -*- coding: utf-8 -*-
"""T30–T33:角色後台的列表檢視與批次操作(Benny 2026-12-03,看過名冊同步後的正式站截圖)。

- T30「停用的就不要顯示了」:預設與三個篩選不列已停用的人;「已停用」篩選仍查得到。
- T31「批次啟用」:勾選 → 選角色 → 啟用 / 停用;只開放 reader / sender;規則與逐人按鈕同一套。
- T32「篩選部門」:選上層含下層;按完「啟用 / 停用」回到同一個檢視。
- T33「排序」:表頭連結;空值一律排最後。

計畫:各任務的 dev-log(`docs/dev-logs/2026-12-03_T30…T33_*.md`)計畫段。
🔴 測試資料全是虛構的人(憲法第三條3);UUID 也是。
"""
from __future__ import annotations

import html as htmllib
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import ROOT, _login
from tests.test_directory import (
    P_LEFT,
    P_NEW,
    P_SHARED,
    SELF_SUB,
    _admin,
    _commit,
    _csrf,
    _payload,
    _sync_to_preview,
)

P_EMC = "66666666-7777-8888-9999-aaaaaaaaaaaa"    # 另一個部門(台北 / EMC 測試部)、沒登入過


def _payload_two_depts() -> dict:
    """在 `_payload()` 之外多一個部門與一個人:用來測部門篩選與排序。"""
    p = _payload()
    p["org"] += [
        {"path": "/org/TP", "code": "TP", "name": "台北", "retired": False, "order": 1},
        {"path": "/org/TP/emc", "code": "emc", "name": "EMC 測試部", "retired": False, "order": 0},
    ]
    p["users"].append({"sub": P_EMC, "username": "7001", "name_zh": "張電磁", "name": "Emc Chang",
                       "employee_no": "7001", "org_paths": ["/org/TP/emc"], "enabled": True,
                       "shared": False, "email": ""})
    return p


def _synced(app_client_bootstrap, clock, payload=None):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, payload or _payload_two_depts())
    r = _commit(http)
    assert r.status_code == 303, (r.status_code, r.text[:200])
    return http, transport


def _row_order(html: str) -> list[str]:
    """列表每一列的 sub(依畫面順序);每列 `<tr id="u-<sub>">`(T32 的回到原列錨點)。"""
    return re.findall(r'<tr id="u-([0-9a-f-]{36})"', html)


def _hrefs(html: str) -> list[str]:
    return [htmllib.unescape(h) for h in re.findall(r'href="([^"]*)"', html)]


def _query_of(href: str) -> dict:
    return urllib.parse.parse_qs(urllib.parse.urlparse(href).query)


# ═══════════════════════════════════════════════════════════════════
# T30:停用的不列出
# ═══════════════════════════════════════════════════════════════════
def test_default_list_hides_disabled_people(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users").text
    assert P_LEFT not in _row_order(html), "🔴 平台已停用的人仍列在預設列表"
    assert P_NEW in _row_order(html)
    assert "已停用 1 人不列出" in html, "標題列沒說有幾個人沒列出"


def test_disabled_filter_still_lists_them(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    rows = _row_order(http.get("/inbox/admin/users", params={"show": "disabled"}).text)
    assert rows == [P_LEFT], rows


P_SHARED_OFF = "77777777-8888-9999-aaaa-bbbbbbbbbbbb"   # 平台已停用的共用帳號


@pytest.mark.parametrize("show", ["logged_in", "never", "shared"])
def test_other_filters_hide_disabled_people(app_client_bootstrap, clock, db_session, show):
    """每個篩選各放一個「符合該篩選、但已停用」的人 —— 否則測的是空集合(反向注入時抓到過)。

    登入過 → 本服務已停用、有登入時間的人;未登入過 → 林離職;共用帳號 → 平台已停用的共用帳號。
    """
    from app.models import AppUser

    payload = _payload_two_depts()
    payload["users"].append({"sub": P_SHARED_OFF, "username": "lab-old", "name_zh": "", "name": "",
                             "employee_no": "", "org_paths": ["/org/HY/rf"], "enabled": False,
                             "shared": True, "email": ""})
    http, _ = _synced(app_client_bootstrap, clock, payload)
    db_session.add(AppUser(sub=P_EMC, is_active=False, last_login_at=datetime.now(timezone.utc)))
    db_session.commit()
    hidden = {"logged_in": P_EMC, "never": P_LEFT, "shared": P_SHARED_OFF}[show]
    rows = _row_order(http.get("/inbox/admin/users", params={"show": show}).text)
    assert rows, "篩選結果是空的 —— 這支測試會變成空檢查"
    assert hidden not in rows, (show, rows)
    assert hidden in _row_order(http.get("/inbox/admin/users", params={"show": "disabled"}).text)


def test_locally_deactivated_user_is_hidden_too(app_client_bootstrap, clock, db_session):
    """「已停用」= 平台已停用 **或** 本服務已停用(沿 T26 的定義)。"""
    from app.models import AppUser

    http, _ = _synced(app_client_bootstrap, clock)
    db_session.add(AppUser(sub=P_EMC, is_active=False))
    db_session.commit()
    html = http.get("/inbox/admin/users").text
    assert P_EMC not in _row_order(html)
    assert P_EMC in _row_order(http.get("/inbox/admin/users", params={"show": "disabled"}).text)


# ═══════════════════════════════════════════════════════════════════
# T31:批次啟用 / 停用
# ═══════════════════════════════════════════════════════════════════
BULK = "/inbox/admin/users/roles/bulk"


def _bulk(http, subs, role, enabled="1", view="", csrf=True):
    # 重複欄位(`subs`)用 dict 的 list 值送(httpx 的 form 編碼不吃 tuple 清單)
    data = {"role": role, "enabled": enabled, "view": view, "subs": list(subs)}
    if csrf:
        data["csrf_token"] = _csrf(http)
    return http.post(BULK, data=data, follow_redirects=False)


def _active_roles(db_session, sub):
    from app.models import AppUser

    db_session.expire_all()
    user = db_session.get(AppUser, sub)
    return None if user is None else user.active_roles()


def _role_events(capsys) -> list[dict]:
    out = capsys.readouterr().out
    events = []
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "role_changed":
            events.append(e)
    return events


def test_bulk_enable_sender_for_selected_people(app_client_bootstrap, clock, db_session, capsys):
    http, _ = _synced(app_client_bootstrap, clock)
    capsys.readouterr()
    r = _bulk(http, [P_NEW, P_EMC], "sender")
    assert r.status_code == 303, (r.status_code, r.text[:200])
    q = _query_of(r.headers["location"])
    assert (q.get("ok"), q.get("skip")) == (["2"], ["0"]), r.headers["location"]
    assert _active_roles(db_session, P_NEW) == ["sender"]
    assert _active_roles(db_session, P_EMC) == ["sender"]
    events = _role_events(capsys)
    assert sorted(e["target"] for e in events) == sorted([P_NEW, P_EMC])
    # 兩人都沒登入過 → 先建本地列再派(逐人那條記 `pre_grant`,批次記 `bulk_pre_grant`)
    assert {e["via"] for e in events} == {"bulk_pre_grant"} and {e["actor"] for e in events} == {SELF_SUB}
    # 🔴 稽核只有 sub / 角色 / 開關 —— 不記姓名、不記部門
    assert not any(s in json.dumps(events, ensure_ascii=False) for s in ("王測試", "張電磁", "台北", "新竹"))


def test_bulk_skips_shared_account_for_sender(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW, P_SHARED], "sender")
    q = _query_of(r.headers["location"])
    assert (q.get("ok"), q.get("skip")) == (["1"], ["1"]), r.headers["location"]
    assert _active_roles(db_session, P_NEW) == ["sender"]
    assert _active_roles(db_session, P_SHARED) is None, "🔴 共用帳號被批次授了 sender"


def test_bulk_reader_still_reaches_shared_account(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    _bulk(http, [P_SHARED], "reader")
    assert _active_roles(db_session, P_SHARED) == ["reader"]


def test_bulk_skips_disabled_person(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_LEFT, P_NEW], "reader")
    q = _query_of(r.headers["location"])
    assert (q.get("ok"), q.get("skip")) == (["1"], ["1"]), r.headers["location"]
    assert _active_roles(db_session, P_LEFT) is None, "🔴 平台已停用的人被建了本地列"


def test_bulk_skips_unknown_sub(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    ghost = "99999999-0000-0000-0000-000000000000"
    r = _bulk(http, [ghost, P_NEW], "reader")
    assert _query_of(r.headers["location"]).get("skip") == ["1"]
    assert _active_roles(db_session, ghost) is None


@pytest.mark.parametrize("role", ["admin", "announcer", "nope"])
def test_bulk_refuses_roles_outside_reader_sender(app_client_bootstrap, clock, db_session, role):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW], role)
    assert r.status_code == 400 and r.json() == {"error": "bulk_role_not_allowed"}, (r.status_code, r.text[:200])
    assert _active_roles(db_session, P_NEW) is None


def test_bulk_disable(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    _bulk(http, [P_NEW, P_EMC], "reader")
    r = _bulk(http, [P_NEW], "reader", enabled="0")
    assert r.status_code == 303
    assert _active_roles(db_session, P_NEW) == []
    assert _active_roles(db_session, P_EMC) == ["reader"]


def test_bulk_without_selection_is_400(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [], "reader")
    assert r.status_code == 400 and r.json() == {"error": "no_selection"}, (r.status_code, r.text[:200])


def test_bulk_without_csrf_has_no_effect(app_client_bootstrap, clock, db_session):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW], "reader", csrf=False)
    assert r.status_code == 403, r.status_code
    assert _active_roles(db_session, P_NEW) is None


def test_bulk_by_reader_is_403(app_client):
    http, transport = app_client
    _login(http, transport)
    r = http.post(BULK, data={"subs": P_NEW, "role": "reader", "enabled": "1"}, follow_redirects=False)
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}, (r.status_code, r.text[:200])


def test_bulk_too_many_is_400(app_client_bootstrap, clock):
    """上限 900(Starlette 表單預設最多 1000 欄;超過 900 由本服務回自己的錯誤碼,不是 Starlette 的 JSON)。"""
    from app.routes_admin import BULK_MAX

    assert BULK_MAX + 4 < 1000, "批次上限 + 其餘四欄必須小於 Starlette 的表單欄位上限"
    http, _ = _synced(app_client_bootstrap, clock)
    many = [f"{i:08d}-0000-0000-0000-000000000000" for i in range(BULK_MAX + 1)]
    r = _bulk(http, many, "reader")
    assert r.status_code == 400 and r.json() == {"error": "too_many_selected"}, (r.status_code, r.text[:200])


def test_checkboxes_and_select_all_link(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users").text
    assert 'id="bulk-roles"' in html, "沒有批次表單"
    box = re.search(rf'<input[^>]*name="subs"[^>]*value="{P_NEW}"[^>]*>', html)
    assert box and 'form="bulk-roles"' in box.group(0), "每列的勾選框要以 form 屬性掛在批次表單上(表單不能巢狀)"
    assert "checked" not in box.group(0)
    select_all = [h for h in _hrefs(html) if _query_of(h).get("select") == ["all"]]
    assert select_all, "沒有「全選」連結"
    html2 = http.get(select_all[0]).text
    box2 = re.search(rf'<input[^>]*name="subs"[^>]*value="{P_NEW}"[^>]*>', html2)
    assert box2 and "checked" in box2.group(0), "全選之後勾選框沒有打勾"


def test_bulk_result_note_is_shown(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW, P_SHARED], "sender")
    html = http.get(r.headers["location"]).text
    assert "已處理 1 人" in html and "略過 1 人" in html, "批次結果沒有顯示"


# ═══════════════════════════════════════════════════════════════════
# T32:部門篩選 + 按完回到原檢視
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("dept,want,not_want", [
    ("新竹", P_NEW, P_EMC),
    ("新竹 / RF 測試部", P_NEW, P_EMC),
    ("台北", P_EMC, P_NEW),
])
def test_dept_filter_includes_sub_departments(app_client_bootstrap, clock, dept, want, not_want):
    http, _ = _synced(app_client_bootstrap, clock)
    rows = _row_order(http.get("/inbox/admin/users", params={"dept": dept}).text)
    assert want in rows and not_want not in rows, (dept, rows)


def test_unknown_dept_means_all(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    rows = _row_order(http.get("/inbox/admin/users", params={"dept": "不存在的部門"}).text)
    assert P_NEW in rows and P_EMC in rows


def test_dept_options_list_every_level(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users").text
    depts = {v for h in _hrefs(html) for v in _query_of(h).get("dept", [])}
    assert {"新竹", "新竹 / RF 測試部", "台北", "台北 / EMC 測試部"} <= depts, depts


def test_role_toggle_returns_to_same_view(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    view = urllib.parse.urlencode({"show": "never", "dept": "新竹", "sort": "username", "dir": "desc"})
    r = http.post("/inbox/admin/users/roles", follow_redirects=False,
                  data={"csrf_token": _csrf(http), "sub": P_NEW, "role": "reader", "enabled": "1", "view": view})
    assert r.status_code == 303, (r.status_code, r.text[:200])
    loc = urllib.parse.urlparse(r.headers["location"])
    assert loc.path == "/inbox/admin/users" and loc.fragment == f"u-{P_NEW}", r.headers["location"]
    assert urllib.parse.parse_qs(loc.query) == {"show": ["never"], "dept": ["新竹"],
                                                 "sort": ["username"], "dir": ["desc"]}


@pytest.mark.parametrize("view", [
    "next=//evil.example",
    "show=bogus&sort=x&dir=sideways",
    "dept=不存在的部門",
    "show=never%0d%0aSet-Cookie:%20a=b",
])
def test_view_param_is_validated_not_trusted(app_client_bootstrap, clock, view):
    """🔴 `view` 只取 show / dept / sort / dir 四個鍵、逐一驗過再組回;路徑寫死 —— 不是 open redirect。"""
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW], "reader", view=view)
    loc = r.headers["location"]
    assert loc.startswith("/inbox/admin/users"), loc
    assert "evil" not in loc and "\r" not in loc and "\n" not in loc and "Set-Cookie" not in loc, loc
    q = _query_of(loc)
    assert set(q) <= {"bulk", "ok", "skip", "role", "enabled"}, q


# ═══════════════════════════════════════════════════════════════════
# T33:排序
# ═══════════════════════════════════════════════════════════════════
# 帳號:0001(SELF)、7001(P_EMC)、9001(P_NEW)、rf-lab(P_SHARED);P_LEFT 已停用、不列
def test_sort_by_username(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    asc = _row_order(http.get("/inbox/admin/users", params={"sort": "username"}).text)
    assert asc == [SELF_SUB, P_EMC, P_NEW, P_SHARED], asc
    desc = _row_order(http.get("/inbox/admin/users", params={"sort": "username", "dir": "desc"}).text)
    assert desc == list(reversed(asc)), desc


def test_sort_by_login_puts_never_logged_in_last_both_ways(app_client_bootstrap, clock, db_session):
    from app.models import AppUser

    http, _ = _synced(app_client_bootstrap, clock)
    me = db_session.get(AppUser, SELF_SUB)
    db_session.add(AppUser(sub=P_EMC, is_active=True,
                           last_login_at=me.last_login_at - timedelta(days=1)))
    db_session.commit()
    for direction in ("desc", "asc"):
        rows = _row_order(http.get("/inbox/admin/users", params={"sort": "login", "dir": direction}).text)
        logged = rows[:2]
        assert set(logged) == {SELF_SUB, P_EMC}, (direction, rows)
        assert logged == ([SELF_SUB, P_EMC] if direction == "desc" else [P_EMC, SELF_SUB]), (direction, rows)


def test_sort_by_name_puts_people_without_name_last(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    for direction in ("asc", "desc"):
        rows = _row_order(http.get("/inbox/admin/users", params={"sort": "name", "dir": direction}).text)
        assert rows[-1] == P_SHARED, (direction, rows)    # 共用帳號沒有中英文名


def test_unknown_sort_falls_back_to_default(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    default = _row_order(http.get("/inbox/admin/users").text)
    assert _row_order(http.get("/inbox/admin/users", params={"sort": "bogus", "dir": "x"}).text) == default


def test_header_sort_links_keep_filters(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users", params={"show": "never", "dept": "新竹"}).text
    links = [_query_of(h) for h in _hrefs(html) if _query_of(h).get("sort") == ["username"]]
    assert links and links[0].get("show") == ["never"] and links[0].get("dept") == ["新竹"], links


def test_table_header_and_pills_do_not_wrap():
    """Benny 截圖:「平台狀態」表頭與「已停用」徽章被折成兩行。"""
    css = (ROOT / "app" / "static" / "assets" / "app.css").read_text(encoding="utf-8")
    for selector in (".table-card thead th", ".pill"):
        block = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert block and "white-space: nowrap" in block.group(1), f"{selector} 沒有 white-space: nowrap"


def test_select_all_is_withheld_above_the_limit(app_client_bootstrap, clock, monkeypatch):
    """這一頁人數超過上限時不給「全選」(送出會被 Starlette 擋在門外),改提示先篩部門。"""
    import app.routes_admin as ra

    monkeypatch.setattr(ra, "BULK_MAX", 2)
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users").text
    assert not [h for h in _hrefs(html) if _query_of(h).get("select") == ["all"]], "超過上限仍給「全選」"
    assert "請先篩選部門再全選" in html


def test_bulk_on_existing_local_user_logs_via_bulk(app_client_bootstrap, clock, db_session, capsys):
    """本地已有的人(登入過)→ `via=bulk`。"""
    http, _ = _synced(app_client_bootstrap, clock)
    capsys.readouterr()
    _bulk(http, [SELF_SUB], "sender")
    assert [(e["target"], e["via"]) for e in _role_events(capsys)] == [(SELF_SUB, "bulk")]
    assert "sender" in _active_roles(db_session, SELF_SUB)


# ═══════════════════════════════════════════════════════════════════
# T48:搜尋(Q-20261209-1458;計畫:dev-log `2026-12-09_T48_角色後台搜尋.md`)
# 名冊:0001 陳管理 Admin Chen(SELF)· 9001 王測試 Test Wang(P_NEW)· rf-lab(P_SHARED)· 7001 張電磁 Emc Chang(P_EMC)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("q, want", [
    ("9001", P_NEW),            # 帳號
    ("王測", P_NEW),            # 中文名片段
    ("test wang", P_NEW),       # 英文名,不分大小寫
    ("rf-L", P_SHARED),         # 帳號,不分大小寫
    (P_EMC[:13], P_EMC),        # sub 片段(管理員拿 log 裡的 sub 來找)
])
def test_search_matches_username_names_and_sub(app_client_bootstrap, clock, q, want):
    http, _ = _synced(app_client_bootstrap, clock)
    rows = _row_order(http.get("/inbox/admin/users", params={"q": q}).text)
    assert rows == [want], (q, rows)


def test_search_with_no_match_lists_nobody(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users", params={"q": "不存在的人"}).text
    assert _row_order(html) == []
    assert "篩選後 0 人" in html, "搜尋後標題列沒說剩幾人"


def test_search_combines_with_filter_and_dept(app_client_bootstrap, clock):
    """搜尋與篩選 / 部門是「且」:台北部門裡找「Chang」只剩張電磁;新竹裡找就沒有。"""
    http, _ = _synced(app_client_bootstrap, clock)
    assert _row_order(http.get("/inbox/admin/users", params={"q": "chang", "dept": "台北"}).text) == [P_EMC]
    assert _row_order(http.get("/inbox/admin/users", params={"q": "chang", "dept": "新竹"}).text) == []


def test_search_box_is_on_the_page_and_keeps_the_value(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users", params={"q": "王測", "dept": "新竹"}).text
    form = re.search(r'<form[^>]*role="search"[^>]*>(.*?)</form>', html, re.S)
    assert form, "沒有搜尋表單"
    assert re.search(r'<input[^>]*name="q"[^>]*value="王測"', form.group(1)), "搜尋框沒有回填目前的值"
    # 搜尋時保留目前的部門(hidden),否則按搜尋會把部門清掉
    assert re.search(r'name="dept"[^>]*value="新竹"', form.group(1)), "搜尋表單沒帶著目前的部門"
    assert "清除" in html


def test_filter_and_sort_links_keep_the_search(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    html = http.get("/inbox/admin/users", params={"q": "王測"}).text
    links = [h for h in _hrefs(html) if "/admin/users?" in h and ("show=" in h or "sort=" in h)]
    assert links and all(_query_of(h).get("q") == ["王測"] for h in links), links


def test_role_toggle_returns_to_same_search(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    view = urllib.parse.urlencode({"q": "王測", "dept": "新竹"})
    r = http.post("/inbox/admin/users/roles", follow_redirects=False,
                  data={"csrf_token": _csrf(http), "sub": P_NEW, "role": "reader", "enabled": "1", "view": view})
    assert r.status_code == 303, (r.status_code, r.text[:200])
    q = _query_of(r.headers["location"])
    assert q.get("q") == ["王測"] and q.get("dept") == ["新竹"], r.headers["location"]


def test_bulk_returns_to_same_search(app_client_bootstrap, clock):
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW], "reader", view=urllib.parse.urlencode({"q": "9001"}))
    assert _query_of(r.headers["location"]).get("q") == ["9001"], r.headers["location"]


@pytest.mark.parametrize("bad", ["x" * 65, "a​b"])
def test_bad_search_in_view_is_dropped_not_trusted(app_client_bootstrap, clock, bad):
    """🔴 POST 帶回的 `view` 裡不合格的 `q` 丟掉(不回錯、不原樣接到轉址)。"""
    http, _ = _synced(app_client_bootstrap, clock)
    r = _bulk(http, [P_NEW], "reader", view=urllib.parse.urlencode({"q": bad}))
    assert r.status_code == 303 and "q" not in _query_of(r.headers["location"]), r.headers["location"]


@pytest.mark.parametrize("bad", ["x" * 65, "a\x07b"])
def test_bad_search_on_get_is_400(app_client_bootstrap, clock, bad):
    http, _ = _synced(app_client_bootstrap, clock)
    assert http.get("/inbox/admin/users", params={"q": bad}).status_code == 400
