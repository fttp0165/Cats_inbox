# cats-inbox v0.5.3 Release 內容

**建立日期:** 2026-12-16 13:32
**最後更新:** 2026-12-16 13:32
**版本:** v1.0
**對應問題:** Q-20261216-1331(D23 發版)、Q-20261216-1315(T64)

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:T64(`docs/dev-logs/2026-12-16_T64_回覆框提示可貼圖.md`)、D23(`docs/dev-logs/2026-12-16_D23_發v0.5.3.md`)。

## Title(貼到 Release title 欄)

```text
v0.5.3 — 回覆框提示可直接貼上圖片
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T64** 對話回覆框(完整頁與窗)的提示字改為「純文字,最多 2000 字;可直接貼上圖片(Ctrl+V)」,讓人知道 0.5.1 的貼圖功能。寫第一則的表單沒有圖片欄位,提示不變

## 對現有資料的影響
🟢 **不動 schema、無 migration**(head 仍是 `0008`)。

## 部署注意
- `.env` **無新增變數**;**無 migration**,不需備份演練與 `alembic upgrade`。
- SOP §4:compose 整份換成本版 → `pull` → `up -d` → gateway reload。換版重建容器 → 所有人被登出一次。
- 驗證點:`/inbox/health` 回 `0.5.3`;瀏覽器:對話回覆框顯示「可直接貼上圖片(Ctrl+V)」。
- 退版:換回備份的 compose(映像 `0.5.2`)後 `up -d`、gateway reload;不需 downgrade。

## 測試
- 本機全套(PostgreSQL 起著):待回填
- CI:待回填
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.0 | 2026-12-16 | Claude | 初版(測試段待回填;**Q-20261216-1331**) |
