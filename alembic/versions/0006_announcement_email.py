# -*- coding: utf-8 -*-
"""0006:公告寄 Email —— `directory_person.email`、`email_optout`(退訂)、`announcement_email_run`(寄送紀錄)(T35b)。

Revision ID: 0006
Revises: 0005
建立日期: 2026-12-04(T35b;《公告寄 Email 計畫書》v1.2 §3.4–§3.6、§4)

對現有資料的影響:🟡 **加一欄 + 兩張表**;不 UPDATE、不刪任何既有列。
  既有 `directory_person` 的 `email` 全是 NULL,下一次「從平台同步」才填(且只填 `email_verified=true` 的)。

🔴 `directory_person.email` **不建索引、不設唯一**:契約 §4.2b 第 9 條 —— email 不是查詢鍵;
   同一個信箱可能掛在兩個帳號上(共用信箱),設唯一會讓整份名冊寫不進去。
🔴 `announcement_email_run.announcement_id` **UNIQUE**:一則公告最多寄一次(計畫書 §3.4,不提供重寄)。
   外鍵**不** CASCADE:本服務沒有刪公告的路徑;哪天有了,寄過信的公告刪不掉是對的(同 `push_receipt` 的理由)。
🔴 `announcement_email_run.submit_key` NOT NULL + **(actor_sub, submit_key) UNIQUE**(T35e 複驗 F1,2026-12-04 加):
   同一個人同一次送出(表單的一次性代碼 / API 的 `Idempotency-Key`)只寄一次 —— 原本的 UNIQUE 只擋
   「同一則公告」,而連點兩下會建出**兩則**公告、每人收兩封。⚠ `0006` 尚未發版(`0.3.0` 才帶它),
   所以直接改這支,不另開 `0007`:任何環境都還沒有這張表。
🔴 `downgrade()`:退訂表或寄送紀錄有任何一列 → **中止、不變更任何東西**(同 `0005` 的做法)。
   降版會把退訂的人重新放回收件名單(契約 §4.2b 第 8 條);寄送紀錄則是「這則寄過了」的唯一證據,
   拆掉之後同一則公告可以再寄一次。退版一律只換映像(`0.2.0` 不讀新欄位與新表)。
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# 🔴 與 `app/models.py::EMAIL_RUN_STATUSES` 同一組值;這裡抄一份而不 import(理由同 `0005` 的 `_SHAPE`)
_STATUS_CHECK = "status IN ('sending', 'done', 'interrupted')"


def upgrade() -> None:
    """加欄、建兩張表。"""
    # 254 = RFC 5321 的路徑長度上限;解析端(`app/directory.py::_verified_email`)也以 254 為界
    op.add_column("directory_person", sa.Column("email", sa.String(length=254), nullable=True))

    op.create_table(
        "email_optout",
        # 🔴 不設外鍵到 app_user / directory_person:退訂是「這個 sub 不要收」,
        #    名冊重建或那個人消失再回來,意願都要還在
        sa.Column("sub", sa.String(length=64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )

    op.create_table(
        "announcement_email_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("announcement_id", sa.Uuid(),
                  sa.ForeignKey("announcement.id", name="fk_announcement_email_run_announcement"),
                  nullable=False),
        sa.Column("actor_sub", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("recipients", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        # 128 = API `Idempotency-Key` 的長度上限(與推送 API 同一條規則);表單的代碼是 36 字元的 UUID
        sa.Column("submit_key", sa.String(length=128), nullable=False),
        sa.UniqueConstraint("announcement_id", name="uq_announcement_email_run_announcement"),
        sa.UniqueConstraint("actor_sub", "submit_key", name="uq_announcement_email_run_actor_submit_key"),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_announcement_email_run_status"),
    )


def downgrade() -> None:
    """只拆本 revision 加的東西;有退訂或寄送紀錄時中止(見檔頭)。"""
    conn = op.get_bind()
    optouts = conn.execute(sa.text("SELECT count(*) FROM email_optout")).scalar_one()
    runs = conn.execute(sa.text("SELECT count(*) FROM announcement_email_run")).scalar_one()
    if optouts or runs:
        raise RuntimeError(
            f"0006 downgrade 中止:email_optout 有 {optouts} 列、announcement_email_run 有 {runs} 列;"
            "降版會讓退訂的人重新收信、已寄過的公告可以再寄一次。未變更任何資料。"
            "退版請只換回上一版映像(SOP §4.1 ④)。"
        )
    op.drop_table("announcement_email_run")
    op.drop_table("email_optout")
    # 信箱是名冊的副本:下一次同步就回來,不算遺失
    op.drop_column("directory_person", "email")
