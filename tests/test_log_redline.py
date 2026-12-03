# -*- coding: utf-8 -*-
"""T21:log 紅線 —— 原文不進 log、授權碼不進 access log、log 一律單行 JSON。

緣由(稽核 SAZ-02、SDP-01、SDP-02、SDP-03、SAZ-06、SIS-08):
  ① DB 例外的訊息預設附 `[parameters: (...)]`,Starlette 回 500 之後會重新拋出讓伺服器記錄
     —— 公告與訊息的原文就進了容器 log(違反憲法 A.3「主旨與內容不進 log」);
  ② 一個 NUL 字元就能在 PostgreSQL 上觸發 ①;
  ③ uvicorn 內建 access log 非 JSON,且記下 callback 的 code/state 與 front-channel 的 sid。
"""
from __future__ import annotations

import json
import re

import pytest

from tests.conftest import ROOT, _login

SELF_SUB = "11111111-2222-3333-4444-555555555555"
SENTINEL = "哨兵-不應出現在-log-7f3a"


# ═══════════════════════════════════════════════════════════════════
# 1. 輸入:NUL 與控制字元
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("bad", ["a\x00b", "bell\x07", "esc\x1b[31m", "del\x7f"])
def test_require_text_rejects_control_characters(bad):
    """NUL 與其他 C0 控制字元 → 400(在 PostgreSQL 上 NUL 會讓 INSERT 拋例外,進而帶出原文)。"""
    from app.validation import BadRequest, require_text

    with pytest.raises(BadRequest) as exc:
        require_text(bad, field="body", max_length=100)
    assert exc.value.code == "invalid_characters", exc.value.code


def test_require_text_keeps_newlines_and_tabs():
    """反向:多行內文的換行與 tab 是正常輸入,不得被誤殺。"""
    from app.validation import require_text

    assert require_text("第一行\n第二行\r\n\t縮排", field="body", max_length=100) == "第一行\n第二行\r\n\t縮排"


# ═══════════════════════════════════════════════════════════════════
# 2. DB 例外的訊息不得帶參數值
# ═══════════════════════════════════════════════════════════════════
def test_db_error_message_hides_parameters(db_session):
    """`init_engine` 預設 `hide_parameters=True`:例外訊息不含任何寫入的值。

    測法:同一個主鍵寫兩次(IntegrityError),第二筆的顯示名稱放哨兵;
    斷言例外的字串表示**不含**哨兵 —— 那正是 traceback 裡會印出來的東西。
    """
    from sqlalchemy.exc import IntegrityError

    from app.models import AppUser

    db_session.add(AppUser(sub=SELF_SUB, display_name="第一筆"))
    db_session.commit()
    db_session.add(AppUser(sub=SELF_SUB, display_name=SENTINEL))
    with pytest.raises(IntegrityError) as exc:
        db_session.commit()
    db_session.rollback()
    assert SENTINEL not in str(exc.value), "🔴 DB 例外的訊息帶出了寫入的值(會進容器 log)"


# ═══════════════════════════════════════════════════════════════════
# 3. 存取紀錄:單行 JSON、不含查詢字串
# ═══════════════════════════════════════════════════════════════════
def _events(out: str) -> list[dict]:
    rows = []
    for ln in out.splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            rows.append(json.loads(ln))
    return rows


def test_access_log_is_json_without_query_string(app_client, capsys):
    """每個請求一行 JSON(`http_request`),記路徑、狀態碼、耗時 —— **不記查詢字串**。

    🔴 callback 的 `code`、`state` 與 front-channel 的 `sid` 都在查詢字串裡。
    """
    http, transport = app_client
    _login(http, transport)
    capsys.readouterr()
    http.get(f"/inbox/?code={SENTINEL}&state=s")
    out = capsys.readouterr().out
    assert SENTINEL not in out, "🔴 查詢字串進了 log"
    reqs = [e for e in _events(out) if e.get("event") == "http_request"]
    assert reqs, f"沒有 http_request 事件;stdout:{out[:300]!r}"
    e = reqs[-1]
    assert e["path"] == "/inbox/" and e["method"] == "GET" and e["status"] == 200, e
    assert isinstance(e.get("ms"), (int, float)), e


def test_health_checks_are_not_access_logged(app_client, capsys):
    """Docker 健康檢查每 30 秒打一次 `/inbox/health`:2xx 不記,否則一天 2,880 行雜訊蓋掉真正的事件。"""
    http, _ = app_client
    capsys.readouterr()
    assert http.get("/inbox/health").status_code == 200
    reqs = [e for e in _events(capsys.readouterr().out) if e.get("event") == "http_request"]
    assert not reqs, reqs


def test_log_event_lines_carry_a_utc_timestamp(capsys):
    """每一行事件都帶 `ts`(UTC、ISO 8601)—— 不依賴 Docker 幫忙加時間。"""
    from app.oidc import log_event

    log_event("probe", sub=SELF_SUB)
    e = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00", e.get("ts", "")), e


# ═══════════════════════════════════════════════════════════════════
# 4. 映像的啟動參數
# ═══════════════════════════════════════════════════════════════════
def test_dockerfile_disables_uvicorn_access_log_and_sets_trusted_proxies():
    """uvicorn 內建 access log 關掉(非 JSON、記完整 URL);信任 Docker 網段的 X-Forwarded-Proto。

    ⚠ 不信任的話,尾斜線轉址(`/inbox` → `/inbox/`)會發出 `http://`(SAZ-06)。
    """
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    cmd = next(ln for ln in text.splitlines() if ln.startswith("CMD"))
    assert "--no-access-log" in cmd, cmd
    assert re.search(r"^ENV FORWARDED_ALLOW_IPS=\S+", text, re.M), "缺 ENV FORWARDED_ALLOW_IPS"


# ═══════════════════════════════════════════════════════════════════
# 5. T27:uvicorn 自己的 log(啟動 / 關閉 / 未處理例外)也是單行 JSON
# ═══════════════════════════════════════════════════════════════════
# 緣由:D09 在 VM 上看到 `INFO:     Uvicorn running on http://0.0.0.0:8080` —— T21 只接管了 access log
#       與 `log_event`,`uvicorn.error` 仍是純文字,未處理例外則是多行 traceback(含例外訊息)。
def _record(name, level, msg, args=None, exc_info=None):
    import logging

    return logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)


def _formatted(record) -> dict:
    from app.logjson import JsonFormatter

    line = JsonFormatter().format(record)
    assert "\n" not in line, line
    return json.loads(line)


def test_json_formatter_server_message_has_ts_level_event():
    """uvicorn 的一般訊息:`ts`(與 `log_event` 同形狀)、`level`、`event=server`、`msg`。"""
    import logging

    e = _formatted(_record("uvicorn.error", logging.INFO, "Uvicorn running on %s://%s:%d",
                           ("http", "0.0.0.0", 8080)))
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00", e.get("ts", "")), e
    assert e["level"] == "info" and e["event"] == "server", e
    assert e["msg"] == "Uvicorn running on http://0.0.0.0:8080", e


def test_json_formatter_exception_keeps_type_and_place_not_message():
    """未處理例外:只記 `exc_type` 與 `where`(最內層落在 `app/` 的那一格),🔴 不記例外訊息與 traceback 文字。"""
    import logging
    import sys

    from app.directory import org_label_for

    class Boom(dict):
        def __contains__(self, key):  # 例外從這裡拋出,但最內層的 app/ 框架是 org_label_for
            raise RuntimeError(SENTINEL)

    try:
        org_label_for(["/org/x"], Boom())
    except RuntimeError:
        exc_info = sys.exc_info()
    e = _formatted(_record("uvicorn.error", logging.ERROR, "Exception in ASGI application\n",
                           exc_info=exc_info))
    assert e["event"] == "unhandled_exception" and e["level"] == "error", e
    assert e["exc_type"] == "RuntimeError", e
    assert re.fullmatch(r"app/directory\.py:\d+", e.get("where", "")), e
    assert SENTINEL not in json.dumps(e, ensure_ascii=False), e
    assert "Traceback" not in json.dumps(e), e


def test_json_formatter_unwraps_single_exception_group():
    """anyio / Starlette 可能把例外包成只有一個成員的 ExceptionGroup:記裡面那一個的型別,一樣不記訊息。"""
    import logging

    try:
        raise ExceptionGroup("wrapped", [KeyError(SENTINEL)])
    except ExceptionGroup as exc:
        group = exc
    e = _formatted(_record("uvicorn.error", logging.ERROR, "Exception in ASGI application\n",
                           exc_info=(type(group), group, group.__traceback__)))
    assert e["exc_type"] == "KeyError", e
    assert SENTINEL not in json.dumps(e, ensure_ascii=False), e


def test_json_formatter_never_prints_access_or_third_party_messages():
    """🔴 `uvicorn.access` 的訊息帶完整 URL(callback 的 code / state);第三方套件的訊息不受本專案控制 —— 都不記 msg。"""
    import logging

    access = _formatted(_record("uvicorn.access", logging.INFO, '%s - "%s %s HTTP/%s" %d',
                                ("10.0.0.9:5555", "GET", f"/inbox/oidc/callback?code={SENTINEL}", "1.1", 200)))
    third = _formatted(_record("httpx", logging.WARNING, "HTTP Request: %s", (f"https://idp/?q={SENTINEL}",)))
    for e in (access, third):
        text = json.dumps(e, ensure_ascii=False)
        assert SENTINEL not in text and "10.0.0.9" not in text, e
        assert "msg" not in e, e
    assert third["logger"] == "httpx" and third["level"] == "warning", third


def test_log_config_routes_to_stdout_and_silences_access_log():
    """設定檔:寫 stdout(uvicorn 預設 stderr)、`uvicorn.access` 不掛 handler 也不往上傳、root 只收 WARNING 以上。"""
    import importlib

    cfg = json.loads((ROOT / "app" / "log_config.json").read_text(encoding="utf-8"))
    factory = next(iter(cfg["formatters"].values()))["()"]
    module, _, attr = factory.rpartition(".")
    assert getattr(importlib.import_module(module), attr), factory
    assert all(h.get("stream") == "ext://sys.stdout" for h in cfg["handlers"].values()), cfg["handlers"]
    access = cfg["loggers"]["uvicorn.access"]
    assert access.get("handlers") == [] and access.get("propagate") is False, access
    assert cfg["root"]["level"] == "WARNING", cfg["root"]
    # 預設 True 會把設定當下已存在的 logger(如 asyncio)整個靜音 —— 它們的錯誤就看不到了
    assert cfg.get("disable_existing_loggers") is False, cfg.get("disable_existing_loggers")


def test_dockerfile_uses_json_log_config():
    """映像的 CMD 帶 `--log-config`,指向存在的設定檔;`--no-access-log` 仍保留。"""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    cmd = json.loads(next(ln for ln in text.splitlines() if ln.startswith("CMD"))[len("CMD"):].strip())
    assert "--log-config" in cmd, cmd
    path = cmd[cmd.index("--log-config") + 1]
    assert (ROOT / path).is_file(), path
    assert "--no-access-log" in cmd, cmd


def test_real_uvicorn_writes_only_json_lines():
    """端對端:真的起 uvicorn(帶本專案的 log 設定)→ 打一次會拋例外的路由 → 關閉。

    🔴 stdout 與 stderr 的**每一行**都必須是 JSON;例外訊息裡的哨兵不得出現在任何一行。
    ⚠ 用 `tests/crash_app.py`(不連資料庫)—— 這裡驗的是 log 設定,不是正式 app。
    """
    import os
    import signal
    import socket
    import subprocess
    import sys
    import time

    import httpx

    from tests.crash_app import SENTINEL as CRASH_SENTINEL

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "tests.crash_app:app", "--host", "127.0.0.1",
         "--port", str(port), "--no-access-log", "--log-config", "app/log_config.json"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/boom", timeout=2)
                break
            except httpx.TransportError:
                assert proc.poll() is None, proc.communicate()
                assert time.monotonic() < deadline, "uvicorn 15 秒內沒有起來"
                time.sleep(0.2)
        assert r.status_code == 500, r.status_code
    finally:
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=15)

    lines = [ln for ln in (out + err).splitlines() if ln.strip()]
    for ln in lines:
        e = json.loads(ln)  # 不是 JSON 就在這裡炸,訊息就是那一行
        assert {"ts", "level", "event"} <= e.keys(), ln
    assert CRASH_SENTINEL not in out + err, "🔴 例外訊息進了 log"
    events = [json.loads(ln) for ln in lines]
    msgs = [e.get("msg", "") for e in events if e["event"] == "server"]
    assert any("Application startup complete" in m for m in msgs), msgs
    assert any("Finished server process" in m for m in msgs), msgs
    crash = [e for e in events if e["event"] == "unhandled_exception"]
    assert len(crash) == 1 and crash[0]["exc_type"] == "RuntimeError", crash
    assert re.fullmatch(r"tests/crash_app\.py:\d+", crash[0]["where"]), crash
    assert not err.strip(), f"log 應全部寫 stdout,stderr 卻有:{err!r}"
