# -*- coding: utf-8 -*-
"""OIDC 登入路由(T04):`/oidc/login`、`/oidc/callback/`、`/me`。

用途: 把 Authorization Code + PKCE 的兩段流程接起來,並在每一次請求上
      維護 session(含契約 §3.3 要求的伺服器端主動續期)。
副作用: 設定/刪除 cookie、對 IdP 發請求、在記憶體建立 session。

🔴 這支模組刻意**不做授權判定**。首登建號、自動授 `reader`、待開通頁
   一律是 T05 的事。理由:登入(你是誰)與授權(你能做什麼)混在一起,
   之後要單獨停用 `reader`(portal 核可條件 C2)就沒有下手的地方。
"""

from __future__ import annotations

import secrets


from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.templating import make_templates, nav_context
from app.oidc import (
    LoginFailed,
    OidcClient,
    OidcError,
    code_challenge_for,
    log_event,
    new_code_verifier,
)
from app import silent_login
from app.session import (
    QUIET_COOKIE,
    REFRESH_MARGIN_SECONDS,
    SESSION_COOKIE,
    SILENT_STATE_PREFIX,
    TX_COOKIE,
    TX_TTL_SECONDS,
    PendingLogin,
    SessionData,
    SessionStore,
)


def _display_claim(claims: dict, key: str) -> str | None:
    """取一個顯示用 claim;不是非空字串就當作沒有(T08e)。

    參數: claims — 已驗簽的 ID token claims;key — claim 名
    回傳: 去頭尾空白後的字串,或 None
    副作用: 無
    ⚠ Keycloak 的屬性 mapper 沒設 `multivalued=false` 時,claim 會是陣列 `["林某某"]`
      (portal RFWO-NAME 段記過)—— 照印會在頁尾出現 `['林某某']`。這裡只收字串,
      其他形狀一律當作沒有,讓頁尾退回下一個可用的值,而不是印出一個怪東西。
    """
    value = claims.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None

# T19:待開通頁用的「角色 → 使用者看得懂的功能名稱」。只用於顯示。
_ROLE_FEATURE = {
    "reader": "讀取自己的訊息與公告",
    "sender": "寄站內信",
    "announcer": "發布公告",
    "admin": "管理角色與推送來源",
}


# T26:名冊同步 step-up 的 scope。🔴 **只有**同步按鈕帶它;一般登入維持 `openid`
#   (`directory:read` 的 audience mapper 會讓 token 的 aud 含 portal-admin —— 帶進每一次登入,
#    等於每一張登入 token 都讀得到全公司名冊。portal 手冊 §2)。
DIRECTORY_SCOPE = "openid directory:read"

# T17 複驗 #5:IdP 回傳的 `error` 只認這些代碼(RFC 6749 §4.1.2.1、OIDC Core §3.1.2.6)。
#   🔴 `error` 是網址參數 —— 任何人都能做一個連結把任意文字塞進來。原樣寫進 log 會讓使用者可控的
#      文字(人名、查詢字串、幾 KB 的垃圾)進入 log,違反「log 只放 id、sub 與固定代碼」;
#      原樣當錯誤代碼丟出去則會進錯誤頁與例外處理的 log。不在表上的一律記 `other`。
_KNOWN_IDP_ERRORS = frozenset({
    "invalid_request", "unauthorized_client", "access_denied", "unsupported_response_type",
    "invalid_scope", "server_error", "temporarily_unavailable",
    "interaction_required", "login_required", "account_selection_required", "consent_required",
    "invalid_request_uri", "invalid_request_object", "request_not_supported",
    "request_uri_not_supported", "registration_not_supported",
})


def _idp_error_code(error: str | None) -> str:
    """IdP 的 `error` 參數 → 可以寫進 log 的固定代碼(已知代碼原樣,其他一律 `other`)。"""
    return error if error in _KNOWN_IDP_ERRORS else "other"


def _same_state(got: str | None, expected: str) -> bool:
    """定時比對 state。

    🔴 比 **bytes**,不比 str(T17 複驗 #6):`secrets.compare_digest` 遇到非 ASCII 的 str 會丟 TypeError,
       網址上的 state 是任何人都能填的 —— 填一個 `é` 就是一個 500(而且 500 走不到安全標頭的中介層)。
    """
    if not got:
        return False
    return secrets.compare_digest(got.encode("utf-8", "surrogatepass"),
                                  expected.encode("utf-8", "surrogatepass"))


def _landing_path(base_path: str, roles) -> str:
    """登入完成後該去哪一頁(T18)。

    參數: base_path — 例 `/inbox`;roles — 該人**登入當下**的啟用角色
    回傳: 站內相對路徑
    副作用: 無

    順序即優先序:能讀信 → 收件匣;能管角色 → 角色後台;能發公告 → 發布頁;都不能 → 待開通頁。
    🔴 為什麼不是「有角色 → 收件匣,沒角色 → 待開通」兩分:`admin` **刻意不含** `read_own`
       (`app/authz.py`,DI-2 條件②:停用 reader 要對管理員也有效)。只有 admin 的人若被導到
       收件匣會得 403,導到待開通頁則會看到錯的「你的帳號尚未開通」—— 兩種都是在告訴他假話。
    ⚠ 原本一律導 `/me`(JSON 探針),是 T04 先求能驗證登入的暫時做法,T08 該改而沒改
      (T04/T05 dev-log 遺留項;稽核 UXF-01 等 4 條)。`/me` 本身保留給探針。
    ⚠ 刻意**不**收 `?next=`(登入後回原頁):那會新增一條轉址面,要同站白名單與測試,
      延到 T12 與優化計畫書 U7 一起做。
    """
    from app.authz import (
        CAP_MANAGE_ROLES,
        CAP_PUBLISH_ANNOUNCEMENT,
        CAP_READ_OWN,
        has_capability,
    )

    if has_capability(roles, CAP_READ_OWN):
        return f"{base_path}/"
    if has_capability(roles, CAP_MANAGE_ROLES):
        return f"{base_path}/admin/users"
    if has_capability(roles, CAP_PUBLISH_ANNOUNCEMENT):
        return f"{base_path}/announcements/new"
    return f"{base_path}/pending"


def build_auth_router(*, settings, oidc: OidcClient, store: SessionStore, clock) -> APIRouter:
    """建立 auth 路由。

    參數:
      settings — Settings 快照
      oidc     — OidcClient(已注入 transport 與 clock)
      store    — SessionStore
      clock    — 回傳 epoch 秒的可呼叫物
    回傳: APIRouter(呼叫方負責加 `/inbox` 前綴)
    副作用: 無(只組 router)
    """
    router = APIRouter(tags=["auth"])
    cookie_kwargs = store.cookie_kwargs(settings.base_path)

    # T26:同步按鈕的兩個相依。🔴 順序 = 能力在前、CSRF 在後(reader 要拿到 403 `forbidden`)。
    from app.authz import CAP_MANAGE_ROLES, require_capability
    from app.csrf import require_csrf

    _require_manage_roles = require_capability(CAP_MANAGE_ROLES)
    _require_csrf = require_csrf
    # T08c:共用的模板環境(`taipei` 過濾器只在 app/templating.py 登記一次)
    templates = make_templates()

    # 🔴 登出後的落地頁,必須是 client 已登記的 post-logout 值之一,**逐字**。
    #    登記的兩個是 `/inbox/` 與 `/inbox/logged-out/`;選後者的理由見
    #    `logged_out()` 的 docstring。未登記的值會讓 Keycloak 拒絕導回,
    #    使用者停在 IdP 頁面上,而我方 log 只看到「他登出了」——一切正常。
    post_logout_redirect = f"{settings.public_base_url.rstrip('/')}{settings.base_path}/logged-out/"

    def _current(request: Request):
        """取當前 session(委派給 `app.deps.resolve_session`)。

        🔴 續期邏輯**不**寫在這裡:它必須對每一個已認證端點生效,
        所以放在 `app/deps.py`。留在本 closure 裡只有 `/me` 用得到,
        而業務端點(T08 起)少接的那一個就是「登入 5 分鐘後靜默未登入」。
        """
        from app.deps import resolve_session

        return resolve_session(request)

    def _session_from_tokens(tokens: dict, *, nonce: str) -> SessionData:
        """把 callback 換回來的 token 轉成 SessionData,並完成首登建號。

        參數: tokens — token 端點回應;nonce — 本次登入發出的一次性值(**必比**)
        回傳: SessionData
        錯誤: id_token 驗不過 → OidcError(401)
        副作用: 驗簽 + **寫資料庫**(建號 / 更新 L1 快取 / 授角色)

        ⚠ 只服務 callback。續期那條路在 `app/deps.py` —— 兩者的差別是
        **續期換來的 id_token 依規範不帶 nonce**;合成一個函式會讓
        「nonce 要不要比」變成一個參數,而那個參數遲早會被傳錯。
        """
        access = tokens.get("access_token", "")
        id_token = tokens.get("id_token", "")
        claims = oidc.verify_id_token(id_token, nonce=nonce, access_token=access or None)
        expires_in = float(tokens.get("expires_in", 300))

        # 🔴 首登建號 / 每次登入的身分維護就掛在這裡——**驗簽通過之後**。
        #    掛在驗簽之前等於讓任何人送一個 sub 就能在我方建號。
        #    `display_name` 只從**這個** claims 取,是 L1 快取的唯一寫入路徑。
        from app.db import session_scope
        from app.repo import ensure_user_on_login

        with session_scope() as db:
            ensure_user_on_login(
                db,
                sub=claims["sub"],
                display_name=claims.get("name"),
                bootstrap_admin_subs=settings.bootstrap_admin_subs,
                auto_grant_reader=settings.auto_grant_reader,
                auto_grant_sender=settings.auto_grant_sender,
            )

        return SessionData(
            sub=claims["sub"],
            idp_sid=claims.get("sid"),
            access_token=access,
            refresh_token=tokens.get("refresh_token"),
            id_token=id_token,
            access_expires_at=clock() + expires_in,
            created_at=clock(),
            # T08e:頁尾「登入身分」的顯示用欄位(契約 v4.0 §4.2)。只取自**驗簽之後**的
            #   claims —— 與 `display_name` 同一個理由:驗簽之前的值是任何人都能送的字串。
            #   🔴 不進 log(§4.2.4);不當鍵、不作授權依據(§4.2.2)。
            username=_display_claim(claims, "preferred_username"),
            name=_display_claim(claims, "name"),
            name_zh=_display_claim(claims, "name_zh"),
        )

    # ── 登入 ──────────────────────────────────────────────────────
    @router.get("/oidc/login", include_in_schema=False)
    def login(request: Request):
        """導向 Keycloak 授權端點(Authorization Code + PKCE S256)。

        回傳: 302
        副作用: 設 `inbox_oidc_tx` cookie(存 state/nonce/verifier 的索引)
        """
        verifier = new_code_verifier()
        pending = PendingLogin(
            state=secrets.token_urlsafe(24),
            nonce=secrets.token_urlsafe(24),
            code_verifier=verifier,
            created_at=clock(),
        )
        tx_key = store.start_login(pending)
        url = oidc.authorization_url(
            state=pending.state, nonce=pending.nonce, code_challenge=code_challenge_for(verifier)
        )

        # 🔴 契約 v2.14 的落點:把**實際要送出的** redirect_uri 印出來,
        # 供人眼與 client 登記值逐字比對。PLM 的事故是實際送出值與登記值不同,
        # 而錯誤停在 Keycloak 的頁面、自家 log 是空的——這一行就是那個空的 log。
        log_event(
            "oidc_login_redirect",
            redirect_uri=oidc.redirect_uri,
            code_challenge_method="S256",
            scope="openid",
        )

        resp = RedirectResponse(url, status_code=302)
        resp.set_cookie(TX_COOKIE, store.seal(tx_key), max_age=TX_TTL_SECONDS, **cookie_kwargs)
        return resp

    # ── callback ──────────────────────────────────────────────────
    # 🔴 路徑**帶結尾斜線**,逐字對齊 client 登記值
    # `https://catsapp.sporton.com.tw/inbox/oidc/callback/`。
    # OAuth 對 redirect_uri 是逐字比對:少一個斜線就是另一個值。
    @router.get("/oidc/callback/", include_in_schema=False)
    def callback(request: Request, code: str | None = None, state: str | None = None,
                 error: str | None = None):
        """接 IdP 的授權碼,換 token、驗 id_token、建 session。

        回傳: 302 到依角色決定的落地頁(T18,見 `_landing_path`)
        副作用: 建立 session、設 session cookie、刪交易 cookie
        """
        if state and state.startswith(SILENT_STATE_PREFIX):
            # T16c:浮動窗的靜默登入。🔴 這條路上**一律轉址回窗內**,不算繪錯誤頁(見 `_silent_callback`)
            return _silent_callback(request, code=code, state=state, error=error)
        if error:
            # IdP 明確回錯(使用者按取消、consent 被拒)——不是我方的錯,別當 500
            # 🔴 只記 / 只丟固定代碼(T17 複驗 #5,見 `_idp_error_code`)
            # ⚠ 變數不叫 `code`:那是授權碼的名字,log 守門(`test_redline_teeth.py`)不准它進 log
            idp_error = _idp_error_code(error)
            log_event("oidc_callback_idp_error", error=idp_error)
            # T26:名冊同步的 step-up 也走這條 callback。它失敗時要說「沒有寫入任何資料」,
            #   不是「登入沒有完成」(那個人明明還登入著)。只在 state 對得上時才採信交易種類。
            failed = store.take_login(store.unseal(request.cookies.get(TX_COOKIE)))
            if failed is not None and failed.purpose == "directory" and _same_state(state, failed.state):
                raise OidcError(400, "directory_step_up_failed", "名冊同步的登入確認被 IdP 拒絕")
            raise LoginFailed(400, idp_error, "IdP 回傳錯誤")

        pending = store.take_login(store.unseal(request.cookies.get(TX_COOKIE)))
        if pending is None:
            # 交易不存在:cookie 過期、被清、或**同一個 callback 被重放第二次**
            raise LoginFailed(400, "no_login_transaction", "登入交易不存在或已用過")
        if not _same_state(state, pending.state):
            # state 是 CSRF 防護;不符一律拒,且**不建 session**
            log_event("oidc_state_mismatch")
            raise LoginFailed(400, "state_mismatch", "state 不符")
        if not code:
            raise LoginFailed(400, "missing_code", "缺授權碼")

        if pending.purpose == "directory":
            # T26:名冊同步的 step-up —— **不建 session、不動既有 session**,見 `_directory_callback`
            return _directory_callback(request, pending, code)

        try:
            tokens = oidc.exchange_code(code=code, code_verifier=pending.code_verifier)
            data = _session_from_tokens(tokens, nonce=pending.nonce)
        except OidcError as exc:
            # 💡 契約 v2.17:壞 code 在這裡會得到 `invalid_grant`,
            # 而 secret 錯會是 `invalid_client`——log 這個代碼就能分辨兩者。
            log_event("oidc_callback_failed", error=exc.code)
            raise LoginFailed(exc.status_code, exc.code, exc.detail) from exc

        key = store.create(data)
        log_event("oidc_login_ok", sub=data.sub)

        # T18:依登入當下的本地角色決定落地頁。角色在 `_session_from_tokens` 裡的首登建號 /
        #   bootstrap 比對**之後**才讀,所以新同事第一次登入就拿得到自動授與的 reader。
        from app.db import session_scope
        from app.repo import get_user

        with session_scope() as db:
            user = get_user(db, data.sub)
            roles = user.active_roles() if user is not None else []
        resp = RedirectResponse(_landing_path(settings.base_path, roles), status_code=302)
        resp.set_cookie(SESSION_COOKIE, store.seal(key), **cookie_kwargs)
        resp.delete_cookie(TX_COOKIE, path=cookie_kwargs["path"])
        return resp

    # ── T16c:浮動窗的靜默登入(後半)─────────────────────────────────
    def _silent_callback(request: Request, *, code: str | None, state: str, error: str | None):
        """靜默登入(`prompt=none`)回來之後。前半在 `app/silent_login.py::start`。

        回傳: 302 —— 成功回交易裡存的窗內路徑;**任何**失敗回同一個路徑(沒有交易時回窗的根)並種安靜 cookie
        副作用: 成功時建 session(首登建號照常,與一般登入同一個 `_session_from_tokens`)
        🔴 不 raise、不算繪錯誤頁:callback 的 CSP 是 `frame-ancestors 'none'`,在 iframe 裡算繪
           = 一片空白;轉址回 `/inbox/dock/…` 才看得到「請先登入」。
        🔴 目的地只取自**伺服器端的交易**,不取自網址(`?next=` 一律不讀)。
        ⚠ 失敗不分原因(IdP 說沒登入、交易過期、state 不符、換 token 失敗):對窗來說都是
          「現在沒辦法登入」,差別只進 log。
        """
        # 🔴 只讀**這個 state 那一槽**的交易(T17 複驗 #4,見 `silent_login.tx_cookie_name`):
        #    對不上的 callback 讀不到、也就吃不掉別人進行中的靜默登入。
        tx_cookie = silent_login.tx_cookie_name(state)
        pending = store.take_login(store.unseal(request.cookies.get(tx_cookie)))
        ok = pending is not None and pending.purpose == "silent" and _same_state(state, pending.state)
        target = pending.next_path if ok and pending.next_path else silent_login.dock_prefix(settings.base_path)
        if not silent_login.is_dock_path(target, settings.base_path):
            target = silent_login.dock_prefix(settings.base_path)   # 防呆:不可能發生,發生了也不轉去別處

        def give_up():
            return silent_login.give_up(target, store=store, base_path=settings.base_path, state=state)

        if error:
            # IdP 的固定代碼(`login_required` / `interaction_required` …)—— 但網址參數任何人都能填,
            # 🔴 一律經白名單(T17 複驗 #5)
            log_event("oidc_callback_idp_error", error=_idp_error_code(error), via="silent")
            return give_up()
        if not ok:
            log_event("oidc_state_mismatch", via="silent")
            return give_up()
        if not code:
            return give_up()
        try:
            tokens = oidc.exchange_code(code=code, code_verifier=pending.code_verifier)
            data = _session_from_tokens(tokens, nonce=pending.nonce)
        except OidcError as exc:
            log_event("oidc_callback_failed", error=exc.code, via="silent")
            return give_up()
        key = store.create(data)
        log_event("oidc_login_ok", sub=data.sub, via="silent")
        resp = RedirectResponse(target, status_code=302)
        resp.set_cookie(SESSION_COOKIE, store.seal(key), **cookie_kwargs)
        resp.delete_cookie(tx_cookie, path=cookie_kwargs["path"])
        resp.delete_cookie(QUIET_COOKIE, path=silent_login.dock_prefix(settings.base_path))
        return resp

    # ── T26:名冊同步(step-up)─────────────────────────────────────
    def _directory_callback(request: Request, pending: PendingLogin, code: str):
        """名冊同步 step-up 的後半:換 token → 驗本人 → 取名冊 → 存預覽。

        參數: pending — `purpose="directory"` 的交易(state 已在 callback 比對過);code — 授權碼
        回傳: 303 到預覽頁
        副作用: 對 IdP 換 token、對 portal-admin 取名冊、在**記憶體**存一份預覽;**不寫資料庫**
        錯誤: 換人 → 400 `directory_wrong_person`;換 token 失敗 → 400 `directory_step_up_failed`;
              portal 拒絕 → 502 `directory_denied`;portal 失敗 / 逾時 / 形狀不對 → 502 `directory_unavailable`
              (🔴 全部**零寫入**:計畫書 §3.5-3、4)

        🔴 step-up 換到的 token(能讀全公司名冊)**只活在這個函式的區域變數裡**:
           不寫進 session、不落地、不進 log、不進例外訊息;用一次即丟。
           登入 session 的 token 原封不動(`tests/test_directory.py` 釘住)。
        """
        from app.authz import CAP_MANAGE_ROLES, Forbidden, has_capability
        from app.db import session_scope
        from app.deps import resolve_session
        from app.directory import DirectoryMalformed, build_preview, parse_directory
        from app.repo import get_user

        # ① 這個瀏覽器現在登入的人,必須就是按下同步的那個人
        session_key, data = resolve_session(request)
        if data.sub != pending.for_sub:
            log_event("directory_sync_rejected", sub=data.sub, reason="session_changed")
            raise OidcError(400, "directory_wrong_person", "同步途中 session 換了人")
        # ② 他現在仍有 manage_roles(按下按鈕之後可能被停用;每一步都重查,不信先前的判斷)
        with session_scope() as db:
            user = get_user(db, data.sub)
            if user is None or not has_capability(user.active_roles(), CAP_MANAGE_ROLES):
                raise Forbidden(CAP_MANAGE_ROLES)

        try:
            tokens = oidc.exchange_code(code=code, code_verifier=pending.code_verifier)
            access = tokens.get("access_token", "")
            claims = oidc.verify_id_token(tokens.get("id_token", ""), nonce=pending.nonce,
                                          access_token=access or None)
        except OidcError as exc:
            log_event("directory_sync_rejected", sub=data.sub, reason="step_up_failed", error=exc.code)
            raise OidcError(400, "directory_step_up_failed", "名冊同步的登入確認沒有完成") from None
        # ③ 🔴 token 的 sub 必須等於本人:IdP 那邊可能已換成另一個帳號(同一瀏覽器中途換人)。
        #    不符就停在這裡 —— **不呼叫名冊**(別人的 token 不能拿來替這個 session 讀全公司名冊)。
        if claims.get("sub") != pending.for_sub:
            log_event("directory_sync_rejected", sub=data.sub, reason="token_sub_mismatch")
            raise OidcError(400, "directory_wrong_person", "step-up token 的 sub 與操作者不同")

        # ④ 取名冊。🔴 網址只來自設定(SSRF);任何失敗都**零寫入**
        try:
            status, payload = oidc.get_with_bearer(settings.directory_url, access, timeout=10.0)
        except Exception as exc:     # 逾時、連不上、DNS —— 一律當「取不到」
            # ⚠ 只記例外的**類別名**:例外訊息可能帶 URL 或標頭片段
            log_event("directory_fetch_failed", sub=data.sub, reason=type(exc).__name__)
            raise OidcError(502, "directory_unavailable", "名冊取不到") from None
        if status in (401, 403):
            log_event("directory_fetch_failed", sub=data.sub, status=status)
            raise OidcError(502, "directory_denied", "portal 拒絕讀名冊")
        if status != 200:
            log_event("directory_fetch_failed", sub=data.sub, status=status)
            raise OidcError(502, "directory_unavailable", "名冊取不到")
        try:
            snapshot = parse_directory(payload)
        except DirectoryMalformed:
            log_event("directory_fetch_failed", sub=data.sub, reason="malformed")
            raise OidcError(502, "directory_unavailable", "名冊形狀不對") from None

        with session_scope() as db:
            preview = build_preview(db, snapshot, actor_sub=data.sub)
        store.put_preview(session_key, preview)
        log_event("directory_previewed", sub=data.sub, total=preview.counts["total"],
                  added=preview.counts["added"], changed=preview.counts["changed"],
                  gone=preview.counts["gone"])
        resp = RedirectResponse(f"{settings.base_path}/admin/directory/preview", status_code=303)
        resp.delete_cookie(TX_COOKIE, path=cookie_kwargs["path"])
        return resp

    @router.post("/admin/directory/sync", include_in_schema=False)
    def directory_sync(request: Request, identity=Depends(_require_manage_roles), _csrf=Depends(_require_csrf)):
        """「從平台同步」按鈕:發起 step-up(`openid directory:read`)。

        回傳: 303 到 IdP 授權端點(Keycloak 已有 SSO session,不會再問密碼)
        副作用: 在記憶體建一筆 `purpose="directory"` 的登入交易、設交易 cookie
        錯誤: 非 admin → 403(🔴 能力檢查在 CSRF 之前:沒權限的人不該得到「頁面過期」這種答案)

        ⚠ 計畫書 §3.1 原寫 `GET`,實作改 **POST + CSRF**:發起一次會換到「全公司名冊讀取權」的授權,
          不應該能被別站一個 `<img src>` 觸發(見 T26 dev-log〈與計畫書的差異〉)。
        🔴 表單上的任何欄位(例 `url`)一律不讀 —— 名冊網址只來自設定。
        """
        sub, _roles = identity
        verifier = new_code_verifier()
        pending = PendingLogin(
            state=secrets.token_urlsafe(24),
            nonce=secrets.token_urlsafe(24),
            code_verifier=verifier,
            created_at=clock(),
            purpose="directory",
            for_sub=sub,
        )
        tx_key = store.start_login(pending)
        url = oidc.authorization_url(
            state=pending.state, nonce=pending.nonce, code_challenge=code_challenge_for(verifier),
            scope=DIRECTORY_SCOPE,
        )
        log_event("directory_step_up_redirect", sub=sub, scope=DIRECTORY_SCOPE)
        resp = RedirectResponse(url, status_code=303)
        resp.set_cookie(TX_COOKIE, store.seal(tx_key), max_age=TX_TTL_SECONDS, **cookie_kwargs)
        return resp

    # ── 自發登出(契約 §10,方向一)────────────────────────────────
    @router.get("/logout", include_in_schema=False)
    def logout(request: Request):
        """使用者主動登出:**先清本地 session**,再導 IdP 的 end_session。

        回傳: 302(有 session → IdP;無 session → 已登出頁)
        副作用: 刪除本地 session 與 session cookie

        🔴 順序不能反。先導 IdP 的話,使用者中途關掉分頁、或 IdP 當下不可用,
        本地 session 就還活著——他按了登出,而 inbox 還認得他。
        本地清除是我方能保證的部分,IdP 那一段是 best-effort。
        """
        key = store.unseal(request.cookies.get(SESSION_COOKIE))
        data = store.get(key)
        store.delete(key)          # ← 先刪,再組導向

        if data is None:
            # 沒有 session 就沒有 id_token_hint,拿去 end_session 只會得到
            # 一個要使用者確認的頁面。直接送他到已登出頁,語意正確也少一次往返。
            target = f"{settings.base_path}/logged-out/"
        else:
            target = oidc.end_session_url(
                id_token_hint=data.id_token,
                post_logout_redirect=post_logout_redirect,
            )
            log_event("oidc_logout", sub=data.sub)

        resp = RedirectResponse(target, status_code=302)
        resp.delete_cookie(SESSION_COOKIE, path=cookie_kwargs["path"])
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── 被通知登出(契約 §10.3,方向二)────────────────────────────
    # 🔴 路徑**無結尾斜線**,逐字對齊 client 的 `frontchannel.logout.url`
    #    登記值 `https://catsapp.sporton.com.tw/inbox/oidc/frontchannel-logout`。
    #    §10.3a:真正的規格不是「無斜線」,是**與登記值逐字相同**——
    #    Keycloak 拿它去**呼叫**而非比對,差一個字元的症狀是**端點零呼叫**,
    #    而那與「設定根本沒套用」完全無法區分(PLM 2026-08-14 前例)。
    @router.get("/oidc/frontchannel-logout", include_in_schema=False, status_code=204)
    def frontchannel_logout(request: Request, sid: str | None = None, iss: str | None = None):
        """IdP 通知登出(front-channel):清 session、回 204。

        參數: sid / iss — Keycloak 會帶(portal 註冊時開 `session.required=true`);
              **帶與不帶都必須能處理**
        回傳: 204(永遠;冪等)
        副作用: 刪除 session 與 session cookie —— **只有刪,沒有別的**

        🔴 本端點**免認證**:契約 §10.3——IdP 是以 iframe 載入它,
        那個請求不會帶任何 API token。免認證的代價由「只准刪」來封住:
        「**被任意第三方呼叫的最壞後果必須是使用者被登出**」。
        故此處不得建立 session、不得寫業務資料、不得依 sid 反查任何個資。

        🔴 兩條刪除路徑都要有,少一條就會靜默漏掉:
          ① 依 `sid` 刪 —— IdP 的 iframe **可能沒有那個人的 cookie**
             (分頁凍結、cookie 政策、或從別的脈絡發起)。只靠 cookie 的實作
             在那種情況下靜默不生效:使用者以為登出了,inbox 還是登入狀態。
             這也是 T04 決定「session 放伺服器端」的唯一理由。
          ② 依本次請求的 cookie 刪 —— 同站 iframe 通常帶得到 cookie,
             而**無 `sid` 的呼叫只有這條路**。
        """
        removed = 0
        if sid:
            removed += store.delete_by_idp_sid(sid)
        key = store.unseal(request.cookies.get(SESSION_COOKIE))
        if key:
            store.delete(key)
            removed += 1
        # 只記事件與數量,不記 sid 內容也不記 sub(§10.3 的最小副作用原則)
        log_event("oidc_frontchannel_logout", removed=removed, had_sid=bool(sid))

        resp = Response(status_code=204)
        resp.delete_cookie(SESSION_COOKIE, path=cookie_kwargs["path"])
        # 🔴 被快取的登出等於登出無效,而症狀是「有時登得出、有時登不出」
        #    ——間歇性症狀沒有人查得動。
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── 已登出頁 ──────────────────────────────────────────────────
    @router.get("/logged-out/", include_in_schema=False, response_class=HTMLResponse)
    def logged_out(request: Request):
        """已登出說明頁(登出後的落地頁)。

        回傳: 200 HTML
        副作用: 無

        🔴 為什麼需要這一頁,而不是像原本規劃那樣導回 `/inbox/`:
        導回 `/inbox/` 會讓未登入者立刻被推去 IdP 登入頁,使用者**看不出
        登出成功沒有**;而萬一 SSO session 還在,他會被**靜默登回去**
        ——那正是契約 §10 緣起描述的「登出看起來沒用」。
        本路徑 `/inbox/logged-out/` **早已在 client 的 post-logout 登記值裡**,
        所以改用它不需要 portal 動任何設定。
        """
        return templates.TemplateResponse(
            request=request,
            name="logged_out.html",
            # T08b:模板要用 base_path 組本地 Bootstrap 的路徑(不寫死 /inbox/)
            context={"login_url": f"{settings.base_path}/oidc/login", "base_path": settings.base_path},
            headers={"Cache-Control": "no-store"},
        )

    # ── 身分探針 ──────────────────────────────────────────────────
    # ── 待開通頁(契約 §4.3 的雞生蛋解法)────────────────────────
    @router.get("/pending", include_in_schema=False, response_class=HTMLResponse)
    def pending(request: Request, session=Depends(_current)):
        """待開通頁:顯示**本人的 `sub`** 供自助交給管理員。

        回傳: 200 HTML(已登入即可見,不要求任何角色)
        副作用: 無

        🔴 為什麼是 200 而不是 403:這一頁本身就是 403 的**去處**。
        把它也做成 403 會讓使用者看到一個沒有下一步的錯誤頁,
        而契約 §4.3 明文建議「待開通頁顯示使用者自己的 sub 供自助取得」。
        """
        _key, data = session
        # T19:依角色說三種話(UXF-10、UXS-08)。原本一律寫「你的帳號尚未開通」,而 403 頁的
        #   「查看我的識別碼」會把**已開通**的人帶來這裡 —— 告訴他一件不是事實的事。
        #   opened = 有啟用中的角色(列出目前的功能,缺的請管理員開);disabled = 有角色列但全被停用;
        #   none = 從沒被開通過。⚠ 只讀角色顯示,不作任何授權判斷(這一頁本來就不要求角色)。
        from app.db import session_scope
        from app.repo import get_user

        with session_scope() as db:
            user = get_user(db, data.sub)
            active = user.active_roles() if user is not None else []
            has_rows = bool(user is not None and user.roles)
        state = "opened" if active else ("disabled" if has_rows else "none")
        features = [_ROLE_FEATURE[r] for r in active if r in _ROLE_FEATURE]
        return templates.TemplateResponse(
            request=request,
            name="pending.html",
            # 導覽列依實際角色(T19;原本固定為空 —— 已開通的人在這頁看不到回收件匣的入口)
            context={"sub": data.sub, "base_path": settings.base_path, "state": state,
                     "features": features, **nav_context(active, active="pending")},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/me")
    def me(session=Depends(_current)):
        """回報「我是誰」。

        回傳: 200 {"authenticated": true, "sub": ...} / 401
        副作用: 可能觸發續期(見 `_current`)

        用途有兩個,都刻意:
          ① 這是 T04 唯一能讓人**親眼看到登入成功**的頁面(第九條7);
          ② 續期是否真的有作用,只能靠「過了 300 秒還回 200」來證明。
        ⚠ T08 會把收件匣首頁接上來,callback 的導向目標屆時改成首頁。
        🔴 只回 `sub`,不回姓名/email——本服務不取那些 claim。
        """
        _key, data = session
        from app.db import session_scope
        from app.repo import get_user

        with session_scope() as db:
            user = get_user(db, data.sub)
            roles = user.active_roles() if user else []
        return {
            "authenticated": True,
            "sub": data.sub,
            "roles": roles,
            "access_expires_in": int(data.access_expires_at - clock()),
        }

    return router
