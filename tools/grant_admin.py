#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""救回管理員:把某個 sub 的 `admin` 角色明確啟用(T20)。

用途: 後台沒有任何人進得去時(例如唯一的管理員停用了自己的 admin —— T20 起介面已擋,
      但直接改庫、或舊版留下的狀態仍可能發生),不必對正式庫手寫 SQL。
副作用: **INSERT 或 UPDATE 一列 `user_role`**(`admin` 角色設為啟用)。不動其他角色、不動使用者。

用法(在容器內;`INBOX_DB_URL` 已在容器環境變數裡):
    python3 tools/grant_admin.py --sub 某人的sub
    python3 tools/grant_admin.py --sub 某人的sub --dry-run

🔴 為什麼不能靠 bootstrap 清單:`repo.grant_role` **刻意不復活**已停用的角色
   (否則停用在任何自動路徑上都無效)—— 所以被停用的 admin 重新登入也拿不回來。
   這支工具走的是明確的 `set_role_enabled(True)`。
🔴 對象必須是**本地已存在**的人(登入過一次)。打錯一個字元不得憑空建出一個管理員。
⚠ 一律印出實際變更;一個永遠成功卻什麼都沒做的工具比沒有工具更糟(同 purge_display_names.py)。
⚠ 動正式庫:依憲法附則,執行前先跑 `ops/backup.sh`(T22)。
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    """解析參數並啟用 admin。

    回傳: 0 成功;1 缺設定或查無此人;2 參數錯誤(argparse)
    副作用: 連資料庫;非 --dry-run 時 commit
    """
    ap = argparse.ArgumentParser(description="救回管理員:明確啟用某人的 admin 角色")
    ap.add_argument("--sub", required=True, help="要啟用 admin 的人的 sub(完整 UUID)")
    ap.add_argument("--dry-run", action="store_true", help="只報會做什麼,不寫入")
    args = ap.parse_args()

    url = os.getenv("INBOX_DB_URL")
    if not url:
        print("❌ 未設定 INBOX_DB_URL", file=sys.stderr)
        return 1

    from app.authz import ROLE_ADMIN
    from app.db import init_engine, session_scope
    from app.repo import get_user, grant_role, set_role_enabled

    init_engine(url)
    with session_scope() as db:
        user = get_user(db, args.sub)
        if user is None:
            print(f"❌ 查無此人:{args.sub}(本地沒有這個 sub;對方要先登入過一次)", file=sys.stderr)
            return 1
        before = ROLE_ADMIN in user.active_roles()
        if args.dry_run:
            print(f"[dry-run] {args.sub} 的 admin 目前{'已' if before else '未'}啟用;會設為啟用(未寫入)")
            db.rollback()
            return 0
        grant_role(db, args.sub, ROLE_ADMIN, granted_by="tools/grant_admin")
        set_role_enabled(db, args.sub, ROLE_ADMIN, enabled=True)
    changed = 0 if before else 1
    print(f"✅ {args.sub} 的 admin 已啟用(變更 {changed} 列;原本{'已' if before else '未'}啟用)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
