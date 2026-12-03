#!/usr/bin/env bash
# =============================================================================
# cats-inbox 還原演練(T22)—— 證明備份「還原得回來」
#
# 用法(在 Cats VM 上):
#   sudo /opt/cats-inbox/ops/restore-drill.sh                 # 演練最新一份
#   sudo /opt/cats-inbox/ops/restore-drill.sh 備份檔完整路徑    # 演練指定那份
#
# 做什麼:
#   1. 起一個**一次性**的 PostgreSQL 容器(與 compose 同一個映像 tag、`--network none`);
#   2. 把備份還原進去;
#   3. 逐表比對列數:演練庫 vs 正式庫;
#   4. **不論成功失敗**都刪掉那個容器(trap)。
#
# 🔴 正式庫只讀不寫:演練寫在一次性容器裡。不在正式的 PG 實例裡建演練庫 ——
#    「建一個 database 再刪掉」也是動到正式實例(憲法附則:動資料庫前先備份、先演練)。
# ⚠ 比對的是「現在的正式庫」:備份之後若有新寫入,列數會不同而回報不一致 ——
#    那時在低峰重跑一次 `backup.sh` + 本腳本即可(收件匣寫入很少,實務上不會一直不一致)。
#
# 環境變數:DEPLOY_DIR=/opt/cats-inbox  BACKUP_DIR=$DEPLOY_DIR/backups  PG_CONTAINER=cats-inbox-pg
#          DRILL_IMAGE=postgres:15.8-alpine(🔴 必須與 docker-compose.yml 的 pg 映像同一個 tag;測試釘住)
#          MODE=docker | local(local 只給測試:演練庫建在本機 server 上,名稱帶 PID,結束即 drop)
# =============================================================================
set -euo pipefail
umask 077

DEPLOY_DIR="${DEPLOY_DIR:-/opt/cats-inbox}"
BACKUP_DIR="${BACKUP_DIR:-$DEPLOY_DIR/backups}"
PG_CONTAINER="${PG_CONTAINER:-cats-inbox-pg}"
DRILL_IMAGE="${DRILL_IMAGE:-postgres:15.8-alpine}"
MODE="${MODE:-docker}"

env_value() {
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

DUMP="${1:-$(ls -1t "$BACKUP_DIR"/cats_inbox_*.dump 2>/dev/null | head -1 || true)}"
[ -n "$DUMP" ] && [ -s "$DUMP" ] || { echo "❌ 找不到備份檔(先跑 ops/backup.sh):${DUMP:-$BACKUP_DIR 是空的}"; exit 1; }

DRILL_NAME="cats-inbox-drill-$$"
DRILL_DB="${DB}_drill_$$"
cleanup() {
  if [ "$MODE" = "docker" ]; then
    docker rm -f "$DRILL_NAME" >/dev/null 2>&1 || true
  else
    dropdb -U "$USER_NAME" --if-exists "$DRILL_DB" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# ── 1. 準備演練目標 ──
if [ "$MODE" = "docker" ]; then
  # 🔴 --network none:演練容器不接任何網路(它只需要被 docker exec)
  docker run -d --name "$DRILL_NAME" --network none \
    -e POSTGRES_USER="$USER_NAME" -e POSTGRES_DB="$DB" \
    -e POSTGRES_PASSWORD="drill-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')" \
    "$DRILL_IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    # 官方映像初始化時會先起一個臨時 server 再重啟;兩次都 ready 才算數
    docker exec "$DRILL_NAME" pg_isready -U "$USER_NAME" -d "$DB" >/dev/null 2>&1 \
      && docker exec "$DRILL_NAME" psql -U "$USER_NAME" -d "$DB" -tAc 'select 1' >/dev/null 2>&1 && break
    sleep 1
  done
  drill_psql() { docker exec "$DRILL_NAME" psql -U "$USER_NAME" -d "$DB" -tA -c "$1"; }
  live_psql()  { docker exec "$PG_CONTAINER" psql -U "$USER_NAME" -d "$DB" -tA -c "$1"; }
  docker exec -i "$DRILL_NAME" pg_restore -U "$USER_NAME" -d "$DB" --no-owner --exit-on-error < "$DUMP"
else
  createdb -U "$USER_NAME" "$DRILL_DB"
  drill_psql() { psql -U "$USER_NAME" -d "$DRILL_DB" -tA -c "$1"; }
  live_psql()  { psql -U "$USER_NAME" -d "$DB" -tA -c "$1"; }
  pg_restore -U "$USER_NAME" -d "$DRILL_DB" --no-owner --exit-on-error "$DUMP"
fi

# ── 2. 逐表比對列數 ──
TABLES="$(live_psql "select tablename from pg_tables where schemaname='public' order by 1")"
[ -n "$TABLES" ] || { echo "❌ 正式庫讀不到任何資料表"; exit 1; }
mismatch=0
n=0
for t in $TABLES; do
  live="$(live_psql "select count(*) from \"$t\"")"
  drill="$(drill_psql "select count(*) from \"$t\"" 2>/dev/null || echo '缺表')"
  n=$((n + 1))
  if [ "$live" != "$drill" ]; then
    echo "  ❌ $t:正式庫 $live 列 / 還原 $drill 列"
    mismatch=1
  else
    echo "  ✅ $t:$live 列"
  fi
done

if [ "$mismatch" -ne 0 ]; then
  echo "❌ 還原演練不一致($DUMP)。若備份之後有新寫入,低峰時重跑 backup.sh 再演練;仍不一致就不要跑 migration。"
  exit 1
fi
echo "✅ 還原演練一致:$DUMP($n 張表,逐表列數相同)"
