# -*- coding: utf-8 -*-
"""人對人站內信的表單端點(T16a;M6 計畫書 v1.1 §3.3)。

用途: 開對話、回覆、對自己隱藏 —— 三個 `POST`,成功一律 303 轉回。
      規則全在 `app/direct.py`;這裡只做「身分 → CSRF → 呼叫資料層 → 轉址」。
副作用: 經 `app/direct.py` 寫資料庫與 log。

⚠ 303 的目的地(`/inbox/t/`、`/inbox/t/{id}`)是 T16c 的頁面;T16a 完工時還沒有,點過去是 404。

🔴 **相依順序:能力(401 / 403)→ CSRF(403)→ 參與者(404)。**
   能力在 CSRF 之前:沒有權限的人拿到的是「找管理員開通」,不是「頁面過期」(兩者都是 403,
   下一步完全不同);參與者在最後,在資料層裡判(與 T16c 的頁面共用同一個判定)。
🔴 **端點參數裡沒有任何寄件人欄位**(本專案紅線「`sender_sub` 一律取 token」)——
   `tests/test_direct.py::test_send_endpoints_have_no_sender_parameter` 以 AST 釘住;
   表單多塞 `sender_sub` 也不會被讀(FastAPI 只取簽章上宣告的欄位)。
🔴 `thread_id` 以**字串**收、在資料層自己解析:宣告成 `uuid.UUID` 的話格式不對會是 422,
   而「格式不對」與「不存在」應該分不出來(一律 404)。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form
from fastapi.responses import RedirectResponse

from app import direct
from app.authz import CAP_READ_OWN, CAP_SEND_MESSAGE, require_capability
from app.csrf import require_csrf
from app.db import session_scope


def build_direct_router(*, settings) -> APIRouter:
    """建立 `/t/…` 的三個表單端點。

    參數: settings — 取 `base_path`(轉址目的地用它組,不寫死 `/inbox/`)
    回傳: APIRouter(由 `app/main.py` 掛在 `base_path` 底下)
    """
    router = APIRouter()
    base = settings.base_path.rstrip("/")

    @router.post("/t/start", include_in_schema=False)
    def start(
        identity=Depends(require_capability(CAP_SEND_MESSAGE)),
        _csrf=Depends(require_csrf),
        recipient: str = Form(default=""),
        body: str = Form(default=""),
    ):
        """對某人開對話(已有就沿用同一串)+ 第一則訊息。

        參數: recipient — 收件人的 sub;body — 內文(純文字)
        回傳: 303 → `/inbox/t/{id}`
        副作用: 見 `direct.start_thread`
        錯誤: 401 / 403(能力、CSRF)/ 400(內文、收件人)/ 429(額度)
        """
        sub, _roles = identity
        with session_scope() as s:
            thread, _msg = direct.start_thread(s, sender_sub=sub, recipient_sub=recipient, body=body)
            tid = thread.id
        return RedirectResponse(f"{base}/t/{tid}", status_code=303)

    @router.post("/t/{thread_id}/send", include_in_schema=False)
    def send(
        thread_id: str,
        identity=Depends(require_capability(CAP_SEND_MESSAGE)),
        _csrf=Depends(require_csrf),
        body: str = Form(default=""),
    ):
        """在既有對話裡回覆。

        回傳: 303 → 同一串
        錯誤: 401 / 403 / 404(不是參與者、id 不對)/ 400 / 429
        """
        sub, _roles = identity
        with session_scope() as s:
            msg = direct.send_in_thread(s, thread_id=thread_id, sender_sub=sub, body=body)
            tid = msg.thread_id
        return RedirectResponse(f"{base}/t/{tid}", status_code=303)

    @router.post("/t/{thread_id}/hide", include_in_schema=False)
    def hide(
        thread_id: str,
        identity=Depends(require_capability(CAP_READ_OWN)),
        _csrf=Depends(require_csrf),
    ):
        """只對自己隱藏這串對話(`reader` 就能做:這是整理自己的列表,不是寄信)。

        回傳: 303 → 對話列表
        錯誤: 401 / 403 / 404
        """
        sub, _roles = identity
        with session_scope() as s:
            direct.hide_thread(s, thread_id=thread_id, sub=sub)
        return RedirectResponse(f"{base}/t/", status_code=303)

    return router
