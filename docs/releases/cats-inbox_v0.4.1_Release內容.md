# cats-inbox v0.4.1 Release 內容

**建立日期:** 2026-12-09 18:51
**最後更新:** 2026-12-10 10:50
**版本:** v1.1
**對應問題:** Q-20261209-1840(D19 發版)、Q-20261209-1827-1(T59)、Q-20261209-1827-2(告知公告)

> 貼到 GitHub Release 頁用。在 GitHub 上打開本檔,區塊右上角有複製鈕。
> 🔴 Release 頁的 **Choose a tag** 一律從下拉選單點**已存在的** tag(命令列 `git tag -a` 推上的);不要打字新建(發版 SOP §2、§5 第 7 項)。
> 任務:T59(`docs/dev-logs/2026-12-09_T59_停用更新說明視窗.md`)、D19(`docs/dev-logs/2026-12-09_D19_發v0.4.1.md`)。

## Title(貼到 Release title 欄)

```text
v0.4.1 — 停用「站內信更新了」視窗
```

## Content(貼到 Release 說明欄)

````markdown
## 本版內容
- **T59** 「站內信更新了」視窗停用(會卡住登入):`app/whats_new.py` `ENABLED = False`,只關顯示;說明資料、「知道了」端點與 cookie 保留,要重開只改這個常數(重開前先查卡登入的原因)
- 憲法 v1.24 A.3 ③:「管理員可依程序查閱訊息」的告知改為只靠上線公告(公告「站內信訊息查閱說明」另行發布)

## 對現有資料的影響
🟢 **不動 schema、無 migration**(head 仍是 `0007`)。

## 部署注意
- `.env` **無新增變數**;**無 migration**,不需備份演練與 `alembic upgrade`。
- SOP §4:compose 整份換成本版 → `pull` → `up -d` → gateway reload。換版重建容器 → 所有人被登出一次。
- 驗證點:`/inbox/health` 回 `0.4.1`;`alembic current` 仍 `0007 (head)`;瀏覽器刪掉 `inbox_seen_version` cookie 後重新整理,**不跳**「站內信更新了」。
- 退版:換回備份的 compose(映像 `0.4.0`)後 `up -d`、gateway reload;不需 downgrade。

## 測試
- 本機全套(PostgreSQL 起著):**1044 passed**、0 skipped
- CI:✅ 綠燈(tag `v0.4.1` 的 `ci` #270 與 `release-image` 皆 success;image 冒煙 health 回 `0.4.1`)
````

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.1 | 2026-12-10 | Claude | 測試段回填:本機 1044 passed、tag CI #270 與 release-image 綠(**Q-20261209-1840**) |
| v1.0 | 2026-12-09 | Claude | 初版(測試段待回填;**Q-20261209-1840**) |
