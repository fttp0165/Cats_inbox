# cats-inbox v0.1.8 Release 內容

**建立日期:** 2026-12-03 15:54
**最後更新:** 2026-12-03 16:02
**版本:** v1.1

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:D11(`docs/dev-logs/2026-12-03_D11_發v0.1.8.md`)。

## Title(貼到 Release title 欄)

```text
v0.1.8 — 頁尾顯示版本;角色後台:不列停用、批次啟用、篩選部門、排序
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T29** 每一頁的頁尾右側顯示版本(`Sporton 統一入口 · 站內信 · v0.1.8`),取自程式的版本常數,不寫死在模板
- **T30** 角色後台預設不列已停用的人(平台已停用或本服務已停用);「已停用」篩選仍查得到;標題列寫「已停用 N 人不列出」
- **T31** 角色後台批次啟用 / 停用:每列勾選框 +「全選這一頁」;只處理 `reader` / `sender`(`announcer`、`admin` 仍逐人按);共用帳號不給 `sender`、已停用或查無此人的略過;一次最多 900 人;每個對象各記一筆稽核
- **T32** 角色後台篩選部門:每一層都列出、附人數,選上層含下層;按完「啟用 / 停用」回到同一個篩選與排序,並停在那一列
- **T33** 角色後台排序:帳號 / 姓名 / 部門 / 最後登入,再點一次反向,空值一律排最後;「平台狀態」表頭與「已停用」徽章不再折成兩行

## 對現有資料的影響
🟢 **無 migration、不動 schema**(head 仍是 `0004`)。
⚠ 管理員用批次啟用時會 INSERT / UPDATE `user_role`(名冊上沒登入過的人另 INSERT `app_user`)——與逐人按鈕寫的是同一張表(功能行為,非 migration)。

## 部署注意
- `.env` **無新增變數**。
- **不需備份演練與 migration**(本版無 migration;發版 SOP §4 只對有 migration 的版本要求)。
- 🔴 **compose 整份換成本版**(SOP §4),舊檔先備份;本版 compose 與 `0.1.7` 只差映像 tag。
- 換版重建容器 → **所有人被登出一次**;容器重建後必 `docker exec portal-gateway nginx -s reload`。
- 驗證點:`/inbox/health` 回 `0.1.8`;頁尾顯示 `v0.1.8`;角色後台有勾選框、「部門:全部 ▾」、可點的表頭。
- 退版:換回備份的 compose 後 `up -d` 即可,**不需 downgrade**。

## 測試
- 文件層 **86** + pytest **424**(本版新增 42:T29 3、T30–T33 39);本機 PostgreSQL **424 passed / 0 skipped**。
- CI(PostgreSQL 15.8):tag 所在的 `c644664`:`ci #118` ✅ —— 文件層 86 過 / 0 敗、**424 passed**、無 skipped 行。
- 映像:`release-image #9` ✅(版本一致性、建置、冒煙 health 回 `0.1.8`、推送);GHCR 匿名拉 `0.1.8` manifest 回 200,無 `latest`。
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.1 | 2026-12-03 | Benny | 回填 CI:`ci #118` ✅(86 + 424)、`release-image #9` ✅、GHCR 匿名 200 |
| v1.0 | 2026-12-03 | Benny | 初版(與版號同一批 commit;CI run 編號待回填) |
