# -*- coding: utf-8 -*-
"""T34:新版上線後跳出更新說明(Benny 2026-12-03「更新版本後跳出更新功能訊息」)。

為什麼要有:一天換三次版,而「改了什麼」只寫在 GitHub Release 頁 —— 使用者不會去看那一頁。

釘住的四件事:
  ① 看過就不再跳(cookie 記版號),而 cookie 的值**一律由伺服器決定**(表單送來的不採信);
  ② 只列這個人**用得到**的條目(依能力過濾;一條都沒有就不跳);
  ③ 「知道了」之後回原頁,而 `next` 只接受 `/inbox/` 底下的同站路徑(不是 open redirect);
  ④ 🔴 發版守門:當前 `__version__` 在 `app/whats_new.py` 必須有一筆 —— 忘了寫說明,這支先紅。
"""
from __future__ import annotations

import re

import pytest

import app
from app import whats_new
from app.authz import ROLE_CAPABILITIES
from tests.conftest import _login

CUR = app.__version__


def _bump(v: str, minor_delta: int) -> str:
    """把 `X.Y.Z` 往前 / 往後數 `minor_delta` 個版號(造測試用的前後版號;一定是合法、可比大小的版號)。

    🔴 修正根因(T17,發 `0.2.0` 時才露出來):原本直接算 `Z + minor_delta`,當前版是 `0.2.0` 時
       「前一版」成了 `0.2.-1` —— `parse_version` 看不懂 → 測試資料本身是壞的,兩支測試紅。
       `0.1.8` 以前 Z ≥ 4 所以一直沒出事。改為**借位**:`0.2.0` 往前一版是 `0.1.9999`(每段最多 4 位數,
       與 `_VERSION_RE` 一致),順序與真實版號相同。
    """
    a, b, c = (int(x) for x in v.split("."))
    n = (a * 10_000 + b) * 10_000 + c + minor_delta
    a, rest = divmod(n, 10_000 ** 2)
    b, c = divmod(rest, 10_000)
    return f"{a}.{b}.{c}"


PREV1, PREV2, PREV3, PREV4 = (_bump(CUR, -n) for n in (1, 2, 3, 4))


def _rel(version: str, *notes: tuple[str, str]) -> whats_new.Release:
    return whats_new.Release(
        version=version, date="2026-12-03",
        notes=tuple(whats_new.Note(capability=c, text=t) for c, t in notes),
    )


READER_NOTE = ("read_own", "讀者看得到的新功能")
ADMIN_NOTE = ("manage_roles", "只有管理員看得到的新功能")


@pytest.fixture
def fake_releases(monkeypatch):
    """換成可控的說明資料:當前版兩條(讀者一條、管理員一條),前四版各一條讀者條目。"""
    data = (
        _rel(CUR, READER_NOTE, ADMIN_NOTE),
        _rel(PREV1, ("read_own", f"{PREV1} 的讀者條目")),
        _rel(PREV2, ("read_own", f"{PREV2} 的讀者條目")),
        _rel(PREV3, ("read_own", f"{PREV3} 的讀者條目")),
        _rel(PREV4, ("read_own", f"{PREV4} 的讀者條目")),
    )
    monkeypatch.setattr(whats_new, "RELEASES", data)
    # T59:視窗預設停用;本檔 1–3 節驗的是「打開時」的行為,一律明確打開
    monkeypatch.setattr(whats_new, "ENABLED", True)
    return data


def _dialog(page: str) -> str | None:
    """取出共用版面裡的更新說明視窗;沒有回 None。"""
    m = re.search(r'<dialog[^>]*class="whats-new".*?</dialog>', page, re.S)
    return m.group(0) if m else None


def _set_seen(http, value: str) -> None:
    """模擬瀏覽器帶著 `inbox_seen_version` cookie(不指定網域:TestClient 的主機名沒有點)。"""
    http.cookies.set(whats_new.SEEN_COOKIE, value, path="/inbox/")


def _csrf_in(dialog: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]*)"', dialog)
    assert m, "視窗裡的表單沒有 csrf_token"
    return m.group(1)


# ═══════════════════════════════════════════════════════════════════
# 1. 跳不跳、跳什麼
# ═══════════════════════════════════════════════════════════════════
def test_reader_without_cookie_sees_current_release(app_client, fake_releases):
    """驗收 1:讀者、沒有 cookie → 收件匣有視窗,只列當前版的讀者條目。"""
    http, transport = app_client
    _login(http, transport)
    dialog = _dialog(http.get("/inbox/").text)
    assert dialog, "沒有跳出更新說明"
    assert READER_NOTE[1] in dialog
    assert f"v{CUR}" in dialog
    # 沒有 cookie 只列當前版:前一版的條目不該出現
    assert f"{PREV1} 的讀者條目" not in dialog


def test_admin_only_note_hidden_from_reader(app_client, fake_releases):
    """驗收 4:管理員條目,讀者看不到。"""
    http, transport = app_client
    _login(http, transport)
    dialog = _dialog(http.get("/inbox/").text)
    assert dialog and ADMIN_NOTE[1] not in dialog


def test_admin_sees_admin_note(app_client_bootstrap, fake_releases):
    """驗收 4:管理員看得到管理員條目(也看得到讀者條目:bootstrap 管理員也有 reader)。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    dialog = _dialog(http.get("/inbox/admin/users").text)
    assert dialog, "管理員頁沒有跳出更新說明"
    assert ADMIN_NOTE[1] in dialog


def test_release_with_only_admin_notes_does_not_pop_for_reader(app_client, monkeypatch):
    """驗收 4:這一版只有管理員條目 → 讀者**不跳**(不是跳一個空視窗)。"""
    monkeypatch.setattr(whats_new, "RELEASES", (_rel(CUR, ADMIN_NOTE),))
    monkeypatch.setattr(whats_new, "ENABLED", True)   # T59:驗的是打開時的過濾
    http, transport = app_client
    _login(http, transport)
    page = http.get("/inbox/").text
    assert _dialog(page) is None
    assert "whats-new/seen" not in page


def test_no_pop_when_cookie_is_current(app_client, fake_releases):
    """驗收 2 後半:cookie 已是當前版 → 不跳。"""
    http, transport = app_client
    _login(http, transport)
    _set_seen(http, CUR)
    assert _dialog(http.get("/inbox/").text) is None


def test_old_cookie_lists_versions_in_between_newest_first_max_three(app_client, fake_releases):
    """驗收 5:cookie 是四版前 → 列 當前、前一、前二(最多 3 版、新的在上),不列前三。"""
    http, transport = app_client
    _login(http, transport)
    _set_seen(http, PREV4)
    dialog = _dialog(http.get("/inbox/").text)
    assert dialog
    order = [dialog.find(f"v{v}") for v in (CUR, PREV1, PREV2)]
    assert all(i >= 0 for i in order), order
    assert order == sorted(order), f"不是新的在上:{order}"
    assert f"{PREV3} 的讀者條目" not in dialog, "超過 3 版還在列"


def test_garbage_cookie_is_treated_as_absent(app_client, fake_releases):
    """驗收 5:cookie 看不懂 → 當作沒有(只列當前版),頁面不壞。"""
    http, transport = app_client
    _login(http, transport)
    _set_seen(http, "9.9.9<script>")
    r = http.get("/inbox/")
    assert r.status_code == 200
    dialog = _dialog(r.text)
    assert dialog and READER_NOTE[1] in dialog
    assert f"{PREV1} 的讀者條目" not in dialog


def test_pending_user_does_not_pop(app_client_no_autogrant, fake_releases):
    """驗收 6:零角色(待開通)→ 不跳。"""
    http, transport = app_client_no_autogrant
    _login(http, transport)
    r = http.get("/inbox/pending")
    assert r.status_code == 200
    assert _dialog(r.text) is None


def test_logged_out_page_does_not_pop(app_client, fake_releases):
    """驗收 6:未登入的頁 → 不跳。"""
    http, _ = app_client
    assert _dialog(http.get("/inbox/logged-out/").text) is None


# ═══════════════════════════════════════════════════════════════════
# 2. 「知道了」
# ═══════════════════════════════════════════════════════════════════
def test_dismiss_sets_cookie_and_returns_to_page(app_client, fake_releases):
    """驗收 2:按「知道了」→ 303 回原頁;cookie = 當前版、四個屬性齊;之後不再跳。"""
    http, transport = app_client
    _login(http, transport)
    dialog = _dialog(http.get("/inbox/").text)
    assert dialog
    m = re.search(r'name="next" value="([^"]*)"', dialog)
    assert m and m.group(1) == "/inbox/", m and m.group(1)

    r = http.post("/inbox/whats-new/seen",
                  data={"csrf_token": _csrf_in(dialog), "next": "/inbox/"},
                  follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    assert r.headers["location"] == "/inbox/"
    cookie = next(h for h in r.headers.get_list("set-cookie")
                  if h.startswith(whats_new.SEEN_COOKIE + "="))
    assert cookie.startswith(f"{whats_new.SEEN_COOKIE}={CUR};"), cookie
    low = cookie.lower()
    for attr in ("path=/inbox/", "httponly", "secure", "samesite=lax"):
        assert attr in low, f"cookie 少了 {attr}:{cookie}"

    assert _dialog(http.get("/inbox/").text) is None, "按過「知道了」還在跳"


def test_dismiss_ignores_client_supplied_version(app_client, fake_releases):
    """驗收 3:表單多塞一個 version → 不採信,cookie 仍是伺服器的版號。"""
    http, transport = app_client
    _login(http, transport)
    token = _csrf_in(_dialog(http.get("/inbox/").text))
    r = http.post("/inbox/whats-new/seen",
                  data={"csrf_token": token, "next": "/inbox/", "version": "99.0.0"},
                  follow_redirects=False)
    assert r.status_code == 303
    cookie = next(h for h in r.headers.get_list("set-cookie")
                  if h.startswith(whats_new.SEEN_COOKIE + "="))
    assert cookie.startswith(f"{whats_new.SEEN_COOKIE}={CUR};"), cookie


@pytest.mark.parametrize("bad", [
    "https://evil.example/",
    "//evil.example/inbox/",
    "/other-app/",
    "/inboxevil/",
    "/inbox/\r\nSet-Cookie: x=1",
    "/inbox/\\evil",
    "",
])
def test_dismiss_next_only_accepts_same_site_inbox_paths(app_client, fake_releases, bad):
    """驗收 7:`next` 不是 `/inbox/` 底下的同站路徑 → 一律回 `/inbox/`。"""
    http, transport = app_client
    _login(http, transport)
    token = _csrf_in(_dialog(http.get("/inbox/").text))
    r = http.post("/inbox/whats-new/seen",
                  data={"csrf_token": token, "next": bad}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/inbox/", (bad, r.headers["location"])


def test_dismiss_keeps_inbox_path_with_query(app_client_bootstrap, fake_releases):
    """驗收 7:角色後台的篩選要回得去 —— `/inbox/admin/users?…` 原樣保留,視窗裡的 next 也帶查詢字串。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    dialog = _dialog(http.get("/inbox/admin/users?show=never&sort=name").text)
    assert dialog
    m = re.search(r'name="next" value="([^"]*)"', dialog)
    assert m and m.group(1) == "/inbox/admin/users?show=never&amp;sort=name", m and m.group(1)
    r = http.post("/inbox/whats-new/seen",
                  data={"csrf_token": _csrf_in(dialog), "next": "/inbox/admin/users?show=never&sort=name"},
                  follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/inbox/admin/users?show=never&sort=name"


def test_dismiss_requires_login(app_client):
    """驗收 8:未登入 → 401(不是設了 cookie 就走)。"""
    http, _ = app_client
    r = http.post("/inbox/whats-new/seen", data={"csrf_token": "x", "next": "/inbox/"},
                  follow_redirects=False)
    assert r.status_code == 401
    assert not any(h.startswith(whats_new.SEEN_COOKIE + "=")
                   for h in r.headers.get_list("set-cookie"))


# ═══════════════════════════════════════════════════════════════════
# 3. 純函式
# ═══════════════════════════════════════════════════════════════════
def test_safe_next_unit():
    """`safe_next` 本身:只放行 `/inbox/` 開頭、無控制字元、無反斜線、長度合理的值。"""
    ok = "/inbox/admin/users?dept=%E5%8F%B0%E5%8C%97"
    assert whats_new.safe_next(ok, "/inbox") == ok
    assert whats_new.safe_next("/inbox/", "/inbox") == "/inbox/"
    for bad in ("/inbox", "/inbox/" + "a" * 3000, "/inbox/\x00", None):
        assert whats_new.safe_next(bad, "/inbox") == "/inbox/", bad


def test_releases_for_filters_before_capping(monkeypatch):
    """先依能力過濾、再取最多 3 版:前幾版全是管理員條目時,讀者仍看得到更早的讀者條目。"""
    data = (
        _rel(CUR, ADMIN_NOTE),
        _rel(PREV1, ADMIN_NOTE),
        _rel(PREV2, ("read_own", "讀者 A")),
        _rel(PREV3, ("read_own", "讀者 B")),
    )
    got = whats_new.releases_for(PREV4, CUR, frozenset({"read_own"}), releases=data)
    assert [r["version"] for r in got] == [PREV2, PREV3]
    assert got[0]["notes"] == ["讀者 A"]


def test_releases_for_seen_newer_than_current_shows_nothing():
    """cookie 比當前版還新(退版之後)→ 不跳。"""
    data = (_rel(CUR, READER_NOTE),)
    assert whats_new.releases_for(_bump(CUR, 1), CUR, frozenset({"read_own"}), releases=data) == []


# ═══════════════════════════════════════════════════════════════════
# 4. 🔴 發版守門:說明資料本身
# ═══════════════════════════════════════════════════════════════════
def test_current_version_has_whats_new_entry():
    """驗收 9:**當前 `__version__` 必須在 `app/whats_new.py` 有一筆**。

    🔴 改版號常數(第八條4)時忘了寫說明 → 這支紅,發不了版。
       零條也可以(= 「這版沒有使用者看得到的改變」),但要明寫一筆。
    """
    # T59:停用期間不要求 —— 每版寫一筆沒人看得到的說明是白工。`ENABLED` 改回 True 時這支自動恢復守門。
    versions = [r.version for r in whats_new.RELEASES]
    assert (not whats_new.ENABLED) or CUR in versions, (
        f"`app/whats_new.py` 沒有 {CUR} 這一版的說明 —— 改版號時要同批寫(發版 SOP §1)"
    )


def test_whats_new_data_is_well_formed():
    """驗收 9:版號格式正確、不重複、由新到舊;每條的能力都是已知能力;文字非空且不長。"""
    known = frozenset().union(*ROLE_CAPABILITIES.values())
    parsed = [whats_new.parse_version(r.version) for r in whats_new.RELEASES]
    assert all(p is not None for p in parsed), [r.version for r in whats_new.RELEASES]
    assert len(set(parsed)) == len(parsed), "版號重複"
    assert parsed == sorted(parsed, reverse=True), "不是由新到舊"
    for r in whats_new.RELEASES:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", r.date), r.date
        for n in r.notes:
            assert n.capability in known, f"{r.version}:未知能力 {n.capability}"
            assert n.text.strip() and len(n.text) <= 200, n.text


# ═══════════════════════════════════════════════════════════════════
# 5. T59:停用(Benny 2026-12-09「把這個功能停用 他會卡登入」;Q-20261209-1827-1)
# ═══════════════════════════════════════════════════════════════════
def test_t59_disabled_by_default_no_dialog_anywhere(app_client):
    """T59:預設設定(不打開開關)下,登入後收件匣與對話頁都不跳視窗 —— 帶舊版 cookie、真的說明資料也一樣。"""
    http, transport = app_client
    _login(http, transport)
    _set_seen(http, _bump(CUR, -1))
    for path in ("/inbox/", "/inbox/t/"):
        page = http.get(path).text
        assert _dialog(page) is None, f"{path} 還在跳更新說明(T59 已停用)"
        assert "whats-new-backdrop" not in page, f"{path} 還留著遮罩"
