# T27 — uvicorn 自身 log 改單行 JSON

**建立日期:** 2026-12-03 12:26
**最後更新:** 2026-12-03 12:32
**版本:** v1.1
**對應任務:** **T27**(D09 遺留問題 1;任務表 O2;T26 計畫書 §5 第 11 項;與 T26 同版 `0.1.6` 發)

---

## 計畫(動工前寫,第二條2)

### 目標

`docker logs cats-inbox-api` 的**每一行**都是單行 JSON(共通紅線「log 走 stdout、單行 JSON」)。
D09 在 VM 上看到 `INFO:     Uvicorn running on http://0.0.0.0:8080 (Press CTRL+C to quit)` —— T21 接管了 access log 與 `log_event`,
沒有接管 uvicorn 自己的 logger(`uvicorn.error`:啟動 / 關閉訊息、**未處理例外的 traceback**)。

做法:uvicorn `--log-config app/log_config.json`(dictConfig)→ formatter `app.logjson.JsonFormatter`:

| 紀錄 | 輸出 |
|---|---|
| `uvicorn.error` 一般訊息 | `{"ts", "level", "event": "server", "logger", "msg"}` —— msg 是 uvicorn 的固定字串(含 host / port / pid),不含使用者資料 |
| 任何帶例外的紀錄 | `{"ts", "level", "event": "unhandled_exception", "logger", "exc_type", "where"}` —— 🔴 **不記例外訊息、不記 traceback 文字**:`str(exc)` 可能帶公告 / 訊息原文(`KeyError('原文')`、驗證錯誤等);`where` = 最內層落在 `app/` 的那一格 `app/x.py:行號`(沒有就取最內層、只留檔名) |
| `uvicorn.access` | 🔴 不記 msg(它帶完整 URL,含 callback 的 `code` / `state`、front-channel 的 `sid`);設定上也不掛 handler、不往上傳 —— 即使有人拿掉 `--no-access-log` 仍然靜音 |
| 其他 logger(第三方套件) | 只記 `logger` 與 `level`,不記 msg(內容不受本專案控制);root 設 `WARNING` —— `httpx` 的 INFO(整條 URL)不會出現 |

`ts` 與 `log_event` 同形狀(UTC、ISO 8601、毫秒);一律寫 **stdout**(uvicorn 預設寫 stderr)。

### 影響範圍

| 檔案 | 異動 |
|---|---|
| `app/logjson.py`(新) | `JsonFormatter` |
| `app/log_config.json`(新) | dictConfig:formatter、stdout handler、`uvicorn` / `uvicorn.error` INFO、`uvicorn.access` 靜音、root WARNING |
| `Dockerfile` | `CMD` 加 `--log-config app/log_config.json`(保留 `--no-access-log`) |
| `tests/test_log_redline.py` | 紅測試:formatter 單元 + **真的起一個 uvicorn 子行程**(壞掉的小 app),stdout / stderr 每一行都得是 JSON、哨兵字串不得出現 |

### 驗收標準

1. 真 uvicorn 子行程:啟動、一次未處理例外、關閉 —— stdout 與 stderr 的**每一行**都能 `json.loads`,含 `ts`、`level`、`event`。
2. 例外訊息裡的哨兵字串**不出現**在任何一行;`exc_type` 與 `where` 有值。
3. `uvicorn.access` 紀錄帶查詢字串哨兵 → 不出現;第三方 logger 的訊息哨兵 → 不出現。
4. `Dockerfile` 的 `CMD` 帶 `--log-config` 指向存在的檔案,且仍有 `--no-access-log`。
5. 既有測試全綠(文件層 + pytest)。

### 對現有資料的影響

🟢 不動資料。只改 log 形狀。

### 回滾方式

換回前一版映像;或在 compose 以 `command:` 覆寫成不帶 `--log-config` 的原指令(兩者都不涉資料)。

---

## 執行紀錄

### 做了什麼

| 檔案 | 異動 |
|---|---|
| `app/logjson.py`(新) | `JsonFormatter`:`ts`(UTC、毫秒,同 `log_event`)/ `level` / `event` / `logger`;`msg` 只給 `uvicorn`、`uvicorn.error`;帶例外者 `event=unhandled_exception` + `exc_type` + `where`;單成員 ExceptionGroup 拆開;formatter 本身不拋例外 |
| `app/log_config.json`(新) | dictConfig:一個 stdout handler;`uvicorn` INFO 不往上傳;`uvicorn.access` 無 handler、不往上傳;root WARNING;`disable_existing_loggers: false` |
| `Dockerfile` | `CMD` 加 `--log-config app/log_config.json`(`--no-access-log` 保留) |
| `tests/crash_app.py`(新) | 端對端測試用的最小 Starlette app(一個路由拋出帶哨兵的例外;不連資料庫) |
| `tests/test_log_redline.py` | §5 新增 7 支 |

### 為什麼這樣做

- **例外只記型別與位置,不記訊息**:`str(exc)` 不受本專案控制。實測對照(同一個壞掉的小 app,不帶 `--log-config`):
  uvicorn 預設輸出多行 traceback,**最後一行 `RuntimeError: 哨兵-…` 把例外訊息原文印出來了**(`grep -c 哨兵` = 1)。
  這正是 T21 的 `hide_parameters=True` 只擋得住 SQL 參數、擋不住其他例外的那個缺口。
- **`where` 取最內層落在 `app/` 的框架**:例外多半從 SQLAlchemy / httpx 深處拋出,指到套件原始碼對修 bug 沒有幫助;
  沒有 `app/` 框架時取最內層,第三方檔案只留 `site-packages` 之後那段(不洩漏主機路徑)。不輸出原始碼那一行的文字。
- **`msg` 用白名單而不是黑名單**:`uvicorn.access` 帶完整 URL、`uvicorn.asgi` 在 TRACE 會印 ASGI 訊息本體、`httpx` 的 INFO 是整條 URL ——
  新的 logger 出現時預設不印內容,錯的方向是「少一點資訊」而不是「多一份原文」。
- **`uvicorn.access` 在設定檔裡也靜音**:與 `--no-access-log` 重複,是刻意的 —— 兩者擋的是不同的人(拿掉旗標的人 / 換掉設定檔的人)。
- 捨棄:`python-json-logger` 套件(多一個依賴,且它預設把 `exc_info` 格式化成 traceback 文字 —— 正是要擋的東西);
  在 `app/main.py` 裡自己接 `uvicorn.error`(uvicorn 在 import app 之前就已設定 logging,啟動訊息會漏掉)。

### 測試結果(紅 → 綠)

- 紅:新增 7 支先跑 → **7 failed**(`app.logjson` 不存在、設定檔不存在、`CMD` 無 `--log-config`、子行程 exit 2)。
- 綠:`tests/test_log_redline.py` **17 passed**。
- 端對端實際輸出(`tests/crash_app.py`,啟動 → `/boom` 500 → SIGINT):stdout 9 行全是 JSON,**stderr 0 行**,哨兵 0 次。例外那一行:

  ```
  {"ts": "2026-12-03T04:28:24.412+00:00", "level": "error", "event": "unhandled_exception", "logger": "uvicorn.error", "msg": "Exception in ASGI application", "exc_type": "RuntimeError", "where": "tests/crash_app.py:18"}
  ```

- 反向注入(每一項都讓測試轉紅,還原後 17 passed):
  ① formatter 多記 `str(exc)` → 3 紅;② `msg` 白名單加 `uvicorn.access`、`httpx` → 1 紅;
  ③ `uvicorn.access` 掛 handler + 改寫 stderr → 2 紅;④ `CMD` 拿掉 `--log-config` → 1 紅;⑤ 不拆 ExceptionGroup → 1 紅。
- 全套(本機 PG 起著):文件層 **81 過 / 0 敗**、pytest **377 passed / 0 skipped**。

### 對現有資料的實際影響

🟢 無。只改 log 形狀;映像換版(`0.1.6`)後才在 VM 生效。

### 遺留問題與後續建議

1. ⚠ **VM 驗證點**(併入 `0.1.6` Release 的〈部署注意〉):`sudo docker logs cats-inbox-api --tail 20` 每一行都以 `{"ts":` 開頭,
   不再有 `INFO:     Uvicorn running on …`。這一次 Release 頁可以**照實**寫「`docker logs` 全部為單行 JSON」—— `0.1.5` 那句說得比實際寬(D09 遺留 1)。
2. `alembic` 指令(換版時手動跑)的輸出仍是 alembic 自己的純文字格式:它不是服務 log,是操作者在終端機上看的,本任務刻意不動。
3. `INBOX_LOG_LEVEL` 讀進了 `settings.log_level`,但**沒有任何程式用它**(T27 之前與之後都一樣);uvicorn 的層級寫死在 `app/log_config.json`(INFO)。
   要不要接上是另一件事,本任務不動 —— 接上的話 DEBUG 層級可能放出第三方套件的內容,要先過白名單那一關。

### 補充驗證:正式 app

以假設定(SQLite、假 OIDC issuer)在本機起 `app.main:app` + `--log-config`:`/inbox/health` 回 `0.1.5`、打一次 `/inbox/oidc/callback?code=SECRETCODE&state=x`(307)、SIGINT —— **9 行全是 JSON、非 JSON 0 行、`SECRETCODE` 0 次**;啟動 / 關閉 4+4 行是 `event=server`,請求那一行是既有的 `http_request`(只記路徑)。

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.1 | 2026-12-03 | Benny | 執行紀錄:7 支紅測試轉綠、反向注入 5 項、全套 81 + 377 / 0 skipped |
| v1.0 | 2026-12-03 | Benny | 計畫段(動工前) |
