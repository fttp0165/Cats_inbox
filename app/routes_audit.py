# -*- coding: utf-8 -*-
"""管理員訊息查詢的三個頁面(T16f;憲法 v1.12 A.3 唯一例外;M6 計畫書 v1.2 §3.7)。

用途: 表單頁、查詢結果頁、稽核檢視頁。規則全在 `app/message_audit.py`;
      這裡只做「能力 → CSRF → 驗證 → 呼叫資料層 → 算繪」。
副作用: 查詢結果頁寫一列稽核(經 `message_audit.search_and_record`)。

🔴 相依順序:能力(401 / 403)→ CSRF(403)→ 驗證(400)。能力在 CSRF 之前:
   沒有權限的人拿到的是「找管理員開通」,不是「頁面過期」(同 T26 的名冊寫入)。
🔴 查詢以 **POST** 送出、結果頁**直接回 200**(不 303 轉址):條件可能是人名或案情關鍵字,
   放在網址會進瀏覽器歷史、access log 與 Referer。
🔴 三頁一律 `no-store`;不在 `/inbox/dock/` 底下(那裡會放寬 `frame-ancestors`,T16c)。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from app import message_audit as ma
from app.authz import CAP_AUDIT_MESSAGES, require_capability
from app.csrf import csrf_token_for, require_csrf
from app.db import session_scope
from app.templating import TAIPEI, make_templates, nav_context


def build_audit_router(*, settings) -> APIRouter:
    """建立 `/admin/messages…` 三個端點。

    參數: settings — 取 `base_path`
    回傳: APIRouter(由 `app/main.py` 掛在 `base_path` 底下)
    """
    router = APIRouter()
    templates = make_templates()

    def _page(request: Request, roles, name: str, **ctx):
        return templates.TemplateResponse(
            request=request,
            name=name,
            context={
                **nav_context(roles, active="admin"),
                "base_path": settings.base_path,
                "csrf_token": csrf_token_for(request),
                **ctx,
            },
            headers={"Cache-Control": "no-store"},
        )

    def _defaults() -> dict:
        """表單預設值:近 30 天(台北日期)、類別全部、其他空白。"""
        today = datetime.now(TAIPEI).date()
        return {"reason": "", "sender": "", "recipient": "", "keyword": "", "category": "all",
                "date_from": (today - timedelta(days=29)).isoformat(), "date_to": today.isoformat()}

    def _common() -> dict:
        return {"categories": ma.CATEGORIES, "limit": ma.RESULT_LIMIT, "span_max": ma.SPAN_MAX_DAYS,
                "reason_min": ma.REASON_MIN, "reason_max": ma.REASON_MAX}

    @router.get("/admin/messages", response_class=HTMLResponse, include_in_schema=False)
    def query_page(request: Request, identity=Depends(require_capability(CAP_AUDIT_MESSAGES))):
        """查詢表單(不查、不寫稽核)。

        錯誤: 未登入 401;沒有 `audit_messages`(非 admin)403
        """
        _sub, roles = identity
        return _page(request, roles, "admin_messages.html", form=_defaults(), results=None,
                     more=False, **_common())

    @router.post("/admin/messages/search", response_class=HTMLResponse, include_in_schema=False)
    def search(
        request: Request,
        identity=Depends(require_capability(CAP_AUDIT_MESSAGES)),
        _csrf=Depends(require_csrf),
        reason: str = Form(default=""),
        sender: str = Form(default=""),
        recipient: str = Form(default=""),
        keyword: str = Form(default=""),
        category: str = Form(default="all"),
        date_from: str = Form(default=""),
        date_to: str = Form(default=""),
    ):
        """查詢 + 寫稽核,直接回結果頁。

        回傳: 200 HTML(最多 50 則,含完整內文)
        副作用: INSERT 一列 `message_query_audit`;log `messages_queried`(sub + 筆數)
        錯誤: 401 / 403(能力、CSRF)/ 400(事由、期間、類別、條件全空、未知的人、字元)——
              🔴 400 時**不查詢、不寫稽核**
        """
        sub, roles = identity
        c = ma.validate_criteria(reason=reason, sender=sender, recipient=recipient, keyword=keyword,
                                 category=category, date_from=date_from, date_to=date_to)
        with session_scope() as s:
            results, more = ma.search_and_record(s, actor_sub=sub, c=c)
        form = {"reason": c.reason, "sender": c.sender_raw, "recipient": c.recipient_raw,
                "keyword": c.keyword, "category": c.category,
                "date_from": c.date_from.isoformat(), "date_to": c.date_to.isoformat()}
        return _page(request, roles, "admin_messages.html", form=form, results=results,
                     more=more, **_common())

    @router.get("/admin/messages/audit", response_class=HTMLResponse, include_in_schema=False)
    def audit_page(request: Request, identity=Depends(require_capability(CAP_AUDIT_MESSAGES))):
        """稽核檢視:所有 admin 的查詢紀錄(互相監督);不含內文。

        錯誤: 401 / 403
        """
        _sub, roles = identity
        with session_scope() as s:
            rows, more = ma.list_audit(s)
        return _page(request, roles, "admin_messages_audit.html", rows=rows, more=more,
                     list_limit=ma.AUDIT_LIST_LIMIT, categories=ma.CATEGORIES)

    return router
