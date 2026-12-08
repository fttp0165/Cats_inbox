# -*- coding: utf-8 -*-
"""浮動訊息窗的靜默登入(T16c;M6 計畫書 v1.3 §3.4 ③④)。

用途: 窗(`/inbox/dock/*`)沒有 session 時,以 `prompt=none` 向 IdP 要一張 token;
      IdP 那邊沒登入就安靜放棄,種 5 分鐘的安靜 cookie,這段期間不再試。
副作用: 寫登入交易(記憶體)、設 / 刪 cookie、寫 log(只有固定代碼)。

🔴 **登入畫面絕不出現在 iframe 裡。** 窗是別人頁面上的一個小框,把 IdP 的帳密表單放進去,
   使用者分不出它在哪一頁 —— 那是釣魚的形狀,不是便利。`prompt=none` 讓 IdP 只會轉址回來。
🔴 **callback 在這條路上一律轉址回窗內,不算繪錯誤頁**:`/inbox/oidc/callback/` 的 CSP 是
   `frame-ancestors 'none'`,在窗內算繪等於一片空白而零錯誤訊息。轉址回 `/inbox/dock/…`
   才看得到「請先登入」。callback 那一半在 `app/routes_auth.py::callback`(它需要首登建號的那段 closure)。
🔴 轉址目的地只在**開交易時**由伺服器取自請求路徑,且必須在 `{base}/dock/` 底下;
   callback 不從網址讀目的地 —— 這條路上沒有開放重導。
"""
from __future__ import annotations

import hashlib
import secrets

from fastapi.responses import RedirectResponse

from app.oidc import code_challenge_for, log_event, new_code_verifier
from app.session import (
    QUIET_COOKIE,
    QUIET_SECONDS,
    SILENT_STATE_PREFIX,
    SILENT_TX_COOKIE,
    TX_TTL_SECONDS,
    PendingLogin,
)


def dock_prefix(base_path: str) -> str:
    """窗的路徑前綴(含結尾斜線):`/inbox/dock/`。

    🔴 一定要含斜線:`/inbox/dockyard` 這種路徑不得被當成窗(CSP 會被放寬)。
    """
    return f"{base_path.rstrip('/')}/dock/"


def is_dock_path(path: str, base_path: str) -> bool:
    """這個路徑在窗底下嗎(CSP 放寬、錯誤頁換版面、401 改走靜默登入都看這一個判斷)。"""
    return path.startswith(dock_prefix(base_path))


def tx_cookie_name(state: str) -> str:
    """這一筆靜默登入的交易 cookie 名稱:`inbox_oidc_tx_silent_` + state 的 SHA-256 前 16 碼。

    🔴 修 T17 複驗 #4:原本全部靜默登入共用**一個** cookie 槽。徽章與面板(或兩個 App 分頁)同時開窗時,
       後開的蓋掉先開的;先回來的 callback 拿到別人的交易 → state 對不上 → 放棄並**吃掉**那筆交易 →
       兩個都失敗、5 分鐘不再試。每一筆交易一個槽,callback 只讀**自己 state 那一槽**。
    ⚠ 名稱由 state 雜湊而來(不直接用 state):cookie 名稱只能是 token 字元,而 callback 的 state 來自網址、
      可能是任何字;雜湊之後一律是 16 個十六進位字。
    """
    digest = hashlib.sha256(state.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{SILENT_TX_COOKIE}_{digest}"


def is_quiet(request) -> bool:
    """安靜期內嗎(上一次靜默登入失敗後 5 分鐘內)。"""
    return request.cookies.get(QUIET_COOKIE) == "1"


def start(request, *, base_path: str) -> RedirectResponse:
    """開一筆 `purpose="silent"` 的登入交易,302 到授權端點(`prompt=none`)。

    參數: request — 觸發的那一個窗內 GET;base_path — `/inbox`
    回傳: 302
    副作用: 存登入交易;設 `inbox_oidc_tx_silent_<state 雜湊>`(不動一般登入的 `inbox_oidc_tx`);
            log `oidc_login_redirect`(`prompt="none"`)
    🔴 呼叫方必須先確認:路徑在窗底下、方法是 GET、不在安靜期。
    """
    oidc = request.app.state.oidc
    store = request.app.state.session_store
    path = request.url.path
    # 防呆:只接受窗內路徑;否則回窗的根(不可能發生,發生了也不轉去任何別的地方)
    next_path = path if is_dock_path(path, base_path) else dock_prefix(base_path)
    verifier = new_code_verifier()
    pending = PendingLogin(
        state=SILENT_STATE_PREFIX + secrets.token_urlsafe(24),
        nonce=secrets.token_urlsafe(24),
        code_verifier=verifier,
        created_at=request.app.state.clock(),
        purpose="silent",
        next_path=next_path,
    )
    key = store.start_login(pending)
    url = oidc.authorization_url(state=pending.state, nonce=pending.nonce,
                                 code_challenge=code_challenge_for(verifier), prompt="none")
    log_event("oidc_login_redirect", redirect_uri=oidc.redirect_uri, code_challenge_method="S256",
              scope="openid", prompt="none")
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(tx_cookie_name(pending.state), store.seal(key), max_age=TX_TTL_SECONDS,
                    **store.cookie_kwargs(base_path))
    return resp


def give_up(target: str, *, store, base_path: str, state: str) -> RedirectResponse:
    """靜默登入沒成功(任何原因):種安靜 cookie,302 回窗內。

    參數: target — 交易裡存的窗內路徑;沒有交易時傳 `dock_prefix(base_path)`
          state — 這一次 callback 的 state(只刪**這一槽**的交易 cookie)
    回傳: 302
    副作用: 設 `inbox_dock_quiet`(`Max-Age=300`,`Path=/inbox/dock/`);刪這一槽的靜默交易 cookie
    🔴 只刪自己那一槽:對不上的 callback(含跨站連結偽造的)不得清掉別人進行中的靜默登入(T17 複驗 #4)。
    ⚠ 沒有交易也照樣種安靜 cookie(接受跨站連結能讓窗 5 分鐘不自動登入):不種的話,
      cookie 存不進去的瀏覽器會在「開窗 → 靜默登入 → 沒交易 → 回窗」之間無限轉址。
    """
    resp = RedirectResponse(target, status_code=302)
    kw = store.cookie_kwargs(base_path)
    resp.set_cookie(QUIET_COOKIE, "1", max_age=QUIET_SECONDS,
                    **{**kw, "path": dock_prefix(base_path)})
    resp.delete_cookie(tx_cookie_name(state), path=kw["path"])
    return resp
