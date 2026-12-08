# -*- coding: utf-8 -*-
"""0005:人對人對話串 —— `thread`、`thread_participant`,`message.thread_id` 外鍵 + 形狀約束 + 兩個索引(T16a);
管理員訊息查詢的稽核表 `message_query_audit` + 只能新增的觸發器(T16f)。

Revision ID: 0005
Revises: 0004
建立日期: 2026-12-03(T16a;M6 計畫書 v1.1 §3.1)

對現有資料的影響:🟡 **加三張表 + `message` 加外鍵、CHECK、兩個索引 + 一個函式、兩個觸發器**;不 UPDATE、不刪任何既有列。
  既有 `message` 全是 `system`、`thread_id` 全空 → 新約束對既有列成立。
  🔴 upgrade 第一步先**數**違反新約束的列;不是 0 就**中止**(拋例外、不建任何東西、版本停在 0004)。
     不中止的話,PostgreSQL 加 CHECK / 外鍵會在半途失敗;或有人為了讓它過而「先把那幾列改掉」——
     那是動資料,要另立計畫、先備份演練(附則資料紅線)。

🔴 `downgrade()` 只拆本 revision 加的東西 —— **不刪任何訊息**(含人對人訊息:它們留在 `message`,
   `thread_id` 指向一張已不存在的表;`0.1.7` 起的映像會照 T28 顯示成「私訊」)。
⚠ T16f 的 `message_query_audit` 加在**本支**(`0.2.0` 發版前 `0005` 沒有上過任何環境,可以改;T16f 已併入)。
🔴 **上線後不得以 downgrade 回滾**:降到 `0004` 會連稽核表一起拆掉 = 刪掉稽核紀錄(憲法 A.3 例外條件 ①)。
   要停用訊息查詢,revert 路由、保留表(T16f dev-log〈回滾方式〉)。
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# 🔴 與 `app/models.py::MESSAGE_SHAPE_SQL` 同一段 SQL。這裡**抄一份而不 import**:
#    migration 要描述「當時」的 schema,import 應用程式碼的話,日後改 model 會悄悄改掉這一版的 migration。
#    兩份逐字一致由 `tests/test_direct.py::test_model_and_migration_share_the_same_shape_check` 釘住
#    (`test_models_match_migration_schema` 只比欄位與 nullable,不比 CHECK);擋不擋得住由
#    `tests/test_schema.py::test_message_shape_check_rejects_bad_rows` 在真的 PostgreSQL 上 INSERT 驗。
_SHAPE = (
    "(category = 'direct' AND sender_sub IS NOT NULL AND thread_id IS NOT NULL "
    "AND source_app IS NULL AND action_url IS NULL) "
    "OR (category = 'system' AND thread_id IS NULL)"
)


def upgrade() -> None:
    """先驗既有列,再建表、加約束與索引。"""
    conn = op.get_bind()
    # 新表此刻是空的,所以任何帶 `thread_id` 的列都會違反外鍵;任何 `direct` 列都缺對話串。
    bad = conn.execute(sa.text(
        "SELECT count(*) FROM message WHERE thread_id IS NOT NULL OR category <> 'system'"
    )).scalar_one()
    if bad:
        raise RuntimeError(
            f"0005 中止:message 有 {bad} 列不符新約束(direct 列,或帶 thread_id 的列);"
            "未變更任何資料。處理方式要另立計畫(動資料須先備份演練)。"
        )

    op.create_table(
        "thread",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(length=16), nullable=False, server_default="direct"),
        sa.Column("pair_key", sa.String(length=129), nullable=False),
        sa.Column("created_by_sub", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('direct')", name="ck_thread_kind"),
        sa.UniqueConstraint("pair_key", name="uq_thread_pair_key"),
    )
    op.create_table(
        "thread_participant",
        sa.Column("thread_id", sa.Uuid(),
                  sa.ForeignKey("thread.id", name="fk_thread_participant_thread", ondelete="CASCADE"),
                  primary_key=True),
        # 🔴 不設外鍵到 app_user:收件人多半沒登入過本服務
        sa.Column("sub", sa.String(length=64), primary_key=True),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("hidden_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_thread_participant_sub", "thread_participant", ["sub"])

    op.create_foreign_key("fk_message_thread", "message", "thread", ["thread_id"], ["id"])
    op.create_check_constraint("ck_message_direct_shape", "message", _SHAPE)
    op.create_index("ix_message_thread_created", "message", ["thread_id", "created_at"])
    op.create_index("ix_message_sender_created", "message", ["sender_sub", "created_at"])

    # ── T16f:管理員訊息查詢的稽核表(憲法 v1.12 A.3 唯一例外,條件 ①「只能新增」)──
    op.create_table(
        "message_query_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_sub", sa.String(length=64), nullable=False),
        sa.Column("queried_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("criteria", sa.JSON(), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("message_ids", sa.JSON(), nullable=False),
    )
    op.create_index("ix_message_query_audit_queried", "message_query_audit", ["queried_at"])
    # 🔴 資料庫那一層的「只能新增」:程式碼沒有改 / 刪的路徑(源碼守門),這裡再擋手動 SQL 與日後的新程式。
    #    TRUNCATE 是另一種語句、不觸發 DELETE 的列觸發器,所以要第二個(語句級)觸發器。
    #    ⚠ 擋不住的:DB 超級使用者 `DROP TABLE` / 停用觸發器 —— 那是維運權限,不是應用程式路徑;
    #      對策是備份(T22)與「上線後不得 downgrade」(檔頭)。
    op.execute(
        "CREATE OR REPLACE FUNCTION message_query_audit_append_only() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'message_query_audit 只能新增(% 被拒)', TG_OP; "
        "END $$"
    )
    op.execute(
        "CREATE TRIGGER trg_message_query_audit_no_change BEFORE UPDATE OR DELETE ON message_query_audit "
        "FOR EACH ROW EXECUTE FUNCTION message_query_audit_append_only()"
    )
    op.execute(
        "CREATE TRIGGER trg_message_query_audit_no_truncate BEFORE TRUNCATE ON message_query_audit "
        "FOR EACH STATEMENT EXECUTE FUNCTION message_query_audit_append_only()"
    )


def downgrade() -> None:
    """只拆本 revision 加的東西。🔴 不刪任何訊息,不動 `0001`–`0004` 的表與欄位。

    🔴 會拆掉 `message_query_audit`(連同稽核紀錄)—— **上線後不得執行**,見檔頭。
    🔴 T17 複驗 #7:把「上線後不得執行」從文件變成程式 —— 稽核表有任何一列、或有任何 `direct` 訊息,
       就**中止、不變更任何東西**。理由兩個:①拆稽核表 = 刪稽核紀錄(憲法 A.3 例外條件 ①「只能新增」);
       ②拆了 `thread` 卻留著 `direct` 列,再 upgrade 會被 `upgrade()` 自己的前置檢查擋下 —— 回不去也上不來。
       退版一律只換映像(SOP §4.1 ④;`0.1.8` 不讀新表)。
    """
    conn = op.get_bind()
    audits = conn.execute(sa.text("SELECT count(*) FROM message_query_audit")).scalar_one()
    directs = conn.execute(sa.text("SELECT count(*) FROM message WHERE category = 'direct'")).scalar_one()
    if audits or directs:
        raise RuntimeError(
            f"0005 downgrade 中止:message_query_audit 有 {audits} 列、direct 訊息 {directs} 則;"
            "降版會刪掉稽核紀錄、且之後無法再 upgrade。未變更任何資料。退版請只換回上一版映像(SOP §4.1 ④)。"
        )

    op.drop_table("message_query_audit")          # 觸發器隨表消失
    op.execute("DROP FUNCTION IF EXISTS message_query_audit_append_only()")
    op.drop_index("ix_message_sender_created", table_name="message")
    op.drop_index("ix_message_thread_created", table_name="message")
    op.drop_constraint("ck_message_direct_shape", "message", type_="check")
    op.drop_constraint("fk_message_thread", "message", type_="foreignkey")
    op.drop_index("ix_thread_participant_sub", table_name="thread_participant")
    op.drop_table("thread_participant")
    op.drop_table("thread")
