# cats-inbox v0.4.0 Release 內容

**建立日期:** 2026-12-09 17:49
**最後更新:** 2026-12-09 18:14
**版本:** v1.2
**對應問題:** Q-20261209-1748(D18 發版)、Q-20261209-1614(T51)、Q-20261209-1624-1(T52)、Q-20261209-1624-2(T53)、Q-20261209-1635-2(T54)、Q-20261209-1636(T55)

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:T51、T52、T53、T54、T55(各自的 dev-log)、D18(`docs/dev-logs/2026-12-09_D18_發v0.4.0.md`)。

## Title(貼到 Release title 欄)

```text
v0.4.0 — 已讀、最近活動燈、Enter 送出、查詢事由自動記錄
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T52** 對話裡自己送出的最後一則被對方打開過 → 下方顯示「已讀」(依據是對方開啟對話時寫的已讀時間;憲法 v1.21 A.1)
- **T53** 名字旁的最近活動燈(橘):對方 5 分鐘內用過站內信就亮,在對話標題與左欄名字旁;每人每分鐘最多記一次,時間不進 log(憲法 v1.21 A.1)
- **T54** 對話按 Enter 送出、Shift+Enter 換行、輸入法選字中不送;站內信第一支同源小腳本,CSP 加 `script-src 'nonce-…'`(不用 `'self'`,同 hostname 有別的 App),仍不開 inline
- **T55** 管理員訊息查詢:事由欄拿掉,由伺服器自動記「YYYY-MM-DD HH:MM 管理員 <帳號> 查閱」,前端送來的一律不採信;稽核照舊逐步記錄(憲法 v1.22 A.3 ①)
- **T51** 對話頁「其他人」與對話標題:姓名在上、帳號在第二行
- 更新說明視窗加 `0.4.0` 一版(四條,依能力顯示)

## 對現有資料的影響
🟡 **加欄位,有 migration `0007`**:`app_user` 加 `last_seen_at timestamptz NULL`(只加不改;既有使用者為 NULL = 不亮燈,用過一次站內信後才有值)。downgrade 刪該欄。本機 up→down→up 已演練(`test_0007_up_down_up`)。

## 部署注意
- `.env` **無新增變數**。
- 🔴 **有 migration**:換版**前**先做 SOP §4.1 ①(`ops/backup.sh` + `ops/restore-drill.sh`,**演練一致才往下**)。
- SOP §4:compose 整份換成本版 → `pull` → `up -d` → 立刻做 §4.1 ②:`alembic current` 應為 **`0007 (head)`** → gateway reload。換版重建容器 → 所有人被登出一次。
- 驗證點:`/inbox/health` 回 `0.4.0`;經 gateway `curl -sI` 的 `Content-Security-Policy` 含 `script-src 'nonce-`;`/inbox/assets/chat.js` 回 200。瀏覽器(桌面寬度):①自己最後一則被對方讀過後出現「已讀」;②對方剛用過 → 名字旁橘燈;③Enter 送出、Shift+Enter 換行;④訊息查詢頁沒有事由欄,稽核紀錄的事由是「日期時間 管理員 帳號 查閱」;⑤「其他人」姓名在上、帳號在下。
- 退版:換回備份的 compose(映像 `0.3.5`)後 `up -d`、gateway reload。`0007` 只加欄位、舊映像不讀它,**不需 downgrade**(SOP §4.1 ④);資料壞才從 ① 的備份覆蓋。

## 測試
- 本機全套(PostgreSQL 起著):**文件層 109 + pytest 1043 passed,0 skipped**(含 Chromium 實測與 `test_0007_up_down_up`)
- CI:✅ tag 觸發的 **`ci #247`**(`ea3d560`)與兩條分支同 commit 的 `#245`、`#246` 皆綠;`release-image` **#17** 綠,GHCR 有 `0.4.0`(匿名 200)、無 `latest`(404)
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.2 | 2026-12-09 | Claude | 測試段回填 CI 與 GHCR 實查 |
| v1.1 | 2026-12-09 | Claude | 測試段回填本機全套 |
| v1.0 | 2026-12-09 | Claude | 初版(測試段待回填;**Q-20261209-1748**) |
