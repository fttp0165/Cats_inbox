# -*- coding: utf-8 -*-
"""T16a:人對人資料層 —— 開對話 / 寄信 / 開啟標已讀 / 隱藏 + 收件人驗證 + 速率上限。

計畫:`docs/dev-logs/2026-12-03_T16a_人對人資料層.md`(驗收 1–11;本檔管 2–10,
     1 與 11 的 migration 部分在 `tests/test_schema.py`,要真的 PostgreSQL)。
上位:`docs/plans/人對人站內信計畫書.md` v1.1 §3.1–§3.3、§3.6;憲法 v1.12 A.3 讀取範圍。

🔴 本檔每一支「被拒」的測試都同時斷言**零寫入** —— 只看狀態碼的話,
   「先寫入再丟 400」的實作會讓測試全綠,而那一列下一次查詢就會被端出來。
"""
from __future__ import annotations

import ast
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.conftest import _login

ROOT = Path(__file__).resolve().parent.parent

SELF_SUB = "11111111-2222-3333-4444-555555555555"   # 測試替身簽出的 sub
PEER = "22222222-3333-4444-5555-666666666666"
THIRD = "33333333-4444-5555-6666-777777777777"
GONE = "44444444-5555-6666-7777-888888888888"       # 名冊有,但這一次同步沒看到(present=False)
OFF = "55555555-6666-7777-8888-999999999999"        # 名冊有,平台已停用(enabled=False)
SHARED = "66666666-7777-8888-9999-aaaaaaaaaaaa"     # 共用帳號:可以收
NOBODY = "77777777-8888-9999-aaaa-bbbbbbbbbbbb"     # 名冊沒有這個人


# ─────────────────────────────────────────────────────────────────────
# 共用工具(全部是 fixture 假資料;第三條3)
# ─────────────────────────────────────────────────────────────────────
def _people(session) -> None:
    """名冊:六個人,涵蓋收件人驗證的每一種情況。"""
    from app.models import DirectoryPerson

    session.add_all([
        DirectoryPerson(sub=SELF_SUB, username="u-self"),
        DirectoryPerson(sub=PEER, username="u-peer"),
        DirectoryPerson(sub=THIRD, username="u-third"),
        DirectoryPerson(sub=GONE, username="u-gone", present=False),
        DirectoryPerson(sub=OFF, username="u-off", enabled=False),
        DirectoryPerson(sub=SHARED, username="u-shared", shared=True),
    ])
    session.commit()


def _grant(session, role: str, sub: str = SELF_SUB) -> None:
    from app.repo import grant_role

    grant_role(session, sub, role, granted_by="test")
    session.commit()


def _token(http) -> str:
    """這個 session 的 CSRF token(與模板算繪的是同一個值)。

    ⚠ 不從頁面抓:收件匣只有在有未讀時才有表單,抓頁面會讓測試依賴資料狀態。
    """
    from app.session import SESSION_COOKIE

    store = http.app.state.session_store
    return store.csrf_token(store.unseal(http.cookies.get(SESSION_COOKIE)))


def _ready(app_client, db_session, *, sender: bool = True):
    """登入 + 名冊 + (預設)授 sender。回傳 (http, token)。"""
    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    if sender:
        _grant(db_session, "sender")
    return http, _token(http)


def _counts(db_session) -> dict:
    """三張表的列數 + 已讀數 + 有隱藏的參與者數(「零寫入」用)。"""
    from sqlalchemy import func, select

    from app.models import Message, Thread, ThreadParticipant

    db_session.expire_all()
    return {
        "message": db_session.scalar(select(func.count()).select_from(Message)),
        "thread": db_session.scalar(select(func.count()).select_from(Thread)),
        "participant": db_session.scalar(select(func.count()).select_from(ThreadParticipant)),
        "read": db_session.scalar(select(func.count()).select_from(Message).where(Message.is_read.is_(True))),
        "hidden": db_session.scalar(
            select(func.count()).select_from(ThreadParticipant).where(ThreadParticipant.hidden_at.is_not(None))),
    }


def _seed_thread(db_session, a: str, b: str, body: str = "第一則"):
    """以資料層函式開一串(a 寄給 b);回傳 thread_id。"""
    from app import direct

    thread, _msg = direct.start_thread(db_session, sender_sub=a, recipient_sub=b, body=body)
    db_session.commit()
    return thread.id


def _start(http, token, recipient=PEER, body="你好", **extra):
    return http.post("/inbox/t/start",
                     data={"csrf_token": token, "recipient": recipient, "body": body, **extra},
                     follow_redirects=False)


# ═══════════════════════════════════════════════════════════════════
# 驗收 2:同兩人永遠同一串
# ═══════════════════════════════════════════════════════════════════
def test_start_creates_thread_message_and_two_participants(app_client, db_session):
    """開對話:303 到 `/inbox/t/{id}`;一串、兩位參與者、一則訊息(寄件人 = token 的 sub)。"""
    from sqlalchemy import select

    from app.models import Message, Thread

    http, token = _ready(app_client, db_session)
    r = _start(http, token, body="第一行主旨\n第二行內容")
    assert r.status_code == 303, r.text[:300]

    db_session.expire_all()
    thread = db_session.scalar(select(Thread))
    assert r.headers["location"] == f"/inbox/t/{thread.id}"
    assert thread.kind == "direct"
    assert thread.pair_key == ":".join(sorted([SELF_SUB, PEER]))
    assert thread.created_by_sub == SELF_SUB

    msg = db_session.scalar(select(Message))
    assert (msg.category, msg.sender_sub, msg.recipient_sub, msg.thread_id) == ("direct", SELF_SUB, PEER, thread.id)
    assert msg.source_app is None and msg.action_url is None
    assert msg.subject == "第一行主旨", "主旨 = 內文第一行"
    assert msg.body == "第一行主旨\n第二行內容"
    assert _counts(db_session)["participant"] == 2


def test_second_start_by_either_side_reuses_the_same_thread(app_client, db_session):
    """🔴 同兩人第二次開對話(任一方發起)→ 同一串;`thread` 只有一列。"""
    from sqlalchemy import select

    from app.models import Thread

    http, token = _ready(app_client, db_session)
    first = _start(http, token).headers["location"]
    second = _start(http, token, body="再一則").headers["location"]
    assert first == second

    # 對方從他那一邊開 → 仍是同一串
    from app import direct

    thread, _ = direct.start_thread(db_session, sender_sub=PEER, recipient_sub=SELF_SUB, body="回你")
    db_session.commit()
    assert f"/inbox/t/{thread.id}" == first
    c = _counts(db_session)
    assert (c["thread"], c["participant"], c["message"]) == (1, 2, 3)
    assert db_session.scalar(select(Thread)).created_by_sub == SELF_SUB, "開串的人不因對方回覆而改變"


def test_send_in_thread_appends_and_redirects(app_client, db_session):
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "回覆"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/inbox/t/{tid}"
    from sqlalchemy import select

    from app.models import Message

    db_session.expire_all()
    mine = db_session.scalars(select(Message).where(Message.sender_sub == SELF_SUB)).all()
    assert [(m.recipient_sub, m.thread_id, m.body) for m in mine] == [(PEER, tid, "回覆")]


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:非參與者 → 404,零寫入
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("action", ["send", "hide"])
def test_non_participant_gets_404_and_nothing_is_written(app_client, db_session, action):
    """🔴 別人的對話:寄 / 隱藏 → 404(不是 403:不讓人用狀態碼探出對話串存在),零寫入。"""
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, THIRD)
    before = _counts(db_session)
    r = http.post(f"/inbox/t/{tid}/{action}", data={"csrf_token": token, "body": "插話"}, follow_redirects=False)
    assert r.status_code == 404, r.text[:200]
    assert _counts(db_session) == before


@pytest.mark.parametrize("bad_id", ["not-a-uuid", str(uuid.UUID(int=0)), "1' OR '1'='1"])
@pytest.mark.parametrize("action", ["send", "hide"])
def test_unknown_or_malformed_thread_id_is_404_not_422(app_client, db_session, action, bad_id):
    """id 格式不對、不存在 → 同樣 404(不是 422:格式錯與不存在不該分得出來)。"""
    http, token = _ready(app_client, db_session)
    before = _counts(db_session)
    r = http.post(f"/inbox/t/{bad_id}/{action}", data={"csrf_token": token, "body": "x"}, follow_redirects=False)
    assert r.status_code == 404
    assert _counts(db_session) == before


def test_open_thread_refuses_non_participant(db_session):
    """資料層:非參與者開不到別人的對話(T16c 的頁面會直接用這個函式)。"""
    from app import direct
    from app.validation import NotFound

    _people(db_session)
    tid = _seed_thread(db_session, PEER, THIRD)
    with pytest.raises(NotFound):
        direct.open_thread(db_session, thread_id=str(tid), sub=SELF_SUB)
    db_session.rollback()
    assert _counts(db_session)["read"] == 0, "🔴 非參與者開啟後有訊息被標已讀"


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:寄件人一律取 token
# ═══════════════════════════════════════════════════════════════════
def test_send_endpoints_have_no_sender_parameter():
    """🔴 AST 守門:`app/routes_direct.py` 每一個端點的參數名都不得含 `sender`、`from`、`author`。

    有這個參數 = 寄件人可以由前端指定 = 任何人可以冒名寄信(本專案紅線「`sender_sub` 一律取 token」)。
    同 T14a 推送 API 的做法:看簽章,不看行為 —— 行為測試只能證明「這一次」沒採信。
    """
    path = ROOT / "app" / "routes_direct.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    endpoints = [
        fn for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        and any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "post" for d in fn.decorator_list)
    ]
    assert len(endpoints) >= 3, f"只找到 {len(endpoints)} 個 POST 端點 —— 掃描可能壞了"
    bad = []
    for fn in endpoints:
        for a in [*fn.args.args, *fn.args.kwonlyargs]:
            if any(w in a.arg.lower() for w in ("sender", "from", "author")):
                bad.append(f"{fn.name}({a.arg})")
        # Form(alias="sender_sub") 這種借名也擋
        for node in ast.walk(fn):
            if isinstance(node, ast.keyword) and node.arg == "alias" and isinstance(node.value, ast.Constant):
                if any(w in str(node.value.value).lower() for w in ("sender", "from", "author")):
                    bad.append(f"{fn.name}(alias={node.value.value})")
    assert not bad, f"🔴 寄信端點出現寄件人參數:{bad}"


@pytest.mark.parametrize("where", ["start", "send"])
def test_form_field_sender_sub_is_ignored(app_client, db_session, where):
    """表單多塞 `sender_sub=別人` → 存的仍是 token 的 `sub`。"""
    from sqlalchemy import select

    from app.models import Message

    http, token = _ready(app_client, db_session)
    if where == "start":
        r = _start(http, token, sender_sub=THIRD)
    else:
        tid = _seed_thread(db_session, PEER, SELF_SUB)
        r = http.post(f"/inbox/t/{tid}/send",
                      data={"csrf_token": token, "body": "x", "sender_sub": THIRD}, follow_redirects=False)
    assert r.status_code == 303
    db_session.expire_all()
    assert THIRD not in {m.sender_sub for m in db_session.scalars(select(Message))}


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:收件人驗證 —— 四種情況逐字相同
# ═══════════════════════════════════════════════════════════════════
def test_unavailable_recipients_get_one_identical_answer(app_client, db_session):
    """🔴 自己 / 已停用 / 不在名冊上(present=False)/ 不存在 → 400 `recipient_not_available`,body 逐字相同、零寫入。

    逐字相同:回應若說「此人已停用」,寄信表單就成了「查某人離職了沒」的工具。
    """
    http, token = _ready(app_client, db_session)
    before = _counts(db_session)
    bodies = set()
    for who in (SELF_SUB, OFF, GONE, NOBODY):
        r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": who, "body": "你好"},
                      headers={"accept": "application/json"}, follow_redirects=False)
        assert r.status_code == 400, f"{who}: {r.status_code}"
        assert r.json() == {"error": "recipient_not_available"}
        bodies.add(r.content)
    assert len(bodies) == 1
    assert _counts(db_session) == before


def test_shared_account_can_receive(app_client, db_session):
    """共用帳號**可以收**(計畫書 §3.3;不能寄是 T16b 的自動授與規則)。"""
    http, token = _ready(app_client, db_session)
    assert _start(http, token, recipient=SHARED).status_code == 303


def test_reply_revalidates_recipient(app_client, db_session):
    """舊對話在對方停用後仍在,但寄信時重驗 → 400,零寫入。"""
    from app.models import DirectoryPerson

    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    db_session.get(DirectoryPerson, PEER).enabled = False
    db_session.commit()
    before = _counts(db_session)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "還在嗎"},
                  headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (400, {"error": "recipient_not_available"})
    assert _counts(db_session) == before


def test_browser_gets_an_error_page_for_unavailable_recipient(app_client, db_session):
    """瀏覽器拿到錯誤頁(不是裸 JSON),文案不說是哪一種情況。"""
    http, token = _ready(app_client, db_session)
    r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": OFF, "body": "x"},
                  headers={"accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 400
    assert "<html" in r.text
    for leak in ("停用", "離職", "名冊"):
        assert leak not in r.text.split("<main", 1)[1], f"🔴 錯誤頁洩漏了收件人狀態({leak})"


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:速率上限(以資料庫計數)
# ═══════════════════════════════════════════════════════════════════
def _bulk_threads(db_session, n: int, *, ago: timedelta, by: str = SELF_SUB) -> None:
    """直接造 n 串由 `by` 開的對話(建立時間 = 現在 − ago)。"""
    from app.models import Thread

    when = datetime.now(timezone.utc) - ago
    for i in range(n):
        db_session.add(Thread(kind="direct", pair_key=f"{by}:fake-{ago.total_seconds()}-{i}",
                              created_by_sub=by, created_at=when))
    db_session.commit()


def _bulk_messages(db_session, n: int, *, ago: timedelta, by: str = SELF_SUB) -> None:
    """直接造 n 則 `by` 寄出的訊息(掛在一串假對話上)。"""
    from app.models import Message, Thread, ThreadParticipant

    when = datetime.now(timezone.utc) - ago
    t = Thread(kind="direct", pair_key=f"{by}:bulk-{ago.total_seconds()}", created_by_sub=THIRD,
               created_at=when - timedelta(days=1))
    db_session.add(t)
    db_session.flush()
    db_session.add_all([ThreadParticipant(thread_id=t.id, sub=by), ThreadParticipant(thread_id=t.id, sub=THIRD)])
    for _ in range(n):
        db_session.add(Message(recipient_sub=THIRD, sender_sub=by, category="direct", subject="s",
                               body="b", thread_id=t.id, created_at=when))
    db_session.commit()


def test_eleventh_new_thread_in_an_hour_is_429(app_client, db_session, capsys):
    """🔴 一小時內第 11 則**新對話** → 429;一小時前的不算;log 只有事件名、sub、reason。"""
    http, token = _ready(app_client, db_session)
    _bulk_threads(db_session, 9, ago=timedelta(minutes=10))
    _bulk_threads(db_session, 5, ago=timedelta(hours=2))      # 一小時前的不算
    assert _start(http, token, recipient=PEER).status_code == 303   # 第 10 則
    before = _counts(db_session)
    capsys.readouterr()
    r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": THIRD, "body": "x"},
                  headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"})
    assert _counts(db_session) == before

    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    hit = [x for x in lines if x.get("event") == "rate_limited"]
    assert len(hit) == 1
    assert set(hit[0]) == {"ts", "event", "sub", "reason"}
    assert (hit[0]["sub"], hit[0]["reason"]) == (SELF_SUB, "new_threads")


def test_existing_thread_is_not_a_new_thread_for_the_limit(app_client, db_session):
    """已有的對話不算「新對話」:新對話額度用完,仍可在舊對話裡寄。"""
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    _bulk_threads(db_session, 10, ago=timedelta(minutes=5))
    assert _start(http, token, recipient=PEER).status_code == 303
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "x"}, follow_redirects=False)
    assert r.status_code == 303


@pytest.mark.parametrize("where", ["start", "send"])
def test_sixty_first_message_in_an_hour_is_429(app_client, db_session, where):
    """🔴 一小時內第 61 則**訊息** → 429(開對話與回覆共用同一個額度);一小時前的不算。"""
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    _bulk_messages(db_session, 59, ago=timedelta(minutes=30))
    _bulk_messages(db_session, 30, ago=timedelta(minutes=61))
    ok = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "第 60 則"}, follow_redirects=False)
    assert ok.status_code == 303
    before = _counts(db_session)
    if where == "start":
        r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": PEER, "body": "x"},
                      headers={"accept": "application/json"}, follow_redirects=False)
    else:
        r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "x"},
                      headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (429, {"error": "rate_limited"})
    assert _counts(db_session) == before


def test_browser_gets_an_error_page_for_rate_limit(app_client, db_session):
    http, token = _ready(app_client, db_session)
    _bulk_threads(db_session, 10, ago=timedelta(minutes=1))
    r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": PEER, "body": "x"},
                  headers={"accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 429
    assert "<html" in r.text and "每小時" in r.text


# ═══════════════════════════════════════════════════════════════════
# 驗收 7:能力 —— sender 停用 403、reader 不能寄但能隱藏
# ═══════════════════════════════════════════════════════════════════
def test_reader_without_sender_cannot_send_but_can_hide(app_client, db_session):
    http, token = _ready(app_client, db_session, sender=False)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    before = _counts(db_session)
    assert _start(http, token).status_code == 403
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "x"}, follow_redirects=False)
    assert r.status_code == 403
    assert _counts(db_session) == before
    r = http.post(f"/inbox/t/{tid}/hide", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert _counts(db_session)["hidden"] == 1


def test_disabled_sender_role_gets_403(app_client, db_session):
    """🔴 五條件 (2):`sender` 被後台停用 → 開對話 / 寄信 403,零寫入。"""
    from app.repo import set_role_enabled

    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    set_role_enabled(db_session, SELF_SUB, "sender", enabled=False)
    db_session.commit()
    before = _counts(db_session)
    assert _start(http, token).status_code == 403
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "x"}, follow_redirects=False)
    assert r.status_code == 403
    assert _counts(db_session) == before


def test_capability_is_checked_before_csrf(app_client, db_session):
    """相依順序:沒有 `send_message` 時,即使 CSRF 也錯,拿到的是 `forbidden` 不是 `csrf_failed`。"""
    http, _token_ = _ready(app_client, db_session, sender=False)
    r = http.post("/inbox/t/start", data={"csrf_token": "wrong", "recipient": PEER, "body": "x"},
                  headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (403, {"error": "forbidden"})


def test_not_logged_in_is_401(app_client, db_session):
    http, _transport = app_client
    for path in ("/inbox/t/start", f"/inbox/t/{uuid.uuid4()}/send", f"/inbox/t/{uuid.uuid4()}/hide"):
        r = http.post(path, data={"body": "x"}, headers={"accept": "application/json"}, follow_redirects=False)
        assert r.status_code == 401, path


# ═══════════════════════════════════════════════════════════════════
# 驗收 8:內文
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("body,code", [
    ("看起來是‮abc.exe", "invalid_characters"),   # RLO
    ("隔離⁦x⁩", "invalid_characters"),        # LRI … PDI
    ("零寬​空白", "invalid_characters"),
    ("零寬‍Joiner", "invalid_characters"),
    ("﻿BOM", "invalid_characters"),
    ("NUL\x00", "invalid_characters"),
    ("   \n  ", "empty_field"),
    ("", "empty_field"),
    ("字" * 2001, "field_too_long"),
])
def test_bad_body_is_400_and_nothing_is_written(app_client, db_session, body, code):
    http, token = _ready(app_client, db_session)
    before = _counts(db_session)
    r = http.post("/inbox/t/start", data={"csrf_token": token, "recipient": PEER, "body": body},
                  headers={"accept": "application/json"}, follow_redirects=False)
    assert (r.status_code, r.json()) == (400, {"error": code})
    assert _counts(db_session) == before


def test_body_of_exactly_2000_chars_is_accepted(app_client, db_session):
    http, token = _ready(app_client, db_session)
    assert _start(http, token, body="字" * 2000).status_code == 303


def test_strip_invisible_removes_both_kinds():
    from app.direct import strip_invisible

    assert strip_invisible("王‮小​明⁦﻿") == "王小明"
    assert strip_invisible("Normal Name") == "Normal Name"
    assert strip_invisible(None) == ""


@pytest.mark.parametrize("body,subject", [
    ("單行", "單行"),
    ("第一行\n第二行", "第一行"),
    ("\n\n  空行之後  \n下一行", "空行之後"),
    ("長" * 61, "長" * 60 + "…"),
    ("長" * 60, "長" * 60),
])
def test_subject_is_first_line_of_body(body, subject):
    from app.direct import subject_from_body

    assert subject_from_body(body) == subject


# ═══════════════════════════════════════════════════════════════════
# 驗收 9:開啟對話只標「寄給我的」已讀;舊 → 新、最多 50 則
# ═══════════════════════════════════════════════════════════════════
def test_open_marks_only_messages_sent_to_me(db_session):
    from sqlalchemy import select

    from app import direct
    from app.models import Message

    _people(db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="給我 1")
    direct.send_in_thread(db_session, thread_id=str(tid), sender_sub=SELF_SUB, body="我寄的")
    direct.send_in_thread(db_session, thread_id=str(tid), sender_sub=PEER, body="給我 2")
    db_session.commit()

    _thread, msgs = direct.open_thread(db_session, thread_id=str(tid), sub=SELF_SUB)
    db_session.commit()
    assert [m.body for m in msgs] == ["給我 1", "我寄的", "給我 2"], "舊 → 新"

    db_session.expire_all()
    state = {m.body: m.is_read for m in db_session.scalars(select(Message))}
    assert state == {"給我 1": True, "給我 2": True, "我寄的": False}, (
        "🔴 我寄出的那則被標成已讀 —— 那是**對方**的未讀,開啟的人不是收件人"
    )


def test_open_returns_last_50_oldest_first(db_session):
    from app import direct

    _people(db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="m00")
    from app.models import Message

    base = datetime.now(timezone.utc) - timedelta(hours=3)
    for i in range(1, 60):
        db_session.add(Message(recipient_sub=SELF_SUB, sender_sub=PEER, category="direct", subject="s",
                               body=f"m{i:02d}", thread_id=tid, created_at=base + timedelta(seconds=i)))
    db_session.commit()
    _t, msgs = direct.open_thread(db_session, thread_id=str(tid), sub=SELF_SUB)
    # m01–m59 在三小時前、m00 是剛剛 → 最後 50 則 = m11…m59 + m00,舊的在前
    assert [m.body for m in msgs] == [f"m{i:02d}" for i in range(11, 60)] + ["m00"]


# ═══════════════════════════════════════════════════════════════════
# 驗收 10:隱藏只影響本人;新訊息到就回來
# ═══════════════════════════════════════════════════════════════════
def test_hide_only_affects_me_and_new_message_brings_it_back(app_client, db_session):
    from app import direct

    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.post(f"/inbox/t/{tid}/hide", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/inbox/t/"

    db_session.expire_all()
    assert [t["id"] for t in direct.list_threads(db_session, sub=SELF_SUB)] == []
    assert [t["id"] for t in direct.list_threads(db_session, sub=PEER)] == [tid], "🔴 隱藏影響到對方"

    direct.send_in_thread(db_session, thread_id=str(tid), sender_sub=PEER, body="還在嗎")
    db_session.commit()
    assert [t["id"] for t in direct.list_threads(db_session, sub=SELF_SUB)] == [tid], "新訊息到 → 我的列表又出現"


def test_list_threads_is_newest_first_with_unread_counts(db_session):
    """對話列表:最近有訊息的在上;每串帶對方的 sub 與我的未讀數(T16c 的列表直接用)。"""
    from app import direct

    _people(db_session)
    t1 = _seed_thread(db_session, PEER, SELF_SUB, body="舊的")
    t2 = _seed_thread(db_session, SELF_SUB, THIRD, body="新的")
    rows = direct.list_threads(db_session, sub=SELF_SUB)
    assert [(r["id"], r["other_sub"], r["unread"]) for r in rows] == [(t2, THIRD, 0), (t1, PEER, 1)]


# ═══════════════════════════════════════════════════════════════════
# log:內文與主旨不進 log;事件與欄位照計畫
# ═══════════════════════════════════════════════════════════════════
def test_logs_have_ids_only(app_client, db_session, capsys):
    http, token = _ready(app_client, db_session)
    capsys.readouterr()
    loc = _start(http, token, body="祕密內容 XYZZY").headers["location"]
    tid = loc.rsplit("/", 1)[1]
    http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "第二則 PLUGH"}, follow_redirects=False)
    http.post(f"/inbox/t/{tid}/hide", data={"csrf_token": token}, follow_redirects=False)
    out = capsys.readouterr().out
    assert "XYZZY" not in out and "PLUGH" not in out, "🔴 訊息內容進了 log"
    events = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    by = {e["event"]: e for e in events if e["event"] in ("thread_started", "message_sent", "thread_hidden")}
    assert set(by) == {"thread_started", "message_sent", "thread_hidden"}
    assert set(by["thread_started"]) == {"ts", "event", "thread_id", "sub", "recipient_sub"}
    assert (by["thread_started"]["sub"], by["thread_started"]["recipient_sub"]) == (SELF_SUB, PEER)
    assert set(by["thread_hidden"]) == {"ts", "event", "thread_id", "sub"}


# ═══════════════════════════════════════════════════════════════════
# 補洞:`test_csrf.py` 的列舉只看端點簽章上的 Form 欄位,而 hide 沒有 —— 在這裡單獨驗
# ═══════════════════════════════════════════════════════════════════
def test_hide_without_csrf_is_403_and_nothing_changes(app_client, db_session):
    http, _token_ = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.post(f"/inbox/t/{tid}/hide", data={}, headers={"accept": "application/json"},
                  follow_redirects=False)
    assert (r.status_code, r.json()) == (403, {"error": "csrf_failed"})
    assert _counts(db_session)["hidden"] == 0


def test_model_and_migration_share_the_same_shape_check():
    """`ck_message_direct_shape`:model(SQLite 測試用)與 migration `0005`(正式環境)必須是同一段 SQL。

    🔴 `test_models_match_migration_schema` 只比欄位與 nullable,**不比 CHECK** —— 兩邊寫得不一樣時,
       應用層測試(SQLite + create_all)擋的與正式資料庫擋的會是兩套規則,而兩邊各自都是綠的。
    """
    import importlib.util

    from app.models import MESSAGE_SHAPE_SQL

    spec = importlib.util.spec_from_file_location(
        "mig0005", ROOT / "alembic" / "versions" / "0005_direct_threads.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._SHAPE == MESSAGE_SHAPE_SQL
