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
