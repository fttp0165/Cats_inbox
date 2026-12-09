# -*- coding: utf-8 -*-
"""T10b CSRF 紅測試:**列舉式守門** + 兩個後台表單的零副作用。

對應驗收:`docs/任務表.md` T10b、`docs/dev-logs/2026-08-25_T10b_CSRF補齊與列舉式守門.md`。

🔴 **這個洞不是新破的,是從 T05 就一直開著而沒有人注意到。**
角色後台的兩個表單能讓攻擊者**替自己開通任何角色**、**整批清掉顯示名稱快取**
—— 而成功時只是一個 303 導回清單頁,**管理員看到的畫面完全正常**。

🔴 **守門必須是列舉式。** 逐支列出的話,下一個新表單不會被列進去,
而漏掉沒有任何症狀 —— 表單照樣送得出去,只是沒有保護。
與 `test_security.py::test_every_html_response_has_csp` 同一個形狀。
"""

from __future__ import annotations

import inspect
import re

from fastapi import params as fastapi_params

from tests.conftest import _login

SELF_SUB = "11111111-2222-3333-4444-555555555555"
ADMIN_FORMS = (
    "/inbox/admin/users/roles",
    "/inbox/admin/users/purge-display-names",
)


def _grant_all(db_session):
    """把**全部**角色給替身那個 sub。

    🔴 為什麼要全部:列舉式守門會打每一個表單路由,而 403 可能來自
       **沒有權限**而不是**沒有 CSRF** —— 兩者的回應都是 403。
       身上有全部角色時,任何 403 就只能是 CSRF 的那一個。
    🔴 T35b:也要**重新啟用**。`grant_role` 不會復活已停用的角色(刻意的,見其 docstring),
       而列舉迴圈打 `/admin/users/roles` 時,假值 `role=reader, enabled=0, sub=自己`
       會把自己的 reader 停掉 —— 排在它後面、需要 `read_own` 的路由(`/settings/email`)
       於是拿到能力的 403,被誤判成「帶了 CSRF 仍 403」。
    """
    from app.authz import ALL_ROLES
    from app.repo import grant_role, set_role_enabled

    for role in ALL_ROLES:
        grant_role(db_session, SELF_SUB, role, granted_by="test")
        set_role_enabled(db_session, SELF_SUB, role, enabled=True)
    db_session.commit()


API_PREFIX = "/inbox/api/"

# T16d:`/inbox/api/` 底下的 POST 不在 CSRF 列舉裡,**每一支都要在這張表上寫理由**。
#   多一支不在表上 → `test_api_post_routes_are_exactly_the_listed_ones` 紅,逼人決定它要不要 CSRF。
API_POST_ROUTES = {
    "/inbox/api/v1/notifications":
        "推送:S2S bearer token(client_credentials),不讀 cookie —— 沒有可被借用的瀏覽器身分",
    "/inbox/api/v1/messages":
        "JSON 本體:跨站送 application/json 必須預檢;text/plain 送來 FastAPI 不當 JSON 解析 → 422",
    "/inbox/api/v1/announcements":
        "JSON 本體:同上",
    "/inbox/api/v1/messages/{message_id}/read":
        "⚠ 殘餘風險(T16d 日誌設計 1):沒有本體、cookie 認證。跨站由 SameSite=Lax 擋;"
        "同源其他 App 被 HTML 注入時可把某則標成已讀(需知道 UUIDv4 id)。畫面用的是有 CSRF 的 /read/message",
    "/inbox/api/v1/announcements/{announcement_id}/read":
        "⚠ 殘餘風險:同上;畫面用的是有 CSRF 的 /read/announcement",
}


def _all_post_routes(app) -> list:
    """全部 POST 路由:[(path, [Form 欄位名, ...]), ...]。副作用: 無。"""
    from tests.conftest import iter_routes

    found = []
    for full_path, methods, endpoint in iter_routes(app):
        if "POST" not in methods or endpoint is None:
            continue
        fields = [
            name
            for name, p in inspect.signature(endpoint).parameters.items()
            if isinstance(p.default, fastapi_params.Form)
        ]
        found.append((full_path, fields))
    return found


def _form_post_routes(app) -> list:
    """列舉「靠 cookie 認證、收表單」的 POST 路由 = **`/inbox/api/` 以外的全部 POST**。

    回傳: [(path, [Form 欄位名, ...]), ...]
    副作用: 無

    🔴 T16d 改判準。原本是「端點簽章上有 `Form` 參數」—— 只帶 CSRF 欄位、
       由 `Depends(require_csrf)` 讀表單的路由**沒有 `Form` 參數**,列舉不到:
       2026-12-03 實際漏掉 `/t/{id}/hide`、`/admin/directory/commit`、`/admin/directory/sync`。
       漏掉沒有任何症狀 —— 它們剛好都有 CSRF,但下一支沒有的也會一樣安靜。
    為什麼以 `/inbox/api/` 分界:
    🔴 `application/x-www-form-urlencoded` 是 CORS 的「簡單內容型別」,跨站表單**送得出去**;
       `/inbox/api/` 的 JSON 端點會觸發預檢。那一區每一支另列在 `API_POST_ROUTES` 並寫理由。
    """
    return [(p, f) for p, f in _all_post_routes(app) if not p.startswith(API_PREFIX)]


def _dummy_payload(fields) -> dict:
    """給每個表單欄位一個能過型別的假值。

    ⚠ 值不必通過**業務**驗證 —— 400 與 403 是兩件事,而本檔只在意 403。
    只有 `role` 給真值,因為未知角色會在 CSRF 之後才被擋(那也只是 400)。
    """
    out = {}
    for name in fields:
        if name == "csrf_token":
            continue
        out[name] = {"role": "reader", "enabled": "0", "sub": SELF_SUB}.get(name, "x")
    return out


def _csrf_of(http) -> str:
    """從後台頁取出 CSRF token(那一頁一定是登入且有 admin 才看得到)。"""
    html = http.get("/inbox/admin/users").text
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "🔴 後台頁沒有 csrf_token 的 hidden input"
    return m.group(1)


# ═══════════════════════════════════════════════════════════════════
# 1. 🔴 列舉式守門:每一個收表單的 POST 路由都要驗 CSRF
# ═══════════════════════════════════════════════════════════════════
def test_every_form_post_route_requires_csrf(app_client, db_session):
    """**列舉**所有收表單的 POST 路由:無 token → 403、有 token → 不是 403。

    🔴 兩個方向都要驗:
      - 只驗「無 token → 403」的話,一個**所有表單 POST 一律 403** 的實作
        會讓守門全綠,而後台**完全不能用**;
      - 只驗「有 token → 通」的話,根本沒在驗 CSRF。

    🔴 並斷言找到的路由數 ≥3 —— 列舉不到任何路由時,這支測試會全綠
       而**什麼都沒驗**(與 D01 的「新文件沒登記進 TARGETS」同一種空過)。
    """
    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    token = _csrf_of(http)

    routes = _form_post_routes(http.app)
    assert len(routes) >= 3, f"只列舉到 {len(routes)} 支收表單的 POST 路由:{routes}"
    # 🔴 T16d:舊判準漏掉的三支必須在列舉裡 —— 列舉退化回「只看 Form 參數」時這一行會紅
    paths = {p for p, _ in routes}
    for must in ("/inbox/t/{thread_id}/hide", "/inbox/admin/directory/commit", "/inbox/admin/directory/sync"):
        assert must in paths, f"🔴 {must} 不在 CSRF 列舉裡"

    for path, fields in routes:
        _grant_all(db_session)     # 前一支(角色端點)可能用假值停掉了自己的角色,見 `_grant_all`
        path = path.replace("{thread_id}", "00000000-0000-4000-8000-000000000000")
        payload = _dummy_payload(fields)

        without = http.post(path, data=payload, follow_redirects=False)
        # 🔴 先排除 404:路徑算錯的話「沒帶 token 也不是 403」會被誤讀成
        #    「這個路由不需要 CSRF」。`iter_routes` 依賴 FastAPI 內部結構,
        #    這一行就是它算錯前綴時的警報。
        assert without.status_code != 404, (
            f"🔴 {path} 打不到(404)—— iter_routes 算出的路徑不對"
        )
        assert without.status_code == 403, (
            f"🔴 {path} 沒帶 CSRF token 卻得到 {without.status_code}"
        )

        with_token = http.post(
            path, data={**payload, "csrf_token": token}, follow_redirects=False
        )
        assert with_token.status_code != 403, (
            f"🔴 {path} 帶了正確的 CSRF token 仍然 403 —— 這一頁沒人用得了"
            f"({with_token.text[:150]})"
        )


def test_api_post_routes_are_exactly_the_listed_ones(app_client):
    """`/inbox/api/` 底下的 POST 集合**等於** `API_POST_ROUTES`(T16d)。

    🔴 多一支:它不在 CSRF 列舉裡、也沒有人寫過它為什麼不需要 —— 要嘛移出 `/inbox/api/`,
       要嘛在表上寫理由。少一支:表上留著一個不存在的路由,讀的人會以為它還在。
    """
    http, _transport = app_client
    found = {p for p, _ in _all_post_routes(http.app) if p.startswith(API_PREFIX)}
    assert found == set(API_POST_ROUTES), (
        f"多出來的:{sorted(found - set(API_POST_ROUTES))};表上多寫的:{sorted(set(API_POST_ROUTES) - found)}")


def test_csrf_failure_is_a_distinct_error_code(app_client, db_session):
    """CSRF 失敗的錯誤碼要與「沒權限」**分得開**。

    🔴 兩者都是 403,而下一步完全不同:一個是「重新載入頁面再送」,
       另一個是「找管理員開通」。回同一個代碼會讓查問題的人分不出來
       ——第九條9 的「錯誤要寫位置、原因、修法」在這裡的落點。
    """
    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)

    r = http.post(ADMIN_FORMS[1], data={"sub": ""}, follow_redirects=False)
    assert r.status_code == 403
    assert r.json().get("error") == "csrf_failed", f"錯誤碼不對:{r.json()}"


def test_csrf_failure_is_logged(app_client, db_session, capsys):
    """CSRF 失敗要留一行 log,而且**不記表單內容**。

    ⚠ 不留 log 的話,「使用者說他按了沒反應」查不出是 CSRF 還是別的。
    🔴 但也不能把表單內容寫進去(本專案紅線:log 只記 id、sub、事件類型)。
    """
    import json

    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    capsys.readouterr()

    http.post(ADMIN_FORMS[1], data={"sub": "機密內容ZZ"}, follow_redirects=False)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]

    events = [json.loads(ln) for ln in lines]
    assert any(e.get("event") == "csrf_rejected" for e in events), f"沒有 csrf_rejected:{events}"
    assert "機密內容ZZ" not in "".join(lines), "🔴 表單內容進了 log"


# ═══════════════════════════════════════════════════════════════════
# 2. 🔴 兩個後台表單:403 之後不得有任何副作用
# ═══════════════════════════════════════════════════════════════════
def test_role_change_without_csrf_has_no_effect(app_client, db_session):
    """無 CSRF 的「派角色」→ 403,**且角色沒有被改**。

    🔴 只驗狀態碼的話,「先寫再回 403」照樣綠 —— 而攻擊者要的那個角色
       已經到手了。這個表單能讓人**替自己開通任何角色**。
    """
    from app.models import AppUser

    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    # 先把 announcer 停掉,再試著用無 token 的請求把它打開
    from app.repo import set_role_enabled

    set_role_enabled(db_session, SELF_SUB, "announcer", enabled=False)
    db_session.commit()

    r = http.post(ADMIN_FORMS[0],
                  data={"sub": SELF_SUB, "role": "announcer", "enabled": "1"},
                  follow_redirects=False)
    assert r.status_code == 403, f"預期 403,實得 {r.status_code}"

    db_session.expire_all()
    user = db_session.get(AppUser, SELF_SUB)
    assert "announcer" not in user.active_roles(), "🔴 403 卻真的把角色打開了"


def test_purge_without_csrf_has_no_effect(app_client, db_session):
    """無 CSRF 的「清除顯示名稱」→ 403,**且快取還在**。

    🔴 這個表單留空 `sub` 就是**整批清除**。成功時只是一個 303,
       而管理員下一次看清單才會發現整欄變成「—」。
    """
    from app.models import AppUser

    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    db_session.expire_all()
    db_session.get(AppUser, SELF_SUB).display_name = "陳測試"
    db_session.commit()

    r = http.post(ADMIN_FORMS[1], data={"sub": ""}, follow_redirects=False)
    assert r.status_code == 403

    db_session.expire_all()
    assert db_session.get(AppUser, SELF_SUB).display_name == "陳測試", "🔴 403 卻真的清掉了"


# ═══════════════════════════════════════════════════════════════════
# 3. 正向:帶了 token 的後台操作要真的成功
# ═══════════════════════════════════════════════════════════════════
def test_role_change_with_csrf_works(app_client, db_session):
    """帶了 token 的「派角色」要**真的生效**。

    ⚠ 沒有這一條的話,一個「一律 403」的實作會讓上面每一支測試都綠,
      而後台從此不能用 —— 而那不會有錯誤訊息,只會有一個抱怨的管理員。
    """
    from app.models import AppUser
    from app.repo import set_role_enabled

    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    set_role_enabled(db_session, SELF_SUB, "announcer", enabled=False)
    db_session.commit()

    r = http.post(ADMIN_FORMS[0],
                  data={"sub": SELF_SUB, "role": "announcer", "enabled": "1",
                        "csrf_token": _csrf_of(http)},
                  follow_redirects=False)
    assert r.status_code == 303, f"預期 303,實得 {r.status_code} {r.text[:200]}"

    db_session.expire_all()
    assert "announcer" in db_session.get(AppUser, SELF_SUB).active_roles()


def test_admin_page_has_csrf_in_every_form(app_client, db_session):
    """後台頁上**每一個** `<form>` 都要有 csrf 的 hidden input。

    🔴 後端驗了而模板忘了放,症狀是**那個按鈕從此無效** —— 而它回 403,
       看起來像權限問題。這一條把兩邊綁在一起。
    """
    http, transport = app_client
    _login(http, transport)
    _grant_all(db_session)
    html = http.get("/inbox/admin/users").text

    forms = re.findall(r"<form\b.*?</form>", html, re.S)
    assert forms, "後台頁沒有任何 <form> —— 這支測試會變成空檢查"
    for form in forms:
        # T48:GET 表單(搜尋)**反過來不得帶** token —— 帶了會進網址列、瀏覽紀錄與 Referer
        #   (模板開頭的規矩)。只有 GET 表單豁免,所以至少還要有一張 POST 表單被驗到。
        if re.match(r'<form\b[^>]*\bmethod="get"', form):
            assert "csrf_token" not in form, f"🔴 GET 表單帶了 csrf_token(會進網址):{form[:160]}"
            continue
        m = re.search(r'name="csrf_token"\s+value="([^"]*)"', form)
        assert m, f"🔴 有一個表單沒帶 csrf_token:{form[:160]}"
        # 🔴 **值也要驗,不能只驗欄位名在不在。** 突變檢查抓到的:
        #    把 `"csrf_token": csrf_token_for(request)` 改成 `""` 之後,
        #    `name="csrf_token"` 仍然在頁面上,而每一次送出都會 403
        #    —— **後台完全不能用,而這支測試是綠的**。
        assert re.fullmatch(r"[0-9a-f]{64}", m.group(1)), (
            f"🔴 csrf_token 的值不是 HMAC 輸出:{m.group(1)!r}"
        )
