# -*- coding: utf-8 -*-
"""管理員訊息查詢的頁面(T16f;T39 改版;憲法 v1.12 A.3 唯一例外;M6 計畫書 v1.2 §3.7)。

用途: T39 起入口是三步 —— 使用者列表 → 對談對象清單 → 對話紀錄(Q-20261209-1051 選 A);
      原本的條件表單收進「進階查詢」(`/admin/messages/advanced`,查詢仍送 `/admin/messages/search`);
      另有稽核檢視頁。規則全在 `app/message_audit.py`;這裡只做「能力 → CSRF → 驗證 → 呼叫資料層 → 算繪」。
副作用: 對談對象清單、對話紀錄、條件查詢各寫一列稽核;使用者列表 ~~**不寫**~~ T63 起也寫一列
      (它多了每人「訊息數」;Q-20261215-1910 選 A),但不佔每小時額度。

🔴 T55 起事由**由伺服器自動產生**(`ma.auto_reason`:「日期時間 管理員 <帳號> 查閱」;Q-20261209-1636 選 A,
   憲法 A.3 ① v1.22):頁面沒有事由欄,表單送來的 `reason` 一律忽略(端點根本不收這個欄位)。
   每一次查詢照舊逐次寫一列稽核。

🔴 相依順序:能力(401 / 403)→ CSRF(403)→ 驗證(400)。能力在 CSRF 之前:
   沒有權限的人拿到的是「找管理員開通」,不是「頁面過期」(同 T26 的名冊寫入)。
🔴 查詢以 **POST** 送出、結果頁**直接回 200**(不 303 轉址):條件可能是人名或案情關鍵字,
   放在網址會進瀏覽器歷史、access log 與 Referer。
🔴 三頁一律 `no-store`;不在 `/inbox/dock/` 底下(那裡會放寬 `frame-ancestors`,T16c)。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse

from app import images
from app import message_audit as ma
from app.authz import CAP_AUDIT_MESSAGES, require_capability
from app.csrf import csrf_token_for, require_csrf
from app.db import session_scope
from app.direct import validate_query
from app.models import AppUser, DirectoryPerson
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
        return {"sender": "", "recipient": "", "keyword": "", "category": "all",
                "date_from": (today - timedelta(days=29)).isoformat(), "date_to": today.isoformat()}

    def _common() -> dict:
        return {"categories": ma.CATEGORIES, "limit": ma.RESULT_LIMIT, "span_max": ma.SPAN_MAX_DAYS}

    def _auto(sub: str) -> str:
        """T55:這次查詢的事由(伺服器產生;見 `ma.auto_reason`)。另開一個短交易只讀名冊。"""
        with session_scope() as s:
            return ma.auto_reason(s, sub)

    def _recently_used_first(rows: list[dict]) -> list[dict]:
        """T60(Q-20261210-1041):近期有使用站內信的人排在最上面。

        「近期使用」= `last_seen_at`(T53,每人每分鐘最多記一次)與 `last_login_at` 較晚的那個;
        兩個都沒有(只在名冊上、從沒登入過)的排在後面。sort 是 stable 的,同時間或沒用過的人
        維持 `_merge_people` 的部門 → 帳號順序。
        🔴 依據不是訊息資訊(不看誰寄過信),所以這一步照舊零稽核(T39);時間本身也不顯示在頁面上。
        """
        def last_used(r: dict):
            ts = [t for t in (r.get("last_seen_at"), r.get("last_login_at")) if t is not None]
            return max(ts) if ts else None

        used = sorted((r for r in rows if last_used(r) is not None), key=last_used, reverse=True)
        return used + [r for r in rows if last_used(r) is None]

    def _people_page(request: Request, sub: str, roles, *, q: str, dept: str):
        """使用者列表(T39 第一步)。名冊資料 + T63 起每人「訊息數」。

        🔴 T63(Q-20261215-1910 選 A):則數是訊息資訊 → 每次算繪恰寫一列稽核(`view=people`),
           事由照 T55 自動寫;不佔每小時額度(見 `ma.people_counts_and_record`)。
           原本「不顯示則數、不寫稽核」(T39)以此取代。
        ⚠ 已停用的人照樣列出(標「已停用」):離職者的訊息往往正是要查的;角色後台不列他們是因為不能再授角色。
        """
        from app.routes_admin import _dept_options, _in_dept, _known_depts, _merge_people

        query = validate_query(q)                       # ≤ 64 字、拒控制 / 不可見字元(同找人)
        with session_scope() as db:
            people = {p.sub: p for p in db.query(DirectoryPerson).all()}
            users = {u.sub: u for u in db.query(AppUser).all()}
            rows = _merge_people(people, users)
            db.expunge_all()
        known = _known_depts(r["org_label"] for r in rows)
        dept = dept if dept in known else ""
        dept_options = _dept_options(rows)
        if dept:
            rows = [r for r in rows if _in_dept(r, dept)]
        if query:
            needle = query.lower()
            rows = [r for r in rows if any(needle in (v or "").lower()
                                           for v in (r["username"], r["name_zh"], r["name"], r["sub"]))]
        rows = _recently_used_first(rows)
        reason = _auto(sub)
        with session_scope() as db:
            counts = ma.people_counts_and_record(db, actor_sub=sub, reason=reason,
                                                 subs=[r["sub"] for r in rows], q=query, dept=dept)
        return _page(request, roles, "admin_messages_people.html", rows=rows, counts=counts, q=query, dept=dept,
                     dept_options=dept_options, **_common())

    @router.get("/admin/messages", response_class=HTMLResponse, include_in_schema=False)
    def people_page(request: Request, q: str = Query(""), dept: str = Query(""),
                    identity=Depends(require_capability(CAP_AUDIT_MESSAGES))):
        """使用者列表(T39;T63 起含訊息數、每次寫一列稽核)。

        參數: q — 帳號 / 姓名 / sub 片段;dept — 部門(選上層含下層;未知值 = 全部)
        錯誤: 未登入 401;沒有 `audit_messages`(非 admin)403;q 不合格 400
        ⚠ q、dept 在網址 query 上:它們是名冊條件(角色後台同樣以 query 帶部門),不是訊息查詢條件;
          存取紀錄只記路徑(T21),不會進 log。
        """
        sub, roles = identity
        return _people_page(request, sub, roles, q=q, dept=dept)

    @router.post("/admin/messages", response_class=HTMLResponse, include_in_schema=False)
    def people_page_with_reason(request: Request,
                                identity=Depends(require_capability(CAP_AUDIT_MESSAGES)),
                                _csrf=Depends(require_csrf)):
        """從對談對象 / 對話頁「換一個人」:回到同一張列表。

        🔴 T63 起同 GET:寫一列稽核(`view=people`)。T55 起沒有事由要帶回(保留 POST 是為了既有的「換一個人」按鈕不必改方法)。
        """
        sub, roles = identity
        return _people_page(request, sub, roles, q="", dept="")

    @router.post("/admin/messages/user", response_class=HTMLResponse, include_in_schema=False)
    def partners_page(request: Request,
                      identity=Depends(require_capability(CAP_AUDIT_MESSAGES)),
                      _csrf=Depends(require_csrf),
                      user: str = Form(default="")):
        """對談對象清單(T39 第二步)。

        回傳: 200 HTML(對象、則數、最後往來時間;**沒有任何主旨或內文**)
        副作用: INSERT 一列稽核;log `messages_queried`(sub + 筆數)
        錯誤: 401 / 403(能力、CSRF)/ 400(事由、人)/ 429 —— 🔴 都不查、不寫稽核
        """
        sub, roles = identity
        r, u, _p, _b = ma.validate_step(reason=_auto(sub), user=user)
        with session_scope() as s:
            user_sub, rows = ma.partners_and_record(s, actor_sub=sub, reason=r, user_raw=u)
            label = ma._labels(s, {user_sub}).get(user_sub)
        return _page(request, roles, "admin_messages_partners.html", reason=r, user_sub=user_sub,
                     user_label=label, rows=rows, peer_system=ma.PEER_SYSTEM)

    @router.post("/admin/messages/thread", response_class=HTMLResponse, include_in_schema=False)
    def thread_page(request: Request,
                    identity=Depends(require_capability(CAP_AUDIT_MESSAGES)),
                    _csrf=Depends(require_csrf),
                    user: str = Form(default=""),
                    peer: str = Form(default=""),
                    before: str = Form(default="")):
        """對話紀錄(T39 第三步):最後 50 則、舊到新;`before` = 更早 50 則的游標。

        副作用: INSERT 一列稽核(每一頁一列);log `messages_queried`(sub + 筆數)
        錯誤: 401 / 403 / 400(事由、人、游標)/ 429 —— 🔴 都不查內容、不寫稽核
        """
        sub, roles = identity
        r, u, p, cursor = ma.validate_step(reason=_auto(sub), user=user, peer=peer, before=before,
                                          need_peer=True)
        with session_scope() as s:
            page = ma.thread_and_record(s, actor_sub=sub, reason=r, user_raw=u, peer_raw=p, before=cursor)
        return _page(request, roles, "admin_messages_thread.html", reason=r, peer_system=ma.PEER_SYSTEM,
                     limit=ma.RESULT_LIMIT, **page)

    @router.get("/admin/messages/img/{image_id}", include_in_schema=False)
    def audited_image(image_id: str,
                      identity=Depends(require_capability(CAP_AUDIT_MESSAGES))):
        """對話紀錄裡的圖片(T57;計畫書 §2.4)。

        回傳: 200 圖片(標頭同參與者端點,見 `images.image_response`)
        副作用: 無 —— 🔴 不另寫稽核(看到那一則時已記過);不寫 log
        錯誤: 401 / 403(不是 admin)/ 404(id 不對、不存在、或**我近 24 小時的稽核列裡沒有那一則**)
        🔴 GET 不需要 CSRF:它不改任何東西,且只回「我已經查過」的內容。
        """
        sub, _roles = identity
        with session_scope() as s:
            img = ma.audited_image(s, actor_sub=sub, image_id=image_id)
            return images.image_response(img)

    @router.get("/admin/messages/advanced", response_class=HTMLResponse, include_in_schema=False)
    def query_page(request: Request, identity=Depends(require_capability(CAP_AUDIT_MESSAGES))):
        """進階查詢:原本的條件表單(T16f;T39 起從這裡進,不查、不寫稽核)。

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
        c = ma.validate_criteria(reason=_auto(sub), sender=sender, recipient=recipient, keyword=keyword,
                                 category=category, date_from=date_from, date_to=date_to)
        with session_scope() as s:
            results, more = ma.search_and_record(s, actor_sub=sub, c=c)
        form = {"sender": c.sender_raw, "recipient": c.recipient_raw,
                "keyword": c.keyword, "category": c.category,
                "date_from": c.date_from.isoformat(), "date_to": c.date_to.isoformat()}
        return _page(request, roles, "admin_messages.html", form=form, results=results,
                     more=more, reason=c.reason, **_common())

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
