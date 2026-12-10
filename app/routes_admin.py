# -*- coding: utf-8 -*-
"""管理後台:角色(T05)與推送來源登記(T14a)。

用途: 讓管理員能開通別人,並讓核可條件 C2(單獨停用 `reader`)有實際的操作介面;
      T14a 起也在這裡登記/停用推送來源(我方答覆 portal Q2 的「管理後台加一列」)。
副作用: 讀寫 `user_role`、`source_app`;**不寫** `app_user` 的任何欄位。

🔴 本模組是唯一顯示 `display_name` 的地方(契約 §4.2a L1:僅供管理後台顯示)。
   三條約束跟著它:
   ① **顯示資料時間**,過期不隱藏而是標示(L1 第 3 條);
   ② 沒有快取值就顯示「—」,**不回退去查 IdP**(那會把 IdP 變成清單頁的熱路徑);
   ③ 這個值**不進 log**、不參與任何判定。
"""

from __future__ import annotations

import re
import urllib.parse

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select as select_

from app.templating import make_templates, nav_context
from app.authz import (
    ALL_ROLES,
    CAP_MANAGE_ROLES,
    CAP_MANAGE_SOURCES,
    ROLE_ADMIN,
    ROLE_READER,
    require_capability,
)
from app.csrf import csrf_token_for, require_csrf
from app.db import session_scope
from app.direct import validate_query
from app.models import SOURCE_LABEL_MAX, AppUser, DirectoryPerson
from app.oidc import OidcError, log_event
from app.s2s import SCOPE_NOTIFICATION_PUSH
from app.validation import BadRequest, NotFound, iso_utc

# T26:共用帳號不得持有的角色(計畫書 §3.4,Benny 2026-12-03 核可)。
#   理由:共用帳號背後不只一個人,稽核在它身上不成立(portal 憲法 OIDC 紅線第 4 例外);
#   管理角色與發布公告必須認得到「是誰」。`reader` 照常。
#   T17 起加 `sender`(契約 §6 ③「共用帳號不可寄」;複驗 #1):原本「留到 M6」,而 M6 的 T16b 只在
#   **自動授**時擋,逐人按鈕仍授得出去。名冊寫入與登入時的收回見 `app/direct.py::revoke_sender_from_shared`。
SHARED_ACCOUNT_FORBIDDEN_ROLES = ("admin", "announcer", "sender")

# T26:所有人列表的篩選(GET `show=`;值都不是個資)
USER_FILTERS = {
    "all": "全部",
    "logged_in": "登入過",
    "never": "未登入過",
    "shared": "共用帳號",
    "disabled": "已停用",
}

# T31:批次只開放這兩個角色。🔴 `announcer` / `admin` deny-by-default(優化計畫書 §5.2 條件 1),
#   不該一次給一群人 —— 逐人按鈕仍可用,那是一次一個的明確決定。
BULK_ROLES = ("reader", "sender")
# T31:批次時共用帳號**另外**略過的角色(Benny 2026-12-02「共用帳號不可寄」;優化計畫書 §5.2 條件 5)。
#   ⚠ 只管批次:逐人按鈕維持現狀,規則留到 M6(T16b 自動授 sender)一起定。
#   ⚠ T17 起 `SHARED_ACCOUNT_FORBIDDEN_ROLES` 已含 `sender`,本常數在 `_grant_refusal` 裡不再有額外作用;
#     留著是因為批次的「略過」計數與畫面文案以它為準(`tests/test_admin_users_view.py`)。
BULK_SHARED_SKIP_ROLES = ("sender",)
# T31:一次最多幾人。🔴 上限由 Starlette 決定:表單解析預設**最多 1000 個欄位**,超過就在進到本服務之前回
#   `{"detail": "Too many fields…"}`(JSON、不是我們的錯誤頁)。批次表單另有 csrf / role / enabled / view 四欄,
#   取 900 留餘裕;超過時頁面不給「全選」,請先篩部門(模板依 `bulk_max` 判斷)。計畫原寫 2000,實測後改。
BULK_MAX = 900

# T33:可排序的欄位;第一次點的方向(最後登入先看新的)
SORT_KEYS = ("dept", "username", "name", "login")
DEFAULT_SORT = "dept"
FIRST_DIR = {"login": "desc"}
# T32:「(無部門)」的篩選值 —— 不會與部門名稱撞(部門名稱來自名冊 `org[].name`,不以底線開頭)
DEPT_NONE = "__none__"
# T32:轉址錨點只接受 sub 的形狀(UUID / 一般識別字);其餘不加錨點
_ANCHOR_SAFE = re.compile(r"[0-9A-Za-z-]{1,64}")


def _merge_people(people: dict, users: dict) -> list[dict]:
    """把平台名冊與本地使用者以 `sub` 合併成列表的每一列(T26 計畫書 §3.3)。

    參數: people — `{sub: DirectoryPerson}`;users — `{sub: AppUser}`
    回傳: list[dict](排序:部門 → 帳號 → sub;沒有部門的排最後)
    副作用: 無(只讀已載入的物件)

    ⚠ 只在名冊上的人 = 沒登入過本服務;只在本地的人 = 名冊沒同步過、或已不在名冊上。
    """
    rows = []
    for sub in people.keys() | users.keys():
        person, user = people.get(sub), users.get(sub)
        rows.append({
            "sub": sub,
            "username": person.username if person else "",
            "name_zh": person.name_zh if person else None,
            "name": person.name if person else None,
            "org_label": person.org_label if person else None,
            "in_directory": person is not None,
            "present": bool(person and person.present),
            "platform_enabled": person.enabled if person else None,
            "shared": bool(person and person.shared),
            "is_local": user is not None,
            "is_active": user.is_active if user else True,
            "last_login_at": user.last_login_at if user else None,
            # T60:訊息查詢的人員列表用它排「近期使用」;本函式的排序不看它(角色後台順序不變)
            "last_seen_at": user.last_seen_at if user else None,
            # 沒有快取值就是沒有——不回退去查 IdP(見模組 docstring 約束②)
            "display_name": (user.display_name if user else None) or "—",
            "display_name_updated_at": user.display_name_updated_at if user else None,
            "roles": {r.role: r.enabled for r in user.roles} if user else {},
        })
    rows.sort(key=lambda r: (r["org_label"] is None, r["org_label"] or "", r["username"] or "~", r["sub"]))
    return rows


def _is_disabled(row: dict) -> bool:
    """「已停用」= 平台已停用(名冊 `enabled=false`)**或**本服務已停用(`app_user.is_active=false`)(T26 的定義)。"""
    return row["platform_enabled"] is False or not row["is_active"]


def _filtered(rows: list[dict], show: str) -> list[dict]:
    """套用篩選;未知的值當作「全部」(不回錯:這只是畫面偏好)。

    T30(Benny 2026-12-03「停用的就不要顯示了」):**除了「已停用」之外的每個篩選都先排除已停用的人** ——
    名冊同步後列表會出現大量離職者,而他們不能再被授任何角色(T26),列出來只佔畫面。
    要收回離職者身上還留著的角色,走「已停用」篩選。
    """
    if show == "disabled":
        return [r for r in rows if _is_disabled(r)]
    rows = [r for r in rows if not _is_disabled(r)]
    if show == "logged_in":
        return [r for r in rows if r["last_login_at"] is not None]
    if show == "never":
        return [r for r in rows if r["last_login_at"] is None]
    if show == "shared":
        return [r for r in rows if r["shared"]]
    return rows


# ── T32:部門篩選 ─────────────────────────────────────────────────────────
def _dept_labels(org_label: str | None) -> list[str]:
    """一個人的部門名稱(`org_label_for` 以「、」串多個部門)。"""
    return [s for s in (org_label or "").split("、") if s]


def _dept_prefixes(label: str) -> list[str]:
    """「新竹 / RF 測試部」→ ["新竹", "新竹 / RF 測試部"]:每一層都是一個可選的篩選值。"""
    parts = label.split(" / ")
    return [" / ".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _known_depts(org_labels) -> set[str]:
    """可接受的 `dept` 值 = 所有部門名稱的每一層 + 「(無部門)」。不在這裡的值一律當作「全部部門」。"""
    known = {DEPT_NONE}
    for org_label in org_labels:
        for label in _dept_labels(org_label):
            known.update(_dept_prefixes(label))
    return known


def _in_dept(row: dict, dept: str) -> bool:
    """選上層含下層;多部門的人任一個符合就算。"""
    labels = _dept_labels(row["org_label"])
    if dept == DEPT_NONE:
        return not labels
    return any(lab == dept or lab.startswith(dept + " / ") for lab in labels)


def _dept_options(rows: list[dict]) -> list[dict]:
    """部門清單(每一層一項,帶目前檢視下的人數)。排序依完整路徑 —— 上層自然排在下層前面。"""
    counts: dict[str, int] = {}
    none = 0
    for r in rows:
        labels = _dept_labels(r["org_label"])
        if not labels:
            none += 1
            continue
        for p in {p for lab in labels for p in _dept_prefixes(lab)}:
            counts[p] = counts.get(p, 0) + 1
    options = [{"value": p, "label": p.rsplit(" / ", 1)[-1], "depth": p.count(" / "), "count": c}
               for p, c in sorted(counts.items())]
    if none:
        options.append({"value": DEPT_NONE, "label": "(無部門)", "depth": 0, "count": none})
    return options


# ── T33:排序 ─────────────────────────────────────────────────────────────
def _sort_value(row: dict, key: str):
    """排序用的值;None = 空值(一律排最後)。"""
    if key == "username":
        return (row["username"] or "").casefold() or None
    if key == "name":
        # 中文名 → 英文名 → 登入時的顯示名稱快取(「—」= 沒有)
        name = row["name_zh"] or row["name"] or (None if row["display_name"] == "—" else row["display_name"])
        return name.casefold() if name else None
    if key == "login":
        return row["last_login_at"]
    return row["org_label"] or None


def _sorted(rows: list[dict], key: str, desc: bool) -> list[dict]:
    """排序;🔴 **空值一律排最後**,不論升降冪(否則降冪時一整片「—」會排在最前面)。

    中文依 Unicode 碼位 = 部首、筆畫的順序(不是注音)。同值時維持 `_merge_people` 的「部門 → 帳號」順序
    —— Python 的排序是穩定的,`reverse=True` 也一樣。
    """
    have = [r for r in rows if _sort_value(r, key) is not None]
    missing = [r for r in rows if _sort_value(r, key) is None]
    have.sort(key=lambda r: _sort_value(r, key), reverse=desc)
    return have + missing


# ── T32:檢視參數(show / dept / sort / dir;T48 加 q)─────────────────────
VIEW_KEYS = ("show", "dept", "sort", "dir", "q")


def _clean_q(q) -> str:
    """T48:POST 帶回的 `view` 裡的搜尋字串 —— 不合格(太長、控制 / 不可見字元)就**丟掉**,不回錯。

    🔴 GET 的 `q` 由 `users()` 先過 `validate_query`(不合格 400);這裡是轉址用的那一份,
       沿用 `view` 的規矩「逐鍵驗、不合法換預設」—— 按完「啟用」不該因為搜尋字串而失敗。
    """
    try:
        return validate_query(q)
    except BadRequest:
        return ""


def _clean_view(show, dept, sort, direction, known_depts: set[str], q: str = "") -> dict:
    """把檢視參數逐一驗過;不合法的值換成預設(不回錯:這只是畫面偏好)。"""
    sort = sort if sort in SORT_KEYS else DEFAULT_SORT
    first = FIRST_DIR.get(sort, "asc")
    return {
        "show": show if show in USER_FILTERS else "all",
        "dept": dept if dept in known_depts else "",
        "sort": sort,
        "dir": direction if direction in ("asc", "desc") else first,
        "q": _clean_q(q),
    }


def _matches(row: dict, q: str) -> bool:
    """T48 搜尋:帳號 / 中文名 / 英文名 / sub 任一含 `q`(不分大小寫的子字串;規則同 T39 訊息查詢的找人)。

    ⚠ 姓名只用來**找人**;授權照舊只看 `user_role` 的 `sub`(憲法 A.3「身分只認 sub」)。
    """
    needle = q.casefold()
    return any(needle in (v or "").casefold() for v in (row["username"], row["name_zh"], row["name"], row["sub"]))


def _view_qs(view: dict, extra: dict | None = None) -> str:
    """組 query string,**只放非預設值**(預設檢視的網址維持乾淨的 `/admin/users`)。"""
    items = []
    if view.get("show", "all") != "all":
        items.append(("show", view["show"]))
    if view.get("dept"):
        items.append(("dept", view["dept"]))
    sort = view.get("sort", DEFAULT_SORT)
    if sort != DEFAULT_SORT:
        items.append(("sort", sort))
    if view.get("dir", FIRST_DIR.get(sort, "asc")) != FIRST_DIR.get(sort, "asc"):
        items.append(("dir", view["dir"]))
    if view.get("q"):
        items.append(("q", view["q"]))
    items += [(k, v) for k, v in (extra or {}).items() if v not in (None, "")]
    return urllib.parse.urlencode(items)


def _view_from_form(view: str, known_depts: set[str]) -> dict:
    """POST 表單帶回的 `view`(目前檢視的 query string)→ 驗過的檢視。

    🔴 **不是把字串原樣接到轉址後面**:只取 `VIEW_KEYS` 四個鍵、每個值逐一驗過再由 `_view_qs` 重組,
       轉址路徑寫死 `/admin/users` —— 不可能被帶去別的站(open redirect),也帶不進 CR/LF。
    """
    q = urllib.parse.parse_qs(view or "", keep_blank_values=False)
    first = {k: (q.get(k) or [""])[0] for k in VIEW_KEYS}
    return _clean_view(first["show"], first["dept"], first["sort"], first["dir"], known_depts, first["q"])


def _users_url(base_path: str, view: dict, extra: dict | None = None, anchor: str | None = None) -> str:
    qs = _view_qs(view, extra)
    url = f"{base_path}/admin/users" + (f"?{qs}" if qs else "")
    if anchor and _ANCHOR_SAFE.fullmatch(anchor):
        url += f"#u-{anchor}"
    return url


def _grant_refusal(person, role: str, *, bulk: bool = False) -> str | None:
    """「啟用」前依名冊狀態判斷可不可以授;回傳拒絕代碼,None = 可以(逐人與批次共用同一套規則)。

    🔴 只擋「啟用」—— 停用永遠放行(收權不該被任何前置條件卡住)。名冊上沒有的人(沒同步過)不在這裡擋。
    """
    if person is None:
        return None
    if not person.enabled:
        return "person_disabled"           # 平台上已停用(多半是離職)的人不得再被授任何角色
    if person.shared and role in SHARED_ACCOUNT_FORBIDDEN_ROLES:
        return "shared_account_not_allowed"
    if bulk and person.shared and role in BULK_SHARED_SKIP_ROLES:
        return "shared_account_not_allowed"
    return None


def build_admin_router(*, settings) -> APIRouter:
    """建立角色後台路由。

    參數: settings — Settings 快照(取 base_path 組表單的 action)
    回傳: APIRouter
    副作用: 無(只組 router)
    """
    router = APIRouter(prefix="/admin", tags=["admin"])
    # T08c:共用的模板環境(`taipei` 過濾器只在 app/templating.py 登記一次)
    templates = make_templates()

    @router.get("/users", response_class=HTMLResponse, include_in_schema=False)
    def users(request: Request, show: str = "all", dept: str = "", sort: str = DEFAULT_SORT,
              direction: str = Query("", alias="dir"), select: str = "", q: str = "",
              ok: str = "", skip: str = "", role: str = "", enabled: str = "",
              identity=Depends(require_capability(CAP_MANAGE_ROLES))):
        """所有人列表(平台名冊 ∪ 本地使用者)+ 角色開關(T26 起;原為只列登入過的人)。

        參數: show — 篩選(`USER_FILTERS` 之一;未知值 = 全部);
              dept — 部門(T32;選上層含下層;未知值 = 全部部門);
              sort / dir — 排序(T33;`SORT_KEYS` 之一 / asc、desc;未知值 = 預設);
              q — 搜尋(T48;帳號 / 中文名 / 英文名 / sub 的片段;超過 64 字或含控制 / 不可見字元 → 400);
              select — `all` = 這一頁的勾選框全部打勾(T31 的「全選」,零 JS);
              ok / skip / role / enabled — 批次操作的結果(T31,由批次端點轉址帶回,只用來顯示)
        回傳: 200 HTML
        副作用: 讀資料庫
        錯誤: 未登入 → 401;非 admin → 403

        🔴 名冊只用於**顯示**與「先派角色」的前置檢查;授權仍只看 `user_role`(計畫書 §3.2)。
        ⚠ 部門值會出現在網址的 query;存取紀錄只記路徑(T21),不會進 log。
        """
        from app.directory import last_sync

        sub, roles = identity
        query = validate_query(q)          # T48:同 T39 找人(≤ 64 字、拒控制 / 不可見字元,否則 400)
        with session_scope() as db:
            people = {p.sub: p for p in db.scalars(select_(DirectoryPerson))}
            users_by_sub = {u.sub: u for u in db.query(AppUser).all()}
            all_rows = _merge_people(people, users_by_sub)
            run = last_sync(db)
            sync = None if run is None else {
                "synced_at": run.synced_at, "actor_sub": run.actor_sub, "total": run.total,
            }
        view = _clean_view(show, dept, sort, direction, _known_depts(r["org_label"] for r in all_rows), query)
        shown = _filtered(all_rows, view["show"])
        dept_options = _dept_options(shown)                 # 人數依「目前篩選」算,不受已選部門影響
        rows = [r for r in shown if _in_dept(r, view["dept"])] if view["dept"] else shown
        if view["q"]:                                       # T48:與篩選、部門是「且」
            rows = [r for r in rows if _matches(r, view["q"])]
        rows = _sorted(rows, view["sort"], view["dir"] == "desc")

        base = f"{settings.base_path}/admin/users"

        def href(**changes) -> str:
            """組本頁的連結:改 `changes` 指定的檢視參數,其餘照目前檢視(篩選、部門、排序互相保留)。"""
            v = dict(view)
            extra = {}
            for k, val in changes.items():
                if k in VIEW_KEYS:
                    v[k] = val or ("all" if k == "show" else "")
                else:
                    extra[k] = val
            if "sort" in changes and "dir" not in changes:
                v["dir"] = FIRST_DIR.get(v["sort"], "asc")
            qs = _view_qs(v, extra)
            return base + (f"?{qs}" if qs else "")

        # T33:表頭連結 —— 正在排的欄位再點一次反向;換欄位則用那個欄位的第一次方向
        sort_heads = {}
        for key in SORT_KEYS:
            active = key == view["sort"]
            nxt = ("desc" if view["dir"] == "asc" else "asc") if active else FIRST_DIR.get(key, "asc")
            sort_heads[key] = {"href": href(sort=key, dir=nxt), "active": active, "dir": view["dir"]}

        # T31:批次結果(只顯示;數字與角色都驗過形狀,不是就不顯示)
        bulk_result = None
        if ok.isdigit() and skip.isdigit() and role in BULK_ROLES and enabled in ("0", "1"):
            bulk_result = {"ok": int(ok), "skip": int(skip), "role": role, "enabled": enabled == "1"}

        disabled_total = sum(1 for r in all_rows if _is_disabled(r))
        return templates.TemplateResponse(
            request=request,
            name="admin_users.html",
            context={
                "rows": rows,
                "total_rows": len(all_rows),
                "active_total": len(all_rows) - disabled_total,
                "disabled_total": disabled_total,
                "show": view["show"],
                "view": view,
                "filtered": view["show"] != "all" or bool(view["dept"]) or bool(view["q"]),
                "filters": USER_FILTERS,
                "dept_options": dept_options,
                "dept_label": ("(無部門)" if view["dept"] == DEPT_NONE else view["dept"]),
                "sort_heads": sort_heads,
                "href": href,
                # 每張 POST 表單帶回目前檢視,按完回到同一個篩選 / 部門 / 排序(T32)
                "view_qs": _view_qs(view),
                "select_all": select == "all",
                "bulk_roles": BULK_ROLES,
                "bulk_max": BULK_MAX,
                "bulk_result": bulk_result,
                "sync": sync,
                "shared_forbidden": SHARED_ACCOUNT_FORBIDDEN_ROLES,
                "all_roles": ALL_ROLES,
                "base_path": settings.base_path,
                "auto_grant_reader": settings.auto_grant_reader,
                "auto_grant_sender": settings.auto_grant_sender,
                # T08c:頁尾顯示本人 sub(零人名)、導覽列依能力顯示入口
                "sub": sub,
                **nav_context(roles, active="admin"),
                # 🔴 T10b:這一頁的每一張表單都要帶 CSRF token。
                #    後端驗了而模板忘了放,症狀是**那個按鈕從此無效**,
                #    而它回 403 —— 看起來像權限問題,查錯方向。
                "csrf_token": csrf_token_for(request),
            },
            headers={"Cache-Control": "no-store"},
        )

    def _known_depts_in(db) -> set[str]:
        """轉址驗 `dept` 用:目前名冊上所有部門的每一層。"""
        return _known_depts(db.scalars(select_(DirectoryPerson.org_label).distinct()))

    @router.post("/users/roles", include_in_schema=False)
    def set_role(
        sub: str = Form(...),
        role: str = Form(...),
        enabled: str = Form(...),
        view: str = Form(default=""),
        _csrf=Depends(require_csrf),
        identity=Depends(require_capability(CAP_MANAGE_ROLES)),
    ):
        """派/停某人的某個角色。

        參數: sub — 對象;role — `ALL_ROLES` 之一;enabled — "1"/"0";
              view — 目前檢視的 query string(T32;驗過才用,見 `_view_from_form`)
        回傳: 303 回清單頁的同一個檢視,錨點到那一列(T32)
        副作用: INSERT 或 UPDATE 一列 `user_role`
        錯誤: 未知角色 → 400

        🔴 稽核只記「誰、替誰、什麼角色、開還是關」——**不記姓名**
        (本專案紅線:log 只記 id、sub、事件類型)。

        🔴 **CSRF 由 `Depends(require_csrf)` 在進到這裡之前驗完(T10b)。**
           在此之前這個表單**沒有 CSRF** —— 它從 T05 就在,而那時本專案
           還沒有任何 CSRF 機制。攻擊者能誘使已登入的管理員開一個網頁,
           就**替自己開通任何角色**,而管理員看到的畫面完全正常。
        """
        actor_sub, _roles = identity
        if role not in ALL_ROLES:
            raise OidcError(400, "unknown_role", f"未知角色:{role}")
        want = enabled == "1"
        # T20:不能停用**自己的** admin。🔴 一鍵就失去後台,而 bootstrap 清單走的 `grant_role`
        #   刻意不復活已停用的角色 —— 重新登入也救不回來,唯一的路是對正式庫下 SQL(UXF-03、SAZ-01)。
        #   ⚠ 不另寫「最後一位 admin」的檢查:能呼叫這裡的人本身必須是 admin,所以「停用最後一位」
        #     只可能是「停用自己」—— 已由這一條擋下(見 T20 dev-log〈與計畫書的差異〉)。
        if role == ROLE_ADMIN and not want and sub == actor_sub:
            raise OidcError(400, "cannot_disable_own_admin", "不能停用自己的管理員角色;請由另一位管理員操作")

        from app.directory import person_of
        from app.repo import create_user_for_pre_grant, get_user, grant_role, set_role_enabled

        pre_granted = False
        with session_scope() as db:
            # T26:名冊上的狀態只擋「**啟用**」—— 停用角色永遠放行(收權不該被任何前置條件卡住)。
            # T31:判斷抽成 `_grant_refusal`,與批次端點同一套規則。
            person = person_of(db, sub)
            refusal = _grant_refusal(person, role) if want else None
            if refusal == "person_disabled":
                raise BadRequest("person_disabled", "平台上已停用的帳號不能授角色")
            if refusal == "shared_account_not_allowed":
                raise BadRequest("shared_account_not_allowed",
                                 "共用帳號不得持有 admin / announcer(背後不只一個人,稽核不成立)")
            # T20:對象必須是本地已存在的人。原本對不存在的 sub 也回成功並記一筆稽核,
            #   在 PostgreSQL 上則是外鍵違反 → 500(SDP-06)。
            # T26:例外 = 名冊上有、啟用中、仍在名冊裡 → 先建本地列再派(「對未登入的人先派角色」)。
            if get_user(db, sub) is None:
                if not (want and person is not None and person.present):
                    raise OidcError(404, "user_not_found", "本地與平台名冊都查無此人")
                create_user_for_pre_grant(db, sub)
                pre_granted = True
            if want:
                # 先確保那一列存在,再明確啟用 —— `grant_role` 刻意不會復活
                # 已停用的角色(見其 docstring),所以這裡要兩步。
                grant_role(db, sub, role, granted_by=actor_sub)
                set_role_enabled(db, sub, role, enabled=True)
            else:
                set_role_enabled(db, sub, role, enabled=False)
            back = _view_from_form(view, _known_depts_in(db))

        log_event("role_changed", actor=actor_sub, target=sub, role=role, enabled=want,
                  via="pre_grant" if pre_granted else "admin")
        return RedirectResponse(_users_url(settings.base_path, back, anchor=sub), status_code=303)

    @router.post("/users/roles/bulk", include_in_schema=False)
    def bulk_roles(
        identity=Depends(require_capability(CAP_MANAGE_ROLES)),
        _csrf=Depends(require_csrf),
        role: str = Form(...),
        enabled: str = Form(...),
        subs: list[str] | None = Form(default=None),
        view: str = Form(default=""),
    ):
        """批次派 / 停一個角色給勾選的人(T31;Benny 2026-12-03「批次啟用」)。

        參數: subs — 勾選的人(可重複欄位);role — `BULK_ROLES` 之一;enabled — "1"/"0";
              view — 目前檢視(同 `set_role`)
        回傳: 303 回清單頁的同一個檢視,帶 `role` / `enabled` / `ok` / `skip` 讓頁面顯示結果
        副作用: 對每個可處理的人 INSERT 或 UPDATE 一列 `user_role`(名冊上有、沒登入過的人先建本地列);
                全部在**一個交易**裡
        錯誤: 非 admin → 403;CSRF 不符 → 403;角色不在 `BULK_ROLES` → 400;沒勾任何人 → 400;超過 `BULK_MAX` → 400

        🔴 規則與逐人按鈕同一套(`_grant_refusal`),再加兩條只屬於批次的:
           ① 共用帳號略過 `sender`(`BULK_SHARED_SKIP_ROLES`);② 本服務已停用的人不授角色。
           **略過不是錯誤** —— 一群人裡有幾個不適用是常態,整批失敗反而要人逐一找出是誰。
        🔴 稽核:**每個對象各記一筆** `role_changed`(`via=bulk`;先建本地列的是 `bulk_pre_grant`),只有 sub / 角色 / 開關 —— 與逐人那條同形狀,
           事後查「誰給了誰 sender」不必分兩種格式。不記姓名、不記部門。
        """
        actor_sub, _roles = identity
        if role not in BULK_ROLES:
            raise BadRequest("bulk_role_not_allowed", "批次只能處理 reader / sender;announcer / admin 請逐人操作")
        if enabled not in ("0", "1"):
            raise BadRequest("bad_enabled", "enabled 只能是 0 或 1")
        # 去重、保留順序;過長的值(> 64,`app_user.sub` 的欄寬)直接不理 —— 不可能是任何人
        targets = list(dict.fromkeys(s for s in (subs or []) if s and len(s) <= 64))
        if not targets:
            raise BadRequest("no_selection", "沒有勾選任何人")
        if len(targets) > BULK_MAX:
            raise BadRequest("too_many_selected", f"一次最多 {BULK_MAX} 人")
        want = enabled == "1"

        from app.repo import create_user_for_pre_grant, grant_role, set_role_enabled

        done: list[tuple[str, bool]] = []      # (sub, 是否先建本地列)
        skipped = 0
        with session_scope() as db:
            people = {p.sub: p for p in db.scalars(select_(DirectoryPerson).where(DirectoryPerson.sub.in_(targets)))}
            locals_ = {u.sub: u for u in db.query(AppUser).filter(AppUser.sub.in_(targets)).all()}
            for target in targets:
                person, user = people.get(target), locals_.get(target)
                if not want:
                    # 停用永遠放行;本地沒有這個人 = 本來就沒有角色,算略過
                    if user is None:
                        skipped += 1
                        continue
                    set_role_enabled(db, target, role, enabled=False)
                    done.append((target, False))
                    continue
                if _grant_refusal(person, role, bulk=True) or (user is not None and not user.is_active):
                    skipped += 1
                    continue
                pre = False
                if user is None:
                    if person is None or not person.present:
                        skipped += 1           # 本地與名冊都查無此人(或已不在名冊)
                        continue
                    create_user_for_pre_grant(db, target)
                    pre = True
                grant_role(db, target, role, granted_by=actor_sub)
                set_role_enabled(db, target, role, enabled=True)
                done.append((target, pre))
            back = _view_from_form(view, _known_depts_in(db))

        # 交易成功之後才記(與逐人那條一致:寫失敗就沒有稽核列,不會留下沒發生的事)。
        # `via` 沿用既有欄位區分「先建本地列再派」—— 不新增 log 欄位(T21 白名單守門)。
        for target, pre in done:
            log_event("role_changed", actor=actor_sub, target=target, role=role, enabled=want,
                      via="bulk_pre_grant" if pre else "bulk")
        extra = {"role": role, "enabled": enabled, "ok": str(len(done)), "skip": str(skipped)}
        return RedirectResponse(_users_url(settings.base_path, back, extra), status_code=303)

    # ══════════════════════════════════════════════════════════════════
    # T26:名冊同步的預覽與寫入(發起 step-up 的按鈕在 `routes_auth`,因為它要開 OIDC 交易)
    # ══════════════════════════════════════════════════════════════════
    def _my_preview(request: Request, sub: str):
        """取本 session、本人的預覽;沒有或逾時 → 404(🔴 換了人也是 404,不洩漏別人有沒有預覽)。"""
        from app.csrf import session_key_of

        preview = request.app.state.session_store.get_preview(session_key_of(request))
        if preview is None or preview.actor_sub != sub:
            raise OidcError(404, "directory_preview_gone", "名冊預覽不存在或已逾時")
        return preview

    @router.get("/directory/preview", response_class=HTMLResponse, include_in_schema=False)
    def directory_preview(request: Request, identity=Depends(require_capability(CAP_MANAGE_ROLES))):
        """名冊預覽:新增 / 異動 / 消失 / 停用 / 共用帳號的數字與名單(寫入前最後一眼)。

        回傳: 200 HTML
        副作用: 無(🔴 預覽階段**不寫資料庫**)
        錯誤: 非 admin → 403;沒有預覽或已逾時 → 404
        """
        sub, roles = identity
        preview = _my_preview(request, sub)
        return templates.TemplateResponse(
            request=request,
            name="admin_directory_preview.html",
            context={
                "p": preview,
                "base_path": settings.base_path,
                "sub": sub,
                **nav_context(roles, active="admin"),
                "csrf_token": csrf_token_for(request),
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/directory/commit", include_in_schema=False)
    def directory_commit(
        request: Request,
        identity=Depends(require_capability(CAP_MANAGE_ROLES)),
        _csrf=Depends(require_csrf),
    ):
        """把預覽那一份名冊寫入。

        回傳: 303 回所有人列表
        副作用: 🔴 **寫資料庫**(`app.directory.apply_snapshot`);預覽用過即丟
        錯誤: 非 admin → 403(能力在 CSRF 之前);CSRF 不符 → 403;預覽不在 / 逾時 → 404

        🔴 log 只記操作者 `sub` 與數字 —— 名冊的姓名、帳號、部門一律不進 log(本專案紅線)。
        """
        from datetime import datetime, timezone

        from app.csrf import session_key_of
        from app.directory import apply_snapshot

        actor_sub, _roles = identity
        preview = _my_preview(request, actor_sub)
        with session_scope() as db:
            counts = apply_snapshot(db, preview.snapshot, actor_sub=actor_sub,
                                    now=datetime.now(timezone.utc))
            # T16b:名冊寫入之後,對已登入過、符合條件、沒有 sender 列的人補授(計畫書 §3.2 (5))。
            #   🔴 同一個交易:名冊寫進去了而補授失敗,下一次寫入會再補;反過來(補授了而名冊沒寫)不可能發生。
            granted = 0
            if settings.auto_grant_sender:
                from app.direct import backfill_auto_sender

                granted = backfill_auto_sender(db)
            # 🔴 T17 複驗 #1:這一份名冊把誰標成共用,誰的 `sender` 就在同一個交易裡停掉(不看上面的開關)
            from app.direct import revoke_sender_from_shared

            revoked = len(revoke_sender_from_shared(db))
        request.app.state.session_store.drop_preview(session_key_of(request))
        log_event("directory_synced", actor=actor_sub, total=counts["total"], added=counts["added"],
                  disabled=counts["disabled"], changed=counts["changed"], gone=counts["gone"],
                  granted=granted, revoked=revoked)
        return RedirectResponse(f"{settings.base_path}/admin/users", status_code=303)

    @router.post("/users/purge-display-names", include_in_schema=False)
    def purge(
        sub: str = Form(""),
        confirm_all: str = Form(""),
        _csrf=Depends(require_csrf),
        identity=Depends(require_capability(CAP_MANAGE_ROLES)),
    ):
        """清除 `display_name` 快取(留空=整批)。

        回傳: 302 回清單頁
        副作用: UPDATE `app_user`(只清快取欄,不動使用者與角色)

        契約 §4.2a L1 第 7 條要求的清除工具的 UI 入口。
        CLI 版在 `tools/purge_display_names.py`(維運不必登入後台也能清)。

        🔴 **CSRF 由 `Depends(require_csrf)` 驗(T10b)。** 留空 `sub` 就是
           **整批清除**,所以這個表單被跨站觸發的後果是整欄快取消失 ——
           而成功時只是一個 303,管理員下一次看清單才會發現。
        """
        actor_sub, _roles = identity
        sub = sub.strip()
        # T20:整批清除要**明確勾選**。原本「留空即整批」—— 忘了填、或填完被瀏覽器自動清掉,
        #   都會變成清掉所有人的快取,而成功時只是一個 303(UXF-04、A11Y-07)。
        if not sub and confirm_all != "1":
            raise OidcError(400, "confirm_required", "整批清除須勾選「確認清除所有人」")
        from app.repo import purge_display_names

        with session_scope() as db:
            n = purge_display_names(db, sub=sub or None)
        log_event("display_name_purged", actor=actor_sub, scope=sub or "all", cleared=n)
        return RedirectResponse(f"{settings.base_path}/admin/users", status_code=303)

    # ══════════════════════════════════════════════════════════════════
    # T14a:推送來源登記表
    #
    # 🔴 這一頁決定「**誰能以平台的名義發通知給任何人**」。登記一個 `azp`,
    #    等於讓那個 client 的每一張帶 `notification:push` 的 token 都能推 ——
    #    所以能力是 admin 專屬的 `manage_sources`,且兩個 POST 都走 CSRF。
    # ══════════════════════════════════════════════════════════════════
    @router.get("/sources", response_class=HTMLResponse, include_in_schema=False)
    def sources(request: Request, identity=Depends(require_capability(CAP_MANAGE_SOURCES))):
        """來源清單 + 登記表單 + 啟用/停用。

        回傳: 200 HTML
        副作用: 讀資料庫
        錯誤: 未登入 → 401;非 admin → 403
        """
        from app.repo import list_source_apps

        sub, roles = identity
        with session_scope() as db:
            rows = [
                {
                    "azp": s.azp,
                    "label": s.label,
                    "enabled": s.enabled,
                    # 登記者只存、只顯示 sub(稽核資訊);姓名快取只在角色後台那一頁出現
                    "created_by": s.created_by,
                    "created_at": iso_utc(s.created_at),
                }
                for s in list_source_apps(db)
            ]
        return templates.TemplateResponse(
            request=request,
            name="admin_sources.html",
            context={
                "rows": rows,
                "base_path": settings.base_path,
                "scope": SCOPE_NOTIFICATION_PUSH,
                "label_max": SOURCE_LABEL_MAX,
                "own_client_id": settings.oidc_client_id,
                # 🔴 D07 整併:本頁原本寫於介面改版之前(整頁自帶 <style>、沒有導覽列)。
                #    改用共用版面之後,版面需要這兩樣 —— 少了 `sub` 頁尾是空的、
                #    少了導覽列旗標則**整條導覽列只剩「回入口」**,而頁面照樣 200。
                #    本頁屬於後台區,所以作用中的入口是「角色後台」。
                "sub": sub,
                **nav_context(roles, active="admin"),
                "csrf_token": csrf_token_for(request),
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/sources", include_in_schema=False)
    def register_source(
        azp: str = Form(""),
        label: str = Form(""),
        _csrf=Depends(require_csrf),
        identity=Depends(require_capability(CAP_MANAGE_SOURCES)),
    ):
        """登記一個推送來源。

        參數: azp — 呼叫方的 client_id;label — 收件人看到的「寄件人」標籤
        回傳: 303 回來源頁
        副作用: INSERT 一列 `source_app`
        錯誤: 值不合法 / 已登記 / 是我方自己的 client_id → 400(零列)

        🔴 **我方自己的 client_id 不能登記。** 它簽出的 token 一律是**使用者**的
           (我方 client 的 service account 已停用),在推送端點一律 401 ——
           登記了也永遠推不進來,只會讓人以為設定好了。
        ⚠ 欄位用 `Form("")` 而不是 `Form(...)`:缺欄位要回我方的 400(一致的錯誤形狀),
          不是 FastAPI 預設的 422。
        """
        actor_sub, _roles = identity
        from app.repo import register_source_app

        if azp.strip() == settings.oidc_client_id:
            raise BadRequest("reserved_azp", "不能登記本服務自己的 client_id")
        with session_scope() as db:
            row = register_source_app(db, azp=azp, label=label, created_by=actor_sub)
            registered = row.azp
        # 稽核只記「誰、登記了哪個 azp」—— 標籤是系統名,但一律不記內容型的欄位
        log_event("source_app_registered", actor=actor_sub, azp=registered)
        return RedirectResponse(f"{settings.base_path}/admin/sources", status_code=303)

    @router.post("/sources/enabled", include_in_schema=False)
    def toggle_source(
        azp: str = Form(""),
        enabled: str = Form(""),
        _csrf=Depends(require_csrf),
        identity=Depends(require_capability(CAP_MANAGE_SOURCES)),
    ):
        """啟用/停用一個推送來源(**即時生效**)。

        參數: azp;enabled — "1" 啟用 / 其他值停用
        回傳: 303 回來源頁
        副作用: UPDATE 一列 `source_app`
        錯誤: 找不到 → 404

        🔴 停用**即時生效**:`app/s2s.py` 每一次請求都查登記表、不快取。
           停用最需要的時刻,正是某個來源開始亂推的時候 —— 那時候不能等重啟。
        """
        actor_sub, _roles = identity
        from app.repo import set_source_app_enabled

        want = enabled == "1"
        with session_scope() as db:
            found = set_source_app_enabled(db, azp=azp, enabled=want)
        if not found:
            raise NotFound("來源不存在")
        log_event("source_app_toggled", actor=actor_sub, azp=azp.strip(), enabled=want)
        return RedirectResponse(f"{settings.base_path}/admin/sources", status_code=303)

    return router
