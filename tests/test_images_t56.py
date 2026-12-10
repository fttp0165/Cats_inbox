# -*- coding: utf-8 -*-
"""T56:對話傳圖片(一)—— 上傳、重新編碼、存進 `message_image`、每人每天 50 張。

計畫:`docs/dev-logs/2026-12-10_T56_對話傳圖片_上傳與重新編碼.md`(驗收 1–9)。
上位:`docs/plans/對話傳圖片計畫書.md` v1.1 §2.1–2.2、§2.6、§6;憲法 A.3(v1.23 對話圖片條)。

🔴 每一支「被拒」的測試都同時斷言 `message` 與 `message_image` **零寫入**:
   計畫書 §2.2「任何一步失敗 → 整則訊息不寫入」—— 字到了圖沒到,收件人看到的是另一件事。
🔴 測試圖片一律在測試裡現造(第三條3:不放任何真實照片)。
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from tests.test_direct import PEER, SELF_SUB, THIRD, _ready, _seed_thread

FILENAME = "secret-case-ABC123.jpg"      # log 哨兵:原始檔名不得出現在任何地方
MAKE = "SecretCam-9000"                  # log / 存檔哨兵:EXIF 的相機型號


# ── 測試圖片 ───────────────────────────────────────────────────────
def _jpeg(w=300, h=100, *, orientation: int | None = None, gps: bool = False) -> bytes:
    img = Image.new("RGB", (w, h), (200, 30, 30))
    img.paste((30, 30, 200), (0, 0, w // 3, h))          # 左邊一條藍,方便確認方向
    exif = Image.Exif()
    exif[0x010F] = MAKE                                    # Make
    if orientation:
        exif[0x0112] = orientation                         # Orientation
    if gps:
        exif[0x8825] = {1: "N", 2: (25.0, 2.0, 3.0), 3: "E", 4: (121.0, 30.0, 0.0)}
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _png(w=120, h=80, *, alpha=True) -> bytes:
    img = Image.new("RGBA" if alpha else "RGB", (w, h), (0, 128, 0, 100) if alpha else (0, 128, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _webp(w=120, h=80) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 10, 10)).save(buf, "WEBP")
    return buf.getvalue()


def _gif() -> bytes:
    buf = io.BytesIO()
    Image.new("P", (20, 20)).save(buf, "GIF")
    return buf.getvalue()


def _huge_pixels() -> bytes:
    """> 40 MP(8000 × 5001),但檔案很小:解壓縮炸彈的形狀。"""
    buf = io.BytesIO()
    Image.new("1", (8000, 5001)).save(buf, "PNG")
    return buf.getvalue()


# ── 小工具 ─────────────────────────────────────────────────────────
def _send(http, token, tid, *, image: bytes | None, body: str = "", name: str = FILENAME,
          ctype: str = "image/jpeg", where: str = "t"):
    files = {"image": (name, image, ctype)} if image is not None else None
    return http.post(f"/inbox/{where}/{tid}/send", data={"csrf_token": token, "body": body},
                     files=files, follow_redirects=False)


def _rows(db_session):
    from sqlalchemy import func, select

    from app.models import Message, MessageImage

    db_session.expire_all()
    return (db_session.scalar(select(func.count()).select_from(Message).where(Message.sender_sub == SELF_SUB)),
            db_session.scalar(select(func.count()).select_from(MessageImage)))


def _stored(db_session):
    from sqlalchemy import select

    from app.models import Message, MessageImage

    db_session.expire_all()
    return db_session.execute(
        select(Message, MessageImage).join(MessageImage, MessageImage.message_id == Message.id)
        .where(Message.sender_sub == SELF_SUB)).one()


def _setup(app_client, db_session):
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    return http, token, tid


# ═══════════════════════════════════════════════════════════════════
# 驗收 1–3:存進去的是重新編碼過的、沒有 EXIF、方向轉正、縮圖、格式
# ═══════════════════════════════════════════════════════════════════
def test_jpeg_is_reencoded_without_exif_or_gps(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    raw = _jpeg(gps=True)
    r = _send(http, token, tid, image=raw, body="看這張")
    assert r.status_code == 303
    msg, img = _stored(db_session)
    assert msg.body == "看這張" and msg.recipient_sub == PEER
    assert img.content_type == "image/jpeg" and img.scan_status == "not_scanned"
    assert img.data != raw and img.byte_size == len(img.data)
    assert MAKE.encode() not in img.data
    stored = Image.open(io.BytesIO(img.data))
    assert stored.format == "JPEG" and (stored.width, stored.height) == (img.width, img.height) == (300, 100)
    assert dict(stored.getexif()) == {}                     # 含 GPS 的整個 EXIF 都沒了


def test_exif_orientation_is_applied_then_dropped(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    assert _send(http, token, tid, image=_jpeg(300, 100, orientation=6)).status_code == 303
    _msg, img = _stored(db_session)
    assert (img.width, img.height) == (100, 300)            # 轉了 90°
    assert dict(Image.open(io.BytesIO(img.data)).getexif()) == {}


def test_long_side_is_scaled_to_2048(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    assert _send(http, token, tid, image=_jpeg(3000, 1000)).status_code == 303
    _msg, img = _stored(db_session)
    assert img.width == 2048 and img.height == 683


def test_png_with_alpha_stays_png(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    assert _send(http, token, tid, image=_png(), name="a.png", ctype="image/png").status_code == 303
    _msg, img = _stored(db_session)
    assert img.content_type == "image/png" and Image.open(io.BytesIO(img.data)).format == "PNG"


@pytest.mark.parametrize("raw,name", [(_png(alpha=False), "b.png"), (_webp(), "c.webp")], ids=["png", "webp"])
def test_opaque_png_and_webp_become_jpeg(app_client, db_session, raw, name):
    http, token, tid = _setup(app_client, db_session)
    assert _send(http, token, tid, image=raw, name=name, ctype="image/webp").status_code == 303
    _msg, img = _stored(db_session)
    assert img.content_type == "image/jpeg" and Image.open(io.BytesIO(img.data)).format == "JPEG"


def test_dock_reply_accepts_image_too(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    r = _send(http, token, tid, image=_jpeg(), where="dock/t")
    assert r.status_code == 303 and r.headers["location"] == f"/inbox/dock/t/{tid}"
    assert _rows(db_session) == (1, 1)


# ═══════════════════════════════════════════════════════════════════
# 驗收 4:不是圖片、壞檔、太大 → 400,零寫入
# ═══════════════════════════════════════════════════════════════════
BAD = {
    "html_as_jpg": (b"<html><script>alert(1)</script></html>", "x.jpg", "image/jpeg", "bad_image"),
    "svg": (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "x.svg",
            "image/svg+xml", "bad_image"),
    "pdf": (b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF", "x.png", "image/png", "bad_image"),
    "gif": (_gif(), "x.gif", "image/gif", "bad_image"),
    "truncated_jpeg": (_jpeg(400, 400)[:300], "x.jpg", "image/jpeg", "bad_image"),
    "over_10mb": (b"\xff\xd8\xff" + b"\0" * (10 * 1024 * 1024), "x.jpg", "image/jpeg", "image_too_large"),
    "over_40mp": (_huge_pixels(), "x.png", "image/png", "image_too_large"),
}


@pytest.mark.parametrize("case", list(BAD))
def test_bad_upload_is_400_and_nothing_is_written(app_client, db_session, case, capsys):
    http, token, tid = _setup(app_client, db_session)
    raw, name, ctype, code = BAD[case]
    capsys.readouterr()
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "附一張"},
                  files={"image": (name, raw, ctype)}, follow_redirects=False,
                  headers={"accept": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"] == code
    assert _rows(db_session) == (0, 0)                      # 文字也沒寫進去
    out = capsys.readouterr()
    assert '"image_rejected"' in out.out + out.err and code in out.out + out.err


# ═══════════════════════════════════════════════════════════════════
# 驗收 5:近 24 小時第 51 張 → 429
# ═══════════════════════════════════════════════════════════════════
def _bulk_images(db_session, n: int, *, ago: timedelta) -> None:
    """直接造 n 則 SELF 寄出、各帶一張圖的訊息。"""
    from app.models import Message, MessageImage, Thread, ThreadParticipant

    when = datetime.now(timezone.utc) - ago
    t = Thread(kind="direct", pair_key=f"{SELF_SUB}:img-{ago.total_seconds()}", created_by_sub=SELF_SUB,
               created_at=when - timedelta(days=1))
    db_session.add(t)
    db_session.flush()
    db_session.add_all([ThreadParticipant(thread_id=t.id, sub=SELF_SUB), ThreadParticipant(thread_id=t.id, sub=THIRD)])
    for _ in range(n):
        m = Message(recipient_sub=THIRD, sender_sub=SELF_SUB, category="direct", subject="〔圖片〕",
                    body="", thread_id=t.id, created_at=when)
        db_session.add(m)
        db_session.flush()
        db_session.add(MessageImage(message_id=m.id, content_type="image/jpeg", data=b"x", byte_size=1,
                                    width=1, height=1, created_at=when))
    db_session.commit()


def test_fifty_first_image_in_a_day_is_429(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    _bulk_images(db_session, 50, ago=timedelta(hours=23))
    before = _rows(db_session)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": ""},
                  files={"image": (FILENAME, _jpeg(), "image/jpeg")}, follow_redirects=False,
                  headers={"accept": "application/json"})
    assert r.status_code == 429
    assert _rows(db_session) == before
    # 純文字訊息不受圖片額度影響
    assert _send(http, token, tid, image=None, body="只有字").status_code == 303


def test_images_older_than_a_day_do_not_count(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    _bulk_images(db_session, 50, ago=timedelta(hours=25))
    assert _send(http, token, tid, image=_jpeg()).status_code == 303


# ═══════════════════════════════════════════════════════════════════
# 驗收 6:有圖時內文可以空白;沒圖時照舊必填
# ═══════════════════════════════════════════════════════════════════
def test_image_only_message_has_placeholder_subject(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    assert _send(http, token, tid, image=_jpeg(), body="  ").status_code == 303
    msg, _img = _stored(db_session)
    assert msg.body == "" and msg.subject == "〔圖片〕"


def test_blank_body_without_image_is_still_400(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": " "},
                  follow_redirects=False, headers={"accept": "application/json"})
    assert r.status_code == 400 and _rows(db_session) == (0, 0)


def test_non_participant_gets_404_before_image_is_looked_at(app_client, db_session):
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, THIRD)             # 我不在這一串
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": ""},
                  files={"image": (FILENAME, b"not an image", "image/jpeg")}, follow_redirects=False,
                  headers={"accept": "application/json"})
    assert r.status_code == 404


# ═══════════════════════════════════════════════════════════════════
# 驗收 7:log 只有 id、sub、大小;檔名與 EXIF 不進 log
# ═══════════════════════════════════════════════════════════════════
def test_log_has_no_filename_or_metadata(app_client, db_session, capsys):
    http, token, tid = _setup(app_client, db_session)
    capsys.readouterr()
    assert _send(http, token, tid, image=_jpeg(gps=True), body="看這張").status_code == 303
    out = capsys.readouterr()
    text = out.out + out.err
    assert '"image_stored"' in text and '"byte_size"' in text
    for leak in (FILENAME, "secret-case", MAKE, "看這張"):
        assert leak not in text


def test_reply_form_is_multipart_with_one_image_field(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    for path in (f"/inbox/t/{tid}", f"/inbox/dock/t/{tid}"):
        page = http.get(path).text
        assert 'enctype="multipart/form-data"' in page
        assert page.count('type="file"') == 1 and 'name="image"' in page
        assert 'accept="image/jpeg,image/png,image/webp"' in page


# ═══════════════════════════════════════════════════════════════════
# 驗收 8:migration 0008 雙向(PG)
# ═══════════════════════════════════════════════════════════════════
def test_0008_up_down_up(alembic_cfg, pg_engine):
    from alembic import command
    from sqlalchemy import inspect

    def has():
        return "message_image" in inspect(pg_engine).get_table_names()

    command.upgrade(alembic_cfg, "head")
    assert has()
    command.downgrade(alembic_cfg, "0007")
    assert not has()
    command.upgrade(alembic_cfg, "head")
    assert has()


# ═══════════════════════════════════════════════════════════════════
# 瀏覽器看到的錯誤頁:說清楚「這則沒有送出」
# ═══════════════════════════════════════════════════════════════════
def test_browser_gets_clear_error_page_for_bad_image(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": "附一張"},
                  files={"image": ("x.svg", BAD["svg"][0], "image/svg+xml")}, follow_redirects=False,
                  headers={"accept": "text/html"})
    assert r.status_code == 400
    assert "圖片格式不支援或已損壞" in r.text and "沒有送出" in r.text


def test_browser_gets_image_quota_text_not_the_hourly_one(app_client, db_session):
    http, token, tid = _setup(app_client, db_session)
    _bulk_images(db_session, 50, ago=timedelta(hours=1))
    r = http.post(f"/inbox/t/{tid}/send", data={"csrf_token": token, "body": ""},
                  files={"image": (FILENAME, _jpeg(), "image/jpeg")}, follow_redirects=False,
                  headers={"accept": "text/html"})
    assert r.status_code == 429 and "50 張" in r.text and "每小時最多開 10 個" not in r.text
