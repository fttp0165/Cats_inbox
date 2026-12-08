# -*- coding: utf-8 -*-
"""平台名冊同步(T26):解析 portal 名冊 → 計算預覽 → 確認後寫入。

用途: 讓管理員在角色後台看到**所有人**(含沒登入過、已停用、共用帳號),並對沒登入過的人先派角色。
來源: portal-admin `GET /v1/s2s/directory`(契約 §11.10 使用者代辦;形狀見 portal 手冊 §4)。
計畫: `docs/plans/管理員所有人列表計畫書.md` §3。

副作用: 只有 `apply_snapshot()` 寫資料庫(`directory_person`、`directory_sync_run`);
        其餘函式都是純計算。

🔴 本模組的四條紅線:
   ① **名冊不參與授權**:角色仍只看 `user_role`、身分只認 `sub`(契約 §4.2.2)。
      `app/authz.py`、`app/deps.py` 不得 import 本模組(`tests/test_directory.py` 源碼檢查釘住)。
   ② **全有或全無**:名冊形狀不對就整份不收(`DirectoryMalformed`)—— 半份名冊會讓沒讀到的人
      被當成「平台沒有」而標成消失(手冊 §5)。
   ③ **不刪列**:停用的標 `enabled=False`、名冊裡消失的標 `present=False`(歷史訊息要對得回是誰)。
   ④ **名冊內容不進 log**:log 只記操作者 `sub` 與數字;姓名、帳號、部門、**信箱**一律不記(本專案紅線)。
   ⑤ T35b:**只存已驗證的信箱**(`email_verified is True`,契約 §4.2b 第 2 條);信箱不是鍵、不當查詢條件(第 9 條)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DIRECTORY_NAME_MAX, EMAIL_MAX, DirectoryPerson, DirectorySyncRun

# 預覽頁每一類最多列幾個人(全公司名冊可能上千人;數字一律是全量,名單只是抽樣給人眼看)
PREVIEW_LIST_MAX = 50


class DirectoryMalformed(ValueError):
    """名冊形狀不對(整份不收)。訊息只說哪一類不對,**不帶原值**(原值是人員資料)。"""


@dataclass(frozen=True)
class Person:
    """名冊上的一個帳號(已正規化,可直接寫進 `directory_person`)。"""

    sub: str
    username: str
    name_zh: str | None
    name: str | None
    org_label: str | None
    org_paths: tuple[str, ...]
    enabled: bool
    shared: bool
    # T35b:已驗證的信箱;沒有就 None。預設值讓 T26 時代的呼叫端不必改
    email: str | None = None

    def fields(self) -> tuple:
        """比對「資料有沒有變」用的欄位組(不含 sub 與時間)。

        🔴 含 `email`(T35b):信箱變了、驗證被撤銷都要算「資料變更」—— 否則寫入時不會覆寫,
           已撤銷驗證的信箱會一直留在本地、繼續收到公告。
        """
        return (self.username, self.name_zh, self.name, self.org_label,
                tuple(self.org_paths), self.enabled, self.shared, self.email)


@dataclass(frozen=True)
class Snapshot:
    """一份完整、已驗過形狀的名冊。"""

    generated_at: datetime | None
    people: tuple[Person, ...]


@dataclass
class Preview:
    """寫入前給管理員看的差異(存在伺服器記憶體,10 分鐘過期;見 `SessionStore.put_preview`)。

    🔴 綁 `actor_sub`:預覽頁與寫入端點都會比對「現在操作的人 == 按下同步的人」。
    """

    actor_sub: str
    snapshot: Snapshot
    counts: dict[str, int]
    added: list[Person] = field(default_factory=list)
    changed: list[Person] = field(default_factory=list)
    gone: list[DirectoryPerson | dict] = field(default_factory=list)


# ── 解析 ──────────────────────────────────────────────────────────────
def _text(value, *, limit: int = DIRECTORY_NAME_MAX) -> str | None:
    """取一個顯示用字串;不是非空字串就當作沒有,過長截斷(欄寬 128)。"""
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return None


# T35e 複驗 F3:會讓位址被郵件程式改寫、或讓 smtplib 以 ASCII 送 RCPT 時丟例外的字元。
#   RFC 5322 的 specials(不含 `@` 與 `.`)+ 反斜線。帶引號的 local-part 合法但本服務不收:
#   平台信箱不會長那樣,收了反而要處理引號規則。
_ADDRESS_SPECIALS = frozenset('<>()[],;:"\\')


def mailable_address(addr) -> bool:
    """這個位址能不能放進 SMTP 信封(形狀檢查;**不管**是否已驗證)。

    參數: addr — 信箱字串(已去頭尾空白)
    回傳: 全部成立才 True:長度 3–`EMAIL_MAX`、恰好一個 `@`、`@` 兩側非空、**純 ASCII**、
          沒有 specials(`<>()[],;:"` 與反斜線)、沒有空白與控制字元
    副作用: 無

    🔴 為什麼要純 ASCII(T35e 複驗 F3):smtplib 以 ASCII 編 `RCPT TO`,非 ASCII 位址在那一行丟
       `UnicodeEncodeError` —— 例外落在整批的 `sendmail()` 上,**同一批 50 人全部失敗**;而收件人依 sub 排序,
       每一則公告都是同一批人收不到。國際化信箱(SMTPUTF8)要 relay 支援,本服務不假設它有。
    ⚠ 同步時(`_verified_email`)與選收件人時(`announce_email.select_recipients`)用**同一個**函式:
      兩份檢查會漂移,而寬的那一份會把壞位址放進信封。
    ⚠ 這不是完整的 RFC 5322 驗證;要擋的是「會讓 SMTP 指令或信頭變形」與「明顯不是信箱」的值。
    """
    if not isinstance(addr, str) or not 3 <= len(addr) <= EMAIL_MAX or addr.count("@") != 1:
        return False
    local, _, domain = addr.partition("@")
    if not local or not domain or not addr.isascii():
        return False
    for ch in addr:
        # 空白、CR/LF、NUL 等控制字元,與 specials:任何一個都會讓信頭或 SMTP 指令變形
        if ch.isspace() or not ch.isprintable() or ch in _ADDRESS_SPECIALS:
            return False
    return True


def _verified_email(u: dict) -> str | None:
    """名冊一列 → 可以存的信箱;不能存就 None。

    參數: u — 名冊 `users[]` 的一筆(已確認是 dict)
    回傳: 去頭尾空白後的信箱(大小寫原樣),或 None
    副作用: 無

    🔴 只認 `email_verified is True`(契約 §4.2b 第 2 條):未驗證的信箱不保證屬於那個人,
       寄錯了沒有任何一層會報錯。`is True` 而不是 truthy —— 字串 `"true"`、`1` 都不算(拿不準就從嚴)。
    🔴 `email_verified` 缺欄(portal 還沒部署 0.2.25)→ None,**不是**形狀錯誤:
       它是選填欄位,擋整份名冊會讓同步整個停擺,而 None 已經是安全的那一邊(不寄)。
    形狀檢查見 `mailable_address()`(T35e 複驗 F3 起改為純 ASCII、拒收 specials;
    原本的「不可見格式字元 Cf」已被純 ASCII 涵蓋)。
    ⚠ 不正規化大小寫:寄信端不需要,改了反而和 Keycloak 上的對不起來。
    """
    if u.get("email_verified") is not True:
        return None
    raw = u.get("email")
    if not isinstance(raw, str):
        return None
    addr = raw.strip()
    return addr if mailable_address(addr) else None


def _parse_time(value) -> datetime | None:
    """portal 的 `generated_at`(ISO 8601);解析不了就當作沒給(只是紀錄用,不擋同步)。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def org_label_for(paths, org_names: dict[str, str]) -> str | None:
    """把部門路徑組成人看得懂的名稱。

    參數: paths — 例 `["/org/HY/rf"]`;org_names — `{path: 顯示名}`(來自名冊的 `org[]`)
    回傳: 例 `新竹 / RF 測試部`;多個部門以「、」分隔;一個都組不出來回 None
    副作用: 無

    逐層取前綴(`/org/HY` → `/org/HY/rf`),只用 `org[]` 裡有的那幾層 ——
    `/org` 這種根節點不在 `org[]` 裡,自然被略過。
    ⚠ 某一層在 `org[]` 裡找不到(部門已刪)時退回路徑最後一段,不讓整個人的部門變空白。
    """
    labels = []
    for path in sorted(p for p in paths if isinstance(p, str) and p.startswith("/")):
        parts = [s for s in path.split("/") if s]
        names = []
        for i in range(1, len(parts) + 1):
            prefix = "/" + "/".join(parts[:i])
            if prefix in org_names:
                names.append(org_names[prefix])
        if not names and parts:
            names.append(parts[-1])
        if names:
            labels.append(" / ".join(names))
    return "、".join(labels) if labels else None


def parse_directory(payload) -> Snapshot:
    """驗形狀並正規化 portal 回來的名冊。

    參數: payload — portal 回應的 JSON(已 decode)
    回傳: Snapshot
    錯誤: 形狀不對 → DirectoryMalformed(🔴 整份不收,見模組 docstring ②)
    副作用: 無

    最低要求:頂層是物件、`users` 是清單、每一筆有非空字串 `sub`、`sub` 不重複。
    其餘欄位缺了就當作沒有(顯示「—」),不擋整份 —— 那些只影響顯示。
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("users"), list):
        raise DirectoryMalformed("名冊缺 users 清單")
    org = payload.get("org")
    org_names = {}
    if isinstance(org, list):
        for o in org:
            if isinstance(o, dict) and isinstance(o.get("path"), str):
                org_names[o["path"]] = _text(o.get("name")) or o["path"].rsplit("/", 1)[-1]

    people: dict[str, Person] = {}
    for u in payload["users"]:
        if not isinstance(u, dict):
            raise DirectoryMalformed("users 內有非物件的項目")
        sub = u.get("sub")
        if not isinstance(sub, str) or not sub.strip() or len(sub) > 64:
            raise DirectoryMalformed("users 內有缺 sub 或 sub 不合法的項目")
        if sub in people:
            raise DirectoryMalformed("users 內有重複的 sub")
        paths = tuple(p for p in (u.get("org_paths") or []) if isinstance(p, str))
        people[sub] = Person(
            sub=sub,
            username=_text(u.get("username")) or "",
            name_zh=_text(u.get("name_zh")),
            name=_text(u.get("name")),
            org_label=org_label_for(paths, org_names),
            org_paths=paths,
            # 🔴 缺 `enabled` 當作**停用**,缺 `shared` 當作**共用**:兩者都是「拿不準就從嚴」——
            #    停用的人不能被先派角色、共用帳號不能拿 admin/announcer;放寬的錯比收緊的錯難發現。
            enabled=u.get("enabled") is True,
            shared=u.get("shared") is not False,
            email=_verified_email(u),
        )
    return Snapshot(generated_at=_parse_time(payload.get("generated_at")), people=tuple(people.values()))


# ── 差異 ──────────────────────────────────────────────────────────────
def _existing(db: Session) -> dict[str, DirectoryPerson]:
    return {p.sub: p for p in db.scalars(select(DirectoryPerson))}


def _row_fields(p: DirectoryPerson) -> tuple:
    """資料庫一列 → 與 `Person.fields()` 同順序的欄位組(兩者必須逐項對應,否則每次同步都算「變更」)。"""
    return (p.username, p.name_zh, p.name, p.org_label, tuple(p.org_paths or ()), p.enabled, p.shared, p.email)


def diff(db: Session, snapshot: Snapshot) -> tuple[dict[str, int], list[Person], list[Person], list[DirectoryPerson]]:
    """算出這份名冊相對於現況的差異。

    回傳: (counts, added, changed, gone)
          counts 的鍵 = total / added / changed / gone / disabled / shared / email
            - added   = 本地名冊沒有的人
            - changed = 已有、但資料不同(含「上次消失、這次回來」)
            - gone    = 上次在、這次名冊裡沒有(**只標記,不刪**)
            - disabled / shared = 這份名冊裡**現在**是停用 / 共用帳號的人數(狀態,不是差異)
            - email = 這份名冊裡會存下(已驗證)信箱的人數(T35b;只給數字,預覽頁不列信箱)
    副作用: 只讀資料庫
    """
    existing = _existing(db)
    added, changed = [], []
    for person in snapshot.people:
        row = existing.get(person.sub)
        if row is None:
            added.append(person)
        elif not row.present or _row_fields(row) != person.fields():
            changed.append(person)
    seen = {p.sub for p in snapshot.people}
    gone = [row for sub, row in existing.items() if row.present and sub not in seen]
    counts = {
        "total": len(snapshot.people),
        "added": len(added),
        "changed": len(changed),
        "gone": len(gone),
        "disabled": sum(1 for p in snapshot.people if not p.enabled),
        "shared": sum(1 for p in snapshot.people if p.shared),
        "email": sum(1 for p in snapshot.people if p.email),
    }
    return counts, added, changed, gone


def build_preview(db: Session, snapshot: Snapshot, *, actor_sub: str) -> Preview:
    """組預覽(數字全量,名單各取前 `PREVIEW_LIST_MAX` 位)。

    🔴 `gone` 存成 dict 而不是 ORM 物件:預覽活在 session 範圍之外(記憶體 10 分鐘),
       ORM 物件離開 session 後讀屬性會炸(DetachedInstanceError)。
    """
    counts, added, changed, gone = diff(db, snapshot)
    return Preview(
        actor_sub=actor_sub,
        snapshot=snapshot,
        counts=counts,
        added=added[:PREVIEW_LIST_MAX],
        changed=changed[:PREVIEW_LIST_MAX],
        gone=[{"sub": r.sub, "username": r.username, "name_zh": r.name_zh, "name": r.name,
               "org_label": r.org_label} for r in gone[:PREVIEW_LIST_MAX]],
    )


# ── 寫入 ──────────────────────────────────────────────────────────────
def apply_snapshot(db: Session, snapshot: Snapshot, *, actor_sub: str, now: datetime) -> dict[str, int]:
    """把名冊寫進 `directory_person`,並記一筆 `directory_sync_run`。

    參數: snapshot — 預覽時那一份(🔴 不重新向 portal 取:寫入的必須是管理員看過的那一份)
          actor_sub — 按下「寫入」的人;now — 寫入時間(UTC)
    回傳: 實際寫入時的 counts(以寫入當下的資料庫重算 —— 預覽之後若有人也同步過,數字以這次為準)
    副作用: 🔴 **寫資料庫**:INSERT/UPDATE `directory_person`(以 `sub` 為鍵)、
            UPDATE 消失者的 `present=False`、INSERT 一列 `directory_sync_run`。**不刪任何列**。
    """
    counts, _added, _changed, gone = diff(db, snapshot)
    existing = _existing(db)
    for person in snapshot.people:
        row = existing.get(person.sub)
        if row is None:
            row = DirectoryPerson(sub=person.sub)
            db.add(row)
        row.username = person.username
        row.name_zh = person.name_zh
        row.name = person.name
        row.org_label = person.org_label
        row.org_paths = list(person.org_paths)
        row.enabled = person.enabled
        row.shared = person.shared
        # T35b:未驗證 / 沒有 → 覆寫成 NULL(不是「保留上次的」:驗證被撤銷就不能再寄)
        row.email = person.email
        row.present = True
        row.synced_at = now
    for row in gone:
        row.present = False
    db.add(DirectorySyncRun(
        synced_at=now, actor_sub=actor_sub, generated_at=snapshot.generated_at,
        total=counts["total"], added=counts["added"], disabled=counts["disabled"],
        changed=counts["changed"], gone=counts["gone"],
    ))
    db.flush()
    return counts


def last_sync(db: Session) -> DirectorySyncRun | None:
    """最近一次同步紀錄(角色後台頁首顯示用);沒同步過回 None。"""
    return db.scalar(select(DirectorySyncRun).order_by(DirectorySyncRun.id.desc()).limit(1))


def person_of(db: Session, sub: str) -> DirectoryPerson | None:
    """取名冊上的某人(先派角色前檢查「停用 / 共用帳號」用);🔴 **只供管理後台,不得用於授權**。"""
    return db.get(DirectoryPerson, sub)
