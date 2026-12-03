# -*- coding: utf-8 -*-
"""uvicorn 自身 log 的單行 JSON formatter(T27)。

用途: `app/log_config.json` 以 dictConfig 掛上;映像的 CMD 以 `--log-config app/log_config.json` 啟用。
      讓 `docker logs` 的**每一行**都是 JSON(共通紅線「log 走 stdout、單行 JSON」)——
      T21 接管了 access log 與 `log_event`,但 uvicorn 自己的 logger(啟動 / 關閉、未處理例外)
      在 D09 的 VM 上仍是 `INFO:     Uvicorn running on …` 與多行 traceback。

輸出欄位(`ts` 與 `app.oidc.log_event` 同形狀:UTC、ISO 8601、毫秒):
    一般訊息  → {"ts", "level", "event": "server", "logger", "msg"}
    帶例外的  → {"ts", "level", "event": "unhandled_exception", "logger", "exc_type", "where"[, "msg"]}

🔴 本檔的三條紅線(違反任何一條,原文就會進容器 log):
   ① **不記例外訊息、不記 traceback 文字**。`str(exc)` 不受本專案控制 —— `KeyError('原文')`、
      驗證錯誤、第三方套件的錯誤訊息都可能帶公告或訊息內容(本專案紅線:主旨與內容不進 log)。
      只記例外**型別**與**發生位置**(檔案:行號),除錯夠用:位置指到哪一行,型別說是哪一種錯。
   ② **`msg` 只對白名單 logger 輸出**(`uvicorn`、`uvicorn.error`):它們的訊息是 uvicorn 原始碼裡的
      固定字串(主機、埠、pid)。🔴 `uvicorn.access` 的訊息帶**完整 URL**(callback 的 `code` / `state`、
      front-channel 的 `sid`);`uvicorn.asgi` 在 TRACE 層級會印 ASGI 訊息本體;第三方套件
      (`httpx` 的 INFO 是整條 URL)的內容更不受控制 —— 這些一律只記 `logger` 與 `level`。
   ③ 輸出永遠是**一行**:`json.dumps` 會把訊息裡的換行轉成 `\\n`;formatter 本身不得拋例外
      (拋了的話 logging 會把錯誤印成多行 traceback 到 stderr —— 正是本檔要消滅的東西)。
"""

from __future__ import annotations

import json
import logging
import traceback
from datetime import datetime, timezone
from pathlib import Path

# 專案根目錄(容器內是 /srv/app)與 app/ 目錄:`where` 以專案相對路徑顯示,
# 並優先指到 app/ 裡的那一格 —— 那才是本專案能改的地方。
_APP_DIR = Path(__file__).resolve().parent
_ROOT = _APP_DIR.parent

# 🔴 只有這兩個 logger 的訊息會被輸出(見模組 docstring ②)。新增前先確認它的訊息不會帶請求內容。
_MSG_LOGGERS = frozenset({"uvicorn", "uvicorn.error"})


def _type_name(exc: BaseException) -> str:
    """例外型別的名稱:內建型別只寫類別名(`KeyError`),其餘帶模組(`sqlalchemy.exc.IntegrityError`)。"""
    cls = type(exc)
    if cls.__module__ == "builtins":
        return cls.__qualname__
    return f"{cls.__module__}.{cls.__qualname__}"


def _show_path(filename: str) -> str:
    """把框架的檔名縮成人看得懂、又不洩漏主機路徑的形式。

    專案內 → 專案相對路徑(`app/repo.py`);第三方套件 → `site-packages` 之後那段
    (`sqlalchemy/engine/base.py`);其他 → 只留檔名。
    """
    path = Path(filename)
    try:
        return path.resolve().relative_to(_ROOT).as_posix()
    except (ValueError, OSError):
        pass
    parts = path.parts
    if "site-packages" in parts:
        return "/".join(parts[parts.index("site-packages") + 1:])
    return path.name


def _where(exc: BaseException) -> str | None:
    """例外的發生位置 `檔案:行號`:**最內層落在 app/ 的那一格**;app/ 完全沒出現就取最內層。

    為什麼不直接取最內層:例外多半從第三方套件深處拋出(SQLAlchemy、httpx),
    最內層指到套件原始碼對修 bug 幫助不大;呼叫它的那一行 app/ 程式碼才是要看的地方。
    ⚠ 不輸出那一行的原始碼文字(`FrameSummary.line`)—— 只要檔名與行號。
    """
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return None
    chosen = frames[-1]
    for frame in reversed(frames):
        try:
            Path(frame.filename).resolve().relative_to(_APP_DIR)
        except (ValueError, OSError):
            continue
        chosen = frame
        break
    return f"{_show_path(chosen.filename)}:{chosen.lineno}"


def _unwrap(exc: BaseException) -> BaseException:
    """只有一個成員的 ExceptionGroup(anyio / Starlette 的 TaskGroup 會這樣包)→ 取出裡面那一個。

    多個成員的照舊記 ExceptionGroup —— 硬挑一個會誤導。
    """
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


class JsonFormatter(logging.Formatter):
    """把一筆 LogRecord 轉成一行 JSON(欄位與紅線見模組 docstring)。"""

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003(覆寫 logging 的介面)
        out: dict = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "event": "server",
            "logger": record.name,
        }
        if record.name in _MSG_LOGGERS:
            try:
                # uvicorn 的「Exception in ASGI application\n」尾端帶換行,去掉
                out["msg"] = record.getMessage().strip()
            except Exception:  # 參數與格式字串對不上 —— 不讓 formatter 自己拋例外(紅線 ③)
                out["msg"] = "(訊息格式錯誤)"
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None:
            exc = _unwrap(exc)
            out["event"] = "unhandled_exception"
            out["exc_type"] = _type_name(exc)
            try:
                out["where"] = _where(exc)
            except Exception:  # 取位置失敗也不能讓整行 log 消失(紅線 ③)
                out["where"] = None
        return json.dumps(out, ensure_ascii=False)
