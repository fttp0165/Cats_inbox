# -*- coding: utf-8 -*-
"""T16d:濫用控制與反向測試 —— 能力列舉、`sender` 停用、訊息查詢額度、log 哨兵全面版。

計畫:`docs/dev-logs/2026-12-03_T16d_濫用控制與反向測試.md`(驗收 3–6;1–2 的 CSRF 列舉在 `tests/test_csrf.py`)。
上位:`docs/plans/人對人站內信計畫書.md` §3.2(五條件 2、3、4)、§3.6、§3.7;憲法 v1.12 A.3。

🔴 本檔的守門都是**列舉式**:逐支寫的反向測試涵蓋不到下一支新路由(T16c 的 `/dock/*` 就是一例),
   而漏了保護的路由沒有任何症狀 —— 它照樣回 200,只是誰都能打。
"""
from __future__ import annotations

import inspect
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import params as fastapi_params

from tests.conftest import _login, iter_routes
from tests.test_direct import NOBODY, PEER, SELF_SUB, THIRD, _grant, _people, _seed_thread, _token

ME = SELF_SUB
SEARCH = "/inbox/admin/messages/search"
TAIPEI = timezone(timedelta(hours=8))


# ─────────────────────────────────────────────────────────────────────
# 共用工具
# ─────────────────────────────────────────────────────────────────────
def _capability_of(fn, depth: int = 0) -> str | None:
    """沿著 `Depends` 往下找 `require_capability` 產生的守門(它帶 `capability` 屬性)。"""
    cap = getattr(fn, "capability", None)
    if cap:
        return cap
    if depth > 4:
        return None
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return None
    for p in params.values():
        d = p.default
        if isinstance(d, fastapi_params.Depends) and d.dependency is not None:
            found = _capability_of(d.dependency, depth + 1)
            if found:
                return found
    return None


def _guarded_routes(app) -> list[tuple[str, str, str, list[str]]]:
    """[(method, path, capability, [Form 欄位]), ...] —— 每一支由 `require_capability` 擋的路由。"""
    out = []
    for path, methods, endpoint in iter_routes(app):
        if endpoint is None:
            continue
        cap = _capability_of(endpoint)
        if not cap:
            continue
        fields = [n for n, p in inspect.signature(endpoint).parameters.items()
                  if isinstance(p.default, fastapi_params.Form)]
        for m in sorted(methods & {"GET", "POST"}):
            out.append((m, path, cap, fields))
    return out


def _table_counts(db_session) -> dict[str, int]:
    """**全部**資料表的列數(「零寫入」用;不挑表,新表自動涵蓋)。"""
    from sqlalchemy import func, select

    from app.models import Base

    db_session.expire_all()
    return {t.name: db_session.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}


def _set_roles(db_session, roles, *, disabled=()) -> None:
    """把 ME 的角色列整批換掉(`disabled` 的那幾個以停用的列存在)。"""
    from sqlalchemy import delete

    from app.models import UserRole
    from app.repo import grant_role, set_role_enabled

    db_session.execute(delete(UserRole).where(UserRole.sub == ME))
    db_session.commit()
    for r in (*roles, *disabled):
        grant_role(db_session, ME, r, granted_by="test")
    for r in disabled:
        set_role_enabled(db_session, ME, r, enabled=False)
    db_session.commit()


def _hit(http, method, path, fields, token):
    """以有效 CSRF 打一支路由(路徑參數代隨機 UUID)。

    🔴 帶**有效** token:守門被拿掉時,請求會一路進到處理函式,狀態碼就不是 403 —— 測試才紅得起來。
    """
    url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
    headers = {"accept": "application/json"}
    if method == "GET":
        return http.get(url, headers=headers, follow_redirects=False)
    data = {f: "x" for f in fields if f != "csrf_token"}
    data["csrf_token"] = token
    return http.post(url, data=data, headers=headers, follow_redirects=False)


def _logs_text(capsys, caplog) -> str:
    out = capsys.readouterr()
    return out.out + out.err + "\n".join(r.getMessage() for r in caplog.records)


def _events(text: str) -> list[dict]:
    return [json.loads(x) for x in text.splitlines() if x.startswith("{")]


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:能力列舉 —— 缺該能力 → 403 + 全部資料表零寫入
# ═══════════════════════════════════════════════════════════════════
def test_every_capability_route_denies_whoever_lacks_it_and_writes_nothing(app_client, db_session):
    """每一支 `require_capability` 路由:登入一個**只缺這個能力**的人 → 403、全部資料表筆數不變。

    🔴 「只缺這個能力」= 身上有所有**不授予**它的角色 —— 403 就只能來自這一個能力,
       不是因為別的能力剛好也沒有(同 `test_csrf.py` 給全部角色的理由)。
    """
    from app.authz import ALL_ROLES, has_capability

    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    token = _token(http)

    routes = _guarded_routes(http.app)
    paths = {p for _m, p, _c, _f in routes}
    assert len(routes) >= 20, f"🔴 只列舉到 {len(routes)} 支 —— 列舉退化了?{sorted(paths)}"
    # T50:完整頁的寫信頁拿掉,點人開對話的 `/t/to/{sub}` 接手(同樣要 send_message)
    for must in ("/inbox/dock/start", "/inbox/announcements/new", SEARCH, "/inbox/t/to/{peer_sub}"):
        assert must in paths, f"🔴 {must} 沒被列舉到"

    for cap in sorted({c for _m, _p, c, _f in routes}):
        _set_roles(db_session, [r for r in ALL_ROLES if not has_capability([r], cap)])
        for method, path, c, fields in routes:
            if c != cap:
                continue
            before = _table_counts(db_session)
            r = _hit(http, method, path, fields, token)
            assert r.status_code == 403, f"🔴 {method} {path} 缺 {cap} 卻得到 {r.status_code}:{r.text[:150]}"
            if r.headers.get("content-type", "").startswith("application/json"):
                assert r.json().get("error") == "forbidden", f"{method} {path}:{r.json()}"
            assert _table_counts(db_session) == before, f"🔴 {method} {path} 回 403 之前寫了資料"


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:`sender` 停用(列還在)→ 每一支要寄信能力的路由 403(五條件 2)
# ═══════════════════════════════════════════════════════════════════
def test_disabled_sender_row_blocks_every_send_route(app_client, db_session):
    from app.authz import CAP_SEND_MESSAGE

    http, transport = app_client
    _login(http, transport)
    _people(db_session)
    token = _token(http)
    _set_roles(db_session, ["reader", "announcer", "admin"], disabled=["sender"])

    send_routes = [(m, p, f) for m, p, c, f in _guarded_routes(http.app) if c == CAP_SEND_MESSAGE]
    assert {p for _m, p, _f in send_routes} >= {
        "/inbox/t/to/{peer_sub}", "/inbox/t/start", "/inbox/t/{thread_id}/send",
        "/inbox/dock/new", "/inbox/dock/start", "/inbox/dock/t/{thread_id}/send",
    }, sorted(p for _m, p, _f in send_routes)
    for method, path, fields in send_routes:
        before = _table_counts(db_session)
        r = _hit(http, method, path, fields, token)
        assert r.status_code == 403, f"🔴 sender 停用,{method} {path} 卻得到 {r.status_code}"
        assert _table_counts(db_session) == before


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:訊息查詢額度 —— 每位管理員滾動一小時 30 次成功的查詢
# ═══════════════════════════════════════════════════════════════════
def _day(days_ago: int) -> str:
    return (datetime.now(TAIPEI) - timedelta(days=days_ago)).date().isoformat()


def _qform(token: str, **over) -> dict:
    data = {"csrf_token": token, "reason": "依法遵調查單 2026-001 查閱", "sender": "", "recipient": "u-peer",
            "keyword": "", "category": "all", "date_from": _day(30), "date_to": _day(0)}
    data.update(over)
    return data


def _seed_audits(db_session, n: int, *, actor: str = ME, minutes_ago: int = 10) -> None:
    """直接寫 n 列稽核(測試 fixture;`app/` 裡唯一構造稽核列的仍是 `record_query`)。"""
    from app.models import MessageQueryAudit

    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    db_session.add_all([MessageQueryAudit(actor_sub=actor, queried_at=at, reason="既有的查詢紀錄十字",
                                          criteria={}, result_count=0, message_ids=[]) for _ in range(n)])
    db_session.commit()


def _audit_count(db_session) -> int:
    from sqlalchemy import func, select

    from app.models import MessageQueryAudit

    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(MessageQueryAudit))


def _admin(app_client_bootstrap, db_session):
    http, transport = app_client_bootstrap
    _login(http, transport)
    _people(db_session)
    return http, _token(http)


def test_thirty_first_query_in_an_hour_is_429_without_audit(app_client_bootstrap, db_session, capsys):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_audits(db_session, 29)
    assert http.post(SEARCH, data=_qform(tok)).status_code == 200, "第 30 次還可以"
    before = _audit_count(db_session)
    capsys.readouterr()
    r = http.post(SEARCH, data=_qform(tok), headers={"accept": "application/json"})
    assert r.status_code == 429, r.text[:200]
    assert r.json().get("error") == "rate_limited"
    assert _audit_count(db_session) == before, "🔴 被拒的查詢不得寫稽核(它什麼都沒看到)"
    ev = [e for e in _events(capsys.readouterr().out) if e.get("event") == "rate_limited"]
    assert len(ev) == 1
    assert set(ev[0]) - {"ts", "event", "level"} == {"sub", "reason"}, ev[0]
    assert (ev[0]["sub"], ev[0]["reason"]) == (ME, "message_queries")


def test_browser_gets_an_error_page_for_query_limit(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_audits(db_session, 30)
    r = http.post(SEARCH, data=_qform(tok), headers={"accept": "text/html"})
    assert r.status_code == 429
    assert "查詢太頻繁" in r.text
    assert "寄送" not in r.text, "查詢的額度不是寄信的額度,訊息不能沿用「寄送太頻繁」"


def test_queries_older_than_an_hour_and_other_admins_do_not_count(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_audits(db_session, 30, minutes_ago=61)
    _seed_audits(db_session, 30, actor=PEER)
    assert http.post(SEARCH, data=_qform(tok)).status_code == 200


def test_rejected_queries_do_not_use_up_the_quota(app_client_bootstrap, db_session):
    """400 的查詢沒有稽核列 → 不佔額度(與寄信額度 T16a 同一個規則)。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_audits(db_session, 29)
    # T55:事由改自動寫,不再有「事由太短 → 400」;改用缺期間當第一種被拒
    assert http.post(SEARCH, data=_qform(tok, date_from="")).status_code == 400
    # ⚠ 不用 NOBODY:UUID 形狀的值原樣當 sub 查(名冊已沒有的人也要查得到,T16f),不會 400
    assert http.post(SEARCH, data=_qform(tok, recipient="u-nobody")).status_code == 400
    assert http.post(SEARCH, data=_qform(tok)).status_code == 200, "前兩次被拒的不算"
    assert http.post(SEARCH, data=_qform(tok)).status_code == 429


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:log 哨兵全面版(計畫書驗收 15)
# ═══════════════════════════════════════════════════════════════════
S = "哨兵Q9x7"


def test_sentinel_in_names_queries_bodies_and_reasons_never_reaches_any_log(
        app_client_bootstrap, db_session, capsys, caplog, monkeypatch):
    """同一個哨兵放進姓名、找人查詢、內文(正常與錯誤路徑)、收件人欄位、查詢事由與關鍵字;
    完整頁與窗各走一次 → stdout、stderr、`logging` 都沒有它。

    🔴 同時斷言各事件**確實發生了** —— 否則「什麼都沒 log」也會讓這支測試綠。
    """
    import logging

    from app import direct
    from app.models import DirectoryPerson

    caplog.set_level(logging.DEBUG)
    http, tok = _admin(app_client_bootstrap, db_session)
    _grant(db_session, "sender")
    peer = db_session.get(DirectoryPerson, PEER)
    peer.name_zh, peer.name = f"王{S}", f"Wang {S}"
    db_session.commit()
    inbound = _seed_thread(db_session, PEER, ME, body=f"對方寄來{S}")
    capsys.readouterr()
    caplog.clear()

    def post(path, **data):
        return http.post(path, data={"csrf_token": tok, **data}, follow_redirects=False)

    # 找人(完整頁左欄搜尋 —— T50 起含「其他人」—— + 窗)
    assert post("/inbox/t/", q=S).status_code == 200
    assert post("/inbox/dock/new", q=S).status_code == 200
    # 開對話、回覆(完整頁 + 窗)
    r = post("/inbox/t/start", recipient=PEER, body=f"第一則{S}")
    assert r.status_code == 303, r.text[:200]
    assert post("/inbox/dock/start", recipient=THIRD, body=f"窗的第一則{S}").status_code == 303
    assert post(f"/inbox/t/{inbound}/send", body=f"回覆{S}").status_code == 303
    assert post(f"/inbox/dock/t/{inbound}/send", body=f"窗回覆{S}").status_code == 303
    # 錯誤路徑:收件人不存在 / 是哨兵字串、內文過長、內文含控制字元
    assert post("/inbox/t/start", recipient=NOBODY, body=f"給沒有的人{S}").status_code == 400
    assert post("/inbox/t/start", recipient=S, body=f"收件人是哨兵{S}").status_code == 400
    assert post("/inbox/t/start", recipient=PEER, body=S * 400).status_code == 400
    assert post("/inbox/dock/start", recipient=PEER, body=f"控制字元\x07{S}").status_code == 400
    # 額度 429
    monkeypatch.setattr(direct, "MESSAGES_PER_HOUR", 1)
    assert post(f"/inbox/t/{inbound}/send", body=f"太快了{S}").status_code == 429
    # 畫面(姓名在這些頁上算繪)
    for path in ("/inbox/", "/inbox/t/", f"/inbox/t/{inbound}", "/inbox/dock/", f"/inbox/dock/t/{inbound}",
                 "/inbox/dock/badge"):
        assert http.get(path).status_code == 200, path
    # 管理員查詢:事由與關鍵字
    assert post(SEARCH, **{k: v for k, v in _qform(tok, reason=f"調查事由{S}足十字", keyword=S).items()
                           if k != "csrf_token"}).status_code == 200
    # 隱藏
    assert post(f"/inbox/t/{inbound}/hide").status_code == 303

    text = _logs_text(capsys, caplog)
    assert S not in text, "🔴 哨兵進了 log:" + next(ln for ln in text.splitlines() if S in ln)
    for frag in ("Q9x7", "Wang", "王"):
        assert frag not in text, f"🔴 {frag!r} 進了 log"
    got = {e.get("event") for e in _events(text)}
    need = {"thread_started", "message_sent", "recipient_rejected", "rate_limited", "messages_queried", "thread_hidden"}
    assert need <= got, f"🔴 這些事件沒有出現(測試本身可能空過):{sorted(need - got)}"
