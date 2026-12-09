# -*- coding: utf-8 -*-
"""T55:管理員訊息查詢的事由改由系統自動記錄(Q-20261209-1636 選 A;憲法 A.3 ① v1.22)。

計畫:`docs/dev-logs/2026-12-09_T55_查詢事由自動記錄.md`(驗收 1–4)。
🔴 事由**一律由伺服器產生**:`YYYY-MM-DD HH:MM 管理員 <帳號> 查閱`(台北時間);表單送來的 reason 一律忽略。
🔴 事由現在含帳號 —— 更不能進 log(A.3 ②)。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re

from tests.test_message_audit import ALICE, BOB, ME, _admin, _audits
from tests.test_message_audit_t39 import ADV, LIST, THREAD, USER, _seed_conversations

AUTO = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} 管理員 u-me 查閱$")


def test_steps_work_without_reason_and_audit_gets_auto_text(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    r1 = http.post(USER, data={"csrf_token": tok, "user": ALICE})
    assert r1.status_code == 200, r1.text[:300]
    r2 = http.post(THREAD, data={"csrf_token": tok, "user": ALICE, "peer": BOB})
    assert r2.status_code == 200 and "BODY-AB-2" in r2.text
    rows = _audits(db_session)
    assert len(rows) == 2
    for a in rows:
        assert a.actor_sub == ME
        assert AUTO.match(a.reason), a.reason


def test_client_reason_is_ignored(app_client_bootstrap, db_session):
    """🔴 稽核上的字不能由被稽核的人決定(同 sender_sub 不採信前端)。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    http.post(USER, data={"csrf_token": tok, "user": ALICE, "reason": "FORGED-REASON 隨便寫寫寫寫"})
    http.post(THREAD, data={"csrf_token": tok, "user": ALICE, "peer": BOB, "reason": "短"})
    rows = _audits(db_session)
    assert len(rows) == 2
    for a in rows:
        assert "FORGED" not in a.reason and AUTO.match(a.reason), a.reason


def test_advanced_search_without_reason(app_client_bootstrap, db_session):
    from datetime import date, timedelta

    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    today = date.today()
    r = http.post("/inbox/admin/messages/search", data={
        "csrf_token": tok, "recipient": "Alice", "category": "all",
        "date_from": (today - timedelta(days=29)).isoformat(), "date_to": today.isoformat()})
    assert r.status_code == 200, r.text[:300]
    rows = _audits(db_session)
    assert len(rows) == 1 and AUTO.match(rows[0].reason)


def test_pages_have_no_reason_field(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    pages = [http.get(LIST).text, http.get(ADV).text,
             http.post(USER, data={"csrf_token": tok, "user": ALICE}).text,
             http.post(THREAD, data={"csrf_token": tok, "user": ALICE, "peer": BOB}).text]
    for html in pages:
        assert 'name="reason"' not in html
        assert "事由(必填)" not in html and "事由必填" not in html


def test_auto_reason_not_in_logs(app_client_bootstrap, db_session, capsys):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    capsys.readouterr()
    http.post(USER, data={"csrf_token": tok, "user": ALICE})
    out = capsys.readouterr()
    text = out.out + out.err
    assert "u-me" not in text and "查閱" not in text, "🔴 事由(含帳號)進了 log"
