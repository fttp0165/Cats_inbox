# -*- coding: utf-8 -*-
"""T63:訊息查詢人員列表加「訊息數」(Q-20261215-1910 選 A)。

計畫:`docs/dev-logs/2026-12-15_T63_人員列表訊息數.md`(驗收 1–6)。
上位:憲法 A.3 管理員訊息查詢例外 ①②④;`docs/plans/管理員訊息查詢改版計畫書.md` v1.4。

🔴 則數是訊息資訊 → 每次開列表恰寫一列稽核(`view=people`、`message_ids=[]`、筆數 = 列出幾人)。
🔴 這一列**不佔**每小時 30 次額度,也不被額度擋(只揭露則數,不揭露跟誰、內容)。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from tests.test_message_audit import ALICE, BOB, ME, _admin, _audits, _logs, _msg, _thread
from tests.test_message_audit_t39 import AUTO, CAROL, LIST, USER, _carol, _f, _seed_conversations


def _count_of(html: str, sub: str) -> str | None:
    """取某人那一列的「訊息數」格(`data-msg-count` 標在 <td> 上)。"""
    m = re.search(r'<tr data-sub="' + re.escape(sub) + r'">.*?data-msg-count="(\d+)"', html, re.S)
    return m.group(1) if m else None


# 驗收 1:則數正確
def test_counts_are_sent_plus_received_including_system(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    # Alice:寄 ab1 ab3 ac1、收 ab2、系統 1 → 5;Bob:收 ab1 ab3、寄 ab2 bc1 → 4;Carol:收 ac1 bc1 → 2
    r = http.get(LIST)
    assert r.status_code == 200
    assert "訊息數" in r.text
    assert _count_of(r.text, ALICE) == "5"
    assert _count_of(r.text, BOB) == "4"
    assert _count_of(r.text, CAROL) == "2"
    assert _count_of(r.text, ME) == "0"
    # 則數之外仍然沒有任何主旨 / 內文
    assert "BODY-AB-1" not in r.text and "AB-1" not in r.text


# 驗收 2:每次開列表恰一列稽核
def test_each_list_view_writes_exactly_one_audit_row(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _seed_conversations(db_session)
    http.get(LIST)
    a = _audits(db_session)
    assert len(a) == 1
    row = a[0]
    assert row.actor_sub == ME
    assert row.criteria == {"view": "people", "q": "", "dept": ""}
    assert row.message_ids == []
    assert AUTO.match(row.reason)
    n_people = len(re.findall(r'<tr data-sub="', http.get(LIST).text))
    assert _audits(db_session)[-1].result_count == n_people

    http.get(LIST, params={"q": "愛麗"})
    assert _audits(db_session)[-1].criteria == {"view": "people", "q": "愛麗", "dept": ""}
    assert _audits(db_session)[-1].result_count == 1
    http.get(LIST, params={"dept": "新竹"})
    assert _audits(db_session)[-1].criteria["dept"] == "新竹"
    r = http.post(LIST, data=_f(tok), follow_redirects=False)        # 「換一個人」
    assert r.status_code == 200
    assert len(_audits(db_session)) == 5


# 驗收 3:log 只有 sub + 筆數
def test_log_has_no_query_text(app_client_bootstrap, db_session, capsys):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _carol(db_session)
    capsys.readouterr()
    http.get(LIST, params={"q": "愛麗"})
    logs = _logs(capsys)
    q = [x for x in logs if x.get("event") == "messages_queried"]
    assert len(q) == 1 and q[0]["sub"] == ME and q[0]["result_count"] == 1
    assert "愛麗" not in "".join(str(x) for x in logs)


def _fill_quota(db_session, n: int, view: str | None) -> None:
    """造 n 列稽核;view=None → 條件查詢的形狀(criteria 沒有 view 鍵)。"""
    from app.models import MessageQueryAudit

    crit = {"sender": "x"} if view is None else {"view": view}
    db_session.add_all([MessageQueryAudit(actor_sub=ME, queried_at=datetime.now(timezone.utc), reason="x",
                                          criteria=dict(crit), result_count=0, message_ids=[])
                        for _ in range(n)])
    db_session.commit()


# 驗收 4:列表不佔額度、也不被額度擋
def test_list_opens_even_when_quota_is_full(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _fill_quota(db_session, 30, "partners")
    r = http.get(LIST)
    assert r.status_code == 200
    assert _audits(db_session)[-1].criteria["view"] == "people"


def test_list_views_do_not_use_up_the_quota(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    _msg(db_session, to=BOB, frm=ALICE, thread=_thread(db_session, ALICE, BOB))
    _fill_quota(db_session, 29, "partners")
    _fill_quota(db_session, 10, "people")
    r = http.post(USER, data=_f(tok, user=ALICE))
    assert r.status_code == 200                                   # 第 30 次真正的查詢照樣放行


def test_condition_queries_without_view_key_still_count(app_client_bootstrap, db_session):
    """排除 people 時不能把「沒有 view 鍵」的條件查詢一起排掉(SQL:NULL != 'people' 是 NULL)。"""
    http, tok = _admin(app_client_bootstrap, db_session)
    _fill_quota(db_session, 30, None)
    r = http.post(USER, data=_f(tok, user=ALICE))
    assert r.status_code == 429


# 驗收 5:稽核檢視頁看得出這一種
def test_audit_page_describes_people_view(app_client_bootstrap, db_session):
    http, _tok = _admin(app_client_bootstrap, db_session)
    _carol(db_session)
    http.get(LIST, params={"q": "carol"})
    page = http.get("/inbox/admin/messages/audit").text
    assert "看了人員列表(含訊息數)" in page
    assert "找人:carol" in page
    assert "1 人" in page
