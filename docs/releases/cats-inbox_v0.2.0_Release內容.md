# cats-inbox v0.2.0 Release 內容

**建立日期:** 2026-12-03 18:02
**最後更新:** 2026-12-03 18:37
**版本:** v1.2

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:T17(`docs/dev-logs/2026-12-03_T17_安全複驗與發v0.2.0.md`)。
> 🔴 **換版前先發上線公告「管理員可依程序查閱訊息」**(憲法 A.3 例外條件 ③);沒發不換版。

## Title(貼到 Release title 欄)

```text
v0.2.0 — 人對人站內信:寫信、對話、浮動訊息窗;管理員訊息查詢(留稽核)
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T16a** 人對人資料層:1 對 1 對話串、寄信 / 回覆 / 隱藏;收件人驗證(自己、停用、不在名冊、不存在 → 同一句 400);額度每人每小時 10 個新對話、60 則訊息(以資料庫計數)
- **T16b** 寫信:以帳號或姓名找人(一次最多 20 人);名冊上符合條件的人自動授 `sender`(共用帳號、已停用、名冊沒看到的不授;`INBOX_AUTO_GRANT_SENDER`)
- **T16c** 「對話」頁與對話內容;收件匣私訊可「開啟對話」;可嵌入各 App 的浮動訊息窗(`/inbox/dock/*`、未讀徽章、窗內 `prompt=none` 靜默登入)—— 🔴 **本版沒有任何 App 嵌入**,各 App 嵌入是 T16e
- **T16d** 能力與 CSRF 改列舉式守門;訊息查詢額度;log 哨兵全面版
- **T16f** 管理員訊息查詢(只有 `admin`):每次必填事由、寫入只增不改的稽核表、所有管理員互相看得到查詢紀錄;每位管理員每小時最多 30 次
- **T34** 新版上線後第一次打開跳出更新說明(只列這個人用得到的條目)
- **T17** 發版前獨立安全複驗,7 項確認全數處理:共用帳號的 `sender` 在登入與名冊寫入時停用、後台不能再逐人授;額度計數前取鎖(並發不能繞過);看不見的字全面拒收(全部 Unicode `Cf` + 看起來是空白的字),事由下限數看得到的字;同時兩個靜默登入不再互相踢掉;IdP 的 `error` 參數只記固定代碼;非 ASCII `state` 不再 500;`0005` 有私訊或稽核列時拒絕 downgrade

## 對現有資料的影響
🟡 **有 migration `0005`**(head `0004` → `0005`):新增 `thread`、`thread_participant`、`message_query_audit` 三張表;`message` 加外鍵(`thread_id` → `thread`)、CHECK(`ck_message_direct_shape`)與兩個索引;稽核表加觸發器(UPDATE / DELETE / TRUNCATE 一律拋例外)。migration 先驗既有列,有任何一列不符新約束就**中止、不變更任何資料**。**不 UPDATE、不刪除既有列**;既有 `system` 訊息全數保留(真 PostgreSQL 上 up → down → up 驗過)。
🟡 **登入時停用共用帳號的 `sender` 角色列**(只改 `user_role.enabled`,不刪列、不動訊息;log `role_auto_disabled`)。
🔴 **上線後 `0005` 不得以 downgrade 回滾**:降到 `0004` 會連稽核表一起拆掉 = 刪掉稽核紀錄。**本版起 downgrade 在有私訊或稽核列時會自己中止**(不變更任何資料)。要退版只換回 `0.1.8` 映像(它不讀新表),表留著。

## 部署注意
- 🔴 **先發上線公告**「管理員可依程序查閱訊息」(Benny / 人資),再換版。
- `.env` **新增一個變數,選填**:`INBOX_AUTO_GRANT_SENDER`(預設 `1` = 名冊上符合條件的人自動能寄信;portal 撤回核可時設 `0`,關閉後不收回已授的 `sender`)。不加 = `1`。
- 🔴 **有 migration**:SOP §4.1 ① `backup.sh` + `restore-drill.sh`(**一致才往下**)→ §4 compose 整份換成本版 → `up -d` → §4.1 ② `alembic upgrade head` → gateway reload。
- 換版重建容器 → **所有人被登出一次**;容器重建後必 `docker exec portal-gateway nginx -s reload`。
- 驗證點:`/inbox/health` 回 `0.2.0`;`alembic current` = `0005 (head)`;導覽列有「對話」;寄信頁有「管理員可依程序查閱訊息」;角色後台右上有「訊息查詢」(只有 admin)。
- ⚠ 名冊上標為共用的帳號,換版後第一次登入就不能寄信(導覽列不再有「寫信」);要查誰被停用,看 log `role_auto_disabled`。
- ⚠ 浮動窗經 gateway 的實測要等 portal **P-D1**(`/inbox/dock/` 的 `X-Frame-Options`);不擋本次換版(還沒有 App 嵌入)。
- 退版:換回備份的 compose 後 `up -d`、gateway reload,**不 downgrade**。

## 測試
- 本機全套(PostgreSQL 起著):**文件層 86 + pytest 690,0 skipped**(本版新增 T17 安全複驗 52 支;突變 13/13 紅)
- 本機 PG16:`0005` up → down → up 演練過;有資料時 downgrade 拒絕執行(真 PG 測試)。⚠ VM 是 PG15,換版前照 SOP §4.1 備份 + 還原演練
- CI:✅ run **#129**(`0876fec`,即本版 tag 所在的 commit);Chromium 實測 3 支在 CI 上 skip —— CI 沒有瀏覽器,本機有跑
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.0 | 2026-12-03 | Benny | 初版(測試段與 CI run 編號待回填) |
| v1.1 | 2026-12-03 | Claude | 本版內容加 T17 安全複驗七項;資料影響加「登入時停用共用帳號 `sender`」;`0005` downgrade 自我中止;測試段回填(CI run 編號仍待回填) |
| v1.2 | 2026-12-03 | Claude | 測試段回填 CI run #129(`0876fec`) |
