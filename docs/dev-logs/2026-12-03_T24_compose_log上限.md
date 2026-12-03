# T24 — compose 兩個 service 加 log 大小上限

**建立日期:** 2026-12-03 09:05
**最後更新:** 2026-12-03 09:05
**版本:** v1.0
**對應任務:** **T24**(O1 優化批次 1;計畫書 S9a;稽核 SDP-04、SIS-06)

---

## 計畫(動工前寫,第二條2)

### 現況

`docker-compose.yml` 的 `cats-inbox-api` 與 `cats-inbox-pg` 都沒有 `logging` 設定 → Docker 預設 `json-file` 驅動**不設上限**。
VM 的磁碟與 PLM / AES_KEY 正式站共用:本服務的 log 無限長大,壞的是別人(本服務健康檢查照樣綠)。

### 目標

兩個 service 都加:

```yaml
logging:
  driver: json-file
  options: { max-size: "10m", max-file: "5" }
```

每個容器最多 50 MB。數字取平台常見值;本服務 log 是單行 JSON、量小,10m × 5 足夠追幾天的事件。

### 影響範圍

`docker-compose.yml`、`tests/test_skeleton.py`(+1 參數化測試)、任務表、進度表。

### 對現有資料的影響

🟢 **不動**。只改容器 log 的保留方式。⚠ **VM 上的 compose 是另一份檔案**(部署目錄 `/opt/cats-inbox`,換版時只改映像 tag),
**本變更不會自己到 VM** —— 下一版換版時要一併帶過去(寫進 `0.1.5` Release 的「部署注意」)。套用要 `up -d` 重建容器才生效。

### 驗收標準

1. 紅測試:兩個 service 各自必須有 `logging.options.max-size` 與 `max-file`。
2. `docker compose config` 能解析(本環境無 docker daemon 時以 YAML 解析代替,並記明)。

### 回滾方式

`git revert`。

---

## 結果

(完工後補)

---

## 版本歷史

| 版本 | 日期 | 修改人 | 摘要 |
|---|---|---|---|
| v1.0 | 2026-12-03 | Benny | 計畫段(動工前) |
