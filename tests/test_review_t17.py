# -*- coding: utf-8 -*-
"""T17:獨立安全複驗確認的問題 —— 紅測試先行(第三條1)。

計畫:`docs/dev-logs/2026-12-03_T17_安全複驗與發v0.2.0.md`〈複驗回來後的處置〉#1–#7。
每一支對應處置表的一列;攻擊手法取自複驗者在暫存區跑過的測試,改寫成「修好之後應有的樣子」。

⚠ #2(額度並發)與 #7(`0005` downgrade)要真的 PostgreSQL:沒有 `INBOX_TEST_DB_URL` 時 **skip**,
  不是 pass(「沒跑」不得與「跑過且綠」長得一樣)。
"""
from __future__ import annotations

import ast
import json
import os
import sys
import unicodedata
import urllib.parse

import pytest

from tests.conftest import ROOT, _login
from tests.test_direct import PEER, SELF_SUB, _grant, _token

HTML = {"accept": "text/html"}
CALLBACK = "/inbox/oidc/callback/"
SENTINEL = "哨兵T17q8"

pg = pytest.mark.skipif(
    not os.getenv("INBOX_TEST_DB_URL"),
    reason="需要真的 PostgreSQL:設 INBOX_TEST_DB_URL 後才跑(見 tests/pg_local.sh)",
)


def _q(location: str) -> dict:
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(location).query).items()}


def _events(out: str, name: str) -> list[dict]:
    rows = [json.loads(ln) for ln in out.splitlines() if ln.startswith("{")]
    return [r for r in rows if r.get("event") == name]


def _set_cookies(resp) -> list[str]:
    return resp.headers.get_list("set-cookie")


def _sets(resp, name: str) -> bool:
    """這個回應**種下**(不是刪掉)名為 name 的 cookie 嗎。"""
    for h in _set_cookies(resp):
        if h.startswith(f"{name}=") and "Max-Age=0" not in h and not h.startswith(f'{name}=""'):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════
# #5 IdP 的 `error` 參數不得原樣進 log(共通紅線:log 只放固定代碼)
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("state", ["s.forged", "plain-forged"], ids=["silent", "login"])
def test_idp_error_value_is_not_logged_or_echoed_verbatim(app_client, capsys, state):
    http, _transport = app_client
    capsys.readouterr()
    r = http.get(CALLBACK, params={"state": state, "error": SENTINEL + "王小明" + "A" * 500},
                 headers=HTML, follow_redirects=False)
    out = capsys.readouterr().out
    assert SENTINEL not in out, "🔴 使用者可控的 error 值原樣進了 log"
    assert SENTINEL not in r.text, "🔴 使用者可控的 error 值原樣回彈到頁面"
    logged = _events(out, "oidc_callback_idp_error")
    assert logged and all(e["error"] == "other" for e in logged), logged


def test_known_idp_error_code_is_still_logged(app_client, capsys):
    """已知代碼照記 —— 維運要分得出「沒登入」與「被拒」。"""
    http, _transport = app_client
    capsys.readouterr()
    http.get(CALLBACK, params={"state": "s.forged", "error": "login_required"}, follow_redirects=False)
    logged = _events(capsys.readouterr().out, "oidc_callback_idp_error")
    assert [e["error"] for e in logged] == ["login_required"]


# ═══════════════════════════════════════════════════════════════════
# #6 非 ASCII 的 state 不得 500
# ═══════════════════════════════════════════════════════════════════
def test_non_ascii_state_on_silent_callback_gives_up_instead_of_500(app_client):
    http, _transport = app_client
    r = http.get("/inbox/dock/", headers=HTML, follow_redirects=False)      # 起一筆靜默交易
    assert r.status_code == 302
    r = http.get(CALLBACK, params={"state": "s.é", "code": "x"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/inbox/dock/"), r.status_code


def test_non_ascii_state_on_login_callback_is_400(app_client):
    http, _transport = app_client
    assert http.get("/inbox/oidc/login", follow_redirects=False).status_code == 302
    r = http.get(CALLBACK, params={"state": "é", "code": "x"}, headers=HTML, follow_redirects=False)
    assert r.status_code == 400, r.status_code


# ═══════════════════════════════════════════════════════════════════
# #3 看不見的字:全部 `Cf` + 看起來是空白的字
# ═══════════════════════════════════════════════════════════════════
INVISIBLE_SAMPLES = [
    "‎", "‏", "؜",            # LRM / RLM / ALM(雙向標記)
    "⁠", "⁡", "⁤",            # word joiner、不可見運算子
    " ", " ",                      # 行 / 段分隔
    "\U000e0041", "\U000e007f",              # 標籤字元
    "­",                                # soft hyphen
    "ㅤ", "ᅟ", "ᅠ", "ﾠ",  # 韓文填充字(Lo,但畫面上是空白)
    "⠀",                                # 點字空白
]


@pytest.mark.parametrize("ch", INVISIBLE_SAMPLES, ids=lambda c: f"U+{ord(c):04X}")
def test_body_rejects_and_names_strip_invisible_characters(ch):
    from app.direct import strip_invisible, validate_body
    from app.validation import BadRequest

    with pytest.raises(BadRequest) as exc:
        validate_body("你好" + ch + "世界")
    assert exc.value.code == "invalid_characters"
    assert strip_invisible("王" + ch + "小明") == "王小明"


@pytest.mark.parametrize("ch", INVISIBLE_SAMPLES, ids=lambda c: f"U+{ord(c):04X}")
def test_reason_made_of_invisible_characters_is_refused(ch):
    from app.message_audit import validate_reason
    from app.validation import BadRequest

    with pytest.raises(BadRequest):
        validate_reason(ch * 12)


def test_reason_minimum_counts_visible_characters():
    """事由「至少 10 字」數的是**看得到的字**:空白撐出來的長度不算。"""
    from app.message_audit import validate_reason
    from app.validation import BadRequest

    with pytest.raises(BadRequest) as exc:
        validate_reason("一 二 三 四 五 六 七 八 九")          # 17 個字元,9 個字
    assert exc.value.code == "reason_required"
    assert validate_reason("依法遵調查單第 12 號") == "依法遵調查單第 12 號"   # 10 個非空白字


def test_every_format_character_is_treated_as_invisible():
    """守門:執行環境 `unicodedata` 裡**每一個** `Cf` 都要被擋(換 Python 版本、Unicode 新增字元時會紅)。"""
    from app.direct import _INVISIBLE

    missing = [f"U+{c:04X}" for c in range(sys.maxunicode + 1)
               if unicodedata.category(chr(c)) == "Cf" and not _INVISIBLE.fullmatch(chr(c))]
    assert not missing, f"漏掉的 Cf:{missing[:20]}(共 {len(missing)})"


def test_ordinary_text_still_passes():
    from app.direct import validate_body

    text = "請於 12/5(四)前回覆。謝謝!😀 Ａｂｃ —— 「OK」\n第二行\t縮排"
    assert validate_body(text) == text


# ═══════════════════════════════════════════════════════════════════
# #1 共用帳號只收不寄:角色列本身要說實話
# ═══════════════════════════════════════════════════════════════════
def _send_routes(app):
    from app.authz import CAP_SEND_MESSAGE
    from tests.test_abuse_controls import _guarded_routes

    return [r for r in _guarded_routes(app) if r[2] == CAP_SEND_MESSAGE]


def _sender_row(db_session, sub: str = SELF_SUB):
    from sqlalchemy import select

    from app.models import UserRole

    db_session.expire_all()
    return db_session.scalar(select(UserRole).where(UserRole.sub == sub, UserRole.role == "sender"))


def test_shared_account_loses_sender_on_login_and_cannot_send(app_client, db_session):
    """0.1.8 時代逐人授給共用帳號的 `sender`:下一次登入就停掉,每一支寄信路由都 403。"""
    from sqlalchemy import func, select

    from app.models import DirectoryPerson, Message
    from app.repo import create_user_for_pre_grant
    from tests.test_abuse_controls import _hit

    http, transport = app_client
    db_session.add_all([DirectoryPerson(sub=SELF_SUB, username="u-self", shared=True),
                        DirectoryPerson(sub=PEER, username="u-peer")])
    create_user_for_pre_grant(db_session, SELF_SUB)
    db_session.commit()
    _grant(db_session, "sender")                       # 舊版後台逐人授的那一列
    _login(http, transport)

    row = _sender_row(db_session)
    assert row is not None and row.enabled is False, "🔴 共用帳號登入後 sender 仍啟用"

    token = _token(http)
    routes = _send_routes(http.app)
    assert len(routes) >= 5, routes
    for method, path, _cap, fields in routes:
        r = _hit(http, method, path, fields, token)
        assert r.status_code == 403, f"{method} {path} → {r.status_code}"
    assert db_session.scalar(select(func.count()).select_from(Message)) == 0

    page = http.get("/inbox/", headers=HTML)
    assert page.status_code == 200, "讀自己的信照常"
    assert 'href="/inbox/t/new"' not in page.text, "導覽列仍給共用帳號「寫信」"


def test_directory_commit_disables_sender_of_accounts_now_shared(app_client_bootstrap, clock, db_session):
    """複驗的情境:先以一般帳號自動拿到 `sender`,之後名冊把他標成共用 → 寫入名冊的同一個交易就停掉。"""
    from app.repo import create_user_for_pre_grant, grant_role
    from tests.test_directory import P_SHARED, _admin, _commit, _payload, _sync_to_preview

    create_user_for_pre_grant(db_session, P_SHARED)
    grant_role(db_session, P_SHARED, "sender", granted_by="auto_sender")
    db_session.commit()

    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    assert _commit(http).status_code == 303
    row = _sender_row(db_session, P_SHARED)
    assert row is not None and row.enabled is False, "🔴 名冊標成共用之後 sender 仍啟用"


def test_admin_cannot_grant_sender_to_shared_account_one_by_one(app_client_bootstrap, clock, db_session):
    from tests.test_directory import P_SHARED, _admin, _commit, _payload, _sync_to_preview
    from tests.test_directory import _grant as admin_grant

    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _payload())
    _commit(http)
    r = admin_grant(http, P_SHARED, "sender")
    assert r.status_code == 400 and r.json() == {"error": "shared_account_not_allowed"}, r.text[:200]
    assert _sender_row(db_session, P_SHARED) is None


def test_ordinary_account_keeps_auto_sender(app_client, db_session):
    """反向:名冊上的一般帳號照舊自動拿到 `sender`(修法不得把全員可寄一起關掉)。"""
    from app.models import DirectoryPerson

    http, transport = app_client
    db_session.add(DirectoryPerson(sub=SELF_SUB, username="u-self"))
    db_session.commit()
    _login(http, transport)
    row = _sender_row(db_session)
    assert row is not None and row.enabled is True


# ═══════════════════════════════════════════════════════════════════
# #4 同時兩個靜默登入不得互相踢掉;對不上的 callback 不得吃掉別人的交易
# ═══════════════════════════════════════════════════════════════════
def _silent_start(http, path: str) -> dict:
    r = http.get(path, headers=HTML, follow_redirects=False)
    assert r.status_code == 302, (path, r.status_code)
    return _q(r.headers["location"])


def _silent_finish(http, transport, q: dict):
    transport.next_nonce = q["nonce"]
    return http.get(CALLBACK, params={"code": "a-valid-code", "state": q["state"]}, follow_redirects=False)


def test_two_silent_logins_at_once_both_succeed(app_client):
    from app.session import QUIET_COOKIE, SESSION_COOKIE

    http, transport = app_client
    q1 = _silent_start(http, "/inbox/dock/badge")       # 徽章
    q2 = _silent_start(http, "/inbox/dock/")            # 面板(或另一個分頁)
    a = _silent_finish(http, transport, q1)
    b = _silent_finish(http, transport, q2)
    for resp, want in ((a, "/inbox/dock/badge"), (b, "/inbox/dock/")):
        assert resp.status_code == 302 and resp.headers["location"] == want, (resp.status_code, resp.headers)
        assert _sets(resp, SESSION_COOKIE), f"{want}:沒有建立 session —— 被另一個靜默登入踢掉了"
        assert not _sets(resp, QUIET_COOKIE), f"{want}:種了安靜 cookie"


def test_failed_silent_login_clears_its_own_slot(app_client):
    """放棄時刪的是**自己那一槽**(突變 M13:刪成舊的單一名稱時,用過的交易 cookie 會一直留到過期)。"""
    from app.silent_login import tx_cookie_name

    http, _transport = app_client
    q = _silent_start(http, "/inbox/dock/")
    r = http.get(CALLBACK, params={"state": q["state"], "error": "login_required"}, follow_redirects=False)
    assert r.status_code == 302
    name = tx_cookie_name(q["state"])
    assert any(h.startswith(f"{name}=") and ("Max-Age=0" in h or h.startswith(f'{name}=""'))
               for h in _set_cookies(r)), _set_cookies(r)


def test_forged_silent_callback_does_not_consume_a_pending_login(app_client):
    from app.session import SESSION_COOKIE

    http, transport = app_client
    q = _silent_start(http, "/inbox/dock/")
    forged = http.get(CALLBACK, params={"state": "s.forged", "error": "login_required"}, follow_redirects=False)
    assert forged.status_code == 302
    real = _silent_finish(http, transport, q)
    assert real.status_code == 302 and real.headers["location"] == "/inbox/dock/"
    assert _sets(real, SESSION_COOKIE), "🔴 對不上的 callback 吃掉了進行中的靜默登入"


# ═══════════════════════════════════════════════════════════════════
# #2 額度:PostgreSQL 上計數前以 sub 取交易鎖(並發不得各自通過計數)
# ═══════════════════════════════════════════════════════════════════
_A = "11111111-2222-3333-4444-555555555555"
_B = "22222222-3333-4444-5555-666666666666"


@pg
@pytest.mark.parametrize("which", ["send", "query"])
def test_rate_check_serializes_per_sub_on_postgres(alembic_cfg, pg_engine, which):
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    from app import direct, message_audit

    command.upgrade(alembic_cfg, "head")

    def check(s, sub):
        if which == "send":
            direct._check_rate(s, sub=sub, new_thread=True)
        else:
            message_audit.check_query_rate(s, actor_sub=sub)

    with Session(pg_engine) as s1, Session(pg_engine) as s2:
        check(s1, _A)                                   # s1 的交易沒結束 → 鎖還在
        s2.execute(text("SET LOCAL lock_timeout = '300ms'"))
        check(s2, _B)                                   # 別人不受影響
        with pytest.raises(OperationalError):
            check(s2, _A)                               # 🔴 同一個人要等 s1 寫完
        s2.rollback()
        s1.rollback()                                   # s1 結束 → 放鎖
        s2.execute(text("SET LOCAL lock_timeout = '300ms'"))
        check(s2, _A)
        s2.rollback()


# ═══════════════════════════════════════════════════════════════════
# #7 `0005` 的 downgrade:有私訊或稽核列就拒絕執行
# ═══════════════════════════════════════════════════════════════════
@pg
@pytest.mark.parametrize("seed", ["direct", "audit"])
def test_0005_downgrade_refuses_once_it_would_lose_data(alembic_cfg, pg_engine, seed):
    from alembic import command
    from sqlalchemy import inspect, text

    from tests.test_schema import _INSERT_AUDIT, _INSERT_MSG, _insert_thread_sql

    # T35b:起點寫死 `0005`,不用 head —— 本支測的是 `0005` 的 downgrade 守門。
    #   head 變成 `0006` 之後,`downgrade 0004` 會先過 `0006` 再在 `0005` 中止,整批在同一個交易裡回滾,
    #   版本停在 `0006`(下方「版本仍是 0005」的斷言因此紅)。改的是起點,斷言一字未動。
    command.upgrade(alembic_cfg, "0005")
    with pg_engine.begin() as conn:
        if seed == "direct":
            tid = _insert_thread_sql(conn)
            conn.execute(text(_INSERT_MSG), {"to": _B, "frm": _A, "cat": "direct", "url": None,
                                             "src": None, "tid": tid})
        else:
            conn.execute(text(_INSERT_AUDIT))
    with pytest.raises(Exception, match="0005"):
        command.downgrade(alembic_cfg, "0004")
    tables = set(inspect(pg_engine).get_table_names())
    assert {"thread", "thread_participant", "message_query_audit"} <= tables, sorted(tables)
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0005"


# ═══════════════════════════════════════════════════════════════════
# 源碼守門:錯誤代碼白名單不被繞過
# ═══════════════════════════════════════════════════════════════════
def test_callback_never_logs_the_raw_error_parameter():
    """`routes_auth.py` 裡 `log_event(..., error=error)` 不得再出現(要經白名單)。"""
    tree = ast.parse((ROOT / "app" / "routes_auth.py").read_text(encoding="utf-8"))
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("log_event", "LoginFailed"):
            for kw in node.keywords:
                if isinstance(kw.value, ast.Name) and kw.value.id == "error":
                    bad.append(node.lineno)
            for arg in node.args:
                if isinstance(arg, ast.Name) and arg.id == "error":
                    bad.append(node.lineno)
    assert not bad, f"routes_auth.py 第 {bad} 行把原始 error 參數交出去"
