# -*- coding: utf-8 -*-
"""T57:對話傳圖片(二)—— 圖片端點、泡泡顯示、列表「〔圖片〕」、管理員查詢。

計畫:`docs/dev-logs/2026-12-10_T57_對話傳圖片_顯示.md`(驗收 1–5)。
上位:`docs/plans/對話傳圖片計畫書.md` v1.1 §2.3–2.5;憲法 A.3(讀取範圍、對話圖片條、管理員查詢例外)。

🔴 拿不到的情況一律 404(不是 403):不讓人用狀態碼分辨「圖存在但不是你的」與「沒有這張圖」。
🔴 測試圖片一律現造(第三條3)。
"""
from __future__ import annotations

import io
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from tests.test_direct import PEER, SELF_SUB, THIRD, _ready, _seed_thread
from tests.test_message_audit import ADMIN2, ALICE, BOB, _admin, _audits, _msg, _thread
from tests.test_message_audit_t39 import THREAD, _f

HEADERS = {
    "x-content-type-options": "nosniff",
    "content-disposition": "inline",
    "cache-control": "private, max-age=86400, immutable",
}


def _png_bytes(w=40, h=30) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (0, 90, 200)).save(buf, "PNG")
    return buf.getvalue()


def _attach(session, message_id) -> str:
    """直接替一則訊息掛一張圖(測試資料;上傳路徑的守門在 T56)。回傳 image id(str)。"""
    from app.models import MessageImage

    data = _png_bytes()
    img = MessageImage(id=uuid.uuid4(), message_id=message_id, content_type="image/png", data=data,
                       byte_size=len(data), width=40, height=30)
    session.add(img)
    session.commit()
    return str(img.id)


def _first_message(session, tid):
    from sqlalchemy import select

    from app.models import Message

    session.expire_all()
    return session.scalars(select(Message).where(Message.thread_id == tid)
                           .order_by(Message.created_at)).first()


def _setup(app_client, db_session):
    """SELF ↔ PEER 一串;PEER 寄來的第一則(未讀)掛一張圖。"""
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="看圖")
    msg = _first_message(db_session, tid)
    return http, token, tid, msg, _attach(db_session, msg.id)


# ═══════════════════════════════════════════════════════════════════
# 驗收 1–2:參與者端點
# ═══════════════════════════════════════════════════════════════════
def test_participant_gets_image_with_fixed_headers(app_client, db_session):
    http, _tok, tid, _msg_, iid = _setup(app_client, db_session)
    r = http.get(f"/inbox/t/{tid}/img/{iid}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    for k, v in HEADERS.items():
        assert r.headers.get(k) == v, k
    assert r.content == _png_bytes()


def test_viewing_image_does_not_mark_read(app_client, db_session):
    http, _tok, tid, msg, iid = _setup(app_client, db_session)
    assert http.get(f"/inbox/t/{tid}/img/{iid}").status_code == 200
    assert _first_message(db_session, tid).read_at is None


def test_non_participant_gets_404(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    other = _seed_thread(db_session, PEER, THIRD)
    iid = _attach(db_session, _first_message(db_session, other).id)
    r = http.get(f"/inbox/t/{other}/img/{iid}")
    assert r.status_code == 404
    assert "image/png" not in r.headers.get("content-type", "")


def test_image_of_another_thread_is_404(app_client, db_session):
    """我參與的 A 串網址 + 別串(我不在)的圖 id → 404:圖必須屬於網址上那一串。"""
    http, _tok, tid, _m, _iid = _setup(app_client, db_session)
    other = _seed_thread(db_session, PEER, THIRD)
    foreign = _attach(db_session, _first_message(db_session, other).id)
    assert http.get(f"/inbox/t/{tid}/img/{foreign}").status_code == 404


@pytest.mark.parametrize("iid", ["not-a-uuid", str(uuid.uuid4()), "1"])
def test_bad_or_unknown_image_id_is_404(app_client, db_session, iid):
    http, _tok, tid, _m, _i = _setup(app_client, db_session)
    assert http.get(f"/inbox/t/{tid}/img/{iid}").status_code == 404


def test_bad_thread_id_is_404(app_client, db_session):
    http, _tok, _tid, _m, iid = _setup(app_client, db_session)
    assert http.get(f"/inbox/t/nope/img/{iid}").status_code == 404


def test_not_logged_in_is_401(app_client, db_session):
    http, _transport = app_client
    assert http.get(f"/inbox/t/{uuid.uuid4()}/img/{uuid.uuid4()}").status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 驗收 1、4:泡泡顯示(完整頁的對話區、窗)、只有圖片沒有空段落、列表〔圖片〕
# ═══════════════════════════════════════════════════════════════════
def _img_tags(html: str) -> list[str]:
    return re.findall(r'<img[^>]*class="bubble-img"[^>]*>', html)


@pytest.mark.parametrize("path", ["/inbox/dock/t/{tid}", "/inbox/dock/t/{tid}/feed"])
def test_bubbles_show_image(app_client, db_session, path):
    http, _tok, tid, _m, iid = _setup(app_client, db_session)
    r = http.get(path.format(tid=tid))
    assert r.status_code == 200
    tags = _img_tags(r.text)
    assert len(tags) == 1
    src = f"/inbox/t/{tid}/img/{iid}"
    assert f'src="{src}"' in tags[0] and 'alt="圖片"' in tags[0] and 'loading="lazy"' in tags[0]
    assert re.search(rf'<a[^>]+href="{re.escape(src)}"[^>]+target="_blank"[^>]+rel="noopener"', r.text)


def test_image_only_message_has_no_empty_body_and_list_says_image(app_client, db_session):
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": ""},
                  files={"image": ("a.png", _png_bytes(), "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    feed = http.get(f"/inbox/dock/t/{tid}/feed").text
    assert len(_img_tags(feed)) == 1
    assert '<p class="bubble-body"></p>' not in feed
    assert "〔圖片〕" in http.get("/inbox/t/").text
    assert "〔圖片〕" in http.get("/inbox/dock/").text


def test_text_only_bubble_has_no_img(app_client, db_session):
    http, _tok = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="只有字")
    feed = http.get(f"/inbox/dock/t/{tid}/feed").text
    assert "只有字" in feed and _img_tags(feed) == []


# ═══════════════════════════════════════════════════════════════════
# 驗收 3:管理員 —— 只給「這位管理員近 24 小時查過」的那幾則的圖
# ═══════════════════════════════════════════════════════════════════
ADMIN_IMG = "/inbox/admin/messages/img/{iid}"


def _admin_setup(app_client_bootstrap, db_session):
    http, tok = _admin(app_client_bootstrap, db_session)
    ab = _thread(db_session, ALICE, BOB)
    m = _msg(db_session, to=BOB, frm=ALICE, subject="〔圖片〕", body="", thread=ab, days_ago=1)
    return http, tok, m, _attach(db_session, m.id)


def test_admin_gets_image_only_after_viewing_that_conversation(app_client_bootstrap, db_session):
    http, tok, _m, iid = _admin_setup(app_client_bootstrap, db_session)
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 404, "沒查過不能拿 id 直接撈"
    page = http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB))
    assert page.status_code == 200
    src = ADMIN_IMG.format(iid=iid)
    assert re.search(rf'<img[^>]+src="{re.escape(src)}"[^>]+alt="圖片"', page.text)
    before = len(_audits(db_session))
    r = http.get(src)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    for k, v in HEADERS.items():
        assert r.headers.get(k) == v, k
    assert len(_audits(db_session)) == before, "看圖不另寫稽核"


def _audit_row(session, *, actor, ids, hours_ago=0.0):
    from app.models import MessageQueryAudit

    session.add(MessageQueryAudit(actor_sub=actor, reason="x", criteria={"view": "thread"},
                                  result_count=len(ids), message_ids=ids,
                                  queried_at=datetime.now(timezone.utc) - timedelta(hours=hours_ago)))
    session.commit()


def test_admin_cannot_use_another_admins_audit(app_client_bootstrap, db_session):
    http, _tok, m, iid = _admin_setup(app_client_bootstrap, db_session)
    _audit_row(db_session, actor=ADMIN2, ids=[str(m.id)])
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 404


def test_admin_audit_older_than_24h_does_not_count(app_client_bootstrap, db_session):
    from tests.test_message_audit import ME

    http, _tok, m, iid = _admin_setup(app_client_bootstrap, db_session)
    _audit_row(db_session, actor=ME, ids=[str(m.id)], hours_ago=25)
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 404
    _audit_row(db_session, actor=ME, ids=[str(m.id)], hours_ago=23)
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 200


@pytest.mark.parametrize("iid", ["not-a-uuid", str(uuid.uuid4())])
def test_admin_bad_image_id_is_404(app_client_bootstrap, db_session, iid):
    http, _tok, _m, _i = _admin_setup(app_client_bootstrap, db_session)
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 404


def test_non_admin_gets_403_from_admin_image(app_client, db_session):
    http, _tok, _tid, _m, iid = _setup(app_client, db_session)
    assert http.get(ADMIN_IMG.format(iid=iid)).status_code == 403
