# -*- coding: utf-8 -*-
"""T58:對話傳圖片(三)—— 安全複驗(計畫書 §6 補角度)+ Chromium 1280px。

計畫:`docs/dev-logs/2026-12-11_T58_對話傳圖片_安全複驗.md`。
上位:`docs/plans/對話傳圖片計畫書.md` §6;憲法 A.3(對話圖片條、讀取範圍、管理員查詢例外)。

🔴 這一檔補的是 T56 / T57 沒蓋到的角度:中繼資料不只 JPEG 有(PNG 文字區塊、WebP EXIF)、
   polyglot(合法圖片後面接 HTML)、越權的整個矩陣、取圖路徑的 log、圖片在真瀏覽器裡**實際載入**。
🔴 測試圖片一律現造(第三條3)。
"""
from __future__ import annotations

import io
import itertools
import json

import pytest
from PIL import Image, PngImagePlugin

from tests.test_direct import PEER, SELF_SUB, THIRD, _grant, _people, _ready, _seed_thread
from tests.test_images_t56 import _send, _stored

SECRET = "CASE-SECRET-7731"           # 哨兵:中繼資料 / 夾帶內容裡的字,不得出現在存下來的位元組與 log
SCRIPT = b"<script>alert('t58')</script>"


def _webp_with_exif() -> bytes:
    exif = Image.Exif()
    exif[0x010F] = SECRET                       # Make
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), (20, 120, 20)).save(buf, "WEBP", exif=exif.tobytes())
    return buf.getvalue()


def _png_with_text() -> bytes:
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", SECRET)                     # tEXt
    info.add_itxt("Description", SECRET + "-itxt")       # iTXt
    buf = io.BytesIO()
    Image.new("RGBA", (80, 60), (0, 0, 200, 128)).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def _polyglot_jpeg() -> bytes:
    """合法 JPEG 後面接一段 HTML —— 瀏覽器若把它當 HTML 解讀就會跑 script。"""
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (250, 200, 0)).save(buf, "JPEG")
    return buf.getvalue() + b"<html><body>" + SCRIPT + SECRET.encode() + b"</body></html>"


# ═══════════════════════════════════════════════════════════════════
# §6-1、§6-2 補角度:中繼資料、polyglot
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("raw,name", [(_webp_with_exif(), "w.webp"), (_png_with_text(), "p.png"),
                                      (_polyglot_jpeg(), "x.jpg")], ids=["webp_exif", "png_text", "polyglot"])
def test_metadata_and_trailing_payload_do_not_survive(app_client, db_session, raw, name):
    http, token = _ready(app_client, db_session)
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    assert SECRET.encode() in raw, "樣本本身要帶著哨兵,否則這支測不到東西"
    r = _send(http, token, tid, image=raw, name=name, body="")
    assert r.status_code == 303
    _msg, img = _stored(db_session)
    assert SECRET.encode() not in img.data
    assert SCRIPT not in img.data and b"<html" not in img.data
    stored = Image.open(io.BytesIO(img.data))
    assert dict(stored.getexif()) == {}
    assert not {k for k in stored.info if k not in ("icc_profile", "dpi", "jfif", "jfif_version",
                                                     "jfif_unit", "jfif_density", "progressive",
                                                     "progression", "gamma", "transparency")}, stored.info
    # 取回來的 Content-Type 是重新編碼後的格式;polyglot 照樣只會是圖片
    got = http.get(f"/inbox/t/{tid}/img/{img.id}")
    assert got.headers["content-type"] in ("image/jpeg", "image/png")
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in got.headers


# ═══════════════════════════════════════════════════════════════════
# §6-3 補角度:越權矩陣、只有 reader 的參與者
# ═══════════════════════════════════════════════════════════════════
def _attach(db_session, tid) -> str:
    from tests.test_images_t57 import _attach as attach, _first_message

    return attach(db_session, _first_message(db_session, tid).id)


def test_every_thread_url_and_image_combination(app_client, db_session):
    """三串(我在兩串)× 三張圖:只有「我在這一串 **且** 圖屬於這一串」是 200,其餘全部 404。"""
    http, _tok = _ready(app_client, db_session)
    threads = {
        "self_peer": _seed_thread(db_session, PEER, SELF_SUB),
        "self_third": _seed_thread(db_session, THIRD, SELF_SUB),
        "peer_third": _seed_thread(db_session, PEER, THIRD),
    }
    pics = {k: _attach(db_session, t) for k, t in threads.items()}
    mine = {"self_peer", "self_third"}
    for url_thread, pic_thread in itertools.product(threads, threads):
        r = http.get(f"/inbox/t/{threads[url_thread]}/img/{pics[pic_thread]}")
        want = 200 if (url_thread in mine and url_thread == pic_thread) else 404
        assert r.status_code == want, (url_thread, pic_thread, r.status_code)


def test_reader_without_send_right_still_sees_images_in_own_thread(app_client, db_session):
    http, _tok = _ready(app_client, db_session, sender=False)       # 首登自動 reader
    tid = _seed_thread(db_session, PEER, SELF_SUB)
    iid = _attach(db_session, tid)
    assert http.get(f"/inbox/t/{tid}/img/{iid}").status_code == 200
    assert f"/inbox/t/{tid}/img/{iid}" in http.get(f"/inbox/dock/t/{tid}/feed").text


# ═══════════════════════════════════════════════════════════════════
# §6-5 補角度:取圖路徑的 log
# ═══════════════════════════════════════════════════════════════════
def test_image_requests_log_only_ids(app_client_bootstrap, db_session, capsys):
    from tests.test_message_audit import ALICE, BOB, _admin, _msg, _thread
    from tests.test_message_audit_t39 import THREAD, _f
    from tests.test_images_t57 import _attach as attach

    http, tok = _admin(app_client_bootstrap, db_session)
    ab = _thread(db_session, ALICE, BOB)
    m = _msg(db_session, to=BOB, frm=ALICE, subject=SECRET + "-subj", body=SECRET + "-body", thread=ab)
    iid = attach(db_session, m.id)
    capsys.readouterr()
    assert http.post(THREAD, data=_f(tok, user=ALICE, peer=BOB)).status_code == 200
    assert http.get(f"/inbox/admin/messages/img/{iid}").status_code == 200
    out = capsys.readouterr().out
    assert SECRET not in out
    img_lines = [json.loads(x) for x in out.splitlines() if x.startswith("{") and "/img/" in x]
    assert img_lines, "取圖照樣有 access log"
    for e in img_lines:
        assert set(e) <= {"ts", "event", "method", "path", "status", "ms"}, e


# ═══════════════════════════════════════════════════════════════════
# Chromium 1280px:圖片真的載入(CSP、iframe、窗)
# ═══════════════════════════════════════════════════════════════════
def _loaded(frame, selector="img.bubble-img") -> list[int]:
    frame.wait_for_selector(selector)
    frame.wait_for_function(f"[...document.querySelectorAll('{selector}')].every(i => i.complete)")
    return frame.eval_on_selector_all(selector, "els => els.map(e => e.naturalWidth)")


def _attach_photo(session, message_id) -> None:
    """一張 900 × 600 的「照片」(現造):夠大才看得出寬度不超過泡泡、高度上限 320px。"""
    import uuid

    from app.models import MessageImage

    buf = io.BytesIO()
    img = Image.new("RGB", (900, 600), (70, 130, 180))
    img.paste((240, 200, 80), (0, 400, 900, 600))
    img.save(buf, "JPEG", quality=85)
    data = buf.getvalue()
    session.add(MessageImage(id=uuid.uuid4(), message_id=message_id, content_type="image/jpeg", data=data,
                             byte_size=len(data), width=900, height=600))
    session.commit()


def test_browser_images_render_in_full_page_dock_and_admin(live, browser, db_session):
    import os

    import app as app_pkg
    from app.repo import grant_role
    from app.whats_new import SEEN_COOKIE
    from tests.test_chat_layout_t36 import _browser_login
    from tests.test_images_t57 import _first_message

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="這是現場照片")
    _attach_photo(db_session, _first_message(db_session, tid).id)
    shots = os.environ.get("T58_SHOT_DIR")
    errors: list[str] = []

    ctx = browser.new_context(viewport={"width": 1280, "height": 860})
    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    page = ctx.new_page()
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    _browser_login(page, origin, authz)

    # ① 完整對話頁:圖在 iframe(對話區)裡
    page.goto(f"{origin}/inbox/t/{tid}")
    feed = next(f for f in page.frames if "/feed" in f.url)
    assert all(w > 0 for w in _loaded(feed)), "完整頁 iframe 裡的圖沒有載入"
    if shots:
        page.screenshot(path=f"{shots}/t58_1_full_1280.png")

    # ② 窗(360px 寬的 iframe 內容直接開)
    dock = ctx.new_page()
    dock.set_viewport_size({"width": 360, "height": 640})
    dock.goto(f"{origin}/inbox/dock/t/{tid}")
    assert all(w > 0 for w in _loaded(dock)), "窗裡的圖沒有載入"
    box = dock.query_selector("img.bubble-img").bounding_box()
    assert box["x"] + box["width"] <= 360, "圖不得超出窗寬"
    assert box["height"] <= 320.5, "高度上限 320px"
    if shots:
        dock.screenshot(path=f"{shots}/t58_2_dock_360.png")

    # ③ 管理員對話紀錄
    grant_role(db_session, SELF_SUB, "admin", granted_by="test")
    db_session.commit()
    page.goto(f"{origin}/inbox/admin/messages")
    page.click(f'button[name="user"][value="{SELF_SUB}"]')
    page.wait_for_load_state("load")
    page.click(f'tr[data-peer="{PEER}"] button[name="peer"]')
    page.wait_for_load_state("load")
    assert all(w > 0 for w in _loaded(page)), "管理員對話紀錄的圖沒有載入"
    if shots:
        page.screenshot(path=f"{shots}/t58_3_admin_1280.png", full_page=True)
    ctx.close()
    assert not [e for e in errors if "Content Security Policy" in e or "Refused" in e], errors


def test_browser_dock_reply_row_fits_360_and_shows_chosen_file(live, browser, db_session, tmp_path):
    """窗 360px:回覆列不超出窗寬、「送出」不折行;選了圖片看得到檔名,只有圖也能按 Enter 送出。

    緣起:T58 第一輪截圖 —— 原生檔案欄位「Choose File / No file chosen」在窗裡被切掉,「送出」折成兩行。
    """
    import os

    import app as app_pkg
    from app.whats_new import SEEN_COOKIE
    from tests.test_chat_layout_t36 import _browser_login

    origin, authz = live
    _people(db_session)
    _grant(db_session, "sender")
    tid = _seed_thread(db_session, PEER, SELF_SUB, body="窗寬測試")
    pic = tmp_path / "site-photo.png"
    buf = io.BytesIO()
    Image.new("RGB", (200, 120), (200, 60, 60)).save(buf, "PNG")
    pic.write_bytes(buf.getvalue())

    ctx = browser.new_context(viewport={"width": 360, "height": 640})
    ctx.add_cookies([{"name": SEEN_COOKIE, "value": app_pkg.__version__, "url": origin}])
    page = ctx.new_page()
    _browser_login(page, origin, authz)
    page.goto(f"{origin}/inbox/dock/t/{tid}")
    rights = page.eval_on_selector_all(
        ".reply-form .form-actions > *", "els => els.map(e => e.getBoundingClientRect().right)")
    assert rights and max(rights) <= 360, rights
    send = page.query_selector('.reply-form button[type="submit"]').bounding_box()
    assert send["height"] < 48, "「送出」不得折成兩行"
    page.set_input_files('.reply-form input[type="file"]', str(pic))
    assert "site-photo.png" in page.inner_text(".reply-image")
    if shots := os.environ.get("T58_SHOT_DIR"):
        page.screenshot(path=f"{shots}/t58_4_dock_file_chosen.png")
    page.focus("#reply-body")
    page.keyboard.press("Enter")                     # 只有圖、沒有字:Enter 也送得出去
    page.wait_for_load_state("load")
    page.wait_for_selector("img.bubble-img")
    ctx.close()


try:
    from tests.test_dock_browser import browser, live  # noqa: E402,F401
except pytest.skip.Exception:  # 沒有 playwright 套件
    @pytest.fixture()
    def live():
        pytest.skip("playwright 未安裝")

    @pytest.fixture()
    def browser():
        pytest.skip("playwright 未安裝")
