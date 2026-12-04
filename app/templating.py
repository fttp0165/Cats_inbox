# -*- coding: utf-8 -*-
"""模板共用層(T08c):同一個 Jinja 環境、`taipei` 過濾器、導覽列的能力旗標。

為什麼要有這個模組:
  四個 router 原本各自 `Jinja2Templates(directory=…)` 一次 —— 四個環境、四份設定。
  要加一個過濾器就得改四處,漏一處的症狀是**那一頁 500**(未知過濾器),其他頁正常。
  現在只有一個入口 `make_templates()`,過濾器與設定只登記一次。

🔴 `taipei` 只管**畫面**。JSON API 仍走 `app/validation.py::iso_utc`(帶 `+00:00` 的 ISO 8601):
   輸入側拒收不帶時區的值,輸出側就不能吐不帶時區的值 —— 那是 API 的契約。
   畫面給人看,人在台北;API 給程式看,程式要時區。兩者分開,誰都不遷就誰。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app import __version__

from app.authz import (
    CAP_AUDIT_MESSAGES,
    CAP_MANAGE_ROLES,
    CAP_MANAGE_SOURCES,
    CAP_PUBLISH_ANNOUNCEMENT,
    CAP_READ_OWN,
    CAP_SEND_MESSAGE,
    has_capability,
)

# 🔴 固定 +08:00,不用 zoneinfo("Asia/Taipei"):
#    ① 台灣自 1979 年起沒有日光節約時間,固定位移與 tz 資料庫結果相同;
#    ② 執行期映像是 `python:3.13-slim`,系統 tzdata 不保證存在 —— 缺的話 zoneinfo 會丟
#       ZoneInfoNotFoundError,而症狀是**整個收件匣 500**,只為了顯示一個時間。
TAIPEI = timezone(timedelta(hours=8), name="Asia/Taipei")


def taipei(value: datetime | str | None) -> str:
    """把 UTC 時間轉成台北時間 `YYYY-MM-DD HH:MM`(Jinja 過濾器)。

    參數: value — aware/naive datetime、`iso_utc` 吐出的 ISO 字串、或 None/空字串
    回傳: 例 `2026-10-08 17:08`;None 或空字串回 `—`;看不懂的字串**原樣回傳**
    副作用: 無

    ⚠ naive 一律視為 UTC —— 與 `iso_utc` 同一個慣例(寫入端一律 UTC,naive 只在 SQLite 上出現)。
    ⚠ 看不懂的字串不丟例外:顯示用的過濾器丟 500 會把整頁炸掉,
      而原樣印出來至少讓人看得到那個值是什麼。
    """
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return value
    elif isinstance(value, datetime):
        dt = value
    else:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")


def chat_time(value: datetime | str | None, *, now: datetime | None = None) -> str:
    """對話列表用的短時間(T36):今天 `HH:MM`、今年 `MM-DD`、更早 `YYYY-MM-DD`(台北時間)。

    參數: value — 同 `taipei`;now — 「現在」(測試注入;預設取系統時間,UTC)
    回傳: str;None 或空字串回 `—`;看不懂的字串原樣回傳(同 `taipei` 的理由)
    副作用: 無
    ⚠ 「今天」以**台北的日期**判斷,不是 UTC:UTC 16:00 以後在台北已是隔天,
      用 UTC 判會讓午夜到早上八點的訊息顯示成「昨天」的日期。
    ⚠ 24 小時制,與全站一致(不做 LINE 的「下午 1:55」)。
    """
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return value
    elif isinstance(value, datetime):
        dt = value
    else:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(TAIPEI)
    today = (now or datetime.now(timezone.utc)).astimezone(TAIPEI).date()
    if local.date() == today:
        return local.strftime("%H:%M")
    if local.year == today.year:
        return local.strftime("%m-%d")
    return local.strftime("%Y-%m-%d")


def identity_label(session) -> dict | None:
    """把 session 轉成頁尾「登入身分」要顯示的東西(T08e)。

    參數: session — `SessionData`,或 None(未登入的頁)
    回傳: dict(`text` 顯示字串、`sub` 完整 sub),或 None
    副作用: 無

    格式 `帳號 · 中文名 English name`,缺的部分略過:
      三者都有 → `tlin · 林某某 Test Lin`;沒有中文名 → `tlin · Test Lin`;
      只有帳號 → `tlin`;帳號與姓名都沒有 → 退回 `sub`。
    🔴 依據是契約 v4.0 §4.2(人員資料在平台內可以顯示)。完整 `sub` 一律跟著回傳,
       模板放在 `title` —— §4.2.2 第 2 條「身分只認 `sub`」:回報問題、請管理員開通
       時要給的是它,不是名字(同名同姓;共用帳號一個 `sub` 背後不只一個人)。
    ⚠ 中文名與英文名相同時只印一次(有的帳號 firstName/lastName 就填中文)。
    """
    if session is None:
        return None
    text = account_label(session.username, session.name_zh, session.name, session.sub)
    return {"text": text, "sub": session.sub}


def account_label(username: str | None, name_zh: str | None, name: str | None, sub: str) -> str:
    """一個人的顯示字串 `帳號 · 中文名 English name`(頁尾的登入身分與收件匣的寄件人共用)。

    參數: username / name_zh / name — 可為空;sub — 一律有
    回傳: str;缺的部分略過,帳號與姓名都沒有 → 退回 `sub`
    副作用: 無

    T28 起抽成純函式:頁尾(T08e)與收件匣的私訊寄件人用**同一個格式**,不各寫一套。
    ⚠ 中文名與英文名相同時只印一次(有的帳號 firstName/lastName 就填中文)。
    🔴 呼叫方傳進來的姓名必須來自可信來源(本人登入 token 或平台名冊);
       本函式不判斷可信度,只排版。
    """
    names = [n for n in (name_zh, name) if n]
    if len(names) == 2 and names[0] == names[1]:
        names = names[:1]
    shown = " ".join(names)
    if username and shown:
        return f"{username} · {shown}"
    return username or shown or sub


def _identity_context(request) -> dict:
    """Jinja context processor:每一頁都拿得到 `identity`(T08e)。

    🔴 為什麼用 context processor,不讓每個 router 多傳一個參數:
       D07 整併時,另一條分支加的來源後台**逐頁清單的守門根本沒去看它**;
       「每個 router 都要記得傳」就是那個形狀。集中在這裡,新頁面自動拿到。
    ⚠ 值來自 `app/deps.py::resolve_session` 放在 `request.state.session` 的那一份 ——
      沒經過 session 解析的頁(登出完成頁、錯誤頁)拿到 None,頁尾退回各自傳入的 `sub`。
    """
    return {"identity": identity_label(getattr(request.state, "session", None))}


def _whats_new_context(request) -> dict:
    """Jinja context processor:這一頁要不要跳更新說明(T34)。

    回傳: {"whats_new": None 或 app/whats_new.py::for_request 的結果}
    副作用: 無
    🔴 與 `_identity_context` 同一個理由用 context processor:每一頁自動拿到,不靠 router 記得傳。
    """
    from app.whats_new import for_request

    return {"whats_new": for_request(request)}


def make_templates() -> Jinja2Templates:
    """建立**唯一一種**模板環境(目錄 `app/templates/`,登記 `taipei` 過濾器與全域 `app_version`)。

    回傳: Jinja2Templates
    副作用: 無
    ⚠ 四個 router 各呼叫一次拿到各自的實例沒關係 —— 重點是設定只寫在這裡一處。
    """
    templates = Jinja2Templates(
        directory=str(Path(__file__).parent / "templates"),
        context_processors=[_identity_context, _whats_new_context],
    )
    templates.env.filters["taipei"] = taipei
    templates.env.filters["chat_time"] = chat_time   # T36:對話列表的短時間
    # T29:頁尾標示版本。🔴 唯一來源是 `app.__version__`(第八條4 的常數,release-image 驗它 = tag = compose);
    #    模板寫死的話下一次換版頁面就會說謊而沒有測試會紅(`tests/test_ui_version.py` 第 3 支)。
    #    放 env.globals 而不是 context processor:它不隨請求變,且錯誤頁、已登出頁也拿得到。
    #    ⚠ 未登入的頁也會顯示 —— `/inbox/health` 本來就公開回傳 version,不是新的揭露。
    templates.env.globals["app_version"] = __version__
    return templates


def nav_context(roles, *, active: str) -> dict:
    """由這個人的角色算出共用導覽列要顯示哪些入口。

    參數: roles — 該人的啟用角色;active — 現在這一頁(`inbox` / `publish` / `admin` / `pending`)
    回傳: dict(`can_read` / `can_publish` / `can_admin` / `can_manage_sources` / `nav_active`),直接 `**` 進 context
    副作用: 無

    🔴 只在**真的有能力**時才顯示入口(T09b 的原則):顯示一個點下去會 403 的連結
       **比不顯示更糟** —— 它讓人以為自己做錯了什麼,而其實他從來沒有那個權限。
       守門:`tests/test_ui_design.py::test_nav_hides_admin_and_publish_from_reader`。
    """
    return {
        "can_read": has_capability(roles, CAP_READ_OWN),
        "can_publish": has_capability(roles, CAP_PUBLISH_ANNOUNCEMENT),
        # T16b:「寫信」入口(找人 → 寫第一則)。只有 `send_message` 才顯示 —— `reader` 點了會 403
        "can_send": has_capability(roles, CAP_SEND_MESSAGE),
        "can_admin": has_capability(roles, CAP_MANAGE_ROLES),
        # 🔴 D07(2026-11-27 整併):推送來源登記頁(T14a)的入口旗標。
        #    那一頁是另一條分支加的,當時還沒有這個函式 —— 整併後它的入口
        #    (角色後台右上角的按鈕)照同一個原則:**有能力才顯示**。
        #    ⚠ 目前 `admin` 同時具備 manage_roles 與 manage_sources,兩個旗標恆等;
        #      分開算是為了哪天兩個能力拆給不同角色時,入口不會跟錯旗標。
        "can_manage_sources": has_capability(roles, CAP_MANAGE_SOURCES),
        # T16f:「訊息查詢」入口(角色後台右上)。只有 `audit_messages`(= admin)才顯示
        "can_audit_messages": has_capability(roles, CAP_AUDIT_MESSAGES),
        "nav_active": active,
    }
