# -*- coding: utf-8 -*-
"""T16f:管理員訊息查詢(必填事由 + 只增不改的稽核表)。

計畫:`docs/dev-logs/2026-12-03_T16f_管理員訊息查詢.md`(驗收 1–11;本檔管 1–5、7–10,
     6 的 PG 觸發器在 `tests/test_schema.py`,要真的 PostgreSQL)。
上位:憲法 v1.12 A.3「唯一例外」四條件;`docs/plans/人對人站內信計畫書.md` v1.2 §3.7、驗收 17–20。

🔴 這是本專案**唯一**能讀別人訊息的路徑。本檔釘住的不是「查得到」,而是三件事:
   ① 只有 `admin` 進得來;② 每一次**看到**內容都留下一列改不掉的紀錄,且紀錄與畫面逐一相同;
   ③ 條件、事由、內容一個字都不進 log。
   🔴 每一支「被拒」的測試都同時斷言**零稽核列** —— 「先查再丟 400」的實作只看狀態碼會全綠。
"""
from __future__ import annotations

import ast
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import ROOT, _login

ME = "11111111-2222-3333-4444-555555555555"         # 替身簽出的 sub;app_client_bootstrap 的管理員
ALICE = "22222222-3333-4444-5555-666666666666"
BOB = "33333333-4444-5555-6666-777777777777"
OFF = "44444444-5555-6666-7777-888888888888"         # 平台已停用
GONE = "55555555-6666-7777-8888-999999999999"        # 名冊已沒有這個人(只剩 sub)
ADMIN2 = "66666666-7777-8888-9999-aaaaaaaaaaaa"

TAIPEI = timezone(timedelta(hours=8))
SEARCH = "/inbox/admin/messages/search"


# ─────────────────────────────────────────────────────────────────────
# 共用工具
# ─────────────────────────────────────────────────────────────────────
def _people(session) -> None:
    from app.models import DirectoryPerson

    session.add_all([
        DirectoryPerson(sub=ME, username="u-me", name_zh="管理員"),
        DirectoryPerson(sub=ALICE, username="Alice", name_zh="愛麗絲"),
        DirectoryPerson(sub=BOB, username="bob", name_zh="鮑伯"),
        DirectoryPerson(sub=OFF, username="u-off", enabled=False),
        DirectoryPerson(sub=ADMIN2, username="u-admin2"),
    ])
    session.commit()


def _token(http) -> str:
    from app.session import SESSION_COOKIE

    store = http.app.state.session_store
    return store.csrf_token(store.unseal(http.cookies.get(SESSION_COOKIE)))


def _thread(session, a: str, b: str, *, hidden: bool = False):
    """造一串對話;hidden=True → 對雙方都隱藏。"""
    from app.direct import pair_key
    from app.models import Thread, ThreadParticipant

    t = Thread(id=uuid.uuid4(), pair_key=pair_key(a, b), created_by_sub=a)
    session.add(t)
    session.flush()
    when = datetime.now(timezone.utc) if hidden else None
    session.add_all([ThreadParticipant(thread_id=t.id, sub=a, hidden_at=when),
                     ThreadParticipant(thread_id=t.id, sub=b, hidden_at=when)])
    session.flush()
    return t


def _msg(session, *, to: str, frm: str | None = None, subject: str = "主旨", body: str = "內文",
         days_ago: float = 1, thread=None):
    """直接造一則訊息(測試資料;`app/` 的寫入路徑另有守門)。frm=None → 系統通知。"""
    from app.models import Message

    m = Message(
        id=uuid.uuid4(), recipient_sub=to, sender_sub=frm,
        category="direct" if frm else "system",
        subject=subject, body=body,
        source_app=None if frm else "trf",
        thread_id=thread.id if thread is not None else None,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
    )
    session.add(m)
    session.commit()
    return m


def _day(days_ago: int) -> str:
    return (datetime.now(TAIPEI) - timedelta(days=days_ago)).date().isoformat()


def _form(token: str, **over) -> dict:
    data = {
        "csrf_token": token,
        "reason": "依法遵調查單 2026-001 查閱",
        "sender": "",
        "recipient": "",
        "keyword": "",
        "category": "all",
        "date_from": _day(30),
        "date_to": _day(0),
    }
    data.update(over)
    return data


def _admin(app_client_bootstrap, db_session):
    http, transport = app_client_bootstrap
    _login(http, transport)
    _people(db_session)
    return http, _token(http)


def _audits(db_session) -> list:
    from sqlalchemy import select

    from app.models import MessageQueryAudit

    db_session.expire_all()
    return list(db_session.scalars(select(MessageQueryAudit).order_by(MessageQueryAudit.id)))


def _shown_ids(html: str) -> list[str]:
    return re.findall(r'data-mid="([0-9a-f-]{36})"', html)


def _logs(capsys) -> list[dict]:
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


# ═══════════════════════════════════════════════════════════════════
# 驗收 1:只有 admin(能力精確集合)
# ═══════════════════════════════════════════════════════════════════
def test_audit_capability_belongs_to_admin_only():
    from app.authz import ALL_ROLES, capabilities_of

    assert capabilities_of({"admin"}) == {"manage_roles", "manage_sources", "audit_messages"}
    for role in ALL_ROLES:
        if role != "admin":
            assert "audit_messages" not in capabilities_of({role}), f"🔴 {role} 拿到了訊息查詢"


@pytest.mark.parametrize("method,path", [
    ("get", "/inbox/admin/messages"),
    ("post", SEARCH),
    ("get", "/inbox/admin/messages/audit"),
])
def test_everyone_but_admin_gets_403(app_client, db_session, method, path):
    """reader + sender + announcer 全拿到也一樣 403(憲法 A.3 例外條件 ④:不得援引)。"""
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
        r = http.post(path, data=_form(_token(http), recipient="Alice"))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert "SENTINEL-SUBJ" not in r.text
    assert _audits(db_session) == []


def test_capability_is_checked_before_csrf(app_client, db_session):
    """沒有能力的人送錯的 CSRF:拿到的是 forbidden(找管理員開通),不是 csrf_failed(重新整理)。"""
    http, transport = app_client
    _login(http, transport)
    r = http.post(SEARCH, data=_form("wrong", recipient="Alice"))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


def test_admin_with_wrong_csrf_is_rejected_without_audit(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _msg(db_session, to=ALICE, subject="SENTINEL-SUBJ")
    r = http.post(SEARCH, data=_form("wrong", recipient="Alice"))
    assert r.status_code == 403 and r.json()["error"] == "csrf_failed"
    assert _audits(db_session) == []


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:不合格的查詢 → 400,零稽核列、零結果
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("over,code", [
    ({"reason": ""}, "reason_required"),
    ({"reason": "   "}, "reason_required"),
    ({"reason": "太短了九個字啊啊啊"}, "reason_required"),          # 9 字
    ({"reason": "x" * 201}, "reason_too_long"),
    ({"reason": "依法遵調查單\x00查閱用途"}, "invalid_characters"),
    ({"recipient": ""}, "criteria_required"),                       # 三個條件全空
    ({"date_from": ""}, "period_required"),
    ({"date_to": ""}, "period_required"),
    ({"date_from": "2026/01/01"}, "period_invalid"),
    ({"date_from": _day(0), "date_to": _day(1)}, "period_invalid"),  # 迄 < 起
    ({"date_from": _day(93), "date_to": _day(0)}, "period_too_long"),  # 含頭含尾 94 天
    ({"recipient": "nobody-here"}, "unknown_person"),
    ({"sender": "nobody-here"}, "unknown_person"),
    ({"category": "secret"}, "bad_request"),
    ({"keyword": "x" * 65}, "field_too_long"),
    ({"keyword": "a‮b"}, "invalid_characters"),
])
def test_bad_queries_are_400_with_zero_audit(app_client_bootstrap, db_session, over, code):
    http, tok = _admin(app_client_bootstrap, db_session)
    _msg(db_session, to=ALICE, subject="SENTINEL-SUBJ")
    data = _form(tok, recipient="Alice")
    data.update(over)
    r = http.post(SEARCH, data=data)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == code
    assert "SENTINEL-SUBJ" not in r.text
    assert _audits(db_session) == [], "🔴 400 卻寫了稽核列(或先查了才擋)"


def test_period_of_exactly_93_days_is_allowed(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    r = http.post(SEARCH, data=_form(tok, recipient="Alice", date_from=_day(92), date_to=_day(0)))
    assert r.status_code == 200
    assert len(_audits(db_session)) == 1


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:每一次成功查詢恰好一列稽核,與畫面逐一相同
# ═══════════════════════════════════════════════════════════════════
def test_successful_query_writes_exactly_one_audit_row_matching_the_screen(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, ALICE, BOB)
    m1 = _msg(db_session, to=BOB, frm=ALICE, subject="第一則", body="私訊內文一", thread=t, days_ago=3)
    m2 = _msg(db_session, to=ALICE, frm=BOB, subject="第二則", body="私訊內文二", thread=t, days_ago=2)
    m3 = _msg(db_session, to=ALICE, subject="系統通知", days_ago=1)
    _msg(db_session, to=BOB, subject="不相干")               # 收件人不是 Alice、寄件人也不是

    r = http.post(SEARCH, data=_form(tok, recipient="alice"))   # 帳號不分大小寫
    assert r.status_code == 200
    shown = _shown_ids(r.text)
    assert shown == [str(m3.id), str(m2.id)], "新到舊;只有收件人是 Alice 的"

    rows = _audits(db_session)
    assert len(rows) == 1
    a = rows[0]
    assert a.actor_sub == ME
    assert a.reason == "依法遵調查單 2026-001 查閱"
    assert a.message_ids == shown, "🔴 稽核記的與畫面上出現的不一致"
    assert a.result_count == 2
    assert a.criteria["recipient"] == "alice" and a.criteria["recipient_sub"] == ALICE
    assert a.criteria["category"] == "all"
    assert str(m1.id) not in r.text


def test_sender_criterion_and_raw_sub_for_people_no_longer_in_directory(app_client_bootstrap, db_session):
    """名冊已沒有這個人:以 sub 查,舊訊息仍查得到。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, GONE, ALICE)
    m = _msg(db_session, to=ALICE, frm=GONE, subject="離職者寄的", thread=t)
    r = http.post(SEARCH, data=_form(tok, sender=GONE))
    assert r.status_code == 200
    assert _shown_ids(r.text) == [str(m.id)]
    assert _audits(db_session)[0].criteria["sender_sub"] == GONE


def test_each_query_is_its_own_audit_row(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _msg(db_session, to=ALICE)
    for _ in range(3):
        assert http.post(SEARCH, data=_form(tok, recipient="Alice")).status_code == 200
    assert len(_audits(db_session)) == 3


def test_zero_results_is_still_audited(app_client_bootstrap, db_session):
    """查無結果也是一次查詢:有人帶著事由去找過,這件事本身就要留紀錄。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    r = http.post(SEARCH, data=_form(tok, recipient="bob"))
    assert r.status_code == 200
    rows = _audits(db_session)
    assert len(rows) == 1 and rows[0].result_count == 0 and rows[0].message_ids == []


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:查得到什麼、查不到什麼
# ═══════════════════════════════════════════════════════════════════
def test_finds_direct_bodies_disabled_people_and_hidden_threads(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, OFF, ALICE, hidden=True)
    m = _msg(db_session, to=ALICE, frm=OFF, subject="已隱藏", body="完整的私訊內文 BODY-SENTINEL", thread=t)
    r = http.post(SEARCH, data=_form(tok, sender="u-off"))
    assert r.status_code == 200
    assert _shown_ids(r.text) == [str(m.id)]
    assert "完整的私訊內文 BODY-SENTINEL" in r.text


def test_period_bounds_are_taipei_days_inclusive(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    today = _msg(db_session, to=ALICE, subject="今天", days_ago=0.0001)    # 迄日當天也算(含尾)
    inside = _msg(db_session, to=ALICE, subject="期間內", days_ago=5)
    _msg(db_session, to=ALICE, subject="期間外-太舊", days_ago=40)
    r = http.post(SEARCH, data=_form(tok, recipient="Alice", date_from=_day(10), date_to=_day(0)))
    assert _shown_ids(r.text) == [str(today.id), str(inside.id)]


def test_category_filter(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, BOB, ALICE)
    d = _msg(db_session, to=ALICE, frm=BOB, thread=t, days_ago=2)
    s = _msg(db_session, to=ALICE, days_ago=1)
    only_direct = http.post(SEARCH, data=_form(tok, recipient="Alice", category="direct"))
    only_system = http.post(SEARCH, data=_form(tok, recipient="Alice", category="system"))
    assert _shown_ids(only_direct.text) == [str(d.id)]
    assert _shown_ids(only_system.text) == [str(s.id)]


def test_keyword_matches_subject_or_body_and_percent_is_literal(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    a = _msg(db_session, to=ALICE, subject="進度 100% 完成", days_ago=3)
    b = _msg(db_session, to=BOB, body="內文提到 Budget 預算", days_ago=2)
    _msg(db_session, to=BOB, subject="進度 100 完成", days_ago=1)       # 沒有 %:不得命中
    r = http.post(SEARCH, data=_form(tok, keyword="100%"))
    assert _shown_ids(r.text) == [str(a.id)], "🔴 `%` 被當成萬用字元"
    r = http.post(SEARCH, data=_form(tok, keyword="budget"))
    assert _shown_ids(r.text) == [str(b.id)], "不分大小寫比對內文"


def test_results_are_escaped(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    t = _thread(db_session, BOB, ALICE)
    _msg(db_session, to=ALICE, frm=BOB, thread=t, subject="<script>alert(1)</script>",
         body="<img src=x onerror=alert(2)>")
    r = http.post(SEARCH, data=_form(tok, recipient="Alice"))
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    assert "<img src=x" not in r.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:最多 50 則;稽核只記畫面上那 50 則
# ═══════════════════════════════════════════════════════════════════
def test_more_than_50_shows_50_and_asks_to_narrow(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    ms = [_msg(db_session, to=ALICE, subject=f"n{i}", days_ago=1 + i / 100) for i in range(52)]
    r = http.post(SEARCH, data=_form(tok, recipient="Alice"))
    shown = _shown_ids(r.text)
    assert shown == [str(m.id) for m in ms[:50]], "最新的 50 則,新到舊"
    assert "請縮小條件" in r.text
    a = _audits(db_session)[0]
    assert a.message_ids == shown and a.result_count == 50


# ═══════════════════════════════════════════════════════════════════
# 驗收 7:源碼守門 —— app/ 裡沒有改或刪稽核表的路徑
# ═══════════════════════════════════════════════════════════════════
def _audit_table_offenders() -> list[str]:
    """`app/` 內 `MessageQueryAudit` 的每一次出現,只准是:models 的定義、`record_query` 裡的構造、`select(...)` 的第一個參數。"""
    offenders = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
        # docstring 不是程式路徑(說明文字提到表名是正常的)
        docstrings = {id(b[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                      for b in [n.body] if b and isinstance(b[0], ast.Expr)
                      and isinstance(b[0].value, ast.Constant)}
        for node in ast.walk(tree):
            # 字串 SQL:提到稽核表名的字串常數。models.py 是 schema 本身(表名、索引名),
            # 只在它同時含 UPDATE / DELETE / TRUNCATE 時才算;其他檔一律不准(該走 ORM 的 select)。
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docstrings and "message_query_audit" in node.value.lower():
                if path.name != "models.py" or re.search(r"\b(update|delete|truncate)\b", node.value, re.I):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}(字串)")
            if not (isinstance(node, ast.Name) and node.id == "MessageQueryAudit"):
                continue
            parent = parents.get(node)
            enclosing = [f.name for f in funcs if f.lineno <= node.lineno <= (f.end_lineno or f.lineno)]
            if isinstance(parent, (ast.ImportFrom, ast.alias)):
                continue
            # 型別註記(`-> MessageQueryAudit`、`x: MessageQueryAudit`)不是程式路徑
            if (isinstance(parent, ast.FunctionDef) and parent.returns is node) \
                    or (isinstance(parent, (ast.arg, ast.AnnAssign)) and parent.annotation is node):
                continue
            if isinstance(parent, ast.Attribute):
                # `MessageQueryAudit.queried_at` 之類(排序、篩選欄位)
                continue
            if isinstance(parent, ast.Call) and parent.func is node:
                if path.name == "message_audit.py" and "record_query" in enclosing:
                    continue
            if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) \
                    and parent.func.id == "select" and parent.args and parent.args[0] is node:
                continue
            offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    return offenders


def test_no_code_path_updates_or_deletes_the_audit_table():
    from app.models import MessageQueryAudit  # noqa: F401 — 確認名字真的存在,守門不是空轉

    offenders = _audit_table_offenders()
    assert not offenders, f"🔴 稽核表只准新增與讀取:{offenders}"
    # 至少找到一個構造點與一個 select —— 否則守門可能在空轉(名字改了而這裡沒跟)
    src = (ROOT / "app" / "message_audit.py").read_text(encoding="utf-8")
    assert "MessageQueryAudit(" in src and "select(MessageQueryAudit)" in src


# ═══════════════════════════════════════════════════════════════════
# 驗收 8:哨兵 —— 條件、事由、關鍵字、內容不進 log
# ═══════════════════════════════════════════════════════════════════
def test_nothing_about_the_query_reaches_the_logs(app_client_bootstrap, db_session, capsys):
    http, tok = _admin(app_client_bootstrap, db_session)
    _msg(db_session, to=ALICE, subject="SUBJ-SENTINEL-7f3", body="BODY-SENTINEL-7f3 KW-SENTINEL-7f3")
    capsys.readouterr()
    r = http.post(SEARCH, data=_form(tok, recipient="Alice", keyword="KW-SENTINEL-7f3",
                                     reason="REASON-SENTINEL-7f3 依法遵調查"))
    assert r.status_code == 200 and "BODY-SENTINEL-7f3" in r.text
    # 失敗路徑也一樣
    http.post(SEARCH, data=_form(tok, recipient="Alice", keyword="KW-SENTINEL-7f3", reason="短"))
    out = capsys.readouterr()
    text = out.out + out.err
    for s in ("SENTINEL-7f3", "Alice", "alice", ALICE, "愛麗絲"):
        assert s not in text, f"🔴 {s!r} 進了 log"
    logs = [json.loads(x) for x in out.out.splitlines() if x.startswith("{")]
    q = [x for x in logs if x.get("event") == "messages_queried"]
    assert len(q) == 1
    assert set(q[0]) - {"event", "ts", "level"} == {"sub", "result_count"}, q[0]
    assert q[0]["sub"] == ME and q[0]["result_count"] == 1


def test_query_criteria_never_reach_a_url(app_client_bootstrap, db_session):
    """查詢以 POST 送出:結果頁直接回 200,不轉址(條件不進網址、歷史、Referer)。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    r = http.post(SEARCH, data=_form(tok, recipient="Alice", keyword="KW"), follow_redirects=False)
    assert r.status_code == 200 and "location" not in r.headers
    # T39:舊表單搬到「進階查詢」(`/advanced`);斷言內容不變,只有網址跟著搬
    page = http.get("/inbox/admin/messages/advanced")
    assert re.search(r'<form[^>]+method="post"[^>]+action="/inbox/admin/messages/search"', page.text)


# ═══════════════════════════════════════════════════════════════════
# 驗收 9:稽核檢視 —— admin 互相看得到;不含內文
# ═══════════════════════════════════════════════════════════════════
def test_admins_see_each_others_queries_without_bodies(app_client_bootstrap, db_session):
    from app.repo import grant_role

    http, transport = app_client_bootstrap
    _login(http, transport)
    _people(db_session)
    _msg(db_session, to=ALICE, subject="SUBJ-SENTINEL-9a", body="BODY-SENTINEL-9a")
    r = http.post(SEARCH, data=_form(_token(http), recipient="Alice",
                                     reason="<b>REASON-9a</b> 依法遵調查"))
    assert r.status_code == 200

    # 第二位管理員登入(先登入建本地列,再授 admin),看得到第一位的查詢
    transport.id_token_extra = {"sub": ADMIN2}
    _login(http, transport)
    grant_role(db_session, ADMIN2, "admin", granted_by="test")
    db_session.commit()
    page = http.get("/inbox/admin/messages/audit")
    assert page.status_code == 200
    assert "&lt;b&gt;REASON-9a&lt;/b&gt;" in page.text, "事由要顯示,而且跳脫"
    assert "u-me" in page.text, "操作者以名冊帳號顯示"
    assert "SUBJ-SENTINEL-9a" not in page.text and "BODY-SENTINEL-9a" not in page.text, "🔴 稽核檢視出現了內容"
    assert page.headers.get("cache-control") == "no-store"


# ═══════════════════════════════════════════════════════════════════
# 驗收 10:入口只給有能力的人
# ═══════════════════════════════════════════════════════════════════
def test_entry_link_only_for_admin(app_client_bootstrap, db_session):
    from app.templating import nav_context

    assert nav_context({"admin"}, active="admin").get("can_audit_messages") is True
    for roles in ({"reader"}, {"sender"}, {"announcer"}, {"reader", "sender", "announcer"}):
        assert nav_context(roles, active="inbox").get("can_audit_messages") is False
    http, _tok = _admin(app_client_bootstrap, db_session)
    page = http.get("/inbox/admin/users")
    assert 'href="/inbox/admin/messages"' in page.text


def test_search_page_states_the_rules(app_client_bootstrap, db_session):
    """表單頁明寫:事由必填、每次查詢留紀錄、所有管理員看得到。"""
    http, _tok = _admin(app_client_bootstrap, db_session)
    page = http.get("/inbox/admin/messages")
    assert page.status_code == 200
    for must in ("事由", "稽核", "所有管理員"):
        assert must in page.text
    assert page.headers.get("cache-control") == "no-store"
