# -*- coding: utf-8 -*-
"""0008:`message_image` —— 對話傳圖片(T56)。

Revision ID: 0008
Revises: 0007
建立日期: 2026-12-10(T56;計畫書 `docs/plans/對話傳圖片計畫書.md` v1.1 §2.1;Q-20261209-1719、Q-20261210-1401)

對現有資料的影響:🟡 **加一張表**;既有表與既有列一字不動。
`downgrade()`:drop table —— 🔴 **上線後會刪掉所有圖片**。同 `0005` 的規矩:上線後要停用圖片,
   revert 路由、保留表,不 downgrade(T56 dev-log〈對現有資料的影響〉)。
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """建表(欄位、約束與 `app/models.py::MessageImage` 一致)。"""
    op.create_table(
        "message_image",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("message_id", sa.Uuid(),
                  sa.ForeignKey("message.id", name="fk_message_image_message", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("content_type", sa.String(16), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        # 🔴 掃毒接上之前一律這個值(共通紅線);server_default 讓直接 INSERT 的列也不會是樂觀值
        sa.Column("scan_status", sa.String(16), nullable=False, server_default="not_scanned"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("message_id", name="uq_message_image_message"),
        sa.CheckConstraint("content_type IN ('image/jpeg', 'image/png')", name="ck_message_image_type"),
    )


def downgrade() -> None:
    """刪表(見檔頭:上線後不要用)。"""
    op.drop_table("message_image")
