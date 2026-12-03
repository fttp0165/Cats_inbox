# cats-inbox v0.1.7 Release 內容

**建立日期:** 2026-12-03 15:03
**最後更新:** 2026-12-03 15:03
**版本:** v1.0

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:D10(`docs/dev-logs/2026-12-03_D10_發v0.1.6.md`)。

## Title(貼到 Release title 欄)

```text
v0.1.7 — 管理員所有人列表(平台名冊)、log 全面單行 JSON、私訊不再標成「系統」
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
> `v0.1.6` 作廢(tag 落在錯的 commit,`release-image` 一致性檢查擋下,無映像);本版內容與它原定的完全相同。
- **T26** 管理員所有人列表:角色後台改為「平台名冊 ∪ 本地使用者」;「從平台同步」→ 預覽 → 寫入(step-up `directory:read`,契約 §11.10);可對名冊上還沒登入過的人先派角色(停用者不行、共用帳號不得 `admin` / `announcer`)
- **T27** uvicorn 自己的 log(啟動 / 關閉 / 未處理例外)也改為單行 JSON 寫 stdout;例外只記型別與位置,不記訊息與 traceback 文字
- **T28** 收件匣的人對人訊息顯示「私訊 · 寄件人:帳號 · 姓名」,不再被標成「系統」(M6 前置;目前正式站沒有私訊,畫面看不到差異)

## 對現有資料的影響
🟡 **有 migration `0004`**:新增 `directory_person`、`directory_sync_run` 兩張表;既有表不動、不 UPDATE、不刪。
backward 可回滾(`downgrade 0003` 只刪兩張新表);up→down→up 已在本機(PostgreSQL)與 CI(PostgreSQL 15)演練。
⚠ 管理員對名冊上未登入的人派角色時會 INSERT `app_user` / `user_role`(功能行為,非 migration)。

## 部署注意
- `.env` **新增一個選填變數** `INBOX_DIRECTORY_URL`:留空即用預設 `http://portal-admin:8080/v1/s2s/directory`(cats-edge 內網)。**一般不用填。**
- 🔴 **先備份並演練還原**:`ops/backup.sh` + `ops/restore-drill.sh`,「一致」才往下(發版 SOP §4.1 ①)。
- 🔴 **compose 整份換成本版**(SOP §4),舊檔先備份。
- 🔴 **要跑 migration**:`docker exec cats-inbox-api alembic upgrade head`,`alembic current` 應為 `0004 (head)`(SOP §4.1 ②)。
- 換版重建容器 → **所有人被登出一次**;容器重建後必 `docker exec portal-gateway nginx -s reload`。
- 「從平台同步」要能用,portal 側要先做 EXT-16(portal-admin `0.2.24`、`client-cats-inbox.sh --directory`、指派 `cats-inbox / directory-sync`、重新登入);沒做的話按鈕回「平台名冊暫時取不到」,其他功能不受影響。
- 驗證點:`/inbox/health` 回 `0.1.7`;`docker logs cats-inbox-api --tail 20` **每一行**以 `{"ts":` 開頭(不再有 `INFO:     Uvicorn running on …`);角色後台可開。
- 退版:換回備份的 compose 後 `up -d` 即可,**不需 downgrade**(`0.1.5` 不讀新表)。

## 測試
- 文件層 **86** + pytest **382**;本機 PostgreSQL **382 passed / 0 skipped**。
- CI(PostgreSQL 15.8):tag 所在的 `8ec2e29`:`ci #105` ✅ —— 文件層 86 過 / 0 敗、**382 passed**、無 skipped 行。
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.0 | 2026-12-03 | Benny | 初版。內容原寫在 D10 dev-log 與 scratchpad 檔;Benny 2026-12-03「以後都放在 github docs/ 下」→ 移入 `docs/releases/`,dev-log 改為指向本檔 |
