# cats-inbox v0.3.0 Release 內容

**建立日期:** 2026-12-04 11:07
**最後更新:** 2026-12-05 10:50
**版本:** v1.6

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:T35b–T35e(`docs/dev-logs/2026-12-04_T35e_安全複驗與發v0.3.0.md`)。
> 🔴 **`0.2.0` 必須先在 VM 上**:`0006` 的前一版是 `0005`。

## Title(貼到 Release title 欄)

```text
v0.3.0 — 公告可選擇同時寄 Email(只寄 CB、HY;可退訂)
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T35b** 名冊同步時存信箱(只存 `email_verified=true`、純 ASCII 的);設定頁可關閉「公告寄到我的 Email」(預設收)
- **T35c** 寄信模組:只寄 CB、HY 營運處(含子部門)、名冊啟用中、有已驗證信箱、沒退訂的人;每 50 人一封、收件人只在 SMTP 信封;一則公告最多寄一次;失敗不重寄、中斷不補寄
- **T35d** 發布頁勾選「同時寄 Email」(預設不勾;旁邊寫人數、名冊同步時間、「寄出收不回來」);送出後到寄送狀態頁(已寄 / 失敗 / 略過);API `send_email`
- **T35e** 發版前獨立安全複驗,9 項確認處理 8 項(F9 不修,理由寫在 dev-log):同一張表單送兩次(連點兩下、瀏覽器重送)與 API 帶同一把 key 重試不再寄第二次(表單一次性送出代碼、API 勾寄信必帶 `Idempotency-Key`,重送回 409);`reader` 或帳號停用的人(退不了訂)不寄;兩人共用一個信箱時退訂整個生效;非 ASCII 信箱不再讓同一批 50 人收不到;SMTP 內容改 CRLF;已失效的公告不能勾寄信;`.env` 值檢查補洞;單一 worker 寫死。另加**每位發布人每 24 小時最多 3 則寄信公告**

## 對現有資料的影響
🟡 **有 migration `0006`**(head `0005` → `0006`):`directory_person` 加 `email` 欄(nullable、無索引、無唯一);新增 `email_optout`(退訂)、`announcement_email_run`(寄送紀錄,只存數字,不存收件人)兩張表。**不 UPDATE、不刪除既有列**;既有名冊的人 `email` 全是 NULL,下一次「從平台同步」才填。
🔴 **上線後 `0006` 不 downgrade**:有退訂或寄送紀錄時 downgrade 會自己中止(降版會讓退訂的人重新收信)。要退版只換回 `0.2.0` 映像(它不讀新欄位與新表)。

## 部署注意
- `.env` **新增四個變數**(值只寫在 VM 上,不進 git):`INBOX_SMTP_HOST`、`INBOX_SMTP_PORT`(留空 = 25)、`INBOX_SMTP_FROM`(**裸位址**,不能有顯示名稱)、`INBOX_SMTP_HELO`(FQDN,**不能是** `catsapp.sporton.com.tw`)。不填 = 寄信停用、站內公告照常(發版 SOP §4.0)。
- 🔴 **有 migration**:SOP §4.1 ① `backup.sh` + `restore-drill.sh`(**一致才往下**)→ §4 compose 整份換成本版 → `up -d` → §4.1 ② `alembic upgrade head` → gateway reload。
- 換版重建容器 → 所有人被登出一次;容器重建後必 `docker exec portal-gateway nginx -s reload`。
- 驗證點:`/inbox/health` 回 `0.3.0`;`alembic current` = `0006 (head)`;啟動 log `email_config` 為 `status=ready`;發布頁有「同時寄 Email」勾選框與人數;設定頁有 Email 開關。
- ⚠ **要有人收得到,portal 名冊要帶 `email_verified`**(portal ~~`0.2.25`~~ ~~`0.2.26`~~ **`0.2.28`**,EXT-17 ✅ **2026-12-05 已部署**;PR #230 兩次併 main 改號 —— main 的 0.2.25–0.2.27 已給另外三批)。portal 沒換版前本版照樣能換:所有人的信箱存 NULL,發布頁顯示可寄 0 人。
- 🔴 **驗收 = 發一則勾寄 Email 的公告,自己實際收到**;relay 回 `250` 不算。
- 要先關掉寄信:`.env` 的 `INBOX_SMTP_HOST` 清空再 `up -d`(勾選框反灰,站內公告照常)。
- 退版:換回備份的 compose 後 `up -d`、gateway reload,**不 downgrade**。

## 測試
- 本機全套(PostgreSQL 起著):**文件層 91 + pytest 893,0 skipped**(本版 T35b +61、T35c +48、T35d +38、T35e 安全複驗 +56;T35e 反向注入 13/13 紅)
- 本機 PG16:`0006` up → down → up 演練過;有退訂或寄送紀錄時 downgrade 拒絕執行(真 PG 測試)。⚠ VM 是 PG15,換版前照 SOP §4.1 備份 + 還原演練
- CI:✅ run **#140**(`8d50a2d`,即本版 tag 所在的 commit);tag 觸發的 `ci` **#142** 與 `release-image` **#11** 皆綠,GHCR 有 `0.3.0`、無 `latest`
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.6 | 2026-12-05 | Claude | portal-admin 0.2.28 已部署(EXT-17,**Q006**):本版換上去後第一次「從平台同步」就會存到已驗證信箱 |
| v1.5 | 2026-12-05 | Claude | portal 版號 0.2.26 → **0.2.28**(**Q006**,PR #230 第二次併 main)。⚠ GitHub Release 頁上已貼的文字仍寫 0.2.25,要改得由 Benny 在 GitHub UI 編輯 |
| v1.4 | 2026-12-05 | Claude | portal 版號 0.2.25 → **0.2.26**(**Q002**,PR #230 合併 main 時改號)。⚠ GitHub Release 頁上已貼的舊文字仍寫 0.2.25 |
| v1.3 | 2026-12-04 | Claude | 測試段回填 tag 觸發的 `ci` #142、`release-image` #11 與 GHCR 實查 |
| v1.2 | 2026-12-04 | Claude | 測試段回填 CI run #140(`8d50a2d`) |
| v1.1 | 2026-12-04 | Claude | 測試段回填本機全套與 `0006` 演練(CI run 編號仍待回填);T35e 那一行收斂「上一頁再送」的說法 |
| v1.0 | 2026-12-04 | Claude | 初版(測試段待回填) |
