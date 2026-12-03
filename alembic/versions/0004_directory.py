# -*- coding: utf-8 -*-
"""0004:建立 `directory_person`(平台名冊副本)與 `directory_sync_run`(同步紀錄)(T26)。

Revision ID: 0004
Revises: 0003
建立日期: 2026-12-03(T26,Benny「管理者要有所有人列表」)

對現有資料的影響:🟡 **加表** —— 只有 CREATE TABLE。`0001`–`0003` 的七張表**一欄未動**。

🔴 `directory_person.sub` **不設外鍵**到 `app_user`:名冊裡的人多半沒登入過本服務。
🔴 `downgrade()` 只刪本 revision 建的兩張表 —— **不得動到 `app_user` / `message`**
   (`tests/test_schema.py::test_migration_0004_up_down_up` 有斷言)。
⚠ 原優化計畫書 §5.3 ⑨ 把 `0004` 留給 M6 對話串;改由本任務使用,M6 順延為 `0005`(計畫書 v1.2 已回寫)。
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """建立兩張表(無外鍵、無索引以外的約束)。"""
    op.create_table(
        "directory_person",
        sa.Column("sub", sa.String(length=64), primary_key=True),
        sa.Column("username", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("name_zh", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=True),
        sa.Column("org_label", sa.Text(), nullable=True),
        sa.Column("org_paths", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("shared", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("present", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_table(
        "directory_sync_run",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("actor_sub", sa.String(length=64), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("added", sa.Integer(), nullable=False),
        sa.Column("disabled", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("gone", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    """只刪本 revision 建的兩張表。🔴 不得動到 `0001`–`0003` 的表。"""
    op.drop_table("directory_sync_run")
    op.drop_table("directory_person")
