# =============================================================================
# cats-inbox-api 映像(二段建置)
#
# 🔴 為什麼二段:平台紅線禁止 `build: .` 在正式機一邊運行一邊編譯。
#    第一段裝依賴(含編譯期工具),第二段只留執行期需要的東西——
#    正式環境跑的映像裡沒有編譯器,攻擊面小,體積也小。
# 🔴 base image 釘到 patch 版:FROM 用 latest 會讓「同一份 Dockerfile 重建
#    出不同的東西」,而這種差異查起來沒有任何線索。
# =============================================================================

FROM python:3.13.1-slim AS builder

WORKDIR /build
COPY requirements.txt .
# 先把依賴裝進獨立前綴,第二段整包複製,避免把 pip 快取與編譯工具帶進執行期映像
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


FROM python:3.13.1-slim

# 🔴 non-root:容器被打進來時的破壞半徑差在這幾行。UID 固定 1000,
#    與平台其他服務一致(volume 權限才不會因映像重建而漂移)。
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin appuser

COPY --from=builder /install /usr/local
WORKDIR /srv/app
COPY --chown=appuser:appuser app/ ./app/

# 🔴 **migration 腳本必須跟著映像走**(T10d)。
#    應用刻意**不做** `create_all()`(schema 的唯一權威是 `alembic/versions/`),
#    而平台紅線禁止在正式機 `git pull && build` —— VM 上只有 compose 與 `.env`。
#    少了這兩行,`docker exec cats-inbox-api alembic upgrade head` 會失敗在
#    「找不到 alembic.ini」,而 **v0.1.0 的 Release 頁正是這樣寫的部署步驟**。
#    ⚠ 症狀特別難查:健康檢查刻意不查 DB,所以容器會正常啟動、health 回 200、
#      gateway 也套用成功,**第一個真人打開收件匣時才 500**(表不存在)——
#      而那時 gateway 已經套好了,排查的人會先去看 gateway。
#    🔴 版本與 migration 綁在同一個映像裡,也讓「映像是 0.1.1 而腳本是別的版本」
#      這種狀況不可能發生。
COPY --chown=appuser:appuser alembic.ini ./
COPY --chown=appuser:appuser alembic/ ./alembic/
# T20:維運工具(救回管理員、清除顯示名稱快取)要能在正式機的容器裡跑 ——
#   它們被需要的時刻,往往正是沒有人登得進後台的時候(SIS-10:原本不在映像內)。
COPY --chown=appuser:appuser tools/ ./tools/

USER appuser

# gateway 以 `cats-inbox-api:8080` 反代;埠號是與 portal 的契約的一部分。
# 只 EXPOSE,不由容器對主機發布——全 VM 只有 gateway 對外。
EXPOSE 8080

# T21:信任 Docker 網段送來的 X-Forwarded-Proto / -For(uvicorn 預設只信 127.0.0.1)。
#   不信任的話,尾斜線轉址(`/inbox` → `/inbox/`)會發出 `http://`(SAZ-06)。
#   ⚠ 172.16.0.0/12 涵蓋 Docker 預設的網段;容器沒有對主機開 port,只經 `cats-edge` 可達。
#     這兩個標頭只影響轉址的 scheme 與 client IP,**不影響任何認證判斷**
#     (OIDC 的 redirect_uri 取自 `INBOX_PUBLIC_BASE_URL`,不取自請求)。
#   可在 `.env` 覆寫(執行期環境變數優先於映像的 ENV)。
ENV FORWARDED_ALLOW_IPS=172.16.0.0/12

# 🔴 綁 0.0.0.0:綁 127.0.0.1 會讓容器內看起來完全正常,
#    但 gateway 一律連不上(這種錯的症狀是 502,而容器 healthy)。
# T21:`--no-access-log` —— uvicorn 內建的 access log 不是 JSON,且記下完整 URL
#   (callback 的 code / state、front-channel 的 sid);改由 `app/main.py::_access_log` 記(只記路徑)。
# T27:`--log-config app/log_config.json` —— uvicorn 自己的 log(啟動 / 關閉、未處理例外)也改成
#   單行 JSON 寫 stdout(formatter 在 `app/logjson.py`);例外只記型別與位置,不記訊息與 traceback 文字。
#   ⚠ 設定檔裡 `uvicorn.access` 也是靜音的:即使有人拿掉 `--no-access-log`,完整 URL 仍不會進 log。
# T35e 複驗 F8:`--workers 1` 寫死 —— 不寫的話 uvicorn 會讀 `WEB_CONCURRENCY`;多 worker 時,後起的 worker
#   在啟動鉤子裡會把**別的 worker 正在寄**的公告 Email 標成中斷(`app/main.py::on_startup_email_check`)。
#   改成多 worker 之前,先重想那個啟動鉤子。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log", "--log-config", "app/log_config.json"]
