# cats-inbox 發版 SOP

**建立日期:** 2026-08-25 17:05
**最後更新:** 2026-12-09 14:28
**版本:** v1.16
**適用範圍:** cats-inbox 的每一次發版(打 tag → 建映像 → VM 換版)
**權威依據:** 憲法**第八條**(發版儀式)+ 平台紅線(不用 `latest`、不在正式機建置)

> 本文把第八條變成一份**照著做就會對**的清單。
> 🔴 憲法寫了「content 必含四段」,而在本文之前沒有任何清單把它變成步驟
> —— 那條規則就只在有人記得的時候生效。

---

## 0. 哪些步驟真的跑過了、哪些還沒(先講清楚)

🔴 **共通紅線:未實際跑過的不得宣稱通過。** 本表逐列標狀態,**不留空白**
——空白會被讀成「應該沒問題」。

| 步驟 | 狀態 |
|---|---|
| `release-image.yml` 的三道一致性檢查 | ✅ **已跑過兩次**(`#1` 2026-08-26 79 秒、`#2` 2026-08-27 60 秒,皆 8 步全過) |
| 映像推上 GHCR | ✅ **已推兩版** —— `0.1.0`(`release-image #1`,79 秒)與 **`0.1.1`**(`#2`,60 秒);`tags/list` 回 `["0.1.0","0.1.1"]`,**沒有 `latest`** |
| VM 上 `docker compose up -d` | ✅ **已跑過**(T11b A/B 段,2026-08-29:`/opt/cats-inbox` 建好、兩個容器 healthy、`alembic current` = `0002 (head)`) |
| gateway 路由與 reload | ✅ **已套用**(T11b D 段,2026-10-08 16:25:portal `gateway-apply.sh` 12 條全通,`/inbox/health` 經 gateway 回 `0.1.1`) |

⚠ 前兩列在 T10c 當時都是 ⏳,而 **Benny 2026-08-26 19:28 推 `v0.1.0` 之後 82 秒
它們就變成假的** —— 回寫紀錄見 `docs/dev-logs/2026-08-26_D03_首次發版實測與回寫.md`。
🔴 **後兩列仍然沒跑過**,所以第 4 節到 T11 完成前都用不到。

---

## 1. 發版前(在**開發者本機**)

**① 確認 Actions 額度還夠**

> 🖥️ **在哪執行:** GitHub UI(不是指令)

portal 的 CI 曾因額度用盡紅了一週(2026-08-24),而那種故障的症狀是
**發版當下才發現建不出來**。看 Settings → Billing → Actions 的剩餘分鐘數。

**② 改版本號常數**(🔴 第八條4:必須在打 tag 之前改)

版本號會顯示給使用者(`/inbox/health`、頁尾),tag 與常數不一致等於說謊。
🔴 **兩個檔都要改**,而它們在不同的目錄層級:

> 🖥️ **在哪執行:** WSL(Ubuntu)· 工作目錄 ~/Cats_inbox · 分支 main
> 📄 **編輯哪個檔:** ~/Cats_inbox/app/__init__.py  → `__version__ = "0.2.0"`
> 📄 **編輯哪個檔:** ~/Cats_inbox/docker-compose.yml → `image: ghcr.io/fttp0165/cats-inbox-api:0.2.0`
> 📄 **編輯哪個檔:** ~/Cats_inbox/app/whats_new.py → `RELEASES` **最前面**加一筆 `Release(version="0.2.0", …)`

🔴 **第三個檔(T34 起):使用者看得到的更新說明。** 新版上線後,每個人第一次打開站內信會跳出
`whats_new.py` 裡這一版的條目(只列他用得到的)。寫法要像跟使用者說話,不是 Release 頁那種工程紀錄;
每條標一個能力(`CAP_READ_OWN` 給所有讀者、`CAP_MANAGE_ROLES` 只給管理員⋯⋯)。
這一版沒有使用者看得到的改變,也要加一筆 `notes=()`。
守門:`tests/test_whats_new.py::test_current_version_has_whats_new_entry` —— 改了常數沒寫這一筆,測試先紅。

**③ 全部測試跑過**(🔴 含 migration 那 13 項 —— 要起本機 PG,否則它們是
skipped 而不是 passed,而兩者在輸出上長得很像)

> 🖥️ **在哪執行:** WSL(Ubuntu)· 工作目錄 ~/Cats_inbox · 分支 main

```bash
eval "$(bash tests/pg_local.sh start)"
bash tests/run_all.sh
```

**④ 有 migration 的版本:本機 up → down → up 演練**(第八條6)。
沒有新 migration 的版本跳過這一步。

🔴 **②的兩個檔案必須一起改。** 只改常數而忘了 compose 的後果是
**部署的是舊映像**,而它的 health 回報**舊版本** —— 兩者「看起來完全一致」,
而你以為換版成功了。守門是 `tests/test_release.py::test_compose_image_tag_matches_version_constant`
與 workflow 裡的第①道檢查(它會讓建置直接失敗)。

---

## 2. 打 tag(在**開發者本機**或 **GitHub UI**)

⚠ **實際上 `v0.1.0` / `v0.1.1` 的 tag 都打在開發分支上**(Release 頁的 Target 是
`claude/cats-inbox-development-plan-ghwd9s`),`main` 停在 PR #1(2026-08-15)。`v0.1.2` 沿用,
Target 為 `claude/magical-carson-2vn1ns`。**要不要把發版基準改回 `main`(先併回再打 tag)是待 Benny 決定的事**,
本節的「分支 main」字樣先不改 —— 改了等於宣稱做過。
💡 **GitHub UI 建 Release 時一次建 tag**(指令稿第 0 步)比本機推 tag 再補 Release 更對:沒有裸 tag 的空窗。

🔴 **2026-11-27 更新(D07):上面那個「待 Benny 決定」已經決定 —— 併。**
介面線(`claude/magical-carson-2vn1ns`)與推送線(`claude/exciting-einstein-xnb8wx`)已併回**預設分支**
`claude/cats-inbox-development-plan-ghwd9s`;Release 頁的預設 Target 不再指向 09-01 的舊 commit。
由此立兩條規矩:

1. 🔴 **工作分支做完要併回預設分支。** `v0.1.2`、`v0.1.3` 的失敗不是誰選錯 Target ——
   是預設分支過期 12 週,而表單的預設值指向它。**預設值是對的,比提醒人改預設值可靠。**
2. 🔴 **版本號相同不代表內容相同。** 一致性檢查只比 `tag == __version__ == compose tag`;
   同一個常數可以出現在好幾個 commit 上(例:`0.1.4` 在 `8448b1b` 與其後的 T08d commit 上都是)。
   **打 tag 之後驗 commit**,不只驗綠燈:

   > 🖥️ **在哪執行:** WSL(Ubuntu)· 工作目錄 ~/Cats_inbox · 分支 `claude/cats-inbox-development-plan-ghwd9s`

   ```bash
   git fetch origin --tags
   git rev-list -n1 v0.1.4          # 🔴 必須等於你要發的那個 commit(v0.1.4 → 8448b1b…)
   git ls-tree --name-only v0.1.4 alembic/versions/   # 這一版帶到哪一支 migration
   ```

   ⚠ 第二行回答「這一版要不要跑 migration」—— Release 說明寫「無 migration」而這裡多出一支,就是發錯 commit。

> 🖥️ **在哪執行:** WSL(Ubuntu)· 工作目錄 ~/Cats_inbox · 分支 main

```bash
git tag -a v0.2.0 -m "v0.2.0"
git push origin v0.2.0
```

推上去之後 `release-image.yml` 會自動:

1. 驗 **git tag == `__version__` == compose 的 tag**(任一不符即失敗);
2. 建映像、**先跑起來**驗 `/inbox/health` 回報的版本與 non-root;
3. 推 `ghcr.io/fttp0165/cats-inbox-api:0.2.0`。

🔴 **不會推 `latest`。** `latest` 讓同一個 tag 在不同時間指向不同東西,
回滾時你不知道要回到哪裡。
⚠ 建置失敗時**不要重推同一個 tag**(第八條5)——修好之後用
`workflow_dispatch` 手動補建,或發下一個 patch 版。

⏱ **實測耗時(v0.1.0,`release-image #1`):整趟 79 秒** ——
建置 42s、冒煙 2s、推送 7s,其餘是 setup。額度上這是一次可以接受的花費。
🔴 **綠燈看不出來的兩件事,要離開 GitHub 才驗得到**(v0.1.0 都實測過):

```bash
# 在任何有網路的機器上;不需要登入,也不需要 docker
TOK=$(curl -s "https://ghcr.io/token?scope=repository%3Afttp0165%2Fcats-inbox-api%3Apull&service=ghcr.io" \
      | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
curl -s -H "Authorization: Bearer $TOK" https://ghcr.io/v2/fttp0165/cats-inbox-api/tags/list
```

① **有沒有誤推 `latest`** —— workflow success 不會告訴你,要問 registry
(v0.1.0 實測:`{"tags":["0.1.0"]}`);
② **別人拉不拉得到** —— 見第 4 節開頭。

---

## 3. 寫 Release(在 **GitHub UI**)

**title 格式:** `vX.Y.Z — 一句話重點`

🔴 **title 與 content 先寫成檔案進版控,再貼到 GitHub UI**(Benny 2026-12-03「以後都放在 github docs/ 下」):
`docs/releases/cats-inbox_vX.Y.Z_Release內容.md`,隨常數改版那一批 commit 推上;
title 與 content 各放一個程式碼區塊(GitHub 上有複製鈕)。Release 頁的內容以這個檔為準,
dev-log 只寫指向,不另放一份。`v0.1.7` 起適用;更早各版的內容在各自的 D 編號 dev-log 裡。

**content 必含四段,缺一不可**(第八條3):

```markdown
## 本版內容
- T09:公告(發布 / 有效期 / active / 逐人已讀)
- T10:安全紅線落地(跳脫 / action_url 白名單 / 嚴格 CSP)

## 對現有資料的影響
🟢 不動 / 🟡 加欄位 / 🔴 UPDATE 或刪除 —— 挑一個,並明講**有無 migration**。
例:🟡 加欄位;有 migration `0003_xxx`,已在本機 up→down→up 演練過。

## 部署注意
- `.env` 是否新增變數(新增了就列出變數名,**不列值**)
- 是否需跑 migration(要跑就寫指令)
- 換版後的驗證點(例:`curl -skI https://catsapp.sporton.com.tw/inbox/health` 回 200
  且 `version` 等於本版)

## 測試
本版測試總數、CI 綠燈狀態。
🔴 未實際跑過的不得寫成通過;skipped 要如實寫成 skipped。
```

🔴 **「CI 綠燈」自 2026-08-29(T05b)起才包含那 13 項。**
在那之前 `ci.yml` 沒有 PostgreSQL,那 13 支 schema/migration 測試在 CI 上**整批 skip**,
於是「CI 綠」與「全部測試跑過」是兩件事,而 Release 頁上寫的是前者。
現在 CI 有 `postgres:15.8-alpine`(**與 VM 同一個 tag**),兩件事合而為一。
⚠ 引用 `v0.1.0` / `v0.1.1` 兩份 Release 頁的測試數字時要記得這一點 ——
它們寫的「247 項全綠」當時為真,而**那 13 項是靠人在本機起 PG 才跑到的**。

🔴 **Release 頁是使用者與未來的自己唯一會看的「這一版是什麼」** —— tag 本身
說不出任何事。

---

## 4. VM 換版(在 **CATS VM**)

✅ **T11b 已完成(容器 2026-08-29、路由 2026-10-08),本節自 `v0.1.2`(2026-10-14)起第一次真的使用。** 首次上線是走 `docs/T11b上線指令稿.md`;本節是之後每次換版用的。
🔴 **容器重建後 session 全部清空**(session 在記憶體裡)—— 換版等於把所有人登出一次,要挑人少的時候。

✅ **VM 端不需要 `docker login ghcr.io`。** 2026-08-26 實測:以**匿名** token 打
`ghcr.io/v2/fttp0165/cats-inbox-api/manifests/0.1.0` 回 **HTTP 200**(repo 為 public,
套件跟著公開)。
🔴 **這件事值得專門驗一次**:GHCR 的**新套件預設是 private**,而 private 的症狀是
VM 上 `docker compose pull` 回 `unauthorized` —— 出現的時機與 T10c 想擋掉的
`manifest unknown` 一模一樣(**低峰窗口、gateway 正等著 reload**),而
「要先 `docker login`」這一步當時不在任何一份部署文件裡。
⚠ 哪一天套件被改成 private,這一節就要加回 `docker login`;判斷方式是第 2 節那段 curl。

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox
> 📄 **編輯哪個檔:** /opt/cats-inbox/docker-compose.yml(整份換成本版 tag 的那一份,見 ①)

⚠ **有 migration 的版本**(例 `0.1.5` 帶 `0003`):先做 §4.1 ①(備份 + 還原演練,**一致才往下**),再做本節,
`up -d` 之後立刻做 §4.1 ②。

`版本號` 換成這次要換上的版本(例 `0.1.5`;刻意用中文佔位 —— 照貼不改,`curl` 會 404 而明顯失敗):

```bash
# ① 換成本版的 compose —— 🔴 整份從 tag 抓,不手改、不在正式機 git pull && build(平台紅線)
#    為什麼不再用 sed 只換映像 tag(D06 / S5,2026-12-02 換 0.1.4 時實際踩到):
#    `s|cats-inbox-api:.*|…|` 會連 compose 裡 `proxy_pass http://cats-inbox-api:8080` 那行註解一起改;
#    而且 T24 起 compose 本身會變(log 上限),只換 tag 會讓 VM 的 compose 與該版不一致而沒有任何錯誤訊息。
V=版本號
sudo cp /opt/cats-inbox/docker-compose.yml "/opt/cats-inbox/docker-compose.yml.bak-$(date +%Y%m%d-%H%M)"
sudo curl -fsSL "https://raw.githubusercontent.com/fttp0165/Cats_inbox/v$V/docker-compose.yml" -o /opt/cats-inbox/docker-compose.yml
grep -n 'image:' /opt/cats-inbox/docker-compose.yml
sudo docker compose -f /opt/cats-inbox/docker-compose.yml pull cats-inbox-api
sudo docker compose -f /opt/cats-inbox/docker-compose.yml up -d

# ② 等約 40 秒,確認容器 healthy 且是本版
sudo docker ps --filter name=cats-inbox-api --format '{{.Image}} {{.Status}}'
```

- `grep` 應看到 `cats-inbox-api:版本號` 與 `postgres:15.8-alpine` 兩行;`docker ps` 要是 `…:版本號 Up … (healthy)` 才往下。
- 退回:`/opt/cats-inbox/docker-compose.yml.bak-…` 換回來再 `up -d`(帶 migration 的版本見 §4.1 ④)。

🔴 **接著這一行動的是 portal 擁有的 gateway,不是本服務**:

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-portal
> 🏷️ **動到誰的東西:** cats-portal(全 VM 唯一的 gateway,綁 80/443)

```bash
sudo docker exec portal-gateway nginx -s reload
```

⚠ 本專案最容易貼錯的一組就是這兩段 —— 上面在 `/opt/cats-inbox`,
這一段在 **portal 的**目錄、動的是綁 80/443 的**全 VM 唯一入口**。
🔴 這個指令的**工作目錄根本不重要**,「動到誰的東西」那一行才是全部的重點
——這就是憲法**第九條13** 存在的理由。
**貼錯的代價是動到正式站,而錯誤不會當場顯現。**

**③ 經 gateway 驗證**(🔴 不從主機打 `127.0.0.1:8080` —— 容器只 `expose`、沒有對主機開 port,那條路一定連不上;D06 實測):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox

```bash
curl -sk https://catsapp.sporton.com.tw/inbox/health
curl -skI https://catsapp.sporton.com.tw/inbox/assets/app.css | head -1
```

第一行要有 `"version":"版本號"`,第二行要是 `HTTP/… 200`。

### 4.0 本版新增的 `.env` 變數(換版**前**做)

Release 的「部署注意」列了新變數時,**在 ① 之前**先填進 VM 的 `.env`(值只寫在 VM 上,不進 git、不貼進任何文件或對話)。
容器只在啟動時讀 `.env`:填完之後的那一次 `up -d` 才生效。

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox
> 📄 **編輯哪個檔:** /opt/cats-inbox/.env

| 自哪一版 | 變數 | 說明 | 不填的後果 |
|---|---|---|---|
| `0.3.0` | `INBOX_SMTP_HOST` | 郵件 relay 主機(與 Keycloak、portal-admin 同一台;🔴 **位址不寫進 repo**) | 公告寄 Email 停用:發布頁勾選框反灰、API 勾了回 400。站內公告照常 |
| `0.3.0` | `INBOX_SMTP_PORT` | 留空 = `25` | — |
| `0.3.0` | `INBOX_SMTP_FROM` | **裸位址**,不能有顯示名稱(有的話 Exchange 會靜默丟信) | 同 HOST;啟動 log `email_config` 的 `reason=from_not_bare` |
| `0.3.0` | `INBOX_SMTP_HELO` | 一個 FQDN;**不能是** `catsapp.sporton.com.tw` | 同 HOST;`reason=helo_forbidden` 或 `helo_not_fqdn` |

**現行設定的形狀**(2026-12-09 實查 VM `/opt/cats-portal/idp/.env`,**Q-20261209-1344-1** 選 A):

| 項目 | 值 | 對應本服務 |
|---|---|---|
| 主機 | 🔴 **不寫進 repo** —— 與 portal `/opt/cats-portal/idp/.env` 的 `SMTP_HOST` **同一個值** | `INBOX_SMTP_HOST` |
| port | `25` | `INBOX_SMTP_PORT`(留空即 25) |
| 認證 | 不認證(`SMTP_AUTH=false`) | 本服務沒有帳密變數(內網 relay) |
| 加密 | 不加密(`SMTP_SSL=false`、`SMTP_STARTTLS=false`) | 本服務不做 STARTTLS |
| 寄件位址 | `cats@sporton.com.tw`(功能信箱,裸位址) | `INBOX_SMTP_FROM` |
| HELO | portal 那份沒有這個欄位 | `INBOX_SMTP_HELO` 照上表規則另填 |

換主機或寄件位址時,**先改 portal 那份、再照抄到本服務的 `.env`**,兩邊才不會一邊能寄一邊不能寄。
VM 上對照兩份(只印變數名與是否有值,不印主機位址):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox
> 🏷️ **動到誰的東西:** 只讀 cats-portal 的 `idp/.env`,不改

```bash
grep -E '^SMTP_(PORT|FROM|AUTH|SSL|STARTTLS)=' /opt/cats-portal/idp/.env; grep -E '^INBOX_SMTP_(PORT|FROM)=' /opt/cats-inbox/.env; grep -qE '^INBOX_SMTP_HOST=.+' /opt/cats-inbox/.env && echo "INBOX_SMTP_HOST 有值"
```

驗證:`up -d` 之後看啟動 log 有一行 `"event": "email_config", "status": "ready"`;是 `disabled` 時 `reason` 指出哪一個變數不合格(log 不印值)。

```bash
sudo docker logs cats-inbox-api 2>&1 | grep '"email_config"' | tail -1
```

🔴 `ready` 只代表設定的形狀對。**寄得到**只有一種驗法:發一則勾選「同時寄 Email」的公告,在自己的信箱裡**看到那封信**
(relay 對會被丟棄的信也回 `250`,寄送狀態頁的「已寄」是 relay 收下的人數)。
要先關掉寄信:把 `INBOX_SMTP_HOST` 清空再 `up -d`。

---

## 4.1 migration 在哪裡下(T10d 之後才成立)

🔴 **`0.1.0` 的映像跑不了 migration** —— `Dockerfile` 當時只 `COPY app/`,
映像裡沒有 `alembic.ini` 也沒有 `alembic/versions/`,而 `0.1.0` 的 Release 頁
卻明寫「要跑 migration:是 —— `alembic upgrade head`」。
**`0.1.1` 起映像自己帶著 migration 腳本**,所以下面這一段才成立。

⚠ 症狀為什麼難查:健康檢查刻意不查 DB,所以容器會正常啟動、`/inbox/health` 回 200、
gateway 也套用成功 —— **第一個真人打開收件匣時才 500**(表不存在)。

**① 先備份,再演練還原**(🔴 共通紅線:上線後動資料庫前必先備份;**T22 起用腳本,不再手動 `pg_dump` 到家目錄**。
🔴 **演練沒有「一致」就不跑 migration** —— 沒演練過的備份等於沒有備份):

腳本跟 compose 一樣**從該版的 tag 抓**(不在正式機 clone repo);`版本號` 換成這次要換上的版本(例 `0.1.5`):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox

```bash
V=版本號
sudo mkdir -p /opt/cats-inbox/ops
for f in backup.sh restore-drill.sh; do
  sudo curl -fsSL "https://raw.githubusercontent.com/fttp0165/Cats_inbox/v$V/ops/$f" -o "/opt/cats-inbox/ops/$f"
done
sudo chmod 700 /opt/cats-inbox/ops/*.sh
sudo /opt/cats-inbox/ops/backup.sh
sudo /opt/cats-inbox/ops/restore-drill.sh
```

- `backup.sh` 成功時印 `✅ 備份完成:/opt/cats-inbox/backups/cats_inbox_<時間>.dump(… bytes,N 張表的資料…)`;
  檔案權限 600、目錄 700,只保留最新 14 份。
- `restore-drill.sh` 起一個一次性容器(與 compose 同一個 `postgres:15.8-alpine`、不接網路),還原後逐表比對列數,
  結束一律刪掉容器;成功時印 `✅ 還原演練一致`。**不一致就停在這裡**:低峰時重跑兩支;仍不一致,不要跑 migration。
- `V=版本號` 那一行要先改成實際版本 —— 照貼不改,`curl` 會 404 而**明顯失敗**(刻意用中文佔位,不用 `<…>`:
  尖括號貼進 bash 會變成重導向,portal 憲法〈多資料夾工作線〉第 5 條記過)。

**排程**(只需設一次;每天台北時間 03:17 備份一次,輸出附加到 log):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox
> 📄 **編輯哪個檔:** /etc/cron.d/cats-inbox-backup(新建)

```bash
echo 'CRON_TZ=Asia/Taipei
17 3 * * * root /opt/cats-inbox/ops/backup.sh >> /var/log/cats-inbox-backup.log 2>&1' | sudo tee /etc/cron.d/cats-inbox-backup
sudo chmod 644 /etc/cron.d/cats-inbox-backup
```

⚠ 備份與正式庫在**同一台機器**上 —— 擋得住「改壞資料」,擋不住「磁碟壞掉」。異地複製列為後續(計畫書 S3)。

**② 跑 migration**(顯式的一步,**不在容器啟動時自動跑** —— 見 Dockerfile 內註釋):

```bash
sudo docker exec cats-inbox-api alembic upgrade head
sudo docker exec cats-inbox-api alembic current   # 應顯示最新 revision
```

**③ 驗表真的在**:

```bash
sudo docker exec cats-inbox-pg psql -U cats_inbox -d cats_inbox -c '\dt'
# 期望看到:app_user / user_role / message / announcement / announcement_read
#           + alembic_version
```

**④ 退版(帶 migration 的版本出問題時)**(T22;RCB 實測):

1. **先只換回上一版的映像** —— `0003` 這類「只加表」的 migration,舊程式不讀新表,**不需要 downgrade**:
   照 §4 把 compose 的映像 tag 改回上一版、`pull`、`up -d`、gateway reload。資料不動。
2. 只有資料本身被改壞時,才從備份還原(🔴 破壞性:會以備份**覆蓋**正式庫,動手前先再跑一次 `backup.sh` 留下現狀):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox

```bash
sudo /opt/cats-inbox/ops/backup.sh
sudo docker compose -f /opt/cats-inbox/docker-compose.yml stop cats-inbox-api
sudo docker exec -i cats-inbox-pg pg_restore -U cats_inbox -d cats_inbox --clean --if-exists --no-owner < 備份檔完整路徑
sudo docker compose -f /opt/cats-inbox/docker-compose.yml start cats-inbox-api
```

⚠ `備份檔完整路徑` 換成 `/opt/cats-inbox/backups/` 底下要還原的那一份;`-i` 不能少(少了 pg_restore 讀到空輸入、**靜默什麼都沒做**,T11b 指令稿 v1.13 記過)。

🔴 **沒有新 migration 的版本跳過本節。** 判斷方式:`alembic current` 的輸出
已經等於 `alembic heads`。

---

## 5. 發版前一分鐘檢查(第八條6)

| # | 檢查 | 不做的後果 |
|---|---|---|
| 1 | `__version__` 與 compose 的 tag 都改成本版了 | 部署舊映像而 health 回報舊版本,**看起來完全一致** |
| 2 | 測試全綠,且 migration 那 13 項**不是 skipped** | 「93 passed」與「全部跑過」在輸出上長得一樣 |
| 3 | 有 migration 的版本已本機 up→down→up | 回滾時才發現 downgrade 是空的 |
| 4 | Release 四段都寫了,且未跑過的如實標未跑過 | 讀的人拿它當現況,而它看起來很完整 |
| 5 | Actions 額度還夠 | 打了 tag 才發現建不出來,而 tag 不能重發 |
| 6 | 🔴 **Release 頁真的建出來了**(不是「內容寫好了」而是**頁面存在**)| **裸 tag 的狀態會持續**,而第八條1 明訂不得只推裸 tag。⚠ 2026-08-27 實測發生過一次:tag 推成功、CI 綠、映像上了 GHCR,而 Release 頁不存在(API 查回 404)—— 查法:`https://github.com/fttp0165/Cats_inbox/releases/tag/vX.Y.Z` 打不開就是沒建 |
| 7 | 🔴 **`release-image` 綠,且 GHCR `tags/list` 真的有本版**(第 2 節那段 curl)| **Release 頁存在不等於發版成功。** ⚠ 2026-10-14 `v0.1.2`:Release 頁四段齊,而 Target 預設落在 repo 預設分支,tag 指到常數仍是 `0.1.1` 的舊 commit,`release-image` 第一道檢查失敗、沒有映像 —— **28 天沒人發現**。建 Release 時 Target 一律手選開發分支,並對照 tag 指向的 commit 短碼。🔴 **`v0.1.3` 手選了照樣錯** —— 改為 tag 一律由命令列 `git tag -a vX.Y.Z <commit>` 指定 commit 推上,Release 頁只選既有 tag |

---

## 6. 管理員被鎖在門外(T20 起)

**症狀:** 角色後台 `/inbox/admin/users` 對所有人都是 403,沒有任何人還有 `admin`。
**為什麼重新登入救不回來:** bootstrap 清單走的 `grant_role` **刻意不復活**已停用的角色(否則停用在任何自動路徑上都無效)。
**T20 起的防線:** 介面已擋「停用自己的 admin」;這一節處理介面擋不到的情況(直接改庫、舊版留下的狀態)。
⚠ 救回工具 `tools/grant_admin.py` **自 `0.1.5` 起**才在映像裡(T20 把 `tools/` 帶進映像)。

1. 🔴 先備份(憲法附則:動正式庫前必先備份)—— `ops/backup.sh`(T22)。
2. 先 dry-run 看會做什麼,再實際執行。`貼sub` 換成要救回的那個人的完整 sub(他在待開通頁或頁尾 title 看得到):

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-inbox

```bash
sudo docker exec cats-inbox-api python3 tools/grant_admin.py --sub 貼sub --dry-run
sudo docker exec cats-inbox-api python3 tools/grant_admin.py --sub 貼sub
```

3. 成功時印 `✅ … 的 admin 已啟用(變更 1 列…)`;**查無此人**表示 sub 打錯或對方從沒登入過 —— 工具不會憑空建出一個管理員。
4. 請那個人**重新整理**後台頁(角色每次請求都查資料庫,不必重新登入)。

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.16 | 2026-12-09 | Benny | §4.0 記下現行 SMTP 設定的形狀(port 25、不認證、不加密、寄件位址;主機只寫「與 portal `idp/.env` 同值」,位址照舊不進 repo)與 VM 上的對照指令(**Q-20261209-1344-1** 選 A) |
| v1.15 | 2026-12-04 | Benny | **新增 §4.0「本版新增的 `.env` 變數」**(T35e):`0.3.0` 的四個 `INBOX_SMTP_*`、不填的後果、以啟動 log `email_config` 驗形狀、以「自己實際收到」驗寄得到、關掉寄信的方法。值只寫在 VM 上 |
| v1.14 | 2026-12-03 | Benny | **§1 ② 新增第三個檔 `app/whats_new.py`**(T34):改版號常數時同批寫這一版給使用者看的更新說明;忘了寫由 `test_current_version_has_whats_new_entry` 擋 |
| v1.13 | 2026-12-03 | Benny | **§3 新增:Release 的 title 與 content 先寫成 `docs/releases/cats-inbox_vX.Y.Z_Release內容.md` 進版控**(Benny 2026-12-03「以後都放在 github docs/ 下」)。原本只寫在 dev-log 與 session 的暫存檔,使用者在 GitHub 上找不到;`v0.1.7` 起適用 |
| v1.12 | 2026-12-03 | Benny | **§4 兩處錯誤更正**(D06 收尾 / 計畫書 S5;2026-12-02 換 `0.1.4` 時實際繞過):①`sed 's|cats-inbox-api:.*|…|'` 會連 `proxy_pass` 那行註解一起改,且 T24 起 compose 本身會變 → 改為**整份從 tag 抓**(先備份舊檔、`-f` 絕對路徑);②`curl http://127.0.0.1:8080/…` 從主機打不到(容器只 expose)→ 改為經 gateway 驗。另加「有 migration 的版本先做 §4.1 ①」的順序提示 |
| v1.11 | 2026-12-03 | Benny | **§4.1 改用備份腳本與還原演練**(T22):①「先備份」由手動 `pg_dump` 到家目錄的明文 SQL 改為 `ops/backup.sh`(600、保留 14 份、驗可讀)+ `ops/restore-drill.sh`(一次性容器、逐表比對),**演練不一致不跑 migration**;新增排程(cron,台北 03:17)與 ④ 退版(只加表的 migration 換回舊映像即可;資料壞才從備份覆蓋) |
| v1.10 | 2026-12-03 | Benny | **新增 §6「管理員被鎖在門外」**(T20):救回工具 `tools/grant_admin.py`(先 dry-run、對象須已存在、印出變更數);bootstrap 清單救不回被停用的 admin 的原因寫明 |
| v1.9 | 2026-11-27 | Benny | **§2 補 D07 之後的兩條規矩**。①「要不要把發版基準併回」原標待決,Benny 2026-11-27 回「併」,兩條工作分支已併回預設分支 —— **預設值是對的,比提醒人改預設值可靠**(v1.8 的處置是「tag 一律由命令列指定 commit」,有效但仍靠人記得)。②🔴 **版本號相同不代表內容相同**:一致性檢查只比版本號,而同一個常數可以出現在好幾個 commit 上;整併後若頂端仍是 `0.1.4`,從 UI 發 `v0.1.4` 會**通過**檢查並建出帶 migration `0003` 的映像,而備好的說明寫「無 migration」。新增打 tag 之後的兩行驗證:`git rev-list -n1 <tag>` 對 commit、`git ls-tree <tag> alembic/versions/` 對 migration |
| v1.8 | 2026-11-11 | Benny | **§5 第 7 項加嚴:tag 一律由命令列指定 commit**。`v0.1.3` 在 UI 上「手選 Target」的提醒下照樣落在預設分支,第二次證明那一格不能靠人記得 |
| v1.7 | 2026-11-11 | Benny | **§5 新增第 7 項:驗映像真的在 GHCR**。`v0.1.2` 的 Release 頁存在、四段齊,而 tag 指到預設分支上的舊 commit,建置在一致性檢查失敗、沒有映像,28 天沒人發現 —— 第 6 項只驗頁面存在,擋不住這一種 |
| v1.6 | 2026-10-14 | Benny | **§0 後兩列 ⏳ → ✅**(D06;第二條5):VM 部署 2026-08-29、gateway 路由 2026-10-08 早就完成,SOP 停在 08-29 的狀態 46 天。§2 補一段**tag 實際打在開發分支**的事實(`v0.1.0`/`v0.1.1` 皆然,`main` 停在 PR #1),並明寫「改回 main」是待決、「分支 main」字樣先不改;§4 導言改「本節自 `v0.1.2` 起第一次使用」並補**換版 = 所有人登出一次**(session 在記憶體裡)|
| v1.5 | 2026-08-29 | Benny | **§3 補一段:「CI 綠燈」自 T05b 起才包含那 13 項**(第二條5)。在那之前 `ci.yml` 沒有 PostgreSQL,`test_migration.py`+`test_schema.py` 共 13 支在 CI 上**整批 skip** ——於是本 SOP 要求寫進 Release 頁的「**CI 綠燈狀態**」與「全部測試跑過」是**兩件事**,而 §1 第 ③ 步(要起本機 PG)才是讓它們合起來的那一步、**且靠人記得**。現在 CI 有 `postgres:15.8-alpine`(與 VM 同一個 tag),兩件事合而為一。⚠ 並標明 `v0.1.0`/`v0.1.1` 兩份 Release 頁的「247 項全綠」**當時為真**,而那 13 項是靠人在本機起 PG 才跑到的 —— 已發布的頁面不改(歷史紀錄) |
| v1.4 | 2026-08-27 | Benny | **§0 前兩列更新為兩次實測**:三道一致性檢查已跑過 `#1`(79 秒)與 `#2`(60 秒);映像**已推兩版** `0.1.0` 與 `0.1.1`,`tags/list` 回 `["0.1.0","0.1.1"]` **無 `latest`**。⚠ 順帶記一個 SOP 本身的教訓(已落到 `T11b上線指令稿` v1.3):第 2 節「打 tag」與第 3 節「寫 Release」**是兩節**,而走本機路徑的人推完 tag 就會停 —— **裸 tag 的狀態會持續**,而第八條1 明訂不得只推裸 tag。2026-08-27 實測發生過一次 |
| v1.3 | 2026-08-27 | Benny | **新增 §4.1「migration 在哪裡下」(T10d)**。🔴 本節補的是一個**沒有地方可以下那行指令**的缺口:`0.1.0` 的 `Dockerfile` 只 `COPY app/`,映像裡**沒有 `alembic.ini` 也沒有 `alembic/versions/`**,而 `0.1.0` 的 Release 頁卻明寫「要跑 migration:是 —— `alembic upgrade head`」;應用又刻意不做 `create_all()`、平台紅線禁止在正式機 build —— **三份文件都對,而照 Release 頁做不到**。`0.1.1` 起映像自帶 migration 腳本,本節才成立。三步:先 `pg_dump` 備份(共通紅線,不因「這次沒資料」而豁免)→ `docker exec … alembic upgrade head` → `psql -c '\\dt'` 驗五張表真的在。⚠ 症狀難查的理由一併寫進去:健康檢查刻意不查 DB,所以容器正常啟動、health 200、gateway 套用成功,**第一個真人打開收件匣時才 500** |
| v1.2 | 2026-08-26 | Benny | **首次發版實測回寫(D03)**。§0 前兩列 ⏳ → ✅:`release-image #1`(run `32963503452`)**79 秒全過**、映像 `ghcr.io/fttp0165/cats-inbox-api:0.1.0` 已在 GHCR(digest `sha256:90d5a6f9…`);🔴 **後兩列仍然是 ⏳**(VM 部署、gateway 路由),節標題由「現在還沒真的跑過哪些步驟」改為「哪些真的跑過了、哪些還沒」並要求**逐列標狀態不留空白**(空白會被讀成「應該沒問題」)。§2 新增**離開 GitHub 才驗得到的兩件事**與可直接貼的匿名 curl:①有沒有誤推 `latest`(workflow success 不會告訴你,v0.1.0 實測 `{"tags":["0.1.0"]}`)②別人拉不拉得到。§4 新增 ✅ **VM 端不需要 `docker login`**(匿名 manifest 回 200)—— 🔴 這件事值得專門驗一次,因為 **GHCR 新套件預設 private**,而 private 的症狀是 `docker compose pull` 回 `unauthorized`,出現時機與 `manifest unknown` 一模一樣(低峰窗口、gateway 等著 reload),而「要先 login」當時不在任何部署文件裡 |
| v1.1 | 2026-08-26 | Benny | **改用憲法 v1.5 的新指令位置格式**(D02)。五處指令區塊由 `【機器】【路徑】【專案】` 改為 `> 🖥️ 在哪執行` 引言;🔴 §1 原本把要改的檔藏在指令裡(`$EDITOR app/__init__.py`)—— 現在改成**兩行 `📄 編輯哪個檔` 明列完整路徑**,因為相對路徑要讀的人自己推,而推錯不會有錯誤訊息(改到另一個 repo 裡同名的檔,測試照樣綠);§4 的 gateway reload 改用**第九條13 的 `🏷️ 動到誰的東西`** —— 那個指令的工作目錄根本不重要,而動的是 portal 擁有的全 VM 唯一入口 |
| v1.0 | 2026-08-25 | Benny | 初版(T10c)。把憲法第八條變成可照做的五節:發版前(改**兩個**檔案的版本號、跑含 PG 的全測試、migration 雙向演練)、打 tag(workflow 自動驗三道一致性)、寫 Release(四段模板逐段給例)、VM 換版(🔴 兩段指令分屬**兩個 repo 兩個目錄**,後者動的是全 VM 唯一的 gateway)、發版前一分鐘五項檢查。🔴 §0 誠實列出**目前還沒真的跑過**的四個步驟(workflow 沒在真 Actions 上跑過、映像從未推過、VM 目錄還不存在、gateway 路由未提 PR)——第一次發版就是這份 SOP 的第一次演練,故第 1 步是「確認額度」而不是「打 tag」 |
