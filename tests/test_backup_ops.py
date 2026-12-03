# -*- coding: utf-8 -*-
"""T22:備份(`ops/backup.sh`)與還原演練(`ops/restore-drill.sh`)。

🔴 硬順序:VM 上第一次備份與演練完成之前,不跑 migration `0003`(憲法附則:動資料庫前先備份並演練)。

兩部分:
  ① 靜態守門 —— 腳本的形狀(權限、半截檔、保留數、演練映像與 compose 同 tag、清容器);
  ② 功能測試 —— 在**丟棄式**本機 PostgreSQL 上以 `MODE=local` 實跑(需 `INBOX_TEST_DB_URL` 與 pg 用戶端,
     缺一即 skip;CI 有 PG 15 服務)。
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import urllib.parse
from pathlib import Path

import pytest

from tests.conftest import ROOT

BACKUP = ROOT / "ops" / "backup.sh"
DRILL = ROOT / "ops" / "restore-drill.sh"


# ═══════════════════════════════════════════════════════════════════
# ① 靜態守門
# ═══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("script", [BACKUP, DRILL], ids=["backup", "drill"])
def test_scripts_are_strict_and_private(script):
    text = script.read_text(encoding="utf-8")
    assert os.access(script, os.X_OK), f"{script.name} 不可執行"
    assert "set -euo pipefail" in text, f"{script.name} 少了 set -euo pipefail(中途失敗會被當成成功)"
    assert "umask 077" in text, f"{script.name} 少了 umask 077(備份是全部訊息原文,只給 root 讀)"


def test_backup_writes_partial_then_renames_and_keeps_14():
    text = BACKUP.read_text(encoding="utf-8")
    assert "pg_dump" in text and "-Fc" in text, "應以自訂格式(-Fc)匯出"
    assert ".partial" in text and re.search(r'mv "\$PARTIAL" "\$FINAL"', text), "應先寫 .partial、驗過才改名"
    assert "pg_restore -l" in text, "應以 pg_restore -l 驗備份檔讀得出來"
    assert re.search(r'KEEP="\$\{KEEP:-14\}"', text), "保留份數預設應為 14(2026-12-03 核可的建議值)"
    assert 'BACKUP_DIR="${BACKUP_DIR:-$DEPLOY_DIR/backups}"' in text
    assert "docker exec -i" in text, "經 stdin 餵檔給容器內的 pg_restore 必須帶 -i"


def test_drill_uses_the_same_pg_image_as_compose_and_cleans_up():
    """演練映像必須與 compose 的 pg 映像**同一個 tag** —— 換了 compose 忘了換這裡,演練的就不是正式那一版。"""
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    pg_image = compose["services"]["cats-inbox-pg"]["image"]
    text = DRILL.read_text(encoding="utf-8")
    m = re.search(r'DRILL_IMAGE="\$\{DRILL_IMAGE:-([^}]+)\}"', text)
    assert m and m.group(1) == pg_image, f"演練映像 {m and m.group(1)} ≠ compose 的 {pg_image}"
    assert "--network none" in text, "演練容器不得接任何網路"
    assert "trap cleanup EXIT" in text and "docker rm -f" in text, "演練容器必須一律被刪掉"


# ═══════════════════════════════════════════════════════════════════
# ② 功能測試(丟棄式本機 PostgreSQL,MODE=local)
# ═══════════════════════════════════════════════════════════════════
_HAVE_PG = bool(os.environ.get("INBOX_TEST_DB_URL")) and all(
    shutil.which(b) for b in ("pg_dump", "pg_restore", "psql", "createdb", "dropdb"))


def _pg_env(tmp_path) -> tuple[dict, str]:
    """由 INBOX_TEST_DB_URL 推出連線參數,建一個本測試專用的資料庫並回傳環境變數。"""
    u = urllib.parse.urlparse(os.environ["INBOX_TEST_DB_URL"].replace("postgresql+psycopg", "postgresql"))
    q = urllib.parse.parse_qs(u.query)
    host = q.get("host", [u.hostname or "localhost"])[0]
    port = q.get("port", [str(u.port or 5432)])[0]
    user = u.username or "cats_inbox"
    db = f"cats_inbox_bk_{os.getpid()}"
    env = {**os.environ, "PGHOST": host, "PGPORT": port, "MODE": "local", "PGDB": db,
           "PGUSER_NAME": user, "BACKUP_DIR": str(tmp_path / "backups"), "DEPLOY_DIR": str(tmp_path)}
    if u.password:
        env["PGPASSWORD"] = u.password
    _use_client_matching_server(env, user)
    subprocess.run(["dropdb", "-U", user, "--if-exists", db], env=env, check=True, capture_output=True)
    subprocess.run(["createdb", "-U", user, db], env=env, check=True, capture_output=True)
    return env, db


def _major(text: str) -> int:
    m = re.search(r"(\d+)", text)
    return int(m.group(1)) if m else 0


def _use_client_matching_server(env: dict, user: str) -> None:
    """讓 pg_dump / pg_restore 的主版本**等於** server 的主版本;做不到就 skip。

    🔴 2026-12-03 CI 實測:runner 的 pg_dump 是 17,資料庫是 15 —— pg_dump 17 會在備份檔裡寫
       `SET transaction_timeout`,PG 15 不認得,`pg_restore` 失敗。正式機不會遇到:腳本在 docker 模式下
       是在 `cats-inbox-pg` 容器**裡面**跑 pg_dump / pg_restore,用戶端與 server 同一版。
       測試照同一個條件跑(用戶端 = server 版本),而不是放寬腳本(例如拿掉 `--exit-on-error`)去遷就測試環境。
    """
    out = subprocess.run(["psql", "-U", user, "-d", "postgres", "-tA", "-c", "show server_version_num"],
                         env=env, capture_output=True, text=True, check=True).stdout.strip()
    server = int(out) // 10000
    cand = Path(f"/usr/lib/postgresql/{server}/bin")
    if (cand / "pg_dump").exists():
        env["PATH"] = f"{cand}:{env.get('PATH', '')}"
    client = _major(subprocess.run(["pg_dump", "--version"], env=env, capture_output=True, text=True).stdout)
    if client != server:
        pytest.skip(f"pg 用戶端主版本 {client} ≠ server {server},且找不到 /usr/lib/postgresql/{server}/bin(正式機在容器內同版,不受影響)")


def _psql(env, sql):
    r = subprocess.run(["psql", "-U", env["PGUSER_NAME"], "-d", env["PGDB"], "-tA", "-c", sql],
                       env=env, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _run(script, env, *args):
    return subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True)


@pytest.mark.skipif(not _HAVE_PG, reason="需要 INBOX_TEST_DB_URL 與 pg 用戶端(pg_dump / pg_restore / psql / createdb / dropdb)")
def test_backup_rotation_permissions_and_drill_round_trip(tmp_path):
    env, db = _pg_env(tmp_path)
    try:
        _psql(env, "create table message (id serial primary key, subject text); "
                   "create table announcement (id serial primary key, title text); "
                   "insert into message (subject) values ('一'),('二'),('三'); "
                   "insert into announcement (title) values ('公告');")
        env["KEEP"] = "2"
        outs = []
        for _ in range(3):
            r = _run(BACKUP, env)
            assert r.returncode == 0, r.stdout + r.stderr
            outs.append(r.stdout)
            import time
            time.sleep(1.1)   # 檔名到秒;避免同一秒覆蓋
        files = sorted((tmp_path / "backups").glob("cats_inbox_*.dump"))
        assert len(files) == 2, f"KEEP=2 應只留 2 份,實際 {len(files)}"
        assert not list((tmp_path / "backups").glob("*.partial")), "留下了 .partial"
        for f in files:
            assert stat.S_IMODE(f.stat().st_mode) == 0o600, f"{f.name} 權限 {oct(f.stat().st_mode)}(應為 600)"
        assert stat.S_IMODE((tmp_path / "backups").stat().st_mode) == 0o700

        r = _run(DRILL, env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "還原演練一致" in r.stdout and "message:3 列" in r.stdout, r.stdout

        # 反向:正式庫多一列之後,拿舊備份演練 → 必須回報不一致(證明比對真的在比)
        _psql(env, "insert into message (subject) values ('四');")
        r = _run(DRILL, env, str(files[-1]))
        assert r.returncode == 1, f"多寫一列之後演練應不一致:{r.stdout}"
        assert "message:正式庫 4 列 / 還原 3 列" in r.stdout, r.stdout

        # 演練庫一律被清掉
        left = subprocess.run(["psql", "-U", env["PGUSER_NAME"], "-d", "postgres", "-tA", "-c",
                               f"select count(*) from pg_database where datname like '{db}_drill_%'"],
                              env=env, capture_output=True, text=True, check=True).stdout.strip()
        assert left == "0", f"演練庫沒有被清掉:{left}"
    finally:
        subprocess.run(["dropdb", "-U", env["PGUSER_NAME"], "--if-exists", db], env=env, capture_output=True)


@pytest.mark.skipif(not _HAVE_PG, reason="需要 INBOX_TEST_DB_URL 與 pg 用戶端")
def test_backup_fails_loudly_on_a_bad_database(tmp_path):
    """資料庫名錯 → 非零結束、不留任何檔案(不得產生一個看起來像備份的空檔)。"""
    env, db = _pg_env(tmp_path)
    try:
        env["PGDB"] = "no_such_database_t22"
        r = _run(BACKUP, env)
        assert r.returncode != 0
        assert not list((tmp_path / "backups").glob("*")), list((tmp_path / "backups").glob("*"))
    finally:
        subprocess.run(["dropdb", "-U", env["PGUSER_NAME"], "--if-exists", db], env=env, capture_output=True)
