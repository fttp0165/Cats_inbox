# -*- coding: utf-8 -*-
"""T08 讀取 API + 收件匣 UI 紅測試。

對應驗收:`docs/任務表.md` T08、本專案紅線(收件權限後端判定、`sender_sub`
不信前端、階段一零人名)、契約 §4.2a L1(姓名不得出現在一般使用者可見頁面)。

🔴 這一組測試的四項驗收各自對應一個**不會有錯誤訊息**的洩漏:

| 驗收 | 壞掉時的症狀 |
|---|---|
| 讀他人訊息 → 403 | 列表少一個 `WHERE` 就把全公司的通知端給任何人,而**畫面看起來完全正常**(就是訊息比較多) |
| `sender_sub` 不信前端 | 任何人都能冒充任何人寄信,而收件人看不出差別 |
| UI 零外部 CDN | 沒網路時整頁沒樣式;CSP 上線後被擋 |
| 階段一零人名 | DI-3 未裁決前顯示姓名=**違反契約 §4.2a L1** |
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from tests.conftest import _login

OTHER_SUB = "99999999-8888-7777-6666-555555555555"
SELF_SUB = "11111111-2222-3333-4444-555555555555"   # 替身簽出的 sub


def _make_message(session, *, recipient: str, subject="測試主旨", is_read=False,
                  source_app="workorder", body="測試內容"):
    """在資料庫直接造一筆訊息(fixture 假資料,不經 API)。

    回傳: Message
    副作用: INSERT 一列 `message`
    刻意不經 API:寄信端點是 T09/T14 的事,而本任務要測的是**讀**。
    """
    from app.models import CATEGORY_SYSTEM, Message

    row = Message(
        id=uuid.uuid4(),
        recipient_sub=recipient,
        sender_sub=None,
        category=CATEGORY_SYSTEM,
        subject=subject,
        body=body,
        source_app=source_app,
        is_read=is_read,
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.flush()
    return row


# ═══════════════════════════════════════════════════════════════════
# 1. 🔴 只看得到自己的
# ═══════════════════════════════════════════════════════════════════
def test_list_returns_only_own_messages(app_client, db_session):
    """列表只回自己的訊息——別人的**不得出現**。

    🔴 這條擋的是「列表少一個 `WHERE recipient_sub = 自己`」。
    那個疏漏把全公司的通知端給任何登入的人,而**畫面看起來完全正常**
    ——只是訊息比較多,而沒有人會覺得「我的通知變多了」是個 bug。
    """
    http, transport = app_client
    _login(http, transport)
    mine = _make_message(db_session, recipient=SELF_SUB, subject="給我的")
    theirs = _make_message(db_session, recipient=OTHER_SUB, subject="給別人的")
    db_session.commit()

    r = http.get("/inbox/api/v1/messages")
    assert r.status_code == 200, f"預期 200,實得 {r.status_code} {r.text[:200]}"
    ids = {m["id"] for m in r.json()["items"]}
    assert str(mine.id) in ids, "自己的訊息沒有出現在列表裡"
    assert str(theirs.id) not in ids, "🔴 別人的訊息出現在我的列表裡"

    # 連主旨都不得洩漏(斷言 id 不夠——回應可能用別的欄位帶出內容)
    assert "給別人的" not in r.text


def test_mark_read_on_others_message_is_403(app_client, db_session):
    """拿別人訊息的 id 標已讀 → **403**,且那筆訊息**不得被改動**。

    ⚠ 為什麼是 403 而不是 404:訊息 id 是 **UUIDv4,猜不到** ——
    能打到這個端點表示你已經有那個 id 了,所以 403 沒有多洩漏什麼;
    而 401/403/404 三者混用會讓查問題的人分不出
    「沒登入 / 沒權限 / 不存在」。
    🔴 若日後 id 改成可猜的形式(序號),這個決定必須改回 404。

    後半同樣重要:**斷言那筆訊息沒有被改動**。只回 403 而順手把
    `is_read` 寫下去的話,擋了門卻已經動到別人的資料。
    """
    from app.models import Message

    http, transport = app_client
    _login(http, transport)
    theirs = _make_message(db_session, recipient=OTHER_SUB)
    db_session.commit()

    r = http.post(f"/inbox/api/v1/messages/{theirs.id}/read")
    assert r.status_code == 403, f"標別人的訊息應 403,實得 {r.status_code}"

    db_session.expire_all()
    row = db_session.get(Message, theirs.id)
    assert row.is_read is False, "🔴 回了 403 卻還是把別人的訊息標成已讀了"
    assert row.read_at is None


def test_unread_count_counts_only_own_unread(app_client, db_session):
    """未讀數只算自己的未讀(30 秒輪詢的那個端點)。"""
    http, transport = app_client
    _login(http, transport)
    _make_message(db_session, recipient=SELF_SUB, is_read=False)
    _make_message(db_session, recipient=SELF_SUB, is_read=False)
    _make_message(db_session, recipient=SELF_SUB, is_read=True)
    _make_message(db_session, recipient=OTHER_SUB, is_read=False)
    db_session.commit()

    r = http.get("/inbox/api/v1/messages/unread-count")
    assert r.status_code == 200
    assert r.json()["unread"] == 2, f"預期 2,實得 {r.json()}"


def test_unread_filter_returns_only_unread(app_client, db_session):
    """`?unread=true` 只回未讀的。"""
    http, transport = app_client
    _login(http, transport)
    unread = _make_message(db_session, recipient=SELF_SUB, is_read=False)
    read = _make_message(db_session, recipient=SELF_SUB, is_read=True)
    db_session.commit()

    ids = {m["id"] for m in http.get("/inbox/api/v1/messages?unread=true").json()["items"]}
    assert str(unread.id) in ids
    assert str(read.id) not in ids


# ═══════════════════════════════════════════════════════════════════
# 2. 🔴 冪等的具體語意
# ═══════════════════════════════════════════════════════════════════
def test_mark_read_is_idempotent_and_preserves_read_at(app_client, db_session):
    """第二次標已讀必須**不改變 `read_at`**——不是「不報錯」而已。

    🔴 `read_at` 被第二次呼叫覆寫的話,「這則是什麼時候讀的」就永遠是
    最後一次點擊的時間,而那個欄位存在的意義就沒了。
    而它不會有任何錯誤訊息——兩次呼叫都回 200。
    """
    from app.models import Message

    http, transport = app_client
    _login(http, transport)
    msg = _make_message(db_session, recipient=SELF_SUB)
    db_session.commit()

    assert http.post(f"/inbox/api/v1/messages/{msg.id}/read").status_code == 200
    db_session.expire_all()
    first = db_session.get(Message, msg.id).read_at
    assert first is not None, "第一次標已讀沒有寫 read_at"

    assert http.post(f"/inbox/api/v1/messages/{msg.id}/read").status_code == 200
    db_session.expire_all()
    assert db_session.get(Message, msg.id).read_at == first, (
        "🔴 第二次標已讀覆寫了 read_at ——「什麼時候讀的」就變成最後一次點擊的時間"
    )


def test_read_endpoints_require_read_own_capability(app_client_no_autogrant, db_session):
    """零角色使用者打讀取端點一律 **403**(不是 401)。

    401 = 憑證無效;403 = 已認證但無此權限。混用會讓人查錯方向。
    """
    http, transport = app_client_no_autogrant
    _login(http, transport)
    msg = _make_message(db_session, recipient=SELF_SUB)
    db_session.commit()

    assert http.get("/inbox/api/v1/messages").status_code == 403
    assert http.get("/inbox/api/v1/messages/unread-count").status_code == 403
    assert http.post(f"/inbox/api/v1/messages/{msg.id}/read").status_code == 403


def test_unauthenticated_read_is_401(app_client):
    """未登入打讀取端點 → **401**(與上一條的 403 分開)。"""
    http, _ = app_client
    assert http.get("/inbox/api/v1/messages").status_code == 401
    assert http.get("/inbox/api/v1/messages/unread-count").status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 3. 🔴 身分欄位不信前端
# ═══════════════════════════════════════════════════════════════════
def test_recipient_sub_from_query_is_ignored(app_client, db_session):
    """前端傳 `recipient_sub` 一律**不採信**(本專案紅線)。

    🔴 這條測的是「後端有沒有在某個地方接受前端指定的收件人」。
    接受了的話,任何人加一個查詢參數就能讀別人的收件匣,
    而**那個請求看起來完全正常**。
    """
    http, transport = app_client
    _login(http, transport)
    theirs = _make_message(db_session, recipient=OTHER_SUB, subject="別人的秘密")
    db_session.commit()

    for params in ({"recipient_sub": OTHER_SUB}, {"sub": OTHER_SUB}, {"user": OTHER_SUB}):
        r = http.get("/inbox/api/v1/messages", params=params)
        assert r.status_code == 200, f"{params} → {r.status_code}"
        assert str(theirs.id) not in r.text, f"🔴 {params} 讓我讀到了別人的訊息"
        assert "別人的秘密" not in r.text


# ═══════════════════════════════════════════════════════════════════
# 4. 收件匣頁
# ═══════════════════════════════════════════════════════════════════
def test_inbox_page_renders_for_reader(app_client, db_session):
    """收件匣頁對 `reader` 回 200,並顯示自己的訊息主旨與 `source_app` 標籤。"""
    http, transport = app_client
    _login(http, transport)
    _make_message(db_session, recipient=SELF_SUB, subject="工單已指派", source_app="workorder")
    db_session.commit()

    r = http.get("/inbox/")
    assert r.status_code == 200, f"預期 200,實得 {r.status_code}"
    assert "工單已指派" in r.text
    assert "workorder" in r.text, "缺 source_app 標籤(階段一用它取代人名)"


def test_inbox_page_has_no_personal_names(app_client, db_session):
    """收件匣的**內容區(`<main>`)與 API** 零人名——即使 L1 快取裡**有**姓名也不出現。

    ⚠ **T08e(2026-12-02)改寫範圍,不是刪掉。** 原依據是契約 §4.2a L1「顯示名稱快取
    不得出現在一般使用者可見頁面」+ DI-3 未裁決;**契約 v4.0(2026-09-30)§4.2 已取代
    那段限制**,頁尾因此改為顯示本人的帳號與姓名(`tests/test_ui_identity.py`)。
    仍然成立、故本測試仍守著的兩件事:
      ① 階段一的**設計**:通知的來源以 `source_app` 標籤呈現,不是人 —— 內容區沒有人名;
      ② §4.2.2 第 4 條「API 照舊是白名單」:回應欄位精確,不順手多一個姓名欄位。
    範圍因此由整頁收斂到 `<main>`;頁尾的本人身分不在這兩者之內。

    🔴 **測法是刻意的:先把姓名寫進快取,再斷言它不出現。**
    直接斷言「頁面上沒有姓名」在快取為空時**必然通過** —— 那是假綠。
    (與 T04 那支 `at_hash` 假綠測試同型;這次是動工前就想到的。)
    """
    from app.models import AppUser

    http, transport = app_client
    _login(http, transport)

    user = db_session.get(AppUser, SELF_SUB)
    assert user is not None, "前置:首登應已建號"
    assert user.display_name, "前置:替身給了 name claim,L1 快取應已寫入"
    cached_name = user.display_name

    _make_message(db_session, recipient=SELF_SUB, subject="一則通知")
    db_session.commit()

    r = http.get("/inbox/")
    assert r.status_code == 200
    main = r.text.split("<main", 1)[1].split("</main>", 1)[0]
    assert cached_name not in main, (
        f"🔴 收件匣的內容區出現了快取的姓名 {cached_name!r} —— 階段一的通知以 source_app 標示來源"
    )

    # 🔴 **API 回應也是「一般使用者可見」的面。** 這一段是突變檢查補上的:
    #    原本只驗 HTML 頁面,而往 `_serialize` 加一個姓名欄位**測試照樣綠**
    #    ——因為模板沒有算繪它。但前端 JS 拿得到,而那就是 §4.2a L1 要禁的。
    api = http.get("/inbox/api/v1/messages")
    assert api.status_code == 200
    assert cached_name not in api.text, (
        f"🔴 列表 API 回應裡出現了快取的姓名 {cached_name!r}"
    )

    # 結構性斷言:回應**不得有任何看起來像姓名的鍵**。
    # 它擋的是「加了欄位但值剛好不是這次快取的那個字串」——
    # 上面那條比字串的斷言抓不到那種情形,而它同樣是洩漏。
    for item in api.json()["items"]:
        offenders = [k for k in item if "name" in k.lower()]
        assert not offenders, (
            f"🔴 列表 API 的項目帶了姓名類欄位:{offenders}。"
            "階段一零人名;要露出寄件人請先等 DI-3 裁決"
        )
        # `sender_sub` 也刻意不輸出:把它放進回應等於預告「階段二這裡會有
        # 一個人的 id」,而前端拿它去查姓名就繞過了 DI-3 的裁決。
        assert "sender_sub" not in item, "🔴 回應輸出了 sender_sub(見 _serialize 的說明)"


# ═══════════════════════════════════════════════════════════════════
# T28 🔴 人對人訊息永不標成「系統」(M6 前置,隨 0.1.7 先上;原定 0.1.6 已作廢)
#    要比 M6 早一版上:從 0.2.0 回滾到舊映像時,舊映像得認得 direct。
# ═══════════════════════════════════════════════════════════════════

SENDER_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _make_direct(session, *, recipient: str, sender: str, subject: str):
    """造一則人對人訊息(fixture 假資料;本檔只測顯示)。

    T16a 起 `direct` 訊息必須掛在對話串上(`ck_message_direct_shape`),所以先造一串
    (同兩人沿用同一串,同 `pair_key` 的規則)再掛訊息。
    """
    from sqlalchemy import select

    from app.models import CATEGORY_DIRECT, Message, Thread, ThreadParticipant

    key = ":".join(sorted((recipient, sender)))
    thread = session.scalar(select(Thread).where(Thread.pair_key == key))
    if thread is None:
        thread = Thread(kind="direct", pair_key=key, created_by_sub=sender)
        session.add(thread)
        session.flush()
        session.add_all([ThreadParticipant(thread_id=thread.id, sub=s) for s in (sender, recipient)])
    row = Message(
        id=uuid.uuid4(), recipient_sub=recipient, sender_sub=sender,
        category=CATEGORY_DIRECT, subject=subject, body="測試內容",
        source_app=None, thread_id=thread.id, is_read=False, created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.flush()
    return row


def _card(html: str, subject: str) -> str:
    """取出含指定主旨的那一張訊息卡片(只看那一則,不被頁面其他字干擾)。"""
    main = html.split("<main", 1)[1].split("</main>", 1)[0]
    cards = [c for c in main.split('<li class="msg-card')[1:] if subject in c]
    assert len(cards) == 1, f"前置:應恰有一張主旨為 {subject!r} 的卡片,實得 {len(cards)}"
    return cards[0].split("</li>", 1)[0]


def test_direct_message_is_never_labelled_system(app_client, db_session):
    """`direct` 訊息:卡片沒有「系統」;有「私訊」與寄件人的帳號 + 中英文名。"""
    from app.models import DirectoryPerson

    http, transport = app_client
    _login(http, transport)
    db_session.add(DirectoryPerson(sub=SENDER_SUB, username="tsender", name_zh="測寄件", name="Test Sender"))
    _make_direct(db_session, recipient=SELF_SUB, sender=SENDER_SUB, subject="私訊主旨甲")
    _make_message(db_session, recipient=SELF_SUB, subject="系統主旨乙", source_app=None)
    db_session.commit()

    r = http.get("/inbox/")
    assert r.status_code == 200
    card = _card(r.text, "私訊主旨甲")
    assert "系統" not in card, "🔴 人對人訊息被標成「系統」(inbox.html 的來源徽章沒有依 category 分支)"
    assert "私訊" in card
    assert "tsender · 測寄件 Test Sender" in card, "缺寄件人標示(帳號 · 中文名 English,與頁尾同格式)"
    # 系統訊息照舊:沒有 source_app → 「系統」
    assert "系統" in _card(r.text, "系統主旨乙")


def test_direct_sender_not_in_directory_shows_sub_not_cached_name(app_client, db_session):
    """名冊查不到寄件人 → 顯示完整 `sub`;🔴 不退回 `app_user.display_name`。

    姓名本人可在 Keycloak 自改、帳號不行(優化計畫書 §5.3 ④):只有姓名的標示可以冒充別人。
    """
    from app.models import AppUser

    http, transport = app_client
    _login(http, transport)
    db_session.add(AppUser(sub=SENDER_SUB, display_name="冒充的名字"))
    _make_direct(db_session, recipient=SELF_SUB, sender=SENDER_SUB, subject="私訊主旨丙")
    db_session.commit()

    card = _card(http.get("/inbox/").text, "私訊主旨丙")
    assert SENDER_SUB in card, "名冊查不到時應顯示完整 sender_sub"
    assert "冒充的名字" not in card, "🔴 名冊查不到時退回了可自改的顯示名稱"
    assert "系統" not in card


def test_direct_sender_in_directory_without_username_shows_sub(app_client, db_session):
    """名冊列在但帳號空白 → 顯示 `sub`,🔴 不只顯示姓名(姓名可自改,沒有帳號並列就能冒充)。"""
    from app.models import DirectoryPerson

    http, transport = app_client
    _login(http, transport)
    db_session.add(DirectoryPerson(sub=SENDER_SUB, username="", name="只有姓名"))
    _make_direct(db_session, recipient=SELF_SUB, sender=SENDER_SUB, subject="私訊主旨己")
    db_session.commit()

    card = _card(http.get("/inbox/").text, "私訊主旨己")
    assert SENDER_SUB in card
    assert "只有姓名" not in card


def test_direct_sender_label_is_escaped(app_client, db_session):
    """寄件人姓名含 HTML 字元 → 頁面上是跳脫後的文字(stored XSS 是本系統第一風險)。"""
    from app.models import DirectoryPerson

    http, transport = app_client
    _login(http, transport)
    db_session.add(DirectoryPerson(sub=SENDER_SUB, username="tsender", name="<b>x</b>"))
    _make_direct(db_session, recipient=SELF_SUB, sender=SENDER_SUB, subject="私訊主旨丁")
    db_session.commit()

    card = _card(http.get("/inbox/").text, "私訊主旨丁")
    assert "<b>x</b>" not in card
    assert "&lt;b&gt;x&lt;/b&gt;" in card


def test_direct_message_api_still_has_no_sender_or_names(app_client, db_session):
    """API 不動:`direct` 訊息的列表項目仍不輸出 `sender_sub` 與姓名類欄位(露出寄件人屬 T16a)。"""
    from app.models import DirectoryPerson

    http, transport = app_client
    _login(http, transport)
    db_session.add(DirectoryPerson(sub=SENDER_SUB, username="tsender", name="Test Sender"))
    _make_direct(db_session, recipient=SELF_SUB, sender=SENDER_SUB, subject="私訊主旨戊")
    db_session.commit()

    api = http.get("/inbox/api/v1/messages")
    assert api.status_code == 200
    assert SENDER_SUB not in api.text and "tsender" not in api.text and "Test Sender" not in api.text
    for item in api.json()["items"]:
        assert not [k for k in item if "name" in k.lower() or k.startswith("sender")]


def test_inbox_page_has_zero_external_resources(app_client):
    """收件匣頁不得引用任何外部主機的資源(契約 §4.10 禁外部 CDN)。"""
    http, transport = app_client
    _login(http, transport)
    body = http.get("/inbox/").text
    for bad in ("https://cdn", "http://cdn", "https://fonts", "//unpkg", "jsdelivr",
                "cdnjs", "googleapis"):
        assert bad not in body, f"引用了外部資源:{bad}"
    assert "prefers-color-scheme: dark" not in body, "第四條2:不得深色自動切換"
