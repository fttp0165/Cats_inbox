# -*- coding: utf-8 -*-
"""T53:名字旁的最近活動燈(橘 / 黃)(Q-20261209-1624-2 選 A;憲法 A.1 v1.21)。

計畫段:`docs/dev-logs/2026-12-09_T53_最近活動燈.md`(驗收 1–3)。
🔴 「最近有動作」不是「現在在線」:任何登入中的請求記 `app_user.last_seen_at`(60 秒內只寫一次),5 分鐘內就亮。
🔴 不進 log。
全部是 fixture 假資料(第三條3)。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from tests.conftest import T0
from tests.test_chat_find_t50 import _search, _sidebar
from tests.test_direct import PEER, SELF_SUB, THIRD, _ready, _seed_thread

DOT = 'class="presence-dot"'


def _seen(db_session, sub):
    from app.models import AppUser

    db_session.expire_all()
    u = db_session.get(AppUser, sub)
    return u.last_seen_at if u else None


def _set_seen(db_session, sub, epoch):
    """讓 `sub` 有本地列並設最後活動時間(epoch 秒)。"""
    from app.models import AppUser

    u = db_session.get(AppUser, sub)
    if u is None:
        u = AppUser(sub=sub)
        db_session.add(u)
    u.last_seen_at = datetime.fromtimestamp(epoch, tz=timezone.utc)
    db_session.commit()


def _ts(dt):
    return dt.timestamp() if dt.tzinfo else dt.replace(tzinfo=timezone.utc).timestamp()


# ── 驗收 1:記錄(節流 60 秒)──────────────────────────────────────
def test_request_records_last_seen_throttled(app_client, db_session, clock):
    http, _tok = _ready(app_client, db_session)
    http.get("/inbox/")
    first = _seen(db_session, SELF_SUB)
    assert first is not None and abs(_ts(first) - clock()) < 1
    clock.advance(30)
    http.get("/inbox/")
    assert _ts(_seen(db_session, SELF_SUB)) == _ts(first), "60 秒內不重寫"
    clock.advance(31)
    http.get("/inbox/dock/badge")
    assert abs(_ts(_seen(db_session, SELF_SUB)) - clock()) < 1, "滿 60 秒、徽章請求也算"


# ── 驗收 2:顯示 ────────────────────────────────────────────────
def test_dot_in_heading_and_sidebar_when_peer_active(app_client, db_session, clock):
    http, tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER)
    _set_seen(db_session, PEER, clock() - 120)          # 2 分鐘前
    page = http.get(f"/inbox/t/{tid}").text
    head = re.search(r'<h1 class="page-title chat-peer">.*?</h1>', page, re.S).group(0)
    assert DOT in head, "對話標題要亮"
    row = re.search(rf'<a class="thread-row[^"]*" href="/inbox/t/{tid}".*?</a>', _sidebar(page), re.S).group(0)
    assert DOT in row, "左欄對話列要亮"
    assert 'title="5 分鐘內用過站內信"' in head


def test_dot_on_people_row_and_empty_conversation(app_client, db_session, clock):
    http, tok = _ready(app_client, db_session)
    _set_seen(db_session, THIRD, clock() - 10)
    side = _sidebar(_search(http, tok, "u-third").text)
    assert DOT in side, "「其他人」列要亮"
    page = http.get(f"/inbox/t/to/{THIRD}").text
    head = re.search(r'<h1 class="page-title chat-peer">.*?</h1>', page, re.S).group(0)
    assert DOT in head


def test_no_dot_when_stale_or_never_seen(app_client, db_session, clock):
    http, tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER)
    _set_seen(db_session, PEER, clock() - 301)          # 超過 5 分鐘
    assert DOT not in http.get(f"/inbox/t/{tid}").text
    assert DOT not in http.get(f"/inbox/t/to/{THIRD}").text, "從沒來過不亮"


def test_dock_output_unchanged(app_client, db_session, clock):
    """窗不顯示燈(範圍只寫完整頁;窗的列表輸出一個字不變)。"""
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, SELF_SUB, PEER)
    _set_seen(db_session, PEER, clock() - 10)
    assert DOT not in http.get("/inbox/dock/").text
    assert DOT not in http.get(f"/inbox/dock/t/{tid}").text


# ── 驗收 3:不進 log ────────────────────────────────────────────
def test_last_seen_never_logged(app_client, db_session, clock, capsys):
    http, _tok = _ready(app_client, db_session)
    capsys.readouterr()
    http.get("/inbox/")
    clock.advance(61)
    http.get("/inbox/")
    out = capsys.readouterr()
    assert "last_seen" not in out.out + out.err


# ── 驗收 4:migration 0007 雙向(PG)───────────────────────────────
def test_0007_up_down_up(alembic_cfg, pg_engine):
    """`app_user.last_seen_at`:up 有欄、down 沒欄、再 up 又有(第八條6 的本機演練,也進 CI)。"""
    from alembic import command
    from sqlalchemy import inspect

    def cols():
        return {c["name"] for c in inspect(pg_engine).get_columns("app_user")}

    command.upgrade(alembic_cfg, "head")
    assert "last_seen_at" in cols()
    command.downgrade(alembic_cfg, "0006")
    assert "last_seen_at" not in cols()
    command.upgrade(alembic_cfg, "head")
    assert "last_seen_at" in cols()
