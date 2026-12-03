#!/usr/bin/env bash
# =============================================================================
# cats-inbox 資料庫備份(T22)
#
# 用法(在 Cats VM 上;不必先 cd,腳本不依賴工作目錄):
#   sudo /opt/cats-inbox/ops/backup.sh
#
# 做什麼:
#   1. 經 `docker exec cats-inbox-pg pg_dump -Fc` 匯出整個資料庫(自訂格式,可選擇性還原、已壓縮);
#   2. 先寫成 `.partial`,**確認檔案可讀**(`pg_restore -l`)才改名成正式檔名 ——
#      半截的檔案不會被當成備份,也不會被保留策略留下而把好的擠掉;
#   3. 只保留最新 KEEP 份(預設 14)。
#
# 🔴 為什麼要有這支,而不是 SOP 裡那行手動 pg_dump:
#   那一行寫到**家目錄的明文 SQL**,權限跟著 umask、沒有保留上限、沒有人驗過能不能還原;
#   而下一版 `0.1.5` 要跑第一支線上 migration `0003`。憲法附則:動資料庫前必先備份。
#   能不能還原由 `ops/restore-drill.sh` 驗 —— **沒演練過的備份等於沒有備份**。
# 🔴 umask 077:備份檔是全部訊息與公告的原文,只給 root 讀(600)。
#
# 環境變數(都有預設值;一般不必設):
#   DEPLOY_DIR=/opt/cats-inbox   BACKUP_DIR=$DEPLOY_DIR/backups   KEEP=14
#   PG_CONTAINER=cats-inbox-pg   MODE=docker
#   MODE=local 只給測試用:對本機 PostgreSQL(PGHOST / PGPORT)直接跑,需設 PGDB / PGUSER_NAME。
# =============================================================================
set -euo pipefail
umask 077

DEPLOY_DIR="${DEPLOY_DIR:-/opt/cats-inbox}"
BACKUP_DIR="${BACKUP_DIR:-$DEPLOY_DIR/backups}"
KEEP="${KEEP:-14}"
PG_CONTAINER="${PG_CONTAINER:-cats-inbox-pg}"
MODE="${MODE:-docker}"

# ── 資料庫名與帳號:docker 模式從部署目錄的 .env 讀(只用 grep 取值,不 source —— 不執行 .env 的內容)──
env_value() {
  # 參數: 變數名;回傳: .env 裡該變數的值(去掉引號);找不到回空字串
  grep -E "^$1=" "$DEPLOY_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'" || true
}
if [ "$MODE" = "docker" ]; then
  DB="${PGDB:-$(env_value POSTGRES_DB)}"
  USER_NAME="${PGUSER_NAME:-$(env_value POSTGRES_USER)}"
else
  DB="${PGDB:?MODE=local 需設 PGDB}"
  USER_NAME="${PGUSER_NAME:?MODE=local 需設 PGUSER_NAME}"
fi
[ -n "$DB" ] && [ -n "$USER_NAME" ] || { echo "❌ 讀不到 POSTGRES_DB / POSTGRES_USER($DEPLOY_DIR/.env)"; exit 1; }

dump_to_stdout() {
  if [ "$MODE" = "docker" ]; then
    docker exec "$PG_CONTAINER" pg_dump -U "$USER_NAME" -d "$DB" -Fc
  else
    pg_dump -U "$USER_NAME" -d "$DB" -Fc
  fi
}
list_dump() {
  # 參數: 備份檔路徑;輸出: pg_restore 的目錄清單(讀得出來才算備份成功)
  if [ "$MODE" = "docker" ]; then
    # 🔴 `-i`:經 stdin 把檔案餵進容器;少了它 pg_restore 讀到空輸入(T11b 指令稿 v1.13 記過同一個坑)
    docker exec -i "$PG_CONTAINER" pg_restore -l < "$1"
  else
    pg_restore -l "$1"
  fi
}

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FINAL="$BACKUP_DIR/cats_inbox_${STAMP}.dump"
PARTIAL="$FINAL.partial"
trap 'rm -f "$PARTIAL"' EXIT

dump_to_stdout > "$PARTIAL"
[ -s "$PARTIAL" ] || { echo "❌ 備份檔是空的:$PARTIAL"; exit 1; }
TABLES="$(list_dump "$PARTIAL" | grep -c ' TABLE DATA ' || true)"
[ "$TABLES" -gt 0 ] || { echo "❌ 備份檔讀不出任何資料表(pg_restore -l):$PARTIAL"; exit 1; }
mv "$PARTIAL" "$FINAL"
trap - EXIT

# ── 保留最新 KEEP 份(只動本腳本產生的檔名,不碰目錄裡其他東西)──
ls -1t "$BACKUP_DIR"/cats_inbox_*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
  rm -f -- "$old"
done

SIZE="$(stat -c %s "$FINAL")"
KEPT="$(ls -1 "$BACKUP_DIR"/cats_inbox_*.dump | wc -l)"
echo "✅ 備份完成:$FINAL($SIZE bytes,$TABLES 張表的資料;目錄內共 $KEPT 份,保留上限 $KEEP)"
