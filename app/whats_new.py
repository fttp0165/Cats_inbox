# -*- coding: utf-8 -*-
"""新版上線後跳出的更新說明(T34;Benny 2026-12-03「更新版本後跳出更新功能訊息」)。

用途:
  每一版寫幾條**給使用者看**的說明;使用者第一次打開新版時,共用版面跳出一個視窗列出
  **他用得到的**條目,按「知道了」之後同一版不再出現。

為什麼資料寫在這裡,而不是讀 `docs/releases/`:
  那份是給工程師的(含部署注意、migration、測試數),而且不在映像裡。
  這裡的文字會原封不動顯示給全公司看,寫法要像跟使用者說話。

🔴 **改版號常數(`app/__init__.py`,第八條4)時,同批在 `RELEASES` 最前面加一筆**
   —— `tests/test_whats_new.py::test_current_version_has_whats_new_entry` 會擋。
   這一版沒有使用者看得到的改變,也要加一筆 `notes=()`(明寫「沒有」,不是忘了寫)。

🔴 每一條標一個**能力**(`app.authz` 的 `CAP_*`):只列這個人有的能力的條目。
   顯示一個他用不到的功能比不顯示更糟(T09b 的原則;`nav_context` 同一條)。

⚠ 「看過哪一版」記在瀏覽器 cookie `inbox_seen_version`,**不進資料庫**:
   加欄位要 migration、下一版就得做備份演練;換來的只是「換瀏覽器不再跳一次」。
   代價是換瀏覽器或清 cookie 會再看到一次最新版的說明 —— 無害。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.authz import (
    CAP_AUDIT_MESSAGES,
    CAP_MANAGE_ROLES,
    CAP_PUBLISH_ANNOUNCEMENT,
    CAP_READ_OWN,
    CAP_SEND_MESSAGE,
    capabilities_of,
)

# cookie 名稱。屬性(Path / HttpOnly / Secure / SameSite)一律沿用 session cookie 那一組
# (`SessionStore.cookie_kwargs`,契約 §4.10),不在這裡另訂一套。
# T59(Q-20261209-1827-1;Benny 2026-12-09「把這個功能停用 他會卡登入」):視窗**停用**。
# 🔴 只關顯示、不拆:說明資料、`releases_for`、「知道了」端點與 cookie 全部留著,要重開只改這一個常數。
#    重開之前先查清楚「卡登入」的根本原因(T59 dev-log 遺留)。
#    ⚠ 停用期間,A.3 ③「管理員可依程序查閱訊息」的告知只剩上線公告(憲法 v1.24)。
ENABLED = False

SEEN_COOKIE = "inbox_seen_version"
# 400 天:Chrome 對 cookie 期限的上限;再長也會被截到 400 天。
SEEN_COOKIE_MAX_AGE = 400 * 24 * 3600
# 一次最多列幾版:久沒來的人不該被一長串歷史淹沒。
MAX_RELEASES_SHOWN = 3
# `next` 的長度上限:角色後台的篩選查詢字串很短,超過這個長度的不是正常操作。
NEXT_MAX_LEN = 2048

_VERSION_RE = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})")


@dataclass(frozen=True)
class Note:
    """一條說明。capability:看得到這條的能力;text:顯示給使用者的純文字(模板會跳脫)。"""

    capability: str
    text: str


@dataclass(frozen=True)
class Release:
    """一版的說明。version:`X.Y.Z`;date:上線日 `YYYY-MM-DD`;notes:可以是空的。"""

    version: str
    date: str
    notes: tuple[Note, ...]


# 🔴 由新到舊。新的一版加在**最前面**。
RELEASES: tuple[Release, ...] = (
    Release(
        version="0.4.0",
        date="2026-12-09",
        notes=(
            # T52(Q-20261209-1624-1):只標自己送出的最後一則;依據是對方打開對話時寫的已讀時間。
            Note(CAP_SEND_MESSAGE, "對話裡,自己送出的最後一則被對方打開過後,下方會出現「已讀」。"),
            # T53(Q-20261209-1624-2):燈是「最近有動作」,不是「現在在線」—— 說明要照這個意思寫,免得被讀成在線燈。
            Note(CAP_READ_OWN, "名字旁的橘色小燈:表示對方 5 分鐘內用過站內信(不代表他現在正看著)。"),
            # T54(Q-20261209-1635-2)。
            Note(CAP_SEND_MESSAGE, "寫訊息時按 Enter 直接送出;要換行請按 Shift+Enter。"),
            # T55(Q-20261209-1636):只有管理員看得到;憲法 v1.22 A.3 ①。
            Note(CAP_AUDIT_MESSAGES, "「訊息查詢」不用再填事由:系統自動記下「日期時間 管理員 帳號 查閱」,"
                                     "每一步照舊留下稽核紀錄。"),
            # ⚠ T51(姓名在上、帳號在第二行)不另寫:只是排版,看得到就懂。
        ),
    ),
    Release(
        version="0.3.5",
        date="2026-12-09",
        notes=(
            # T50(Q-20261209-1514-2):寫信鈕不見了,要講清楚改從哪裡找人(0.3.4 那條還寫「按左欄的寫信」)。
            Note(CAP_SEND_MESSAGE, "「對話」頁不再有「寫信」鈕:在左上的搜尋框打帳號或姓名,"
                                   "結果下方的「其他人」點一下就能開始對話。"),
            # T48(Q-20261209-1458):只有管理員看得到角色後台。
            Note(CAP_MANAGE_ROLES, "角色後台可以搜尋:打帳號、姓名或 sub 的一部分,與篩選、部門、排序一起用。"),
            # ⚠ T49(拿掉寄信提示)與 T47(靜態檔 no-cache)不另寫:前者是少了一行字,後者使用者看不到。
            #    「管理員可依程序查閱訊息」的告知在 0.2.0 那一條,照留(憲法 v1.20 A.3 ③)。
        ),
    ),
    Release(
        # ⚠ 沒有 0.3.3 這一條:`v0.3.3`(D14)作廢、從未上線(D15,Q-20261209-1351)。
        #    從 0.3.2 直接換到 0.3.4,看到的就是下面三條。
        version="0.3.4",
        date="2026-12-09",
        notes=(
            # T41(Q-20261209-1151):沒有字的圖示要講清楚在哪、紅點是什麼 —— 原本是寫著「訊息」的按鈕。
            Note(CAP_READ_OWN, "右下角的站內信按鈕換成圓形的對話圖示:有未讀時變成紫色、右上角出現紅點。"
                               "點一下照樣打開站內信。"),
            # T40(Q-20261209-1139):導覽列少了一個入口,要告訴人寫信改從哪裡進。
            Note(CAP_SEND_MESSAGE, "導覽列的「寫信」併進「對話」:要寫信,打開「對話」頁按左欄的「寫信」。"),
            # T39(Q-20261209-1051):只有管理員看得到(能力 audit_messages);事由照舊必填、每一步都留稽核。
            Note(CAP_AUDIT_MESSAGES, "「訊息查詢」改成三步:先選人 → 看他跟誰往來 → 打開那段對話。"
                                     "事由在第一頁填一次,每一步都會留下稽核紀錄;原本的條件查詢移到「進階查詢」。"),
        ),
    ),
    Release(
        version="0.3.2",
        date="2026-12-07",
        notes=(
            # T38(Q-20261207-1453):只改間隔。寫明「原本 20 秒」:0.3.1 那一條還寫著 20 秒,
            #      從 0.3.0 直接跳上來的人兩條會一起看到,不寫的話看起來像互相矛盾。
            Note(CAP_READ_OWN, "「對話」頁的對話內容改成每 5 秒自動更新(原本 20 秒)。"
                               "要複製訊息文字時,先按「暫停自動更新」,免得選取被重新載入打斷。"),
        ),
    ),
    Release(
        version="0.3.1",
        date="2026-12-06",
        notes=(
            # T36:兩欄版面。搜尋只比對對方帳號 / 姓名(憲法 A.1 不做全文檢索)—— 文字照實寫「不搜內容」,
            #      免得使用者以為找不到某句話是壞掉。
            Note(CAP_READ_OWN, "「對話」頁改成兩欄:左邊是對話列表和搜尋(找對方的帳號或姓名,不搜訊息內容),"
                               "右邊是正在看的對話。"),
            # T37:只有完整對話頁的對話區會自動更新;浮動訊息窗、收件匣、對話列表照舊(憲法 A.1 v1.16)。
            #      寫明「15 分鐘沒有操作就停」與「可以暫停」,使用者才不會以為它壞了或停不下來。
            Note(CAP_READ_OWN, "在「對話」頁打開一段對話時,對話內容每 20 秒自動更新;"
                               "15 分鐘沒有操作就停止,也可以按「暫停自動更新」。浮動訊息窗照舊,按「檢查新訊息」才會更新。"),
        ),
    ),
    Release(
        version="0.3.0",
        date="2026-12-04",
        notes=(
            Note(CAP_READ_OWN, "公告可能同時寄到你的公司信箱(只限 CB、HY 營運處)。"
                               "不想收 Email,到「設定」關閉;站內公告照常看得到。"),
            Note(CAP_PUBLISH_ANNOUNCEMENT, "發布公告時可以勾「同時寄 Email」:只寄 CB、HY 營運處有已驗證信箱、"
                                           "沒有退訂的人;寄出後會帶你到寄送狀態頁。每人每 24 小時最多 3 則。"),
        ),
    ),
    Release(
        version="0.2.0",
        date="2026-12-03",
        notes=(
            Note(CAP_SEND_MESSAGE, "可以寫信給同事了:按導覽列的「寫信」,輸入帳號或姓名找人。"
                                   "對方的回覆會出現在「對話」,同一個人的往來排成一串。"),
            Note(CAP_READ_OWN, "新增「對話」頁:同事寫給你的信都在這裡;收件匣裡的私訊可以按「開啟對話」。"),
            Note(CAP_READ_OWN, "管理員可依程序查閱訊息:每次查閱都必須填寫事由,並留下無法修改的紀錄。"),
            Note(CAP_AUDIT_MESSAGES, "角色後台右上新增「訊息查詢」:每次必填事由,每小時最多 30 次;"
                                     "所有管理員都看得到彼此的查詢紀錄。"),
        ),
    ),
    Release(
        version="0.1.8",
        date="2026-12-03",
        notes=(
            Note(CAP_READ_OWN, "每一頁最下方會顯示站內信目前的版本。"),
            Note(CAP_MANAGE_ROLES, "角色後台預設不列出已停用的人;要找他們請選「已停用」。"),
            Note(CAP_MANAGE_ROLES, "角色後台可以勾選多人,一次啟用或停用 reader、sender。"),
            Note(CAP_MANAGE_ROLES, "角色後台可以依部門篩選,點表頭可以依帳號、姓名、部門、最後登入排序。"),
        ),
    ),
)


def parse_version(value: str | None) -> tuple[int, int, int] | None:
    """`X.Y.Z` → (X, Y, Z);格式不對回 None。

    🔴 cookie 是使用者可以改的值:看不懂一律當作沒有,不丟例外 ——
       這是顯示用的提示,不該讓整頁 500。
    """
    if not value:
        return None
    m = _VERSION_RE.fullmatch(value)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def releases_for(seen: str | None, current: str, capabilities: frozenset[str],
                 releases: tuple[Release, ...] | None = None) -> list[dict]:
    """算出這個人這一次要看的說明。

    參數: seen — cookie 裡的版號(可為 None 或亂碼);current — 執行中的版號;
          capabilities — 這個人的能力集合;releases — 測試注入用,預設 `RELEASES`
    回傳: [{"version", "date", "notes": [str, ...]}, ...],新的在上;不該跳時回 []
    副作用: 無

    規則:
      - 沒有 cookie / 看不懂 → 只看**當前版**(新使用者不必讀歷史;本功能第一次上線也是這條);
      - cookie 是舊版 → 看 舊版 < v ≤ 當前版 的各版;
      - cookie ≥ 當前版(含退版之後)→ 不跳。
    🔴 **先依能力過濾,再取前 `MAX_RELEASES_SHOWN` 版**:反過來的話,
       前幾版全是管理員條目時,讀者會連更早那一版他用得到的條目都看不到。
    """
    cur = parse_version(current)
    if cur is None:
        return []
    data = RELEASES if releases is None else releases
    seen_v = parse_version(seen)

    def wanted(v: tuple[int, int, int]) -> bool:
        if seen_v is None:
            return v == cur
        return seen_v < v <= cur

    picked = []
    for rel in sorted(data, key=lambda r: parse_version(r.version) or (0, 0, 0), reverse=True):
        v = parse_version(rel.version)
        if v is None or not wanted(v):
            continue
        notes = [n.text for n in rel.notes if n.capability in capabilities]
        if notes:
            picked.append({"version": rel.version, "date": rel.date, "notes": notes})
    return picked[:MAX_RELEASES_SHOWN]


def safe_next(value: str | None, base_path: str) -> str:
    """「知道了」之後要回去的路徑;不合格一律回本服務首頁。

    參數: value — 表單送來的 `next`;base_path — 本服務子路徑(`/inbox`)
    回傳: 合格的 `value`,或 `<base_path>/`
    副作用: 無

    🔴 只放行**以 `<base_path>/` 開頭**的路徑 —— 那一定是同站、本服務底下的路徑,
       不會是 open redirect(`https://外站`、`//外站` 都不以 `/inbox/` 開頭)。
    🔴 擋控制字元(CR/LF 會變成標頭注入)與反斜線(有的瀏覽器把 `\\` 當 `/`)。
    """
    home = base_path.rstrip("/") + "/"
    if not value or len(value) > NEXT_MAX_LEN:
        return home
    if "\\" in value or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return home
    if not value.startswith(home):
        return home
    return value


def for_request(request) -> dict | None:
    """共用版面的 context processor 用:這一頁要不要跳更新說明、跳什麼。

    參數: request — Starlette Request
    回傳: None(不跳),或 {"releases", "csrf_token", "next", "action"}
    副作用: 無(只讀 cookie 與 `request.state`)

    ⚠ 只在 `app/deps.py::current_identity` 跑過的請求上才有 `request.state.roles`
      —— 未登入的頁(已登出、錯誤頁)拿不到,自然不跳。
    ⚠ 不是 GET 的請求(表單送出後直接算繪的頁)`next` 一律回首頁:
      回到一個只收 POST 的路徑會得到 405。
    """
    if not ENABLED:          # T59:停用中 → 每一頁都不跳
        return None
    roles = getattr(request.state, "roles", None)
    if roles is None:
        return None
    import app as _app  # 執行期讀常數:與 `/health`、頁尾同一個來源

    releases = releases_for(request.cookies.get(SEEN_COOKIE), _app.__version__,
                            capabilities_of(roles))
    if not releases:
        return None

    from app.csrf import csrf_token_for

    base = getattr(request.app.state, "base_path", "/inbox")
    here = request.url.path
    if request.url.query:
        here += "?" + request.url.query
    if request.method != "GET":
        here = ""
    return {
        "releases": releases,
        "csrf_token": csrf_token_for(request),
        "next": safe_next(here, base),
        "action": base.rstrip("/") + "/whats-new/seen",
    }
