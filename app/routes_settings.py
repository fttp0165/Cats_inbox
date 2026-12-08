# -*- coding: utf-8 -*-
"""「設定」頁(T35b):公告也寄到我的 Email —— 收 / 不收。

計畫:`docs/plans/公告寄Email計畫書.md` v1.2 §3.5;dev-log `2026-12-04_T35b_名冊存已驗證email與退訂.md`。
副作用: `POST /settings/email` 寫 `email_optout`(只寫自己那一列)與 log。

🔴 **預設收**(計畫書 §8 ③):沒有列 = 收;按「不收」才 INSERT 一列。退訂是契約 §4.2b 第 8 條的義務。
🔴 **身分一律取 token**:端點簽章上只有 `want` 一個表單欄位(`tests/test_announce_email_t35b.py` 以簽章釘住);
   表單多塞 `sub` 不會被讀(FastAPI 只取簽章上宣告的欄位)。
🔴 頁面只顯示**本人**的信箱,且需登入(契約 §4.2.2:人員資料不得出現在不需登入的端點)。
🔴 log 只記 `sub` 與選擇;**不記信箱**(本專案紅線)。
能力:`read_own`(= reader 即可)—— 收不收信是每個人自己的事,不需另外開通。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete

from app.announce_email import in_email_scope, scope_label
from app.authz import CAP_READ_OWN, require_capability
from app.csrf import csrf_token_for, require_csrf
from app.db import session_scope
from app.directory import last_sync, person_of
from app.models import EmailOptout
from app.oidc import log_event
from app.templating import make_templates, nav_context
from app.validation import BadRequest

# 表單值 → 是否收。只認這兩個字(大小寫也算錯):拿不準就 400,不猜
_WANT = {"on": True, "off": False}


def build_settings_router(*, settings) -> APIRouter:
    """建立 `/settings`(頁面)與 `/settings/email`(表單)。

    參數: settings — 取 `base_path`(轉址目的地用它組,不寫死 `/inbox/`)
    回傳: APIRouter(由 `app/main.py` 掛在 `base_path` 底下)
    """
    router = APIRouter()
    base = settings.base_path.rstrip("/")
    templates = make_templates()

    @router.get("/settings", include_in_schema=False, response_class=HTMLResponse)
    def settings_page(request: Request, identity=Depends(require_capability(CAP_READ_OWN))):
        """設定頁:本人名冊上的信箱、名冊最後同步時間、收 / 不收的開關。

        回傳: 200 HTML(`no-store`:頁面有本人的信箱)
        副作用: 無(只讀)
        錯誤: 未登入 401;沒有 `read_own` 403
        """
        sub, roles = identity
        with session_scope() as s:
            person = person_of(s, sub)
            # ⚠ 只讀**自己的** `sub` 那一列:`person_of` 以主鍵取,沒有任何以信箱為條件的查詢
            email = person.email if person is not None else None
            # T35d:本人部門在不在寄送範圍(in / out);名冊上沒有本人 → unknown(還不知道,不猜)
            if person is None:
                scope_state = "unknown"
            else:
                scope_state = "in" if in_email_scope(person.org_paths) else "out"
            opted_out = s.get(EmailOptout, sub) is not None
            run = last_sync(s)
            synced_at = run.synced_at if run is not None else None
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context={
                **nav_context(roles, active="settings"),
                "base_path": settings.base_path,
                "csrf_token": csrf_token_for(request),
                "email": email,
                "receive": not opted_out,
                "synced_at": synced_at,
                "scope_label": scope_label(),
                "scope_state": scope_state,
                "action": f"{base}/settings/email",
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/settings/email", include_in_schema=False)
    def set_email(
        identity=Depends(require_capability(CAP_READ_OWN)),
        _csrf=Depends(require_csrf),
        want: str = Form(default=""),
    ):
        """收 / 不收公告 Email。

        參數: want — `on`(收)或 `off`(不收);其他值 400
        回傳: 303 → 設定頁
        副作用: `off` → INSERT 自己的 `email_optout`(已有就不動);`on` → DELETE 自己那一列。
                🔴 這是全專案第一個會 DELETE 的使用者自助路徑:它只刪 `sub == 自己` 的那一列,
                   刪掉的是「不要收」的意願,不是任何訊息或資料。log `email_optout_set`(sub、want)。
        錯誤: 401 / 403(能力、CSRF)/ 400(want 不認得;零寫入)
        """
        sub, _roles = identity
        if want not in _WANT:
            raise BadRequest("invalid_want", "want 只能是 on 或 off")
        with session_scope() as s:
            if _WANT[want]:
                s.execute(delete(EmailOptout).where(EmailOptout.sub == sub))
            elif s.get(EmailOptout, sub) is None:
                s.add(EmailOptout(sub=sub))
        log_event("email_optout_set", sub=sub, want=want)
        return RedirectResponse(f"{base}/settings", status_code=303)

    return router
