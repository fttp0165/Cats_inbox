# -*- coding: utf-8 -*-
"""cats-inbox FastAPI 應用進入點。

用途: 建立 app 實例、掛上 `/inbox` 前綴的路由。
副作用: 無(健康檢查不連 DB;OIDC 路由只在設定齊備時才註冊)。

🔴 為什麼路由前綴寫在應用裡,而不是靠 gateway 去掉前綴:
   本服務掛在 `catsapp.sporton.com.tw/inbox/`(D2″ 單一 hostname 之下),
   契約 §4.10 要求「前端 base path 必須設為你的子路徑」。
   把前綴放進應用,代表本機、容器、經 gateway 三種情境下的 URL **完全一致**;
   靠 gateway 改寫路徑的話,本機測全對、上線後靜態資源與 redirect 全歪,
   而那種錯只會在登入當下才發現(契約 §4.1 已記載同型的坑)。
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app import clock as clock_module
from app.config import get_settings
from app.oidc import LoginFailed, OidcClient, OidcError, log_event


def _mark_email_runs_interrupted(now) -> int:
    """把上一個行程沒寄完的公告 Email 紀錄標成 `interrupted`(T35c)。回傳筆數;副作用:UPDATE + commit。"""
    from app.announce_email import mark_interrupted
    from app.db import session_scope

    with session_scope() as s:
        return mark_interrupted(s, now=now)


def on_startup_email_check(*, now=None) -> None:
    """啟動時做的兩件事(T35c;《公告寄 Email 計畫書》§3.4 ④、§3.8)。

    1. 把 `sending` 的寄送紀錄標成 `interrupted` —— 單一 worker(Dockerfile 寫死 `--workers 1`,T35e 複驗 F8),
       啟動當下不可能有本行程自己的寄送在跑,所以還是 `sending` 的就是上次寄到一半。🔴 不補寄。
    2. log 一次寄信設定的狀態(只有原因代碼,不含任何值)。
    副作用: UPDATE `announcement_email_run`;寫 log
    🔴 DB 連不上**不擋啟動**:只記 `email_interrupt_check_failed`(健康檢查本來就不碰 DB,
       不能因為寄信的收尾而讓整個服務起不來)。
    """
    from datetime import datetime, timezone

    from app.announce_email import mail_config

    when = now or datetime.now(timezone.utc)
    try:
        n = _mark_email_runs_interrupted(when)
        if n:
            log_event("email_runs_interrupted", count=n)
    except Exception as exc:   # noqa: BLE001 —— 任何失敗都只記錄,不擋啟動
        log_event("email_interrupt_check_failed", error=type(exc).__name__)
    s = get_settings()
    try:
        _cfg, why = mail_config(host=s.smtp_host, port=s.smtp_port, from_addr=s.smtp_from, helo=s.smtp_helo)
    except Exception as exc:   # noqa: BLE001 —— T35e 複驗 F7:設定檢查本身出錯也不擋啟動
        # 🔴 只記類別名:例外訊息可能帶著 `.env` 的值(relay 位址、寄件信箱)
        log_event("email_config", status="disabled", reason="check_failed", error=type(exc).__name__)
        return
    log_event("email_config", status="ready" if why is None else "disabled", reason=why or "")


def create_app(*, transport=None, clock=None) -> FastAPI:
    """建立 app 實例。

    參數:
      transport — OIDC 的 HTTP 傳輸(測試注入替身;正式環境留空用 httpx)
      clock     — 回傳 epoch 秒的可呼叫物(測試可推進;正式環境用真實時鐘)
    回傳: FastAPI
    副作用: 無(不連線、不建表)

    做成工廠而不是模組層的單一實例,理由有二:
      ① OIDC 路由**是否註冊**取決於環境變數(見下),而模組層實例會在
         第一次 import 時就把設定凍住,測試無法在同一個行程裡驗兩種狀態;
      ② 傳輸與時鐘要能被注入——契約 §3.3 的兩條紅線(±30s、300 秒續期)
         只在時間邊界上出錯,沒有可注入的時鐘就只能靠人手動等 5 分鐘。
    """
    settings = get_settings()
    now = clock or clock_module.now
    # T35c:只有 DB 會被初始化的組態(OIDC 齊備)才做啟動檢查;健康檢查專用的空殼不碰 DB
    db_configured = bool(settings.oidc_issuer and settings.session_secret)

    @asynccontextmanager
    async def _lifespan(_app):
        """啟動 / 關閉鉤子。⚠ 測試的 `TestClient(app)` 不用 `with` 時不會觸發;啟動檢查另有直接呼叫的測試。"""
        if db_configured:
            on_startup_email_check()
        yield

    app = FastAPI(
        title="cats-inbox",
        version=__version__,
        lifespan=_lifespan,
        # T23:自動產生的 API 文件端點**全部關閉**(SAS-14、SAZ-08、SIS-11、UXF-13)。
        #   🔴 Swagger UI 的 HTML 引用外部 CDN —— 違反契約 §4.10「禁外部 CDN」,又被本服務自己的
        #      CSP 擋成白頁:既違規又沒用;openapi.json 免登入就能讀,列出全部端點(含推送 API)。
        #   推送來源的對接文件是 `docs/來源接入指南.md`。schema 仍由 FastAPI 產生,
        #   `app.openapi()` 照樣可呼叫(測試用它守推送契約,見 test_push.py)。
        #   ⚠ `redoc_url` 也要明寫 None:它的預設值是根路徑 `/redoc`,不寫就會留著一個沒人知道的端點。
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # 所有路由統一掛前綴;新增路由一律加進這個 router,不要直接掛 app
    router = APIRouter(prefix=settings.base_path)

    @router.get("/health", tags=["ops"])
    def health() -> dict:
        """健康檢查。

        回傳: {"status": "ok", "version": <版本常數>}
        副作用: 無

        🔴 **刻意不查 DB**(平台容器紅線)。理由:健康檢查是 orchestrator 判斷
        「要不要重啟/摘掉這個容器」的依據。把 DB 查詢放進來,等於讓 DB 一慢
        就把原本健康的 API 容器連帶判死,故障範圍反而被放大。
        DB 的可用性由 `cats-inbox-pg` 自己的 healthcheck 負責。
        """
        return {"status": "ok", "version": __version__}

    # ── OIDC 路由:設定齊備才註冊 ──────────────────────────────────
    # 🔴 這就是 T04 的回滾閥門(比照 portal 對 PLM 要求的 `PLM_SSO_ENABLED`
    #    預設 off、off 時行為逐字不變)。issuer 或 session secret 沒設好時
    #    **不註冊**登入路由,而不是註冊一個會在使用者點下去才炸的路由——
    #    「還沒設定完」因此是一個明確狀態(404),不是一個 500。
    if settings.oidc_issuer and settings.session_secret:
        from app.routes_admin import build_admin_router
        from app.routes_announcements import (
            build_announcements_router,
            build_publish_page_router,
        )
        from app.routes_auth import build_auth_router
        from app.routes_business import build_business_router
        from app.routes_inbox import build_inbox_router
        from app.routes_direct import build_direct_router
        from app.routes_audit import build_audit_router
        from app.routes_push import build_push_router
        from app.routes_settings import build_settings_router
        from app.session import SessionStore

        # 🔴 建立 engine,但**不** create_all —— schema 的唯一權威是
        #    `alembic/versions/`(見 `app/db.py` 檔頭)。engine 是 lazy 的,
        #    所以 DB 不可用時建立本身不會失敗,健康檢查也仍然是 200。
        from app.db import init_engine

        init_engine(settings.db_url or "postgresql+psycopg://localhost/cats_inbox")

        oidc = OidcClient(settings, transport=transport, clock=now)
        store = SessionStore(settings.session_secret, clock=now)
        router.include_router(build_auth_router(
            settings=settings, oidc=oidc, store=store, clock=now
        ))
        router.include_router(build_inbox_router(settings=settings))
        # T16a / T16c:人對人站內信 —— 完整頁 `/t/…` 與浮動窗 `/dock/…`(同一組處理函式)
        router.include_router(build_direct_router(settings=settings))
        router.include_router(build_announcements_router(settings=settings))
        router.include_router(build_publish_page_router(settings=settings))
        router.include_router(build_business_router())
        router.include_router(build_admin_router(settings=settings))
        # T16f:管理員訊息查詢(憲法 v1.12 A.3 唯一例外)
        router.include_router(build_audit_router(settings=settings))
        # T35b:「設定」頁(公告 Email 收 / 不收)。reader 即可
        router.include_router(build_settings_router(settings=settings))
        # T14a:推送 API(S2S)。🔴 它**只認服務憑證**,不讀 session cookie;
        #    沒有任何啟用中的來源時等於全拒(deny-by-default)。
        router.include_router(build_push_router(settings=settings))
        # `app.state` 是 `app/deps.py` 取用 store/oidc/clock 的唯一途徑
        # ——相依函式拿不到 closure,只拿得到 request。
        app.state.oidc = oidc
        app.state.session_store = store
        app.state.clock = now
        # T34:共用版面的更新說明要組「知道了」的表單路徑與回原頁的 `next`(context processor 拿不到 settings)
        app.state.base_path = settings.base_path

    app.include_router(router)

    # ── 安全標頭 + 逐請求 CSP nonce(T10,契約 §4.10「嚴格 CSP」)──────
    @app.middleware("http")
    async def _access_log(request, call_next):
        """本服務自己的存取紀錄:每個請求一行 JSON(T21)。

        副作用: 每個請求印一行 `{"event": "http_request", ...}` 到 stdout

        🔴 **只記路徑,不記查詢字串。** callback 的 `code` / `state` / `session_state`、
           front-channel 的 `sid` 都在查詢字串裡 —— uvicorn 內建的 access log 會把整條 URL 記下來
           (而且不是 JSON),所以映像以 `--no-access-log` 關掉它,改由這裡記(SDP-02、SIS-08)。
        ⚠ `/inbox/health` 的 2xx 不記:Docker 健康檢查每 30 秒一次,一天 2,880 行會蓋掉真正的事件。
           失敗的健康檢查照記 —— 那正是要看的。
        ⚠ 不記 client IP:經 gateway 轉發,而它對除錯沒有幫助、又是一個人員相關的值。
        """
        import time

        start = time.perf_counter()
        response = await call_next(request)
        path = request.url.path
        if not (path == f"{settings.base_path}/health" and response.status_code < 400):
            log_event("http_request", method=request.method, path=path,
                      status=response.status_code,
                      ms=round((time.perf_counter() - start) * 1000, 1))
        return response

    @app.middleware("http")
    async def _security_headers(request, call_next):
        """對**每一個**回應加上安全標頭,並發一個**這一次專用**的 CSP nonce。

        副作用: 在 `request.state.csp_nonce` 留下 nonce 供模板取用

        🔴 **為什麼是 middleware,不是逐路由加標頭:**
           逐路由加的話,下一個新頁面會忘記,而**忘記不會有任何症狀**
           ——頁面照樣顯示,只是沒有 CSP 保護。
           守門是 `tests/test_security.py::test_every_html_response_has_csp`,
           它**列舉所有回 HTML 的路由**,所以新頁面自動被涵蓋。

        🔴 **nonce 每個請求都不同。** 寫死一個等於完全沒有 nonce
           (攻擊者注入一次就永久有效),而寫死的版本在畫面上與正確的版本
           **一模一樣**。

        🔴 **`script-src` 只有這一次的 nonce**(T54 起;原本完全沒有這一項 = 零 JS)。
           唯一的腳本是 `assets/chat.js`(對話輸入框 Enter 送出),只在有對話輸入框的頁面以
           `<script nonce=…>` 載入。**不用 `'self'`**:統一入口是單一 hostname,同源上還有別的 App,
           `'self'` 會放行同 hostname 上任何一支腳本檔;nonce 只放行本服務在這次回應裡點名的那一支。
           🔴 不得加 `'unsafe-inline'`、`'unsafe-eval'`、外部網域(SSO 契約 §4.10 禁外部 CDN)。

        ⚠ `frame-ancestors 'none'` 表示**不可被嵌入 iframe**。
        🔴 T16c 起**唯一的例外是浮動訊息窗** `{base}/dock/`(含結尾斜線)底下:`'self'`,
           讓同一個 hostname 底下的各 App 嵌得進來(M6 計畫書 §3.4 ①)。後台、公告發布、
           角色管理、完整頁一律維持 `'none'`。判斷只寫在 `silent_login.is_dock_path` 一處;
           守門 `tests/test_dock.py` 列舉全部 HTML 路由。
           ⚠ `'self'` 擋得住別的網站,擋不住同站:同 origin 上任一 App 被 XSS,本來就能以本人身分
             操作收件匣 —— 窗不增加也不減少這個風險(計畫書 §7「同源共居」)。
        """
        import secrets

        from app.silent_login import is_dock_path

        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        ancestors = "'self'" if is_dock_path(request.url.path, settings.base_path) else "'none'"
        # T37:`frame-src` 原本沒寫,落回 `default-src 'none'` —— 本服務的頁面不能嵌 iframe。
        # 🔴 唯一的例外是完整對話頁(它把對話區嵌成同源 iframe,計畫書 §3.4 ⑦):由該路由在
        #    `request.state.csp_frame_src` 標記,不是看路徑猜 —— 只有真的輸出 iframe 的那一次回應才開。
        #    其他頁**明寫** 'none'(不靠落回),讀 CSP 的人不必知道落回規則。
        frame_src = getattr(request.state, "csp_frame_src", "'none'")
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; "
            f"style-src 'self' 'nonce-{nonce}'; "
            f"script-src 'nonce-{nonce}'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "form-action 'self'; "
            f"frame-src {frame_src}; "
            f"frame-ancestors {ancestors}; "
            "base-uri 'none'"
        )
        # 這兩個不屬於 CSP,但缺了同樣沒有症狀
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        # T23:動態回應一律 no-store(SAZ-10、PRC-11)。原本是逐路由手寫(9 處),而 JSON API
        #   一支都沒有 —— 收件匣內容可能被瀏覽器或中間快取留住。與 CSP 同一個理由放在這裡:
        #   逐路由加,下一支新路由會忘記,而忘記沒有症狀。
        #   ⚠ 只在**沒有**設定時補,不覆寫路由自己明寫的值;同源靜態資源(`/assets/`)例外 ——
        #     CSS 每次換頁都重抓是白費頻寬,而它不含任何人的資料。
        path = request.url.path
        if (path.startswith(f"{settings.base_path}/")
                and not path.startswith(f"{settings.base_path}/assets/")
                and "cache-control" not in response.headers):
            response.headers["Cache-Control"] = "no-store"
        # T47(Q-20261209-1430-b):靜態檔 `no-cache` —— 可以存,但每次用之前帶 ETag 回來問(沒變就 304)。
        #   🔴 根因(D15 遺留 2):不送 Cache-Control 時瀏覽器依 Last-Modified **自行推算**快取期,期間內完全不問;
        #      換上 v0.3.4 後入口首頁沿用舊 `dock.css`,而它是 portal.js 動態插入的,Ctrl+F5 也不重抓。
        #   ⚠ 不是 no-store(T23 的反向測試):CSS 不含任何人的資料,存著沒問題,問題只在「不問就用」。
        elif (path.startswith(f"{settings.base_path}/assets/")
                and "cache-control" not in response.headers):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ── 靜態資源(T08)────────────────────────────────────────────────
    # 🔴 掛載點是 `{base_path}/assets`,對應目錄 `app/static/assets`。
    #    portal 2026-08-03 踩過:檔案放在 mount 目錄**之外**時,
    #    它在 repo 裡、路徑也算得對,而 app 根本不會送出去 ——
    #    瀏覽器拿到 404,**整頁沒有樣式而伺服器零錯誤**。
    #    守門:`tests/test_static.py::test_every_template_asset_is_actually_served`
    #    ——它打實際的 URL,不是檢查檔案在不在 repo 裡(後者正是當時通過的那種檢查)。
    _assets = Path(__file__).parent / "static" / "assets"
    app.mount(f"{settings.base_path}/assets", StaticFiles(directory=str(_assets)), name="assets")

    # ── T08d:瀏覽器錯誤頁 ─────────────────────────────────────────────
    # 🔴 2026-10-08 真人冒煙時 Benny 在瀏覽器上看到 `{"error":"forbidden"}` 這種裸 JSON。
    #    只對**瀏覽器**換成頁面(Accept 含 text/html 且不是 /api/ 路徑);
    #    🔴 **狀態碼不變**,API 與非瀏覽器呼叫方仍拿 JSON(test_ui_finish 最後一支釘住)。
    # ⚠ 401 只給「登入」按鈕、**不自動導向 IdP**:深層頁未登入要不要導向是 T12 的決定。
    from app.templating import make_templates

    _error_templates = make_templates()
    _ERROR_TEXT = {
        "not_authenticated": ("請先登入", "你還沒有登入,或登入已過期。"),
        "forbidden": ("沒有這個功能的權限", "你的帳號目前沒有開通這個功能。把待開通頁上的識別碼交給管理員即可開通。"),
        "csrf_failed": ("頁面已過期", "這個頁面開太久了(或你在別的分頁重新登入過)。請重新整理後再送出一次。"),
        "not_found": ("找不到這個頁面", "網址可能打錯了,或這則內容已經不存在。"),
        # ── T19:原本這些情況對瀏覽器是「發生錯誤,請稍後再試」或裸 JSON ──
        # 🔴 session_expired:IdP session 逾時 / 續期失敗。文案原本叫人「稍後再試」,而該做的是重新登入。
        "session_expired": ("登入已過期", "你的登入已經過期(閒置太久或已在別處登出)。請重新登入。"),
        "login_failed": ("登入沒有完成", "登入流程中斷了(取消登入、按了上一頁,或在登入頁停留太久)。請重新登入一次。"),
        "cannot_disable_own_admin": ("不能停用自己的管理員角色", "停用自己的 admin 會讓你失去後台,而且重新登入也救不回來。需要的話請另一位管理員操作。"),
        "confirm_required": ("請確認清除所有人", "整批清除會清掉所有人的顯示名稱快取。若確定要做,請勾選「確認清除所有人」後再送出;只清一個人請填 sub。"),
        "user_not_found": ("查無此人", "本地與平台名冊都沒有這個人。先按角色後台的「從平台同步」,或請對方登入一次。"),
        # ── T26:平台名冊同步。🔴 失敗類一律寫明「沒有寫入任何資料」—— 管理員最需要知道的就是這一句 ──
        "directory_wrong_person": ("登入的帳號不一樣", "同步途中確認到的帳號和目前後台登入的帳號不同,已停止;沒有寫入任何資料。請登出後以自己的帳號重新登入,再按一次「從平台同步」。"),
        "directory_step_up_failed": ("同步沒有完成", "向登入服務確認身分的步驟沒有完成;沒有寫入任何資料。請回角色後台再按一次「從平台同步」。"),
        "directory_unavailable": ("平台名冊暫時取不到", "平台名冊暫時取不到(連不上、逾時,或回傳的資料不完整);沒有寫入任何資料。請過幾分鐘再按一次「從平台同步」;持續發生請通知平台管理員。"),
        "directory_denied": ("平台名冊暫時取不到", "平台拒絕了這次讀取:本服務尚未獲准讀名冊,或你的帳號沒有 directory-sync 角色;沒有寫入任何資料。請通知平台管理員。"),
        "directory_preview_gone": ("預覽已失效", "名冊預覽只保留 10 分鐘,而且寫入一次就作廢。請回角色後台重新按「從平台同步」。"),
        "person_disabled": ("這個帳號在平台上已停用", "平台上已停用的帳號(多半是離職)不能再授角色。"),
        "shared_account_not_allowed": ("共用帳號不能拿這個角色", "共用帳號背後不只一個人,稽核認不出是誰,所以不能持有 admin 或 announcer。reader 可以照常開。"),
        "method_not_allowed": ("這個網址不能直接開啟", "這是表單送出用的網址,請回到原本的頁面操作。"),
        "validation_failed": ("送出的內容不完整", "有欄位沒有填或格式不對。請回到原本的頁面重新填寫。"),
        "bad_request": ("送出的內容不正確", "請回到原本的頁面修正後再送出。"),
        "idp_unavailable": ("登入服務暫時連不上", "請過一分鐘再重新登入;持續發生請通知平台管理員。"),
        # ── T16a:人對人站內信 ──
        # 🔴 recipient_not_available 的文案**不得**說是哪一種情況(自己 / 停用 / 名冊沒有):
        #    說了,寄信表單就成了「查某人離職了沒」的工具(`tests/test_direct.py` 釘住)。
        "recipient_not_available": ("沒辦法寄給這個人", "對方目前無法接收站內信。請回到原本的頁面確認收件人。"),
        "rate_limited": ("寄送太頻繁", "每人每小時最多開 10 個新對話、寄 60 則訊息。請過一段時間再寄。"),
        # ── T56:對話傳圖片。🔴 一律寫明「這則沒有送出」:計畫書 §2.2 圖片不收時文字也不寫入 ──
        "bad_image": ("圖片格式不支援或已損壞", "只收 JPEG、PNG、WebP 照片(不收 GIF、SVG、PDF 或其他檔案)。這則訊息沒有送出,文字也沒有;請換一張圖再送。"),
        "image_too_large": ("圖片太大", "圖片上限 10 MB、4000 萬像素。這則訊息沒有送出,文字也沒有;請縮小後再送。"),
        "image_rate_limited": ("今天的圖片傳太多了", "每人 24 小時內最多傳 50 張圖片。這則訊息沒有送出;只傳文字不受影響。"),
        "invalid_characters": ("內容含不允許的字元", "內容裡有看不見的控制字元(常見於從別處複製貼上的文字)。請重新輸入後再送出。"),
        # ── T16f:管理員訊息查詢。🔴 一律寫明「沒有執行查詢、沒有留下紀錄」—— 管理員要知道這次不算數 ──
        "reason_required": ("請填寫查詢事由", "事由必填,至少 10 字(例:依哪一張調查單、為了什麼查)。這次沒有執行查詢,也沒有留下紀錄。"),
        "reason_too_long": ("事由太長", "事由最多 200 字。這次沒有執行查詢,也沒有留下紀錄。"),
        "criteria_required": ("請至少填一個條件", "寄件人、收件人、關鍵字至少填一項;不提供「某段期間全部列出」。這次沒有執行查詢,也沒有留下紀錄。"),
        "period_required": ("請填寫期間", "起、迄兩個日期都要填。這次沒有執行查詢,也沒有留下紀錄。"),
        "period_invalid": ("期間不正確", "日期格式應為 YYYY-MM-DD,且迄日不能早於起日。這次沒有執行查詢,也沒有留下紀錄。"),
        "period_too_long": ("期間太長", "期間最長 93 天(含頭含尾)。請分段查詢。這次沒有執行查詢,也沒有留下紀錄。"),
        # T16d:查詢額度。代碼同為 `rate_limited`,文案不能沿用寄信的那一句
        "query_rate_limited": ("查詢太頻繁", "每位管理員每小時最多查 30 次。這次沒有執行查詢,也沒有留下紀錄;請過一段時間再查。"),
        "unknown_person": ("查無此帳號", "平台名冊沒有這個帳號。已離開名冊的人請改填他的識別碼(sub)。這次沒有執行查詢,也沒有留下紀錄。"),
    }
    # 錯誤代碼沒有專屬文案時,依狀態碼退回的通用文案(T19)。
    _STATUS_FALLBACK = {400: "bad_request", 401: "not_authenticated", 404: "not_found",
                        405: "method_not_allowed", 422: "validation_failed", 429: "rate_limited",
                        503: "idp_unavailable"}

    def _wants_html(request) -> bool:
        """這個請求是瀏覽器在看頁面嗎(而不是程式在呼叫 API)。"""
        return ("text/html" in request.headers.get("accept", "")
                and "/api/" not in request.url.path)

    def _error_page(request, status: int, code: str, *, text_key: str | None = None):
        """算繪錯誤頁(狀態碼照舊)。

        參數: code — 畫面上顯示的錯誤代碼;text_key — 文案的鍵(預設 = code;
              沒有專屬文案時依狀態碼退回通用文案,T19)
        """
        key = text_key or code
        if key not in _ERROR_TEXT:
            key = _STATUS_FALLBACK.get(status, key)
        title, text = _ERROR_TEXT.get(key, ("發生錯誤", "請稍後再試,或回收件匣。"))
        # T16c:窗內的錯誤用窗的版面 —— `error.html` 會在窗內算出整套導覽列(登出、後台),而窗內不得有那些入口
        from app.silent_login import is_dock_path

        name = "dock/error.html" if is_dock_path(request.url.path, settings.base_path) else "error.html"
        return _error_templates.TemplateResponse(
            request=request, name=name, status_code=status,
            context={"base_path": settings.base_path, "code": code, "status": status,
                     "title": title, "text": text, "kind": key,
                     "login_url": f"{settings.base_path}/oidc/login"},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(StarletteHTTPException)
    def _http_error_handler(request, exc: StarletteHTTPException):
        """路由不存在等 Starlette 層錯誤:瀏覽器給頁面,其餘維持 FastAPI 預設的 JSON 形狀。"""
        # T19:404 以外(405 方法不允許等)對瀏覽器也給頁面。
        if _wants_html(request):
            code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
            return _error_page(request, exc.status_code, code)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request, exc: RequestValidationError):
        """表單或參數驗證失敗(422,T19):瀏覽器給頁面,其餘維持 FastAPI 預設的 `{"detail": [...]}`。

        ⚠ 頁面不列出是哪一個欄位、值是什麼 —— 原值可能是公告內容(不回彈、不進畫面)。
        """
        if _wants_html(request):
            return _error_page(request, 422, "validation_failed")
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(OidcError)
    def _oidc_error_handler(request, exc: OidcError):
        """把 OIDC 錯誤轉成對應狀態碼的 JSON。

        🔴 401 與 403 不得混用(契約 §11.5 的分界對登入同樣適用):
           本處只會產生 400/401/503;403「已認證但未開通」是 T05 的事。
           錯誤內容只給代碼,不給細節——細節只進 log,不告訴呼叫方
           「是哪一項不對」(那等於幫攻擊者縮小範圍)。
        """
        # 🔴 D07 整併:這裡是兩條分支各改一半的地方,**兩半都要留**。
        #    T08d(介面線):瀏覽器看頁面時給錯誤頁,不給裸 JSON;
        #    T14a(推送線):S2S 端點的 401/403 要帶 `WWW-Authenticate`(RFC 6750 §3)。
        #    兩者不打架:`_wants_html` 排除路徑含 `/api/` 的請求,而推送端點掛在
        #    `/inbox/api/v1/…` —— 所以服務呼叫方永遠走下面的 JSON 分支並拿到標頭。
        #    ⚠ 只留任一邊都不會有測試以外的症狀:少了上半,真人看到裸 JSON;
        #      少了下半,來源系統的 SDK 拿不到 `WWW-Authenticate` 而無從判斷該重取 token。
        # T16c:窗(`/inbox/dock/`)沒有 session —— GET 且不在安靜期 → 靜默登入一次;
        #   其他(POST、安靜期內)→ 窗內「請先登入」(徽章:留白)。🔴 不看 Accept:窗只會被瀏覽器載入,
        #   而這一步決定的是「要不要把帳密表單帶進 iframe」—— 答案永遠是不要(`prompt=none`)。
        from app import silent_login

        if exc.status_code == 401 and silent_login.is_dock_path(request.url.path, settings.base_path):
            if request.method == "GET" and not silent_login.is_quiet(request):
                return silent_login.start(request, base_path=settings.base_path)
            if request.url.path == f"{silent_login.dock_prefix(settings.base_path)}badge":
                return _error_templates.TemplateResponse(
                    request=request, name="dock/badge.html", status_code=401,
                    context={"base_path": settings.base_path, "count": 0},
                    headers={"Cache-Control": "no-store"})
            return _error_page(request, 401, exc.code)
        # T19:登入流程本身的失敗一律「登入沒有完成」+ 重新登入(畫面只顯示代碼)。
        if isinstance(exc, LoginFailed) and _wants_html(request):
            return _error_page(request, exc.status_code, exc.code, text_key="login_failed")
        # T19:400 與 503 也給頁面(T20 的防呆、IdP 連不上);沒有專屬文案的 400 退回通用文案。
        # T26:502 = 平台名冊取不到(對瀏覽器同樣給頁面,寫明「沒有寫入任何資料」)。
        # T16a:429 = 人對人寄送額度用完(對瀏覽器同樣給頁面)。
        # T16d:例外可帶 `text_key` 指定文案(訊息查詢的 429 與寄信的 429 代碼相同、文案不同)。
        if exc.status_code in (400, 401, 403, 404, 429, 502, 503) and _wants_html(request):
            return _error_page(request, exc.status_code, exc.code, text_key=getattr(exc, "text_key", None))
        return JSONResponse(
            {"error": exc.code}, status_code=exc.status_code, headers=exc.headers
        )

    return app


# uvicorn 的進入點(`app.main:app`)
app = create_app()
