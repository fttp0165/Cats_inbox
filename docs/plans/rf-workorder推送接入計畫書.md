# rf-workorder 推送接入計畫書(T14b 第一個來源)

**建立日期:** 2026-12-10 07:00
**最後更新:** 2026-12-10 07:02
**版本:** v1.1
**對應任務:** T14b(cats-inbox);rf-workorder 端任務編號由該 repo 依其憲法另立
**對應問題:** Q-20261210-0654(用現成推送 API)、Q-20261210-0658(第一個來源 = rf-workorder)、Q-20261210-0700(本計畫書核不核可)
**狀態:** ✅ **2026-12-10 核可**(**Q-20261210-0700** 選 A,§8 全採建議值)

---

## 1. 目標

rf-workorder 的委託單**輪到某人簽、被退回、核准完成**時,用 cats-inbox 現成的推送 API(`POST /inbox/api/v1/notifications`,T14a)把一則系統通知送進那個人的站內信,
收件匣與浮動窗的未讀紅點就會出現,點「前往處理」回到 rf-workorder 那張單。

**cats-inbox 不寫新程式。** 推送 API、來源登記後台、接入指南(`docs/來源接入指南.md` v1.1)都在 T14a 做完、已在正式站;
這次要做的是 T14b:第一張憑證、登記、rf-workorder 端呼叫、冒煙。

## 2. 事件與收件人(DI-4 事件清單)

依 rf-workorder `backend/app/services/approval.py` 的 `submit` / `decide`(2026-12-10 讀 main `e145553`):

| # | 事件(rf-workorder 程式位置) | 收件人 | `X-User-Id`(觸發者) | 主旨(例) |
|---|---|---|---|---|
| E1 | 送審成功,進入第一個待簽關卡(`submit`) | 該關的簽核者:角色 = `approval_step.role_code`、且營運處符合(與審查台同一支 `awaiting_my_signature` 條件) | 送審的人 | 「委託單 #123 待你簽核」 |
| E2 | 某關核准、推進到下一關(`decide` approve 且還有關卡) | 下一關的簽核者(同 E1 規則) | 簽這一關的人 | 「委託單 #123 待你簽核」 |
| E3 | 退回(`decide` return) | 填單人 | 退回的人 | 「委託單 #123 已退回」 |
| E4 | 末關核准(整張單 approved) | 填單人 | 簽末關的人 | 「委託單 #123 已核准」 |

- 一次呼叫只推一個人:E1 / E2 的簽核者有幾位就呼叫幾次(接入指南 §3.2)。
- **觸發者本人不推給自己**(例:填單人自己就是下一關簽核者)。
- 「填單人」以 rf-workorder 自己的紀錄為準(建單的稽核紀錄 `wo.create` 的 user);由 rf-workorder 端計畫書確認欄位。

## 3. 每一則的內容

| 欄位 | 值 | 理由 |
|---|---|---|
| `subject` | `委託單 #<id> 待你簽核` / `已退回` / `已核准` | 只帶單號 |
| `body` | 一句話 + 表單類型(RAD / TH …);退回時**不附退回意見** | 🔴 **不帶客戶名稱、專案號、退回意見**:rf-workorder 的客戶資料有自己的紅線,站內信不是它的資料庫;要看細節點連結回 rf-workorder 看(那邊有權限檢查) |
| `action_url` | `/rfwo/…/wo/<id>`(確切路徑由 rf-workorder 端依其前端路由定) | 同站相對路徑,符合 cats-inbox A.3 `action_url` 紅線 |
| `Idempotency-Key` | `rfwo:<事件>:<approval_id>:<step_no>:<收件人 sub>`(例 `rfwo:e2:881:2:0b5a…`) | 用事件本身的識別組成:重送不會重複、不同事件不撞 key(接入指南 §3.1) |

## 4. 兩邊各做什麼

| 步 | 誰 | 做什麼 | 產出 |
|---|---|---|---|
| ① | Benny | 核可本計畫書(**Q-20261210-0700**) | — |
| ② | portal(Benny 在 Keycloak 操作或走 portal PR) | 依契約 §11 建 `rf-workorder-sa`(client_credentials),掛 optional scope `notification:push` | client_id + secret,🔴 **只走安全管道**,不進聊天、git、issue、CI log |
| ③ | cats-inbox 管理員 | `/inbox/admin/sources` 登記 `azp = rf-workorder-sa`,標籤「RF 委託單」 | 來源登記 |
| ④ | rf-workorder(Claude 在該 repo 開分支 + PR,依**它自己的憲法**:`Docs/` 計畫段、TDD、`bash scripts/ci-local.sh` 讀退出碼) | 取 token(快取到過期前)、E1–E4 在**交易提交之後**背景推送、失敗照接入指南 §5 重試、**推送失敗不得影響簽核**(只寫一行警告) | rf-workorder PR |
| ⑤ | rf-workorder 部署 | `.env` 新增 client_id / secret / token 端點 / 推送位址(內部位址 `http://cats-inbox-api:8080/…`);換版 | — |
| ⑥ | 雙方 | 接入指南 §7 冒煙:201、收件匣看得到、標籤正確、同 key 重送 200、雙方 log 的 key 對得上 | T14b dev-log |

⚠ 順序:③ 沒做之前,②的 token 就算正確也是 **403 `source_not_registered`**(預期中,不是 bug)。

## 5. 對現有資料的影響

- **cats-inbox:** 🟢 不動 schema、無 migration;`source_app` 多一列(後台登記)、`message` 開始有系統通知、`push_receipt` 開始有去重紀錄 —— 都是既有表的正常寫入。
- **rf-workorder:** 由該 repo 計畫書標;預期 🟢(只加設定與背景呼叫,不加欄位)。

## 6. 驗收標準

1. 正式站上 E1–E4 各實際觸發一次,收件人站內信都看得到,來源標籤「RF 委託單」,點「前往處理」打開那張單。
2. 同一事件重送 → cats-inbox 回 200 回放,收件匣只有一則。
3. cats-inbox 暫停時簽核照常完成,rf-workorder log 有一行推送失敗警告。
4. 兩邊 log 都**不含**主旨與內文(cats-inbox A.3:log 只記 id、sub、事件類型)。

## 7. 回滾方式

rf-workorder 端:`.env` 拿掉推送設定 = 不推(程式在沒設定時一律不推,由該 repo 測試釘住);或退版。
cats-inbox 端:後台停用 `rf-workorder-sa` 這個來源 → 之後的推送一律 403,已送出的通知照留。

## 8. 核可事項(**Q-20261210-0700** 選 A,2026-12-10)

| # | 問題 | 定案 |
|---|---|---|
| ① | 事件範圍 | E1–E4 四種(輪到你簽、退回、核准);不推「草稿存檔」「被複製」這類沒人需要動作的事件 |
| ② | 內容 | 只帶單號與表單類型,**不帶客戶名稱、專案號、退回意見** |
| ③ | 觸發者是不是也收 | 不收自己觸發的 |
| ④ | 推送失敗 | 不影響簽核;重試 2 次後放棄、寫警告,不補送 |
| ⑤ | client 名稱與標籤 | `rf-workorder-sa` / 「RF 委託單」 |

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.1 | 2026-12-10 | Benny | 核可:§8 全採建議值(**Q-20261210-0700** 選 A) |
| v1.0 | 2026-12-10 | Claude | 初版(**Q-20261210-0658** 選 A;待核可 **Q-20261210-0700**) |
