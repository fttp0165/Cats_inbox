# Keycloak master 管理員重設 + 建 `rf-workorder-sa` 指令稿(可貼版)

**建立日期:** 2026-12-10 11:39
**最後更新:** 2026-12-10 11:39
**版本:** v1.0
**對應問題:** Q-20261210-1136(Keycloak master 管理員 `admin` 以初始密碼登不進,T14b 建不了 client → 選 B)、Q-20261210-0700(rf-workorder 推送接入計畫書核可)
**收件方:** cats-portal(Keycloak 的擁有者)—— 本稿同時是給 portal 的函:**動的全是 portal 的東西**,由 Benny 以 portal 擁有者身分在維護時段執行
**權威依據:** Keycloak 26 文件〈Bootstrapping and recovering an admin account〉(`kc.sh bootstrap-admin`)、SSO 契約 §11(S2S client)、本 repo `docs/來源接入指南.md` §1 ②

> 🔴 **這份稿沒有被執行過。** 執行中發現與稿不符,依第二條5 回寫本稿並升版。
> 🔴 **只有 C 段會讓全平台 SSO 暫停**(約 5–10 分鐘);A、B 段只讀或只備份,任何時間都可以做。

---

## 為什麼要做

- 要建 S2S client `rf-workorder-sa`(T14b),需要 Keycloak 管理權限。
- `admin`(master realm)用 `/opt/cats-portal/idp/.env` 的 `KC_BOOTSTRAP_ADMIN_PASSWORD` **登不進**:那個值只在 Keycloak 第一次建立時生效,之後密碼被改過。
- Benny 自己的 SSO 帳號進 `sporton` 管理頁 → 「You do not have permission」(2026-12-10 實測)。
- 所以照 Keycloak 官方的復原做法:**停 Keycloak → `kc.sh bootstrap-admin user` 建一個臨時管理員 → 起 Keycloak → 用臨時管理員重設 `admin` 密碼 → 刪掉臨時管理員**。

## 對現有資料的影響

🟡 **寫入 Keycloak 資料庫**(`keycloak-db`):新增一個臨時使用者(做完即刪)、改 `admin` 的密碼、新增 client `rf-workorder-sa`。
**不動** `sporton` realm 的任何使用者、其他 client、角色。B 段先做完整備份(附則:動資料庫前必先備份)。

| 段 | 內容 | 會暫停 SSO? | 估時 |
|---|---|---|---|
| **A** | 確認前置(只讀) | ❌ | 5 分 |
| **B** | 備份 `keycloak-db` | ❌ | 3 分 |
| **C** | 停 Keycloak → 建臨時管理員 → 起 Keycloak → gateway reload | 🔴 **是**,全平台登不進 | 5–10 分 |
| **D** | 管理頁:重設 `admin` 密碼、刪臨時管理員 | ❌ | 5 分 |
| **E** | 管理頁:建 `rf-workorder-sa`、掛 `notification:push` | ❌ | 5 分 |

---

## A 段:確認前置(只讀,任何時間)

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-portal/idp
> 🏷️ **動到誰的東西:** cats-portal(只讀)

```bash
cd /opt/cats-portal/idp
sudo docker inspect keycloak --format '{{index .Config.Labels "com.docker.compose.service"}} | {{index .Config.Labels "com.docker.compose.project.config_files"}} | {{.Config.Image}} | {{json .Config.Cmd}}'
```

應看到四段,用 `|` 隔開。把它們記下來,後面要用:

| 段 | 意思 | 後面怎麼用 |
|---|---|---|
| ① 服務名 | compose 裡的服務名(多半是 `keycloak`) | C 段的 `SVC=` |
| ② compose 檔 | 完整路徑 | C 段的 `CF=` |
| ③ 映像 | 例 `quay.io/keycloak/keycloak:26.x` | 🔴 **主版本要 ≥ 26**;< 26 沒有 `bootstrap-admin`,停在這裡 |
| ④ 啟動參數 | 例 `["start","--optimized"]` | **含 `--optimized`** → C 段的 `OPT=--optimized`;不含 → `OPT=` 留空 |

---

## B 段:備份 `keycloak-db`(任何時間)

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-portal/idp
> 🏷️ **動到誰的東西:** cats-portal(只讀資料庫、寫一個備份檔)

```bash
B=/opt/cats-portal/idp/keycloak-db_$(date -u +%Y%m%dT%H%M%SZ).dump
sudo docker exec keycloak-db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' | sudo tee "$B" >/dev/null
sudo ls -l "$B" && sudo cat "$B" | sudo docker exec -i keycloak-db pg_restore --list | head -3
```

✅ 檔案大小 > 0,且 `pg_restore --list` 印出 `; Archive created at …` 開頭的幾行。**沒有就停**,不要進 C 段。

---

## C 段:🔴 維護時段(全平台 SSO 暫停 5–10 分鐘)

開始前先在平台公告或群組說一聲:「SSO 維護,約 10 分鐘內各系統暫時無法登入」。已登入的頁面在這段期間多半照常,**要重新登入的人會失敗**。

### C-1 臨時管理員的密碼放進變數(不進 shell 歷史、不顯示)

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-portal/idp
> 🏷️ **動到誰的東西:** cats-portal

```bash
read -rs -p "臨時管理員密碼(至少 12 字):" KC_TMP_PASS; echo; export KC_TMP_PASS
SVC=keycloak                       # ← A 段 ①
CF=/opt/cats-portal/idp/docker-compose.yml   # ← A 段 ②
OPT=                                # ← A 段 ④ 含 --optimized 就改成 OPT=--optimized
```

### C-2 停 Keycloak(從這裡開始 SSO 暫停)

```bash
sudo docker compose -f "$CF" stop "$SVC"
```

只停 `$SVC`,**不停 `keycloak-db`**(下一步要連它)。

### C-3 建臨時管理員 `tmp-admin`

```bash
sudo --preserve-env=KC_TMP_PASS docker compose -f "$CF" run --rm -e KC_TMP_PASS "$SVC" \
  bootstrap-admin user --username tmp-admin --password:env KC_TMP_PASS $OPT --no-prompt
```

✅ 最後幾行有 `Created temporary admin user with username tmp-admin`(字樣依版本略有不同),退出碼 0。

| 看到的 | 原因 | 修法 |
|---|---|---|
| `Unknown option: '--optimized'` 或 build 相關錯誤 | `OPT` 與映像不符 | `OPT` 改成相反(空 ↔ `--optimized`)再跑 C-3 |
| 連不到資料庫 | `keycloak-db` 沒在跑,或 `run` 沒接到同一個網路 | `sudo docker ps \| grep keycloak-db`;仍不行 → 直接做 C-4 起回 Keycloak,把輸出貼給 Claude |
| `sorry, you are not allowed to preserve the environment` | sudo 規則不准帶環境變數 | 改用 `sudo env KC_TMP_PASS="$KC_TMP_PASS" docker compose …`(其餘參數照舊;密碼會短暫出現在行程清單,做完 C-4 照樣 `unset`) |
| `user already exists` | 之前建過 `tmp-admin` | 改用 `--username tmp-admin2`,D 段刪的也改成它 |

### C-4 起 Keycloak(不論 C-3 成敗都要做)

```bash
sudo docker compose -f "$CF" up -d "$SVC"
unset KC_TMP_PASS
for i in $(seq 1 30); do curl -sk -o /dev/null -w '%{http_code}\n' https://catsapp.sporton.com.tw/auth/realms/sporton/.well-known/openid-configuration | grep -q 200 && { echo UP; break; }; sleep 5; done
```

✅ 印出 `UP`(最多等 150 秒)。

### C-5 gateway reload(SSO 恢復)

> 🖥️ **在哪執行:** Cats VM(ssh 進去)· 工作目錄 /opt/cats-portal
> 🏷️ **動到誰的東西:** cats-portal(全 VM 唯一的 gateway,綁 80/443)

```bash
sudo docker exec portal-gateway nginx -s reload
```

✅ 開 `https://catsapp.sporton.com.tw/inbox/` 能正常登入 → **維護時段結束**,通知大家恢復。

---

## D 段:重設 `admin` 密碼、刪掉臨時管理員(管理頁)

> 🖥️ **在哪執行:** 開發者本機的瀏覽器 · `https://catsapp.sporton.com.tw/auth/admin/`
> 🏷️ **動到誰的東西:** cats-portal(Keycloak master realm)

1. 用 `tmp-admin` + C-1 設的密碼登入(realm 停在 **master**)。上方會有「temporary admin」的黃色提示,正常。
2. 左欄 **Users** → 點 `admin` → **Credentials** 分頁 → **Reset password**:輸入新密碼兩次,**Temporary 關掉** → Save。
3. 右上角登出 → 用 `admin` + 新密碼登入,確認進得去。
4. **Users** → 勾 `tmp-admin` → **Delete**。
5. 🔴 新密碼存進 portal 管理 secret 的地方,**不貼聊天、不進 git**。
   `/opt/cats-portal/idp/.env` 的 `KC_BOOTSTRAP_ADMIN_PASSWORD` 改不改都不影響現有帳號;建議在它上面加一行註解「只在首次建立時生效,現行密碼另存」,免得下一個人再被它誤導。

✅ `admin` 用新密碼登得進,Users 清單裡沒有 `tmp-admin`。

---

## E 段:建 `rf-workorder-sa`(管理頁)

> 🖥️ **在哪執行:** 開發者本機的瀏覽器 · `https://catsapp.sporton.com.tw/auth/admin/`(用 `admin` 登入)
> 🏷️ **動到誰的東西:** cats-portal(Keycloak `sporton` realm)

1. 左上角 realm 切到 **`sporton`**。
2. **Clients** → **Create client**:Client type `OpenID Connect`、Client ID `rf-workorder-sa`、Name `RF 委託單 推送` → Next。
3. **Client authentication = On**、Authorization = Off;Authentication flow **只勾 Service accounts roles** → Next → Save。
4. **Client scopes** 分頁 → **Add client scope** → 勾 `notification:push` → Add 選 **Optional**。
   🔴 清單裡沒有 `notification:push` → 停,回報 Claude(要另外請 portal 建這個 scope 與它的 audience mapper)。
5. **Credentials** 分頁 → 複製 Client secret → 只貼進 `/opt/workorder/.env` 的 `INBOX_CLIENT_SECRET=`。

之後接回 T14b 的 B 段(cats-inbox 後台登記來源)與 C 段(rf-workorder `.env` + token 驗證)。

---

## 退回

- C-3 失敗 → C-4 照做,Keycloak 回到原狀(沒寫入任何東西)。
- D、E 段的動作都可以在管理頁反向操作(刪 client、再重設密碼)。
- 資料庫壞了(極少見):停 `$SVC` → 用 B 段的備份 `pg_restore --clean -d $POSTGRES_DB` 還原 → 起 `$SVC`。這一步動手前先找 Claude 對過指令。

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.0 | 2026-12-10 | Claude | 初版(**Q-20261210-1136** 選 B):A 前置 → B 備份 → C 維護時段建臨時管理員 → D 重設 `admin` → E 建 `rf-workorder-sa` |
