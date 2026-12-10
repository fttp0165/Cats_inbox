# -*- coding: utf-8 -*-
"""資料模型:`app_user` 與 `user_role`。

用途: 本地身分與角色。**不是**使用者資料的真相來源——真相在 Keycloak。
副作用: 無(純宣告)。

🔴 兩條紅線直接長在 schema 上,不是靠程式自律:

1. **業務庫只存 `sub`**(契約 §4.2)。這張表**沒有** email 欄、沒有密碼欄、
   沒有姓名欄。少一個欄位不是「現在沒寫」,是**寫不進去**——
   而「現在沒寫」會在某次趕工時變成「順手存一下」。
2. **`display_name` 是 §4.2a L1 的具名例外**,故它:
   - `nullable`(沒有就是沒有,不得用空字串假裝有);
   - 帶 `display_name_updated_at`(契約 §4.2a L1 第 3 條:UI 要顯示資料時間,
     過期不隱藏而是標示);
   - **不得出現在授權判定路徑上**(以 `tests/test_authz.py` 的源碼檢查釘住)。
"""

from __future__ import annotations

from datetime import datetime, timezone

import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    LargeBinary,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    """回傳帶時區的當下時間(UTC)。

    🔴 一律存 UTC。平台的 log 是 UTC 而文件是 UTC+8(portal 憲法第四條7),
    而 PLM_HY 2026-08-12 揭露過「資料庫存的其實是 UTC」這種踩過的坑——
    存 naive 時間會讓跨系統對時變成猜。
    """
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """所有模型的基底。"""


class AppUser(Base):
    """一個本地使用者。

    主鍵是 `sub`(Keycloak 的 subject),不另發本地 id ——
    多一個本地 id 就多一組要對應的東西,而 `sub` 本身已經是穩定且唯一的。
    """

    __tablename__ = "app_user"

    sub: Mapped[str] = mapped_column(String(64), primary_key=True)

    # ── §4.2a L1 具名例外:顯示名稱快取 ──
    # 僅得自**本人登入 token** 取得、僅供管理後台顯示、不進 log、nullable、
    # 附整批+單筆清除工具(`app/repo.py::purge_display_names`)。
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    display_name_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # 本地停用:與 IdP 的帳號狀態**分開**(核可條件 C2 的精神——
    # 「還能不能用」不押在 IdP 帳號狀態上)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # T53(`0007`):最後一次登入中的請求(`app/deps.py::current_identity`,60 秒內只寫一次)。
    #   只用來亮「5 分鐘內用過站內信」的橘燈;🔴 不進 log、不當授權依據(憲法 A.1 v1.21)。
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    roles: Mapped[list["UserRole"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )

    def active_roles(self) -> list[str]:
        """回傳**啟用中**的角色名清單(已排序)。

        回傳: list[str]
        副作用: 無

        🔴 「啟用中」是關鍵:被停用的角色列**留在表上**而不是刪掉,
        因為刪掉之後 bootstrap 清單比對會把它當成「還沒給過」而重新授與
        ——那會讓停用在清單成員身上永遠無效(`test_bootstrap_admin_...` 釘住)。
        使用者本身被停用時,一律視為零角色。
        """
        if not self.is_active:
            return []
        return sorted(r.role for r in self.roles if r.enabled)


class UserRole(Base):
    """使用者的一個角色。

    🔴 `enabled` 而不是刪列:見 `AppUser.active_roles` 的說明。
    停用是一個**留下痕跡**的動作,刪除不是。
    """

    __tablename__ = "user_role"
    __table_args__ = (UniqueConstraint("sub", "role", name="uq_user_role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sub: Mapped[str] = mapped_column(
        String(64), ForeignKey("app_user.sub", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    # 誰給的:`bootstrap`(env 清單)/ `auto`(首登自動授)/ 管理員的 sub。
    # 稽核用途;**不存姓名**,只存 sub 或固定字串。
    granted_by: Mapped[str] = mapped_column(String(64), nullable=False, default="auto")

    user: Mapped[AppUser] = relationship(back_populates="roles")


# ═══════════════════════════════════════════════════════════════════════
# T07:通知核心三張表(欄位名照上游《站內信通知中心設計規劃》§4 逐字沿用)
#
# 🔴 **為什麼不「順手把命名統一」**(`announcement.title` vs `message.subject`):
#    上游 §2.1 的「退路保留」明文寫著「併回 compliance 的成本=**搬四張表**
#    + 改 upstream」。改欄位名會讓那句話**當場失效**——搬表就變成一次資料遷移。
#    用詞不一致是**看得見**的 papercut;改名的代價是**看不見**的。
# ═══════════════════════════════════════════════════════════════════════

CATEGORY_SYSTEM = "system"   # 系統通知(階段一)
CATEGORY_DIRECT = "direct"   # 人對人站內信(階段二)
CATEGORIES = (CATEGORY_SYSTEM, CATEGORY_DIRECT)

# T16a:`message` 的形狀約束(model 與 migration `0005` 共用同一段 SQL,避免兩邊寫得不一樣)。
#   direct ⇒ 有寄件人、有對話串、沒有來源系統、沒有 action_url;system ⇒ 沒有對話串。
MESSAGE_SHAPE_SQL = (
    "(category = 'direct' AND sender_sub IS NOT NULL AND thread_id IS NOT NULL "
    "AND source_app IS NULL AND action_url IS NULL) "
    "OR (category = 'system' AND thread_id IS NULL)"
)

THREAD_KIND_DIRECT = "direct"   # 目前只有 1 對 1(計畫書 §1:不做群組)
# `pair_key` = 兩個 sub(各 ≤ 64)排序後以 `:` 連接
PAIR_KEY_MAX = 64 + 1 + 64

AUDIENCE_ALL = "all"
# 🔴 上游 §4.2 的 `audience` 寫「`all` / 群組」,但**群組定向我方做不到**:
#    它需要 `groups` claim,而我方 client **刻意沒有申請 groups**
#    (T03 申請書〈貳〉明載不申請 `email`、不申請 `groups`)。
#    欄位照上游建、約束擋在 `all` —— 因為**建了欄位卻假裝能用**比不建更糟:
#    發布端會以為自己設定了收件範圍,而實際上每一則都送給所有人。
#    要開放群組定向須先向 portal 申請契約 §4.2a **L2**。
AUDIENCES = (AUDIENCE_ALL,)


class Message(Base):
    """一封站內信 / 一則系統通知(**逐人一列**)。

    上游 §4.1。逐人一列的代價是列數,換來的是「已讀狀態就在這一列上」
    ——公告走另一條路(`AnnouncementRead`),因為公告是一則對多人。

    🔴 `body` 一律**純文字**(本專案紅線):stored XSS 是本系統第一風險,
       且同源之下(契約 §4.10)一次 XSS 可觸及 IdP。輸出時必跳脫(T10)。
    🔴 `subject` 與 `body` **不進 log**(本專案紅線);log 只記 id、sub、事件類型。
    """

    __tablename__ = "message"
    __table_args__ = (
        CheckConstraint(
            "category IN ('system', 'direct')", name="ck_message_category"
        ),
        # T16a:人對人訊息的形狀由資料庫再擋一次(計畫書 §3.1;五條件 3「人對人不接受 action_url」)。
        # 🔴 寫入路徑已經驗過(`app/direct.py`);這一條是給**日後任何漏檢的寫入路徑**的 ——
        #    推送 API 若哪天被改成接受 `category=direct`,它會在這裡撞牆而不是悄悄寫進去。
        CheckConstraint(MESSAGE_SHAPE_SQL, name="ck_message_direct_shape"),
        # 未讀鈴鐺:A.1 明訂 **30 秒輪詢**,這個查詢由每一個開著入口首頁的人
        # 每 30 秒跑一次。沒有索引時是全表掃描,而**資料少的時候完全看不出來**;
        # 症狀要等訊息累積起來才出現,而且是「整個入口變慢」不是「inbox 變慢」。
        Index("ix_message_recipient_unread", "recipient_sub", "is_read"),
        # 收件匣列表的排序鍵
        Index("ix_message_recipient_created", "recipient_sub", "created_at"),
        # T16a:對話內容(舊 → 新、最後 50 則)與速率計數(近一小時寄了幾則)
        Index("ix_message_thread_created", "thread_id", "created_at"),
        Index("ix_message_sender_created", "sender_sub", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)

    # 🔴 **刻意不設外鍵到 `app_user.sub`。** 推送 API(T14)必須能推給
    #    **從未登入過 inbox 的人**——新到職的同事,或 PLM 那 50 位沒有 email 的
    #    測試工程師。設了外鍵,那些推送會被資料庫擋掉,而症狀是「通知沒送到」
    #    ——**收件人自己不會知道有東西被丟掉**。
    #    ⚠ 與 `AnnouncementRead.user_sub`(有外鍵)相反是刻意的,見那邊的說明。
    recipient_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    # null = 系統發出(上游 §4.1)
    sender_sub: Mapped[str | None] = mapped_column(String(64), nullable=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # 🔴 只接受**同站**值(本專案紅線):`/` 開頭的相對路徑,或
    #    `https://catsapp.sporton.com.tw/` 前綴;其餘 400 拒收(寫入時驗,T10)。
    #    站內通知是現成的釣魚載具。
    action_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 🔴 一律由 service client 身分推導,**不得取自 request body**(本專案紅線)
    #    ——能自稱來源就能冒充任何系統發通知。
    source_app: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 階段二(人對人)的對話串;`system` 一律 NULL、`direct` 一律有值(`ck_message_direct_shape`)。
    # T16a 起有外鍵到 `thread.id`;**不設 ondelete** —— 對話串不刪,刪了也不該連帶刪訊息
    # (管理員訊息查詢 T16f 與稽核都要能找回原文)。
    thread_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("thread.id", name="fk_message_thread"), nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 後端產生,不信前端時間(上游 §4.1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class Thread(Base):
    """一串人對人對話(T16a;計畫書 §3.1)。目前只有 1 對 1。

    🔴 `pair_key` 唯一 = **同兩人永遠同一串**。並發的兩個「開對話」不會開出兩串
       (第二個撞唯一鍵),而兩串的症狀是「兩人各寫一半、互相看不到對方那一半」。
    ⚠ `created_by_sub` + `created_at` 供「每人新對話 10 則/小時」計數(五條件 3);
      對方回覆不改變它 —— 開串的人才是「開了新對話」的那個人。
    """

    __tablename__ = "thread"
    __table_args__ = (
        CheckConstraint("kind IN ('direct')", name="ck_thread_kind"),
        UniqueConstraint("pair_key", name="uq_thread_pair_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default=THREAD_KIND_DIRECT)
    pair_key: Mapped[str] = mapped_column(String(PAIR_KEY_MAX), nullable=False)
    created_by_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


MESSAGE_IMAGE_TYPES = ("image/jpeg", "image/png")
SCAN_NOT_SCANNED = "not_scanned"


class MessageImage(Base):
    """人對人訊息附的一張圖片(T56;`docs/plans/對話傳圖片計畫書.md` §2.1)。

    🔴 `data` 是**伺服器重新編碼過的**位元組(`app/images.py::reencode`):沒有 EXIF、方向已轉正、長邊 ≤ 2048。
       原始位元組、原始檔名、上傳者說的 Content-Type **都不存**(可能含 GPS、個資或案件名)。
    🔴 `scan_status` 在掃毒接上之前一律 `not_scanned`(共通紅線:未接上的能力不得預設樂觀值)。
    ⚠ 一則訊息最多一張(`message_id` 唯一);訊息刪除時圖片跟著刪(CASCADE)—— 圖片離開訊息沒有意義。
    ⚠ 存 PostgreSQL `bytea` 而不是 volume:跟訊息同一個交易、同一份 `pg_dump` 備份(計畫書 §8 ①)。
    """

    __tablename__ = "message_image"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_message_image_message"),
        CheckConstraint("content_type IN ('image/jpeg', 'image/png')", name="ck_message_image_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("message.id", name="fk_message_image_message", ondelete="CASCADE"), nullable=False)
    content_type: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    scan_status: Mapped[str] = mapped_column(String(16), nullable=False, default=SCAN_NOT_SCANNED)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class ThreadParticipant(Base):
    """對話串的參與者(T16a)。讀取權限與「對自己隱藏」都以這一列判定。

    🔴 `sub` **不設外鍵**到 `app_user`:收件人多半沒登入過本服務(同 `message.recipient_sub`)。
    ⚠ `hidden_at` 只影響本人的列表;對方寄來新訊息時清空(計畫書 §3.1)。
    """

    __tablename__ = "thread_participant"
    __table_args__ = (
        # 「我參與的對話」:對話列表的查詢條件
        Index("ix_thread_participant_sub", "sub"),
    )

    thread_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("thread.id", name="fk_thread_participant_thread", ondelete="CASCADE"),
        primary_key=True)
    sub: Mapped[str] = mapped_column(String(64), primary_key=True)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Announcement(Base):
    """一則公告(**一則對多人**,不逐人複製列)。

    上游 §4.2。有效期以 `starts_at` / `ends_at` 表示;`ends_at` 為 NULL = 無期限。
    """

    __tablename__ = "announcement"
    __table_args__ = (
        CheckConstraint("audience IN ('all')", name="ck_announcement_audience"),
        # 「有效公告」查詢:starts_at <= now AND (ends_at IS NULL OR ends_at > now)
        Index("ix_announcement_window", "starts_at", "ends_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    author_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    # ⚠ 上游 §4.2 用的是 `title`(不是 `subject`)。刻意沿用,見本區塊檔頭。
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    audience: Mapped[str] = mapped_column(String(32), nullable=False, default=AUDIENCE_ALL)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    reads: Mapped[list["AnnouncementRead"]] = relationship(
        back_populates="announcement", cascade="all, delete-orphan"
    )


class AnnouncementRead(Base):
    """某人讀過某則公告(上游 §4.2)。

    🔴 **這裡設外鍵,而 `Message.recipient_sub` 不設 —— 兩者相反是刻意的:**
       要標記公告已讀,你**必然已經登入過**,所以 `app_user` 那一列必定存在;
       而推送可以送給從未登入過的人。
       ⚠ 這在日後看起來會像不一致,所以理由寫在兩邊的註釋裡,不只寫在日誌。
    """

    __tablename__ = "announcement_read"
    __table_args__ = (
        # 公告不逐人複製列,已讀逐人一列 —— 沒有這個唯一約束時,
        # 重複標已讀會長出重複列,而**已讀在畫面上仍然正常**,只有列數在悄悄長。
        UniqueConstraint("announcement_id", "user_sub", name="uq_announcement_read"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    announcement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("announcement.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_sub: Mapped[str] = mapped_column(
        String(64), ForeignKey("app_user.sub", ondelete="CASCADE"), nullable=False, index=True
    )
    read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    announcement: Mapped[Announcement] = relationship(back_populates="reads")


# ═══════════════════════════════════════════════════════════════════════
# T16f:管理員訊息查詢的稽核表(憲法 v1.12 A.3 唯一例外,條件 ①)
#
# 🔴 **只能新增。** 程式碼裡沒有任何 UPDATE / DELETE 這張表的路徑
#    (`tests/test_message_audit.py::test_no_code_path_updates_or_deletes_the_audit_table`
#    以 AST 掃 `app/`);PostgreSQL 上另有觸發器擋 UPDATE / DELETE / TRUNCATE(`0005`)。
#    ⚠ SQLite(單元測試)沒有那個觸發器 —— 資料庫那一層只在 `tests/test_schema.py` 的真 PG 上驗。
# 🔴 沒有保留期、沒有清除工具(計畫書 §3.7)。
# ═══════════════════════════════════════════════════════════════════════
AUDIT_REASON_MAX = 200


class MessageQueryAudit(Base):
    """一次訊息查詢:誰、何時、為什麼、查什麼、看到哪幾則。

    `criteria`:表單原樣 + 換算後的 `sub`(JSON 物件)。
    `message_ids`:**畫面上出現的每一則**的 id,依畫面順序(JSON 陣列)。
    🔴 這兩欄與 `reason` 都是**個資等級**的內容(條件可能是人名、事由可能寫案情):
       只存在這張表與稽核檢視頁,**不進 log**(A.3 例外條件 ②)。
    """

    __tablename__ = "message_query_audit"
    __table_args__ = (
        Index("ix_message_query_audit_queried", "queried_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    queried_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    reason: Mapped[str] = mapped_column(String(AUDIT_REASON_MAX), nullable=False)
    criteria: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_count: Mapped[int] = mapped_column(Integer, nullable=False)
    message_ids: Mapped[list] = mapped_column(JSON, nullable=False)


# ═══════════════════════════════════════════════════════════════════════
# T14a:推送 API 的兩張表(S2S 路徑專用)
#
# 🔴 **為什麼是兩張新表,而不是在 `message` 上加欄位:**
#    上游 §2.1 的退路是「併回 compliance 的成本=**搬四張表**」。在 `message` 上
#    長出 S2S 專用的欄位(呼叫方、去重 key、觸發者),搬表就變成一次資料遷移。
#    這兩張表只屬於「獨立服務 + S2S 推送」這個形態;併回 compliance 時,
#    推送會變成它的內部呼叫,兩張表直接不需要。
# ═══════════════════════════════════════════════════════════════════════

# 🔴 與 `Message.source_app` 的欄寬**必須一致**:標籤會被原樣複製過去。
#    大於它的話,登記一個長標籤會成功,而**每一次推送都在 INSERT 時 500** ——
#    PostgreSQL 對 VARCHAR(n) 超長是報錯、SQLite 是無視(本機綠、上線 500)。
#    守門:`tests/test_schema.py::test_source_label_fits_the_column_it_is_copied_into`
SOURCE_LABEL_MAX = 32
# Keycloak 的 client_id 上限是 255;取同值,免得合法的 client 登記不進來
AZP_MAX = 255
IDEMPOTENCY_KEY_MAX = 128


class SourceApp(Base):
    """來源系統登記表:`azp`(呼叫方 client_id)→ 顯示標籤 + 啟用旗標。

    我方 2026-08-24 答覆 portal Q2 的落點:「資料庫表 `source_app`,以 `azp` 為主鍵;
    新增來源=管理後台加一列;可停用單一來源而不動程式」。

    🔴 **未登記的 `azp` 一律 403**(deny-by-default,契約 §11.5 第 3 條),
       不 fallback 成「未知來源」—— 通知以來源標籤當寄件人顯示,
       一個能自稱來源的呼叫方就是釣魚載具。
    ⚠ **停用而不刪除**(與 `UserRole.enabled` 同一個理由):有推送歷史的來源,
      它的稽核收據指著它;刪除會讓「這則是誰推的」失去對象。
    """

    __tablename__ = "source_app"

    azp: Mapped[str] = mapped_column(String(AZP_MAX), primary_key=True)
    # 顯示標籤:以「寄件人」的位置顯示給**每一個收件人**(階段一零人名:
    # 這裡放的是系統名,例「TRF 系統」,**不得是人名**)
    label: Mapped[str] = mapped_column(String(SOURCE_LABEL_MAX), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 誰登記的:管理員的 sub(稽核用途;**不存姓名**)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class PushReceipt(Base):
    """一次成功推送的收據:去重的依據,**同時是 `X-User-Id` 的持久稽核紀錄**。

    🔴 **`(azp, idempotency_key)` 唯一** —— key 以**呼叫方**為範圍:
       全域唯一的話,B 系統的推送會被「回放」成 A 系統的那一則(跨來源外洩)。
       這個約束也是並行重送時**唯一**擋住重複訊息的東西(先查後寫之間有空窗)。

    🔴 **窗口(24h)以 `created_at` 比對判定,不靠刪列** —— 本服務刻意沒有排程器
       (A.1 極簡棧),而收據同時是稽核紀錄:每日刪收據就是每日刪稽核。
       保留期跟著訊息走(`message_id` 外鍵 CASCADE,N3 定案時一併處理)。
       ⚠ 這與 2026-08-24 答覆 Q3「每日 DELETE」的**內部**描述不同,對外語意不變,
         理由見 dev-log `2026-09-23_T14a` 設計決定 1。
    """

    __tablename__ = "push_receipt"
    __table_args__ = (
        UniqueConstraint("azp", "idempotency_key", name="uq_push_receipt_azp_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # ⚠ 外鍵**不** CASCADE:登記表只停用不刪除;有歷史的來源刪不掉是對的
    azp: Mapped[str] = mapped_column(
        String(AZP_MAX), ForeignKey("source_app.azp"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(IDEMPOTENCY_KEY_MAX), nullable=False)
    # 請求內容的 SHA-256(十六進位)。同 key 不同內容 → 422,見 `repo.push_notification`
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("message.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # `X-User-Id`:觸發這個事件的**人**(稽核鏈;portal 加嚴條件)。只存 sub。
    actor_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


# ═══════════════════════════════════════════════════════════════════════
# T26:平台名冊(portal-admin `GET /v1/s2s/directory` 的落地副本)
#
# 🔴 這是**副本,不是真相來源**:真相在 Keycloak / portal。本服務只在管理員按
#    「從平台同步」→ 預覽 → 確認之後才寫入(`app/directory.py`)。
# 🔴 契約 v4.0 §4.2:人員資料在平台內**可存、可顯示於需登入的頁面**;仍然不可以 ——
#    ① 拿它當鍵或授權依據(身分只認 `sub`;授權只看 `user_role`,源碼測試釘住);
#    ② 進應用程式 log(log 只記 sub 與數字)。
# ⚠ 資料最少化:~~portal 名冊另有 `email`、`employee_no`,本服務用不到,**不存**。~~
#   T35b(2026-12-04,公告寄 Email):**`email` 改為存**,但只存 `email_verified=true` 的(契約 §4.2b 第 2 條);
#   不建索引、不設唯一、不當查詢條件(§4.2b 第 9 條;`tests/test_announce_email_t35b.py` 源碼守門)。
#   `employee_no` 仍用不到,仍不存。
# ═══════════════════════════════════════════════════════════════════════

DIRECTORY_NAME_MAX = 128
# RFC 5321 的路徑長度上限;`app/directory.py::_verified_email` 以同一個值為界
EMAIL_MAX = 254


class DirectoryPerson(Base):
    """平台名冊上的一個帳號(含沒登入過、已停用、共用帳號)。

    🔴 **刻意不設外鍵到 `app_user`**:名冊裡的人多半從未登入過本服務,
       而「先派角色」要能對他們動手(同 `Message.recipient_sub` 的理由)。
    🔴 **不刪列**:名冊裡消失的人標 `present=False`、停用的人標 `enabled=False`
       —— 歷史訊息與稽核要對得回是誰(portal 手冊 §6 第 2 條)。
    """

    __tablename__ = "directory_person"

    sub: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 登入帳號;**會改名,不可當鍵**(手冊 §4.2)
    username: Mapped[str] = mapped_column(String(DIRECTORY_NAME_MAX), nullable=False, default="")
    name_zh: Mapped[str | None] = mapped_column(String(DIRECTORY_NAME_MAX), nullable=True)
    name: Mapped[str | None] = mapped_column(String(DIRECTORY_NAME_MAX), nullable=True)
    # 部門顯示名(同步時由 `org[]` 組好,例「新竹 / RF 測試部」);多個部門以「、」分隔
    org_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 原始部門路徑(留給日後依部門篩選;顯示用 `org_label`)
    org_paths: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 多人共用的帳號:不得授 admin / announcer(T26 計畫書 §3.4,Benny 2026-12-03 核可)
    shared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 最近一次名冊裡有沒有這個人
    present: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # T35b:**已驗證**的信箱(公告寄 Email 用);未驗證、沒有、portal 舊版沒給驗證欄 → NULL。
    # 🔴 不建索引、不設唯一:email 不是身分鍵,也不是查詢條件(只在寄信時逐列讀出)
    email: Mapped[str | None] = mapped_column(String(EMAIL_MAX), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class DirectorySyncRun(Base):
    """一次名冊同步的紀錄:誰、何時、數量。**不存名冊內容**。"""

    __tablename__ = "directory_sync_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    actor_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    # portal 產生名冊的時間(UTC);portal 沒給時為 NULL
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    added: Mapped[int] = mapped_column(Integer, nullable=False)
    disabled: Mapped[int] = mapped_column(Integer, nullable=False)
    changed: Mapped[int] = mapped_column(Integer, nullable=False)
    gone: Mapped[int] = mapped_column(Integer, nullable=False)


# ═══════════════════════════════════════════════════════════════════════
# T35b:公告寄 Email(《公告寄 Email 計畫書》v1.2 §3.4、§3.5;migration `0006`)
# ═══════════════════════════════════════════════════════════════════════

# 與 `alembic/versions/0006_announcement_email.py::_STATUS_CHECK` 同一組值
EMAIL_RUN_SENDING = "sending"
EMAIL_RUN_DONE = "done"
EMAIL_RUN_INTERRUPTED = "interrupted"
EMAIL_RUN_STATUSES = (EMAIL_RUN_SENDING, EMAIL_RUN_DONE, EMAIL_RUN_INTERRUPTED)


class EmailOptout(Base):
    """「公告不要寄到我的 Email」:有一列 = 不收(預設收,計畫書 §8 ③)。

    🔴 只存 `sub` 與時間:不存信箱(信箱在名冊上,會變;意願跟著人走,不跟著信箱走)。
    🔴 不設外鍵:名冊重建、或那個人消失後又回來,意願都要還在。
    寫入路徑只有設定頁(`app/routes_settings.py`),且 `sub` 一律取自 token。
    """

    __tablename__ = "email_optout"

    sub: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class AnnouncementEmailRun(Base):
    """一則公告的寄信紀錄:誰按的、寄了幾封、狀態。**不存收件人清單、不存信箱**。

    🔴 `announcement_id` UNIQUE:一則公告最多寄一次(計畫書 §3.4,不提供重寄)。
    🔴 (actor_sub, submit_key) UNIQUE:同一個人同一次送出只寄一次(T35e 複驗 F1:連點兩下原本會建出兩則公告)。
    🔴 外鍵不 CASCADE:寄過信的公告刪不掉是對的(本服務目前沒有刪公告的路徑)。
    T35b 只建表;寫入在 T35c。
    """

    __tablename__ = "announcement_email_run"
    __table_args__ = (
        UniqueConstraint("announcement_id", name="uq_announcement_email_run_announcement"),
        UniqueConstraint("actor_sub", "submit_key", name="uq_announcement_email_run_actor_submit_key"),
        CheckConstraint(
            "status IN ('sending', 'done', 'interrupted')", name="ck_announcement_email_run_status"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    announcement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("announcement.id"), nullable=False
    )
    actor_sub: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    recipients: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 送出代碼:表單的一次性 UUID,或 API 的 `Idempotency-Key`(1–128 個可見 ASCII)
    submit_key: Mapped[str] = mapped_column(String(128), nullable=False)
