# -*- coding: utf-8 -*-
"""T07 schema 紅測試(三張表 + migration `0002`)。

對應驗收:`docs/任務表.md` T07、上游《站內信通知中心設計規劃》**§4**、
本專案紅線(業務庫只存 `sub`、body 純文字)。

🔴 本檔最有價值的一支是 `test_models_match_migration_schema` ——
   它補的是 **T05 誠實標註的盲點**:應用層測試的 schema 來自 `create_all()`,
   而正式環境的來自 migration,**在此之前沒有任何一支測試在比較兩者**。
   兩者漂移的症狀是「本機好好的,部署後少一個欄位」。

⚠ 本檔全部需要真的 PostgreSQL;無可用 PG 時 **skip 而非 pass**
   (「沒跑」不得與「跑過且綠」長得一樣)。
   ⚠ 仍是 **PG16** 演練;PG15 依 T05 的遺留留在 T11。
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("INBOX_TEST_DB_URL"),
    reason="需要真的 PostgreSQL:設 INBOX_TEST_DB_URL 後才跑(見 tests/pg_local.sh)",
)

T07_TABLES = ("message", "announcement", "announcement_read")


def _insp(engine):
    from sqlalchemy import inspect

    return inspect(engine)


# ═══════════════════════════════════════════════════════════════════
# 1. migration 雙向
# ═══════════════════════════════════════════════════════════════════
def test_migration_0002_up_down_up(alembic_cfg, pg_engine):
    """`0002` 建三張表;降到 `0001` 時三張表消失而 `0001` 的兩張**留著**。

    🔴 後半是重點:降一級不得把 T05 的表一起帶走。
    Alembic 的 `downgrade -1` 只跑一個 revision,但如果 `0002` 的
    `downgrade()` 手誤 drop 了 `app_user`,測試不看就不會發現——
    而那在正式環境是**把所有人的身分與角色刪掉**。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T07_TABLES:
        assert t in tables, f"upgrade 後缺 {t},實得 {sorted(tables)}"

    command.downgrade(alembic_cfg, "0001")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T07_TABLES:
        assert t not in tables, f"🔴 downgrade 後 {t} 還在——backward 是假的"
    assert {"app_user", "user_role"} <= tables, (
        f"🔴 降到 0001 卻把 T05 的表也刪了——那在正式環境是刪掉所有人的身分。"
        f"實得 {sorted(tables)}"
    )

    command.upgrade(alembic_cfg, "head")
    assert set(T07_TABLES) <= set(_insp(pg_engine).get_table_names())


# ═══════════════════════════════════════════════════════════════════
# 2. 欄位:上游 §4.1 齊備 + 紅線欄位不存在
# ═══════════════════════════════════════════════════════════════════
def test_message_schema_matches_upstream(alembic_cfg, pg_engine):
    """`message` 的欄位與上游 §4.1 一致,且**沒有** email / 姓名 / 密碼欄。

    上游 §4 開頭寫「四張表皆遵平台憲章:**只存 sub,不存 email/姓名**」。
    schema 層斷言比行為層強——欄位不存在就是寫不進去。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    cols = {c["name"]: c for c in _insp(pg_engine).get_columns("message")}

    upstream = {
        "id", "recipient_sub", "sender_sub", "category", "subject", "body",
        "action_url", "source_app", "thread_id", "is_read", "read_at", "created_at",
    }
    missing = upstream - set(cols)
    assert not missing, f"缺上游 §4.1 的欄位:{sorted(missing)}"

    forbidden = {"email", "password", "password_hash", "mail",
                 "sender_name", "recipient_name", "full_name"}
    assert not (set(cols) & forbidden), (
        f"🔴 有不該存在的欄位:{sorted(set(cols) & forbidden)}"
    )

    # body 必須是不限長度的 TEXT:純文字通知可能很長,而 VARCHAR(n) 的
    # 截斷在 PG 上是**直接報錯**,症狀是「某些通知推不進來」。
    assert cols["body"]["type"].__class__.__name__.upper() in ("TEXT", "TEXT_"), (
        f"body 應為 TEXT,實得 {cols['body']['type']}"
    )


def test_announcement_schema_matches_upstream(alembic_cfg, pg_engine):
    """`announcement` 的欄位與上游 §4.2 一致(含刻意沿用的 `title` 用詞)。"""
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    cols = {c["name"] for c in _insp(pg_engine).get_columns("announcement")}
    upstream = {"id", "author_sub", "title", "body", "audience",
                "starts_at", "ends_at", "created_at"}
    assert upstream <= cols, f"缺上游 §4.2 的欄位:{sorted(upstream - cols)}"
    # 🔴 `title` 而非 `subject`:上游 §4.2 就是這個字。改名會讓上游 §2.1 的
    #    「退路=搬四張表」失效(變成一次資料遷移)。
    assert "subject" not in cols, "改成 subject 了——上游 §4.2 用的是 title"


# ═══════════════════════════════════════════════════════════════════
# 3. 🔴 兩張表對「sub 要不要設外鍵」給出相反的答案,兩邊都要釘住
# ═══════════════════════════════════════════════════════════════════
def test_message_recipient_sub_has_no_fk(alembic_cfg, pg_engine):
    """🔴 `message.recipient_sub` **不得**有外鍵到 `app_user`。

    推送 API(T14)必須能推給**從未登入過 inbox 的人**——新到職的同事,
    或 PLM 那 50 位沒有 email 的測試工程師。設了外鍵,那些推送會被資料庫擋掉,
    而症狀是「通知沒送到」——**收件人自己不會知道有東西被丟掉**。

    這條斷言擋的是「日後有人順手把外鍵補上」:那個動作看起來是在修
    一個缺漏的約束,實際上是把一個能力靜默關掉。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    fks = _insp(pg_engine).get_foreign_keys("message")
    offending = [fk for fk in fks if "recipient_sub" in (fk.get("constrained_columns") or [])]
    assert not offending, (
        f"🔴 `recipient_sub` 被加上外鍵了:{offending}。"
        "那會讓推給「還沒登入過的人」的通知被資料庫擋掉,而收件人不會知道"
    )


def test_announcement_read_has_fks_and_cascades(alembic_cfg, pg_engine):
    """`announcement_read` 兩個外鍵都要有,且公告刪除時已讀紀錄跟著走。

    ⚠ 與上一條**相反**是刻意的:要標記公告已讀,你必然已經登入過,
    所以 `app_user` 那一列必定存在。理由也寫在 migration 與 model 的註釋裡
    ——不寫的話,這兩條在日後看起來會像不一致。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    fks = _insp(pg_engine).get_foreign_keys("announcement_read")
    targets = {fk["referred_table"]: fk for fk in fks}
    assert "announcement" in targets, f"缺到 announcement 的外鍵,實得 {fks}"
    assert "app_user" in targets, f"缺到 app_user 的外鍵,實得 {fks}"
    for name, fk in targets.items():
        assert (fk.get("options") or {}).get("ondelete", "").upper() == "CASCADE", (
            f"到 {name} 的外鍵不是 CASCADE:{fk}"
        )


def test_announcement_read_unique_per_person(alembic_cfg, pg_engine):
    """同一個人對同一則公告只能有一列(公告**不逐人複製**)。

    上游 §4.2:「AnnouncementRead 記錄誰讀過,公告不逐人複製」。
    沒有唯一約束的話,重複標已讀會長出重複列,而**已讀在畫面上仍然正常**
    ——只有列數在悄悄長。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    uniques = _insp(pg_engine).get_unique_constraints("announcement_read")
    combos = [set(u["column_names"]) for u in uniques]
    assert {"announcement_id", "user_sub"} in combos, (
        f"缺 (announcement_id, user_sub) 的唯一約束,實得 {uniques}"
    )


# ═══════════════════════════════════════════════════════════════════
# 4. 未讀鈴鐺的索引(30 秒輪詢)
# ═══════════════════════════════════════════════════════════════════
def test_unread_count_index_exists(alembic_cfg, pg_engine):
    """未讀數查詢要有覆蓋 `(recipient_sub, is_read)` 的索引。

    A.1 明訂未讀鈴鐺用 **30 秒輪詢**——這個查詢會由每一個開著入口首頁的人
    每 30 秒跑一次。沒有索引時它是全表掃描,而**在資料少的時候完全看不出來**;
    症狀要等到訊息累積起來才出現,而且是「整個入口變慢」而不是「inbox 變慢」。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    indexes = _insp(pg_engine).get_indexes("message")
    ok = any(
        set(ix["column_names"][:2]) == {"recipient_sub", "is_read"}
        or (ix["column_names"] and ix["column_names"][0] == "recipient_sub"
            and "is_read" in ix["column_names"])
        for ix in indexes
    )
    assert ok, f"缺 (recipient_sub, is_read) 的索引,實得 {indexes}"


# ═══════════════════════════════════════════════════════════════════
# 5. CHECK 約束真的擋得住
# ═══════════════════════════════════════════════════════════════════
def test_category_check_rejects_unknown_value(alembic_cfg, pg_engine):
    """`category` 只接受 `system` / `direct`,其餘由**資料庫**擋掉。

    做法是真的 INSERT 一筆壞資料看它被拒——不是讀約束定義。
    讀定義只能證明「約束存在」,INSERT 才能證明「它會擋」。
    """
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    command.upgrade(alembic_cfg, "head")
    ins = text(
        "INSERT INTO message (id, recipient_sub, category, subject, body, created_at) "
        "VALUES (gen_random_uuid(), 'someone', :cat, 's', 'b', now())"
    )
    with pg_engine.begin() as conn:
        conn.execute(ins, {"cat": "system"})     # 合法值必須成功
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(ins, {"cat": "not-a-category"})


def test_audience_check_allows_only_all_for_now(alembic_cfg, pg_engine):
    """🔴 `audience` 現階段只接受 `all`。

    上游 §4.2 寫「`all` / 群組」,但**群組定向我方做不到**:
    它需要 `groups` claim,而我方 client **刻意沒有申請 groups**
    (T03 申請書〈貳〉明載不申請 `email`、不申請 `groups`)。

    欄位照上游建,但約束把它擋在 `all` —— 因為
    **建了欄位卻假裝能用**比不建更糟:發布端會以為自己設定了收件範圍,
    而實際上每一則都送給所有人。要開放群組定向須先向 portal 申請 §4.2a L2。
    """
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    command.upgrade(alembic_cfg, "head")
    ins = text(
        "INSERT INTO announcement (id, author_sub, title, body, audience, starts_at, created_at) "
        "VALUES (gen_random_uuid(), 'admin-sub', 't', 'b', :aud, now(), now())"
    )
    with pg_engine.begin() as conn:
        conn.execute(ins, {"aud": "all"})
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(ins, {"aud": "group:rd"})


# ═══════════════════════════════════════════════════════════════════
# 6. 🔴 補 T05 留下的盲點:model 與 migration 的 schema 必須一致
# ═══════════════════════════════════════════════════════════════════
def test_models_match_migration_schema(alembic_cfg, pg_engine, models_engine):
    """`create_all()` 產出的 schema 必須與 **migration** 產出的一致。

    🔴 這支補的是 T05 誠實標註的盲點:應用層測試用 `create_all()` 建 schema,
    而正式環境用 migration —— 在此之前**沒有任何一支測試在比較兩者**。
    漂移的症狀是「本機測試全綠,部署後少一個欄位」,而那要等到
    某個查詢真的用到它才會出現。

    比對:表名集合、每張表的欄位名集合、以及欄位的 nullable。
    ⚠ **刻意不比對型別字串**:SQLAlchemy 反射回來的型別在 `create_all` 與
    手寫 DDL 之間可能有等價但不同名的表示(例:`VARCHAR` vs `VARCHAR(n)`),
    那會產生假紅燈。抓「欄位少了 / 多了 / nullable 反了」已經涵蓋
    絕大多數真正會出事的漂移。
    """
    from alembic import command
    from sqlalchemy import inspect

    from app.models import Base

    command.upgrade(alembic_cfg, "head")
    Base.metadata.create_all(models_engine)

    mig, mod = inspect(pg_engine), inspect(models_engine)

    mig_tables = {t for t in mig.get_table_names() if t != "alembic_version"}
    mod_tables = set(mod.get_table_names())
    assert mig_tables == mod_tables, (
        f"表名不一致\n  只在 migration:{sorted(mig_tables - mod_tables)}"
        f"\n  只在 model:{sorted(mod_tables - mig_tables)}"
    )

    for table in sorted(mig_tables):
        a = {c["name"]: c["nullable"] for c in mig.get_columns(table)}
        b = {c["name"]: c["nullable"] for c in mod.get_columns(table)}
        assert set(a) == set(b), (
            f"`{table}` 欄位不一致\n  只在 migration:{sorted(set(a) - set(b))}"
            f"\n  只在 model:{sorted(set(b) - set(a))}"
        )
        differing = {k: (a[k], b[k]) for k in a if a[k] != b[k]}
        assert not differing, f"`{table}` 的 nullable 不一致(migration, model):{differing}"


# ═══════════════════════════════════════════════════════════════════
# 7. T14a:migration `0003`(來源登記表 + 去重收據)
# ═══════════════════════════════════════════════════════════════════
T14A_TABLES = ("source_app", "push_receipt")


def _insert_message_sql(conn) -> str:
    """以 SQL 直接造一則訊息,回傳它的 id(字串)。"""
    from sqlalchemy import text

    return str(conn.execute(text(
        "INSERT INTO message (id, recipient_sub, category, subject, body, created_at) "
        "VALUES (gen_random_uuid(), 'someone', 'system', 's', 'b', now()) RETURNING id"
    )).scalar_one())


def test_migration_0003_up_down_up(alembic_cfg, pg_engine):
    """`0003` 建兩張表;降到 `0002` 時兩張表消失,而 `0001`/`0002` 的五張**留著**。

    🔴 後半是重點(與 `0002` 那支同一個理由):`0003` 的 downgrade 手誤 drop 了
       `message`,在正式環境是**刪掉所有人的通知**;drop 了 `app_user` 是刪掉所有人的身分。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T14A_TABLES:
        assert t in tables, f"upgrade 後缺 {t},實得 {sorted(tables)}"

    command.downgrade(alembic_cfg, "0002")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T14A_TABLES:
        assert t not in tables, f"🔴 downgrade 後 {t} 還在——backward 是假的"
    for t in (*T07_TABLES, "app_user", "user_role"):
        assert t in tables, (
            f"🔴 降到 0002 卻把 {t} 也刪了。實得 {sorted(tables)}"
        )

    command.upgrade(alembic_cfg, "head")
    assert set(T14A_TABLES) <= set(_insp(pg_engine).get_table_names())


def test_push_receipt_key_is_unique_per_caller(alembic_cfg, pg_engine):
    """`(azp, idempotency_key)` 唯一 —— 在**真的 PostgreSQL** 上 INSERT 看它擋。

    🔴 這個約束是並行重送時**唯一**擋住重複訊息的東西(先查後寫之間有空窗)。
       同一把 key 在**不同呼叫方**之間必須可以並存(key 以呼叫方為範圍)。
    """
    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    command.upgrade(alembic_cfg, "head")
    ins = text(
        "INSERT INTO push_receipt (azp, idempotency_key, request_hash, message_id, actor_sub, created_at) "
        "VALUES (:azp, 'evt-1', 'h', CAST(:mid AS uuid), '22222222-3333-4444-8555-666666666666', now())"
    )
    with pg_engine.begin() as conn:
        for azp in ("a-sa", "b-sa"):
            conn.execute(text(
                "INSERT INTO source_app (azp, label, enabled, created_by, created_at) "
                "VALUES (:azp, 'L', true, 'test', now())"
            ), {"azp": azp})
        m1, m2, m3 = (_insert_message_sql(conn) for _ in range(3))
        conn.execute(ins, {"azp": "a-sa", "mid": m1})
        conn.execute(ins, {"azp": "b-sa", "mid": m2})     # 不同呼叫方、同一把 key:合法
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(ins, {"azp": "a-sa", "mid": m3})


def test_push_receipt_foreign_keys(alembic_cfg, pg_engine):
    """收據的兩個外鍵:`message_id` 隨訊息刪除(CASCADE)、`azp` 指向登記表。

    ⚠ `message_id` 用 CASCADE:收據同時是稽核紀錄,**保留期跟著訊息走**
      (N3 定案後刪舊訊息時,收據一起走,不會留下指向不存在訊息的孤兒)。
    ⚠ `azp` **不** CASCADE:登記表只停用不刪除;有歷史的來源刪不掉是對的。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    fks = {fk["referred_table"]: fk for fk in _insp(pg_engine).get_foreign_keys("push_receipt")}
    assert "message" in fks, f"缺到 message 的外鍵:{fks}"
    assert (fks["message"].get("options") or {}).get("ondelete", "").upper() == "CASCADE"
    assert "source_app" in fks, f"缺到 source_app 的外鍵:{fks}"
    assert (fks["source_app"].get("options") or {}).get("ondelete", "").upper() != "CASCADE", (
        "🔴 刪除來源會連帶刪掉它的稽核收據"
    )


def test_source_label_fits_the_column_it_is_copied_into(alembic_cfg, pg_engine):
    """`source_app.label` 的欄寬不得大於 `message.source_app`(它被原樣複製過去)。

    🔴 大於的話,登記一個 40 字的標籤會成功,而**每一次推送都在 INSERT 時 500** ——
       PostgreSQL 對 VARCHAR(n) 超長是報錯,SQLite 是無視(本機測試綠、上線 500)。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    label = {c["name"]: c for c in _insp(pg_engine).get_columns("source_app")}["label"]
    target = {c["name"]: c for c in _insp(pg_engine).get_columns("message")}["source_app"]
    assert label["type"].length is not None and target["type"].length is not None
    assert label["type"].length <= target["type"].length, (
        f"🔴 label 欄寬 {label['type'].length} > message.source_app 欄寬 {target['type'].length}"
    )


# ═══════════════════════════════════════════════════════════════════
# 8. T26:migration `0004`(平台名冊)
# ═══════════════════════════════════════════════════════════════════
T26_TABLES = ("directory_person", "directory_sync_run")


def test_migration_0004_up_down_up(alembic_cfg, pg_engine):
    """`0004` 建兩張名冊表;降到 `0003` 時兩張表消失,而 `0001`–`0003` 的七張**留著**。

    🔴 同 `0003` 那支的理由:downgrade 手誤 drop 掉 `app_user` / `message` 在正式環境是刪掉所有人的身分與通知。
    """
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T26_TABLES:
        assert t in tables, f"upgrade 後缺 {t},實得 {sorted(tables)}"

    command.downgrade(alembic_cfg, "0003")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T26_TABLES:
        assert t not in tables, f"🔴 downgrade 後 {t} 還在——backward 是假的"
    for t in (*T07_TABLES, *T14A_TABLES, "app_user", "user_role"):
        assert t in tables, f"🔴 降到 0003 卻把 {t} 也刪了。實得 {sorted(tables)}"

    command.upgrade(alembic_cfg, "head")
    assert set(T26_TABLES) <= set(_insp(pg_engine).get_table_names())


def test_directory_person_has_no_fk_to_app_user(alembic_cfg, pg_engine):
    """名冊裡的人多半沒登入過:`directory_person.sub` **不得**有外鍵到 `app_user`(同 `message.recipient_sub`)。"""
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    fks = _insp(pg_engine).get_foreign_keys("directory_person")
    assert fks == [], f"🔴 directory_person 有外鍵:{fks}"


# ═══════════════════════════════════════════════════════════════════
# 9. T16a:migration `0005`(人對人對話串)
# ═══════════════════════════════════════════════════════════════════
T16A_TABLES = ("thread", "thread_participant")
_A = "11111111-2222-3333-4444-555555555555"
_B = "22222222-3333-4444-5555-666666666666"


def _insert_thread_sql(conn, pair_key: str = f"{_A}:{_B}") -> str:
    """以 SQL 造一串對話(含兩位參與者),回傳 id。"""
    from sqlalchemy import text

    tid = str(conn.execute(text(
        "INSERT INTO thread (id, kind, pair_key, created_by_sub, created_at) "
        "VALUES (gen_random_uuid(), 'direct', :pk, :a, now()) RETURNING id"
    ), {"pk": pair_key, "a": _A}).scalar_one())
    for s in (_A, _B):
        conn.execute(text(
            "INSERT INTO thread_participant (thread_id, sub, joined_at) VALUES (:t, :s, now())"
        ), {"t": tid, "s": s})
    return tid


_INSERT_MSG = (
    "INSERT INTO message (id, recipient_sub, sender_sub, category, subject, body, action_url, "
    "source_app, thread_id, is_read, created_at) VALUES (gen_random_uuid(), :to, :frm, :cat, 's', 'b', "
    ":url, :src, CAST(:tid AS uuid), false, now())"
)


def test_migration_0005_up_down_up(alembic_cfg, pg_engine):
    """`0005` 建兩張表;降到 `0004` 時兩張表消失、既有 `system` 訊息**一則不少**、`0001`–`0004` 的表留著。"""
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "0004")
    with pg_engine.begin() as conn:
        _insert_message_sql(conn)
        _insert_message_sql(conn)

    command.upgrade(alembic_cfg, "head")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T16A_TABLES:
        assert t in tables, f"upgrade 後缺 {t},實得 {sorted(tables)}"

    command.downgrade(alembic_cfg, "0004")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T16A_TABLES:
        assert t not in tables, f"🔴 downgrade 後 {t} 還在——backward 是假的"
    for t in (*T07_TABLES, *T14A_TABLES, *T26_TABLES, "app_user", "user_role"):
        assert t in tables, f"🔴 降到 0004 卻把 {t} 也刪了。實得 {sorted(tables)}"
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM message")).scalar_one() == 2, "🔴 降版刪了既有訊息"
    fks = _insp(pg_engine).get_foreign_keys("message")
    assert fks == [], f"🔴 降版後 message 還有外鍵:{fks}"

    command.upgrade(alembic_cfg, "head")
    assert set(T16A_TABLES) <= set(_insp(pg_engine).get_table_names())
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM message")).scalar_one() == 2


@pytest.mark.parametrize("case", [
    # (說明, category, sender, action_url, source_app, 帶 thread_id)
    ("direct 帶 action_url", "direct", _A, "/inbox/", None, True),
    ("direct 帶 source_app", "direct", _A, None, "portal", True),
    ("direct 缺 sender_sub", "direct", None, None, None, True),
    ("direct 缺 thread_id", "direct", _A, None, None, False),
    ("system 帶 thread_id", "system", None, None, None, True),
])
def test_message_shape_check_rejects_bad_rows(alembic_cfg, pg_engine, case):
    """🔴 人對人訊息的形狀由**資料庫**再擋一次(五條件 3:人對人不接受 `action_url`)。

    日後任何寫入路徑漏檢都寫不進去。做法同 `test_category_check_rejects_unknown_value`:真的 INSERT。
    """
    from alembic import command
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy import text

    _desc, cat, frm, url, src, with_tid = case
    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        tid = _insert_thread_sql(conn)
        # 合法的兩種必須成功(否則下面的「被擋」可能只是 SQL 寫錯)
        conn.execute(text(_INSERT_MSG), {"to": _B, "frm": _A, "cat": "direct", "url": None, "src": None, "tid": tid})
        conn.execute(text(_INSERT_MSG), {"to": _B, "frm": None, "cat": "system", "url": "/inbox/",
                                         "src": "portal", "tid": None})
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(text(_INSERT_MSG), {"to": _B, "frm": frm, "cat": cat, "url": url, "src": src,
                                             "tid": tid if with_tid else None})


def test_message_thread_id_must_point_to_a_thread(alembic_cfg, pg_engine):
    """`message.thread_id` 有外鍵 → 指向不存在的對話串被擋。"""
    import uuid

    from alembic import command
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(text(_INSERT_MSG), {"to": _B, "frm": _A, "cat": "direct", "url": None, "src": None,
                                             "tid": str(uuid.uuid4())})


def test_thread_pair_key_is_unique(alembic_cfg, pg_engine):
    """🔴 同兩人永遠同一串:`pair_key` 重複由資料庫擋(並發的兩個「開對話」不會開出兩串)。"""
    from alembic import command
    from sqlalchemy.exc import IntegrityError

    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        _insert_thread_sql(conn)
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            _insert_thread_sql(conn)


def test_thread_kind_check_allows_only_direct(alembic_cfg, pg_engine):
    from alembic import command
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO thread (id, kind, pair_key, created_by_sub, created_at) "
                "VALUES (gen_random_uuid(), 'group', 'x:y', 'x', now())"
            ))


def test_thread_participant_has_no_fk_to_app_user(alembic_cfg, pg_engine):
    """收件人多半沒登入過本服務:`thread_participant.sub` **不得**有外鍵到 `app_user`(同 `message.recipient_sub`)。"""
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    fks = _insp(pg_engine).get_foreign_keys("thread_participant")
    assert [f["referred_table"] for f in fks] == ["thread"], f"thread_participant 的外鍵不對:{fks}"


def test_0005_indexes_exist(alembic_cfg, pg_engine):
    """計畫書 §3.1 的三個索引:對話內容排序、速率計數、我參與的對話。"""
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    insp = _insp(pg_engine)
    msg = {tuple(i["column_names"]) for i in insp.get_indexes("message")}
    assert ("thread_id", "created_at") in msg
    assert ("sender_sub", "created_at") in msg
    part = {tuple(i["column_names"]) for i in insp.get_indexes("thread_participant")}
    assert ("sub",) in part


@pytest.mark.parametrize("bad_row", [
    "direct 沒有 thread_id(0.1.7 的 T28 可以顯示,但沒有任何寫入路徑)",
    "system 帶 thread_id",
])
def test_0005_aborts_without_changes_when_existing_rows_break_the_new_rules(alembic_cfg, pg_engine, bad_row):
    """🔴 既有列違反新約束 → upgrade **中止**,零變更(不 UPDATE、不刪、不建表、版本停在 0004)。

    不中止的話,PostgreSQL 加 CHECK 會失敗在半途(視交易設定可能留下半套 schema),
    或者有人為了讓它過而「先把那幾列改掉」—— 那是動資料,要另立計畫。
    """
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "0004")
    with pg_engine.begin() as conn:
        if bad_row.startswith("direct"):
            conn.execute(text(
                "INSERT INTO message (id, recipient_sub, sender_sub, category, subject, body, created_at) "
                "VALUES (gen_random_uuid(), 'b', 'a', 'direct', 's', 'b', now())"))
        else:
            conn.execute(text(
                "INSERT INTO message (id, recipient_sub, category, subject, body, thread_id, created_at) "
                "VALUES (gen_random_uuid(), 'b', 'system', 's', 'b', gen_random_uuid(), now())"))

    with pytest.raises(Exception, match="0005"):
        command.upgrade(alembic_cfg, "head")

    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0004"
        assert conn.execute(text("SELECT count(*) FROM message")).scalar_one() == 1
    tables = set(_insp(pg_engine).get_table_names())
    assert not (set(T16A_TABLES) & tables), f"🔴 中止了卻留下新表:{sorted(set(T16A_TABLES) & tables)}"


# ═══════════════════════════════════════════════════════════════════
# 10. T16f:`message_query_audit`(併入 `0005`)—— 只能新增
# ═══════════════════════════════════════════════════════════════════
_INSERT_AUDIT = (
    "INSERT INTO message_query_audit (actor_sub, queried_at, reason, criteria, result_count, message_ids) "
    "VALUES ('a', now(), '依法遵調查單查閱', '{}', 0, '[]')"
)


def test_message_query_audit_exists_with_expected_columns(alembic_cfg, pg_engine):
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    cols = {c["name"]: c for c in _insp(pg_engine).get_columns("message_query_audit")}
    assert set(cols) == {"id", "actor_sub", "queried_at", "reason", "criteria", "result_count", "message_ids"}
    assert all(not c["nullable"] for c in cols.values()), "稽核列的每一欄都必填"


@pytest.mark.parametrize("stmt", [
    "UPDATE message_query_audit SET reason = '改掉事由'",
    "DELETE FROM message_query_audit",
    "TRUNCATE message_query_audit",
])
def test_message_query_audit_rejects_update_delete_truncate(alembic_cfg, pg_engine, stmt):
    """🔴 憲法 A.3 例外條件 ①:稽核表只能新增。程式碼沒有這條路徑(源碼守門),資料庫再擋一次。"""
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        conn.execute(text(_INSERT_AUDIT))
    with pytest.raises(Exception, match="只能新增"):
        with pg_engine.begin() as conn:
            conn.execute(text(stmt))
    with pg_engine.connect() as conn:
        row = conn.execute(text("SELECT count(*), min(reason) FROM message_query_audit")).one()
    assert tuple(row) == (1, "依法遵調查單查閱"), "🔴 稽核列被改或被刪"


def test_message_query_audit_goes_away_with_0005_downgrade(alembic_cfg, pg_engine):
    """`downgrade 0004` 拆掉表、觸發器與函式(上線後**不得**這樣回滾:會刪掉稽核紀錄,見 T16f dev-log)。"""
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "0004")
    assert "message_query_audit" not in _insp(pg_engine).get_table_names()
    with pg_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM pg_proc WHERE proname = 'message_query_audit_append_only'")).scalar_one()
    assert n == 0, "downgrade 後函式還在"
    command.upgrade(alembic_cfg, "head")                     # 再上一次不撞「已存在」
    with pg_engine.begin() as conn:
        conn.execute(text(_INSERT_AUDIT))


# ═══════════════════════════════════════════════════════════════════
# 11. T35b:migration `0006`(公告寄 Email:名冊信箱、退訂、寄送紀錄)
# ═══════════════════════════════════════════════════════════════════
T35B_TABLES = ("email_optout", "announcement_email_run")


def _insert_announcement_sql(conn) -> str:
    """以 SQL 造一則公告,回傳 id。"""
    from sqlalchemy import text

    return str(conn.execute(text(
        "INSERT INTO announcement (id, author_sub, title, body, audience, starts_at, created_at) "
        "VALUES (gen_random_uuid(), :a, 't', 'b', 'all', now(), now()) RETURNING id"
    ), {"a": _A}).scalar_one())


# T35e 複驗 F1:`submit_key` NOT NULL,每列給一個不重複的(UNIQUE 是 (actor_sub, submit_key))
_INSERT_RUN = (
    "INSERT INTO announcement_email_run (announcement_id, actor_sub, status, started_at, submit_key) "
    "VALUES (CAST(:aid AS uuid), :a, :st, now(), gen_random_uuid()::text)"
)


def _email_column(engine):
    return {c["name"]: c for c in _insp(engine).get_columns("directory_person")}.get("email")


def test_migration_0006_up_down_up(alembic_cfg, pg_engine):
    """`0006` 加 `directory_person.email` + 兩張表;降到 `0005` 時三樣都消失、名冊的人**一個不少**。"""
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "0005")
    with pg_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO directory_person (sub, username, org_paths, enabled, shared, present, synced_at) "
            "VALUES (:s, 'u', '[]', true, false, true, now())"), {"s": _A})

    command.upgrade(alembic_cfg, "head")
    tables = set(_insp(pg_engine).get_table_names())
    assert set(T35B_TABLES) <= tables, sorted(tables)
    col = _email_column(pg_engine)
    assert col is not None and col["nullable"], col
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT email FROM directory_person")).scalar_one() is None, \
            "既有的人信箱應為 NULL(下一次同步才填)"

    command.downgrade(alembic_cfg, "0005")
    tables = set(_insp(pg_engine).get_table_names())
    for t in T35B_TABLES:
        assert t not in tables, f"🔴 downgrade 後 {t} 還在——backward 是假的"
    assert _email_column(pg_engine) is None, "🔴 downgrade 後 directory_person.email 還在"
    for t in (*T07_TABLES, *T14A_TABLES, *T26_TABLES, *T16A_TABLES, "message_query_audit", "app_user", "user_role"):
        assert t in tables, f"🔴 降到 0005 卻把 {t} 也刪了。實得 {sorted(tables)}"
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM directory_person")).scalar_one() == 1, "🔴 降版刪了名冊的人"

    command.upgrade(alembic_cfg, "head")
    assert set(T35B_TABLES) <= set(_insp(pg_engine).get_table_names())


def test_email_column_has_no_index_or_unique_in_pg(alembic_cfg, pg_engine):
    """契約 §4.2b 第 9 條:email 不是查詢鍵 → 不建索引、不設唯一(同一個信箱可能是兩個帳號的)。"""
    from alembic import command

    command.upgrade(alembic_cfg, "head")
    insp = _insp(pg_engine)
    for idx in insp.get_indexes("directory_person"):
        assert "email" not in idx["column_names"], f"🔴 email 有索引:{idx}"
    for uq in insp.get_unique_constraints("directory_person"):
        assert "email" not in uq["column_names"], f"🔴 email 有唯一約束:{uq}"


def test_one_email_run_per_announcement(alembic_cfg, pg_engine):
    """一則公告最多寄一次(計畫書 §3.4):第二列撞 UNIQUE。"""
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        aid = _insert_announcement_sql(conn)
        conn.execute(text(_INSERT_RUN), {"aid": aid, "a": _A, "st": "sending"})
    with pytest.raises(Exception, match="announcement_id"):
        with pg_engine.begin() as conn:
            conn.execute(text(_INSERT_RUN), {"aid": aid, "a": _A, "st": "sending"})


def test_email_run_status_check_and_fk(alembic_cfg, pg_engine):
    from alembic import command
    from sqlalchemy import text

    command.upgrade(alembic_cfg, "head")
    with pg_engine.begin() as conn:
        aid = _insert_announcement_sql(conn)
    with pytest.raises(Exception, match="ck_announcement_email_run_status"):
        with pg_engine.begin() as conn:
            conn.execute(text(_INSERT_RUN), {"aid": aid, "a": _A, "st": "resend"})
    with pytest.raises(Exception, match="announcement"):
        with pg_engine.begin() as conn:
            conn.execute(text(_INSERT_RUN), {"aid": "00000000-0000-4000-8000-000000000000", "a": _A, "st": "done"})
    with pg_engine.begin() as conn:
        for st in ("sending", "done", "interrupted"):
            other = _insert_announcement_sql(conn)
            conn.execute(text(_INSERT_RUN), {"aid": other, "a": _A, "st": st})
        row = conn.execute(text(
            "SELECT recipients, sent, failed, skipped, finished_at FROM announcement_email_run LIMIT 1")).one()
    assert tuple(row) == (0, 0, 0, 0, None)


@pytest.mark.parametrize("table", T35B_TABLES)
def test_0006_downgrade_aborts_without_changes_when_rows_exist(alembic_cfg, pg_engine, table):
    """🔴 有退訂或寄送紀錄時降版中止、不變更任何東西 —— 降版會讓退訂的人重新收信(契約 §4.2b 第 8 條)。"""
    from alembic import command
    from sqlalchemy import text

    # T53 起 head 是 0007:這支測的是 0006 的降版中止,升到 0006 為止(否則先降 0007 再中止,整串回滾後停在 0007)
    command.upgrade(alembic_cfg, "0006")
    with pg_engine.begin() as conn:
        if table == "email_optout":
            conn.execute(text("INSERT INTO email_optout (sub, created_at) VALUES (:s, now())"), {"s": _A})
        else:
            aid = _insert_announcement_sql(conn)
            conn.execute(text(_INSERT_RUN), {"aid": aid, "a": _A, "st": "done"})

    with pytest.raises(Exception, match="0006"):
        command.downgrade(alembic_cfg, "0005")

    assert set(T35B_TABLES) <= set(_insp(pg_engine).get_table_names()), "🔴 中止了卻拆了表"
    assert _email_column(pg_engine) is not None
    with pg_engine.connect() as conn:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0006"
