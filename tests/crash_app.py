# -*- coding: utf-8 -*-
"""T27 測試用的最小 ASGI app:一個路由故意拋出帶哨兵字串的例外。

用途: `tests/test_log_redline.py::test_real_uvicorn_writes_only_json_lines` 以子行程跑真的 uvicorn
      (`--log-config app/log_config.json`),看啟動、未處理例外、關閉三種 log 的**實際**形狀。
為什麼不用正式 app: 正式 app 啟動要資料庫與 OIDC 設定;這裡只驗 log 設定本身,越少依賴越不會誤判。
⚠ 檔名不以 `test_` 開頭:它不是測試,pytest 不該收集它。
"""
from starlette.applications import Starlette
from starlette.routing import Route

# 與測試檔同一個哨兵:模擬「例外訊息裡帶了公告原文」
SENTINEL = "哨兵-例外原文-不應進-log-5c1e"


async def boom(request):
    # 🔴 例外訊息帶哨兵 —— 正是 log 不得印出 `str(exc)` 的理由
    raise RuntimeError(SENTINEL)


app = Starlette(routes=[Route("/boom", boom)])
