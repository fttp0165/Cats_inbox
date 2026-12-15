# -*- coding: utf-8 -*-
"""人對人站內信的頁面與表單端點:完整頁(`/inbox/t/…`)與浮動窗(`/inbox/dock/…`)。

T16a:開對話、回覆、對自己隱藏 —— 三個 `POST`,成功一律 303 轉回。
T16b:找人(`/t/new`)。
T16c:對話列表、對話內容;浮動窗的同一組頁面 + 徽章(M6 計畫書 v1.3 §3.3、§3.4)。
T36:完整頁改兩欄 —— 左欄(搜尋 + 對話列表)在列表頁與對話頁都有;搜尋 = `POST /t/`。
     **窗不改**(360px 的小框沒有兩欄的寬度):左欄資料只在 `mode.name == "full"` 時查。
T37:完整頁的對話區改成同源 iframe `/dock/t/{id}/feed`,以 `<meta refresh>` 每 5 秒重新載入(T38 起;原 20 秒)
     (零 JS;憲法 A.1 v1.16 的唯一例外;計畫書 §3.4 ⑦)。窗(`/dock/t/{id}`)不自動更新。
副作用: 經 `app/direct.py` 寫資料庫與 log。

🔴 **完整頁與窗用同一組處理函式**(計畫書 §3.3 標題):`_register()` 以兩種 `_Mode` 各註冊一次,
   差別只有路徑、模板與轉址前綴。分開寫兩份的話,遲早一邊有檢查、一邊沒有 —— 而窗是被嵌在
   別人頁面上的那一個,出錯時最難發現。規則仍全在 `app/direct.py`。
🔴 **相依順序:能力(401 / 403)→ CSRF(403)→ 參與者(404)。**
   能力在 CSRF 之前:沒有權限的人拿到的是「找管理員開通」,不是「頁面過期」(兩者都是 403,
   下一步完全不同);參與者在最後,在資料層裡判(完整頁與窗共用同一個判定)。
🔴 **端點參數裡沒有任何寄件人欄位**(本專案紅線「`sender_sub` 一律取 token」)——
   `tests/test_direct.py::test_send_endpoints_have_no_sender_parameter` 以 AST 釘住本檔每一個 POST;
   表單多塞 `sender_sub` 也不會被讀(FastAPI 只取簽章上宣告的欄位)。
🔴 `thread_id` 以**字串**收、在資料層自己解析:宣告成 `uuid.UUID` 的話格式不對會是 422,
   而「格式不對」與「不存在」應該分不出來(一律 404)。
⚠ 窗沒有 session 時的靜默登入不在這裡:`app/main.py` 的 `OidcError` 處理器看路徑決定(`app/silent_login.py`),
  所有窗內路由自動涵蓋,不靠每一支記得接。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from app import direct, images
from app.authz import CAP_READ_OWN, CAP_SEND_MESSAGE, has_capability, require_capability
from app.csrf import csrf_token_for, require_csrf
from app.db import session_scope
from app.models import CATEGORY_DIRECT
from app.repo import count_unread, count_unread_announcements
from app.templating import make_templates, nav_context

# ⚠ T49(Q-20261209-1514-1 選 A):原本寄信處的固定提示「站內信不是加密通訊…管理員可依程序查閱訊息」已拿掉。
#   它是憲法 A.3 例外條件 ③ 的告知;v1.20 起 ③ 改為「上線前以公告告知全體使用者」,
#   告知留在上線公告與「最新消息」(`app/whats_new.py`,`test_admin_query_disclosure_stays_in_whats_new_t49` 釘住)。
#   要加回來 = 修憲,不是改這裡。

# ── T37:對話區自動更新(憲法 A.1 v1.16;計畫書 §3.4 ⑦)────────────────────
# ⚠ 三個值一律在**請求當下**讀模組變數(測試以 monkeypatch 把秒數調短,Chromium 實測才跑得完)。
FEED_REFRESH_SECONDS = 5          # 幾秒重新載入一次
# ⚠ T38(Benny 2026-12-07「可以改成5秒嗎」,Q-20261207-1453):20 → 5。代價是請求、查詢、access log 各 ×4
#   (每個分頁 15 分鐘內最多 180 次);閒置登出的上限由下一行決定,與間隔無關,所以不動。
FEED_ACTIVE_SECONDS = 15 * 60     # 🔴 這麼久沒有操作就停:閒置登出最多只晚這麼久(A 案列明的取捨)
FEED_FUTURE_SLACK = 60            # `since` 比現在晚超過這麼多 → 無效(只容許時鐘差)
# 只收十進位整數:`1.5`、`-5`、`1;url=…` 一律不認 —— 這個值會被寫回 `<meta refresh>` 的網址裡
_SINCE_RE = re.compile(r"\d{1,12}")


def _feed_since(raw: str, now: int) -> int | None:
    """`since`(這一輪自動更新從何時開始,epoch 秒)還有效就回整數,否則 None(= 停止自動更新)。

    🔴 回傳的是**重新算出來的整數**,不是原字串:呼叫端拿它組 refresh 網址,原字串一個字都不回填。
    ⚠ 沒有簽章:改網址只能延長**自己的**自動更新(自己的分頁、自己的 session),計畫段已列明。
    """
    if not _SINCE_RE.fullmatch(raw or ""):
        return None
    value = int(raw)
    if now - value > FEED_ACTIVE_SECONDS or value > now + FEED_FUTURE_SLACK:
        return None
    return value


@dataclass(frozen=True)
class _Mode:
    """一種呈現方式:完整頁或浮動窗。路徑都相對於 `base_path`。"""

    name: str              # "full" | "dock"
    list_path: str         # 對話列表
    thread_prefix: str     # 對話內容 = thread_prefix + id
    new_path: str          # 找人
    start_path: str        # 開對話
    tpl_list: str
    tpl_thread: str
    tpl_new: str


FULL = _Mode("full", "/t/", "/t/", "/t/new", "/t/start",
             "threads.html", "thread.html", "")   # T50:完整頁沒有寫信頁(找人併進左欄搜尋)
DOCK = _Mode("dock", "/dock/", "/dock/t/", "/dock/new", "/dock/start",
             "dock/threads.html", "dock/thread.html", "dock/new.html")


def _unread_totals(s, sub: str) -> dict:
    """徽章與「通知 N 則未讀」的數字。

    回傳: {"total": 全部未讀訊息 + 未讀有效公告, "notify": 非私訊未讀 + 未讀有效公告}
    🔴 公告算進去(計畫書 §3.4 ④);私訊未讀不算進「通知」那一列(它們已列在各串上)。
    """
    ann = count_unread_announcements(s, user_sub=sub)
    return {
        "total": count_unread(s, recipient_sub=sub) + ann,
        "notify": count_unread(s, recipient_sub=sub, exclude_category=CATEGORY_DIRECT) + ann,
    }


def _initial(label: str | None) -> str:
    """頭像上的一個字(T36):有姓名 → 姓名第一個字(中文名優先);只有帳號 → 帳號第一個字(大寫);
    名冊查不到 → `?`。

    參數: label — `direct.person_labels` 給的「帳號 · 中文名 English」,或 None
    ⚠ 依 `app/templating.py::account_label` 的格式切:` · ` 之後是姓名(中文名在前)。
      格式只在那一處定義,改它的人會看到本函式的測試紅(`tests/test_chat_layout_t36.py`)。
    """
    if not label:
        return "?"
    names = label.split(" · ", 1)[1] if " · " in label else label
    return names[:1].upper() or "?"


def _thread_rows(s, sub: str) -> list[dict]:
    """對話列表的資料(完整頁、窗、T36 左欄共用):未讀的串在上,其餘依最後一則新到舊;隱藏的不列。

    回傳: [{"id", "peer", "initial", "last_at", "unread", "preview", "preview_mine"}, ...]
    副作用: 無(只讀)
    🔴 `preview` 是最後一則的**主旨**,不是內文(`direct.last_messages`)。
    """
    rows = direct.list_threads(s, sub=sub)
    last = direct.last_messages(s, thread_ids=[r["id"] for r in rows])
    labels = direct.person_labels(s, {r["other_sub"] for r in rows})
    # 未讀在上:`sorted` 是穩定排序,同一組內保留 `list_threads` 的「最後一則新到舊」
    rows = sorted(rows, key=lambda r: r["unread"] == 0)
    out = []
    for r in rows:
        label = labels.get(r["other_sub"])
        out.append({
            "id": str(r["id"]),
            "other_sub": r["other_sub"],      # T50:左欄搜尋的「其他人」剔除已有對話的人
            "peer": label or r["other_sub"],
            "initial": _initial(label),
            "last_at": r["last_at"],
            "unread": r["unread"],
            "preview": (last.get(r["id"]) or {}).get("subject", ""),
            "preview_mine": (last.get(r["id"]) or {}).get("sender_sub") == sub,
        })
    return out


def _match(rows: list[dict], query: str) -> list[dict]:
    """T36 搜尋:只比對**對方的標示**(帳號 · 中文名 English),不分大小寫的子字串。

    🔴 **不比對 `preview`(主旨)或任何內文** —— 憲法 A.1:MVP 不做全文檢索。
       LINE 的框是「搜尋聊天和訊息」,後半就是全文檢索;要做是修憲級的決定。
    """
    q = query.casefold()
    return [r for r in rows if q in r["peer"].casefold()]


def _read_mid(msgs, sub: str) -> str:
    """T52:回傳要標「已讀」的那一則 id;沒有就回空字串。

    參數: msgs — 這一頁的訊息(舊 → 新);sub — 看頁面的人
    規則(憲法 A.1 v1.21):只看**整頁最後一則** —— 它是我送的、且 `read_at` 有值才標。
    為什麼只標最後一則:`open_thread` 一次把整串標已讀,最後一則讀了前面就都讀了,每則都標只是重複。
    最後一則是對方的 → 不標(對方回了,當然讀過)。
    🔴 `read_at` 只有**收件人**開啟對話時才寫(`direct.open_thread` 只標 `recipient_sub == 開的人`),
       所以我自己開頁面永遠不會讓自己的訊息變「已讀」。
    """
    if not msgs:
        return ""
    last = msgs[-1]
    return str(last.id) if last.sender_sub == sub and last.read_at is not None else ""


def _bubble_items(s, msgs, sub: str) -> list[dict]:
    """泡泡要的欄位(完整頁、窗、對話區共用)。T57 起帶 `image_id`(沒有圖 → None)。

    🔴 只帶圖片 id,不帶位元組:圖由 `<img>` 另外向 `/t/{串}/img/{圖}` 取,那支端點再判一次參與者。
    """
    pics = direct.image_ids_for(s, [m.id for m in msgs])
    return [{"id": str(m.id), "mine": m.sender_sub == sub, "body": m.body,
             "created_at": m.created_at, "image_id": pics.get(str(m.id))} for m in msgs]


def _read_upload(image) -> bytes | None:
    """讀上傳的圖片:沒選檔案 → None;最多讀 10 MB + 1 位元組(多一個就知道超過,交給 `reencode` 回 400)。

    ⚠ 瀏覽器在「沒選檔案」時仍會送一個檔名空白、內容空的欄位 —— 那不是圖片,當作沒附。
    """
    from app.images import MAX_UPLOAD_BYTES

    if image is None:
        return None
    raw = image.file.read(MAX_UPLOAD_BYTES + 1)
    if not raw and not image.filename:
        return None
    return raw


def build_direct_router(*, settings) -> APIRouter:
    """建立 `/t/…`(完整頁)與 `/dock/…`(浮動窗)的路由。

    參數: settings — 取 `base_path`(轉址目的地用它組,不寫死 `/inbox/`)
    回傳: APIRouter(由 `app/main.py` 掛在 `base_path` 底下)
    """
    router = APIRouter()
    base = settings.base_path.rstrip("/")
    templates = make_templates()

    def _render(request: Request, roles, mode: _Mode, name: str, **ctx):
        """算繪一頁(兩種呈現共用);一律 `no-store`。"""
        return templates.TemplateResponse(
            request=request,
            name=name,
            context={
                # T40:寫信頁也亮「對話」(導覽列已沒有「寫信」;寫信是對話的一部分)
                **nav_context(roles, active="threads"),
                "base_path": settings.base_path,
                "csrf_token": csrf_token_for(request),
                "mode": mode.name,
                "list_href": base + mode.list_path,
                "thread_href": base + mode.thread_prefix,
                "new_action": base + mode.new_path,
                "start_action": base + mode.start_path,
                "full_list_href": base + FULL.list_path,
                "full_thread_href": base + FULL.thread_prefix,
                **ctx,
            },
            headers={"Cache-Control": "no-store"},
        )

    def _register(mode: _Mode) -> None:
        """以一種呈現方式註冊列表 / 對話 / 回覆 / 找人 / 開對話。

        🔴 每一個 `def` 都在這個函式裡,兩種呈現拿到的是同一份程式碼的兩個實例 ——
           不是兩份相似的程式碼。
        """

        # ⚠ `/t/new` 必須比 `/t/{thread_id}` 先註冊(Starlette 依註冊順序比對):
        #   否則 GET /t/new 會被當成「id = new 的對話」而回 404。
        # T50(Q-20261209-1514-2 選 A):完整頁的寫信頁併入左欄搜尋 —— 找人兩個端點**只給窗**;
        #   完整頁的 `GET /t/new` 改 303 回列表(在 `build_direct_router` 裡、`_register(FULL)` 之前註冊)。
        if mode.name == "dock":
            _register_find(mode)

        _register_threads(mode)

    def _register_find(mode: _Mode) -> None:
        """找人 + 寫第一則(T16b);T50 起只有窗用。"""

        @router.get(mode.new_path, include_in_schema=False, response_class=HTMLResponse)
        def find_page(request: Request, identity=Depends(require_capability(CAP_SEND_MESSAGE))):
            """找人(T16b):只有查詢表單,**不列任何人**(不把整份名冊倒出來)。

            錯誤: 未登入 401;沒有 `send_message`(只有 reader)403
            """
            _sub, roles = identity
            return _render(request, roles, mode, mode.tpl_new, query=None, people=[], more=False,
                           limit=direct.FIND_LIMIT, body_max=direct.BODY_MAX)

        @router.post(mode.new_path, include_in_schema=False, response_class=HTMLResponse)
        def find_people(
            request: Request,
            identity=Depends(require_capability(CAP_SEND_MESSAGE)),
            _csrf=Depends(require_csrf),
            q: str = Form(default=""),
        ):
            """找人結果:帳號 / 姓名子字串,最多 20 筆;每筆可展開寫第一則(送到開對話端點)。

            🔴 以 **POST** 送出:查詢字串可能是一個人名,放在 URL 會進瀏覽器歷史、access log 與 Referer。
            🔴 查詢字串**不進 log**(本專案紅線;計畫書 §3.6 的事件清單刻意沒有「查詢」)。
            錯誤: 401 / 403(能力、CSRF)/ 400(超過 64 字、控制字元、不可見字元)
            """
            sub, roles = identity
            query = direct.validate_query(q)
            with session_scope() as s:
                people, more = direct.find_people(s, sender_sub=sub, query=query)
            return _render(request, roles, mode, mode.tpl_new, query=query, people=people, more=more,
                           limit=direct.FIND_LIMIT, body_max=direct.BODY_MAX)

    def _register_threads(mode: _Mode) -> None:
        """開對話 / 列表 / 對話 / 回覆(兩種呈現都有)。"""

        @router.post(mode.start_path, include_in_schema=False)
        def start(
            identity=Depends(require_capability(CAP_SEND_MESSAGE)),
            _csrf=Depends(require_csrf),
            recipient: str = Form(default=""),
            body: str = Form(default=""),
        ):
            """對某人開對話(已有就沿用同一串)+ 第一則訊息。

            參數: recipient — 收件人的 sub;body — 內文(純文字)
            回傳: 303 → 這種呈現的對話頁(完整頁 `/inbox/t/{id}`;窗 `/inbox/dock/t/{id}` ——
                  🔴 窗不能轉到完整頁:完整頁 `frame-ancestors 'none'`,在窗裡是一片空白)
            副作用: 見 `direct.start_thread`
            錯誤: 401 / 403(能力、CSRF)/ 400(內文、收件人)/ 429(額度)
            """
            sub, _roles = identity
            with session_scope() as s:
                thread, _msg = direct.start_thread(s, sender_sub=sub, recipient_sub=recipient, body=body)
                tid = thread.id
            return RedirectResponse(f"{base}{mode.thread_prefix}{tid}", status_code=303)

        @router.get(mode.list_path, include_in_schema=False, response_class=HTMLResponse)
        def thread_list(request: Request, identity=Depends(require_capability(CAP_READ_OWN))):
            """對話列表:未讀的串在上,其餘依最後一則時間新到舊;隱藏的不列。

            回傳: 200 HTML(含「通知 N 則未讀」一列)
            副作用: 無(只讀)
            錯誤: 未登入 401(窗:靜默登入,見 `app/main.py`);沒有 `read_own` 403
            """
            sub, roles = identity
            with session_scope() as s:
                threads = _thread_rows(s, sub)
                totals = _unread_totals(s, sub)
                # T53:只有完整頁亮燈,窗不多查這一次
                active = (direct.recently_active(s, {t["other_sub"] for t in threads}, request.app.state.clock())
                          if mode.name == "full" else set())
                # T61(Q-20261215-1834 選 A):窗的列表下方列「同部門」—— 有 `send_message` 才列(reader 點了也不能寄);
                #      已有對話的人只在上面的對話列表,不重複
                dept = (direct.same_department(s, sub=sub, exclude={t["other_sub"] for t in threads})
                        if mode.name == "dock" and has_capability(roles, CAP_SEND_MESSAGE) else [])
            return _render(request, roles, mode, mode.tpl_list, threads=threads, query="", active_subs=active,
                           dept=dept, notify_count=totals["notify"], unread_total=totals["total"])

        @router.get(mode.thread_prefix + "{thread_id}", include_in_schema=False, response_class=HTMLResponse)
        def thread_page(thread_id: str, request: Request, identity=Depends(require_capability(CAP_READ_OWN))):
            """一串對話:最後 50 則舊到新;開啟即把**寄給我的**標已讀。

            回傳: 200 HTML
            副作用: UPDATE 寄給我且未讀的那幾則(`direct.open_thread`)
            錯誤: 401 / 403 / 404(不是參與者、id 不對;零寫入)
            🔴 回覆表單只在「我有 `send_message`」**且**「對方現在收得到」時顯示 —— 後者用不寫 log 的
               `direct.can_receive`(開頁面不是寄信,不得記一筆 `recipient_rejected`)。
            """
            sub, roles = identity
            with session_scope() as s:
                thread, msgs = direct.open_thread(s, thread_id=thread_id, sub=sub)
                peer = direct.peer_of(s, thread=thread, sub=sub)
                label = direct.person_labels(s, {peer}).get(peer) or peer
                heading = direct.person_heading(s, peer)      # T51:標題姓名在上、帳號在第二行
                # reader 沒有 send_message:兩者皆 False(不顯示表單,也不說「對方收不到」—— 那不是原因)
                may_send = has_capability(roles, CAP_SEND_MESSAGE)
                receivable = may_send and direct.can_receive(s, sender_sub=sub, recipient_sub=peer)
                tid = str(thread.id)
                items = _bubble_items(s, msgs, sub)
                read_mid = _read_mid(msgs, sub)           # T52:我最後一則被對方讀了 → 標「已讀」
                # T36:完整頁的左欄。在 `open_thread` **之後**查 —— 這一串剛標已讀,左欄不該還顯示未讀數。
                #      窗不查(沒有左欄),少兩次查詢。
                side = {}
                if mode.name == "full":
                    totals = _unread_totals(s, sub)
                    rows = _thread_rows(s, sub)
                    side = {"threads": rows, "notify_count": totals["notify"],
                            # T53:對方與左欄各列 5 分鐘內有活動 → 名字旁橘燈(只有完整頁)
                            "active_subs": direct.recently_active(
                                s, {peer} | {r["other_sub"] for r in rows}, request.app.state.clock())}
            if mode.name == "full":
                # T37:對話區是 iframe。`since` = 這次開頁的時間(開頁就是一個操作 → 重新計 15 分鐘);
                #      `seen` = 最新一則,feed 拿它判斷「有沒有新訊息」。#latest 讓第一次載入停在最底。
                newest = items[-1]["id"] if items else ""
                side["feed_src"] = (f"{base}{DOCK.thread_prefix}{tid}/feed"
                                    f"?since={int(request.app.state.clock())}&seen={newest}#latest")
                side["feed_seconds"] = FEED_REFRESH_SECONDS
                # 🔴 只有這一頁開 `frame-src 'self'`(`app/main.py` 的 CSP middleware 讀這個標記)
                request.state.csp_frame_src = "'self'"
            return _render(request, roles, mode, mode.tpl_thread, thread_id=tid, peer=label, heading=heading,
                           peer_sub=peer,
                           messages=items, read_mid=read_mid, show_reply_form=receivable,
                           img_base=f"{base}/t/{tid}/img/",
                           peer_unavailable=may_send and not receivable,
                           limit=direct.CONVERSATION_LIMIT, body_max=direct.BODY_MAX,
                           current_id=tid, query="", **side)

        @router.post(mode.thread_prefix + "{thread_id}/send", include_in_schema=False)
        def send(
            thread_id: str,
            identity=Depends(require_capability(CAP_SEND_MESSAGE)),
            _csrf=Depends(require_csrf),
            body: str = Form(default=""),
            image: UploadFile | None = File(default=None),
        ):
            """在既有對話裡回覆;T56 起可以附一張圖片(`image` 欄位,選填)。

            回傳: 303 → 同一種呈現的同一串
            錯誤: 401 / 403 / 404(不是參與者、id 不對)/ 400(含圖片不收)/ 429(含圖片每天 50 張)
            🔴 檔名(`image.filename`)與瀏覽器給的 Content-Type **完全不讀**:格式由 `app/images.py` 看檔頭判定。
            """
            sub, _roles = identity
            raw = _read_upload(image)
            with session_scope() as s:
                msg = direct.send_in_thread(s, thread_id=thread_id, sender_sub=sub, body=body, image_raw=raw)
                tid = msg.thread_id
            return RedirectResponse(f"{base}{mode.thread_prefix}{tid}", status_code=303)

    # ── T50:完整頁的寫信頁併入左欄(Q-20261209-1514-2 選 A)──────────────────
    # ⚠ 兩條都必須比 `/t/{thread_id}` 先註冊(`/t/new` 會被當成 id = new)。
    @router.get(FULL.new_path, include_in_schema=False)
    def old_find_page():
        """舊書籤:寫信頁已併進對話頁左欄的搜尋 → 303 回列表(不 404)。"""
        return RedirectResponse(f"{base}{FULL.list_path}", status_code=303)

    def _register_to_person(mode: _Mode) -> None:
        @router.get(mode.thread_prefix + "to/{peer_sub}", include_in_schema=False, response_class=HTMLResponse)
        def to_person(peer_sub: str, request: Request,
                      identity=Depends(require_capability(CAP_SEND_MESSAGE))):
            """「其他人」/「同部門」點下去:與這個人的對話(完整頁 T50;窗 T61)。

            回傳: 已有對話 → 303 到那一串(同一種呈現);沒有且對方收得到 → 200 空白對話 + 第一則的表單(送 `start_path`)
            副作用: 無(只讀;**打開不建立對話** —— 送出第一則才建,沿用 `direct.start_thread`)
            錯誤: 401;沒有 `send_message` 403;沒有對話**且**收不到(停用 / 不在名冊 / 自己 / 亂打的值)→ 404
            🔴 收不到時回 404、不顯示任何名冊資料:否則任何 sender 能拿 sub 換姓名、探某人是否離職
               (與回覆框「對方收不到」不說原因同一條理由)。
            ⚠ 網址帶的是 `sub`(log 本來就只記 sub);姓名只在 POST 的搜尋裡,不進 URL。
            """
            from sqlalchemy import select

            from app.models import Thread
            from app.validation import NotFound

            sub, roles = identity
            with session_scope() as s:
                thread = s.scalar(select(Thread).where(Thread.pair_key == direct.pair_key(sub, peer_sub)))
                if thread is not None and peer_sub != sub:
                    return RedirectResponse(f"{base}{mode.thread_prefix}{thread.id}", status_code=303)
                if not direct.can_receive(s, sender_sub=sub, recipient_sub=peer_sub):
                    raise NotFound("找不到這個人")
                label = direct.person_labels(s, {peer_sub}).get(peer_sub) or peer_sub
                heading = direct.person_heading(s, peer_sub)      # T51
                totals = _unread_totals(s, sub)
                rows = _thread_rows(s, sub) if mode.name == "full" else []   # 窗沒有左欄
                active = (direct.recently_active(s, {peer_sub} | {r["other_sub"] for r in rows},
                                                 request.app.state.clock())          # T53
                          if mode.name == "full" else set())
            tpl = "thread_new.html" if mode.name == "full" else "dock/thread_new.html"
            return _render(request, roles, mode, tpl, peer=label, peer_sub=peer_sub, heading=heading,
                           threads=rows, active_subs=active, notify_count=totals["notify"], query="", current_id="",
                           body_max=direct.BODY_MAX)

    _register_to_person(FULL)
    _register_to_person(DOCK)

    _register(FULL)
    _register(DOCK)

    # ── 對話圖片(T57):完整頁與窗共用同一支 ─────────────────────────
    #    窗是同源 iframe,CSP `img-src 'self'` 本來就放行,不需要 `/dock/` 底下再開一支。
    @router.get("/t/{thread_id}/img/{image_id}", include_in_schema=False)
    def thread_image(thread_id: str, image_id: str, identity=Depends(require_capability(CAP_READ_OWN))):
        """一張對話圖片(計畫書 §2.3、§2.5)。

        回傳: 200 圖片(jpeg / png;標頭見 `images.image_response`)
        副作用: 無 —— 🔴 不標已讀、不寫 log 以外的東西(access log 只有路徑上的兩個 id)
        錯誤: 401 / 403 / 404(不是參與者、圖不屬於這一串、id 不對 —— 同一個 404)
        """
        sub, _roles = identity
        with session_scope() as s:
            img = direct.thread_image(s, thread_id=thread_id, image_id=image_id, sub=sub)
            return images.image_response(img)

    # ── 只有窗的路徑:完整對話頁的對話區(T37)───────────────────────────
    # 🔴 放在 `/dock/` 底下是刻意的:CSP `frame-ancestors 'self'`(完整頁才嵌得進來)、窗版錯誤頁、
    #    沒有 session 時的靜默登入,全部沿用 `silent_login.is_dock_path` —— 不新增第二個可嵌入的路徑例外。
    @router.get(DOCK.thread_prefix + "{thread_id}/feed", include_in_schema=False, response_class=HTMLResponse)
    def feed(
        thread_id: str,
        request: Request,
        since: str = "",
        seen: str = "",
        paused: str = "",
        identity=Depends(require_capability(CAP_READ_OWN)),
    ):
        """完整對話頁裡的對話區:訊息泡泡 + `<meta refresh>`。

        參數: since — 這一輪自動更新的起點(epoch 秒,見 `_feed_since`);
              seen — 上一次看到的最新一則 id;paused — "1" = 使用者按了暫停
        回傳: 200 HTML(三種狀態:自動更新中 / 已暫停 / 已停止)
        副作用: UPDATE 寄給我且未讀的那幾則(與 `/t/{id}` 相同的 `direct.open_thread`;畫面上看到了)
        錯誤: 401 / 403 / 404(不是參與者、id 不對;零寫入)
        🔴 refresh 網址**不帶 #**:Chromium 實測,帶 # 的 refresh 只是頁內跳轉、不會重新載入;
           不帶 # 的同網址 refresh 會保留捲動位置(往上翻舊訊息不會被拉回)。
        🔴 有新訊息(最新一則 ≠ `seen`,含 `seen` 不合法)→ 0 秒跳到 `…&seen=<新的>#latest`:
           網址變了,所以是一次完整載入,#latest 生效 —— 新訊息一定在畫面內。
           ⚠ 跳轉沿用原本的 `since`:對方傳訊息不算**我的**操作,不得把 15 分鐘往後推。
        🔴 refresh 與連結裡的值全是伺服器算的(`since` 重算整數、`seen` 取資料庫 id),不回填查詢字串。
        """
        sub, roles = identity
        now = int(request.app.state.clock())
        with session_scope() as s:
            thread, msgs = direct.open_thread(s, thread_id=thread_id, sub=sub)
            peer = direct.peer_of(s, thread=thread, sub=sub)
            label = direct.person_labels(s, {peer}).get(peer) or peer
            tid = str(thread.id)
            items = _bubble_items(s, msgs, sub)
            read_mid = _read_mid(msgs, sub)               # T52:我最後一則被對方讀了 → 標「已讀」
        newest = items[-1]["id"] if items else ""
        start = _feed_since(since, now)
        feed_url = f"{base}{DOCK.thread_prefix}{tid}/feed"

        def _at(origin: int, *, pause: bool = False) -> str:
            return f"{feed_url}?since={origin}&seen={newest}" + ("&paused=1" if pause else "")

        refresh = None
        if paused == "1":
            state = "paused"
        elif start is None:
            state = "stopped"
        else:
            state = "active"
            refresh = (f"0;url={_at(start)}#latest" if seen != newest
                       else f"{FEED_REFRESH_SECONDS};url={_at(start)}")
        return _render(request, roles, DOCK, "dock/feed.html", thread_id=tid, peer=label,
                       messages=items, read_mid=read_mid, limit=direct.CONVERSATION_LIMIT, state=state, refresh=refresh,
                       img_base=f"{base}/t/{tid}/img/",
                       refresh_seconds=FEED_REFRESH_SECONDS,
                       pause_href=(_at(start, pause=True) + "#latest") if start is not None else "",
                       # 「繼續」以按下去的當下重新計時:按下去就是一個操作
                       resume_href=_at(now) + "#latest")

    # ── 只有完整頁 ────────────────────────────────────────────────────
    def _register_search(mode: _Mode) -> None:
        @router.post(mode.list_path, include_in_schema=False, response_class=HTMLResponse)
        def search_threads(
            request: Request,
            identity=Depends(require_capability(CAP_READ_OWN)),
            _csrf=Depends(require_csrf),
            q: str = Form(default=""),
        ):
            """T36 左欄搜尋(T61 起窗也有):只列對方帳號 / 姓名符合的對話 + 「其他人」。

            參數: q — 帳號或姓名(中文名、英文名)的一部分;空白 = 全部列出
            回傳: 200 HTML(列表頁,只剩符合的;沒有符合時寫「找不到…」)
            副作用: 無(只讀)
            錯誤: 401 / 403(能力、CSRF)/ 400(超過 64 字、控制字元、不可見字元 —— 與找人同一個驗證)
            🔴 以 **POST** 送出:查詢字串可能是一個人名,放在 URL 會進瀏覽器歷史、gateway 的 access log
               與 Referer(T16b 找人同一條理由)。查詢字串**不進 log**。
            🔴 不搜訊息內文(`_match` 的說明)。
            ⚠ T61(Q-20261215-1833 交辦):窗原本沒有這個端點(T36「窗不改版」),現在兩種呈現同一套;
              窗在搜尋時**不列同部門**(結果只有符合的)。
            """
            sub, roles = identity
            query = direct.validate_query(q)
            people = []
            with session_scope() as s:
                rows = _thread_rows(s, sub)
                totals = _unread_totals(s, sub)
                # T50:有 `send_message` 才找「其他人」(reader 點了也不能寄);條件同 `find_people`
                #      (收得到信、排除自己、≤ 20 筆)。已有對話的人只列在「對話」區,不出現兩次。
                if query and has_capability(roles, CAP_SEND_MESSAGE):
                    found, _more = direct.find_people(s, sender_sub=sub, query=query)
                    have = {r["other_sub"] for r in rows}
                    people = [p for p in found if p["sub"] not in have]
                active = (direct.recently_active(s, {r["other_sub"] for r in rows} | {p["sub"] for p in people},
                                                 request.app.state.clock())          # T53(只有完整頁亮燈)
                          if mode.name == "full" else set())
            shown = _match(rows, query) if query else rows
            return _render(request, roles, mode, mode.tpl_list, threads=shown, query=query, people=people,
                           dept=[], active_subs=active, notify_count=totals["notify"], unread_total=totals["total"])

    _register_search(FULL)
    _register_search(DOCK)

    @router.post("/t/{thread_id}/hide", include_in_schema=False)
    def hide(
        thread_id: str,
        identity=Depends(require_capability(CAP_READ_OWN)),
        _csrf=Depends(require_csrf),
    ):
        """只對自己隱藏這串對話(`reader` 就能做:這是整理自己的列表,不是寄信)。

        回傳: 303 → 對話列表
        錯誤: 401 / 403 / 404
        ⚠ 窗內不放(T16c 計畫段範圍):窗是別人頁面上的小框,少一個破壞性按鈕。
        """
        sub, _roles = identity
        with session_scope() as s:
            direct.hide_thread(s, thread_id=thread_id, sub=sub)
        return RedirectResponse(f"{base}/t/", status_code=303)

    # ── 只有窗 ────────────────────────────────────────────────────────
    from app.deps import current_identity

    @router.get("/dock/badge", include_in_schema=False, response_class=HTMLResponse)
    def badge(request: Request, identity=Depends(current_identity)):
        """徽章:浮動訊息鈕的圓形圖示(T41;原為一個數字),嵌在各 App 的那顆鈕上。

        回傳: 200 HTML;未讀總數 = 全部未讀訊息 + 未讀有效公告;0 → 深藍圖示、>0 → 紫羅蘭 + 紅點;
              待開通 → 空白
        副作用: 無(只讀;**不標任何東西已讀**)
        錯誤: 未登入 → 靜默登入一次;安靜期內 → 空白(`app/main.py`)
        🔴 不用 `require_capability`:沒有 `read_own`(待開通)時給空白,不給 403 頁 ——
           徽章是膠囊上一個 20px 的框,塞不下、也不該出現一段錯誤訊息。
        """
        sub, roles = identity
        count = 0
        # T41(Q-20261209-1151):能讀的人一律畫圖示(0 則 = 深藍、有未讀 = 紫羅蘭 + 紅點);
        #   待開通不畫 —— 留白時主頁面那顆鈕露出「訊息」兩個字(dock.css 的後備),不會變成看不見的鈕。
        can_read = has_capability(roles, CAP_READ_OWN)
        if can_read:
            with session_scope() as s:
                count = _unread_totals(s, sub)["total"]
        return templates.TemplateResponse(
            request=request, name="dock/badge.html",
            context={"base_path": settings.base_path, "count": count, "show_icon": can_read},
            headers={"Cache-Control": "no-store"},
        )

    return router
