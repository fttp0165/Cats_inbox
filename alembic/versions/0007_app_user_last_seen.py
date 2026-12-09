# -*- coding: utf-8 -*-
"""0007:`app_user.last_seen_at` —— 最近活動燈(T53)。

Revision ID: 0007
Revises: 0006
建立日期: 2026-12-09(T53;Q-20261209-1624-2 選 A;憲法 A.1 v1.21)

對現有資料的影響:🟡 **加一欄**(可為 NULL);既有列全是 NULL(= 不亮燈),不 UPDATE、不刪任何既有列。
🔴 不建索引:只以 `sub` 主鍵查(對話頁一次查幾個人)。
`downgrade()`:刪欄 —— 只丟掉「最近活動時間」,沒有其他資料依賴它;下一次請求就重新記錄。
   退版仍建議只換映像(舊映像不讀這一欄),不必 downgrade。
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """加欄。"""
    op.add_column("app_user", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """刪欄(見檔頭)。"""
    op.drop_column("app_user", "last_seen_at")
