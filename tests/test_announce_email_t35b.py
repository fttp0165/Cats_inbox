# -*- coding: utf-8 -*-
"""T35b:名冊存**已驗證**的 email + 退訂 + 「設定」頁。

計畫:`docs/dev-logs/2026-12-04_T35b_名冊存已驗證email與退訂.md`(驗收 1–3、5、6)。
上位:`docs/plans/公告寄Email計畫書.md` v1.2 §3.5、§3.6;契約 §4.2b 第 2、8、9 條。
migration `0006` 的雙向與約束在 `tests/test_schema.py`(要真的 PostgreSQL)。

🔴 測試資料全是虛構的人與 `example.com` 信箱(憲法第三條3)。
🔴 被拒的情況同時斷言**零寫入**:只看狀態碼的話,「先寫一列再丟 403」會全綠。
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone

import pytest

from tests.conftest import ROOT, _login
from tests.test_directory import (
    P_NEW,
    P_SHARED,
    SELF_SUB,
    _admin,
    _commit,
    _count,
    _payload,
    _people,
    _sync_to_preview,
)

OTHER_SUB = "66666666-7777-8888-9999-aaaaaaaaaaaa"
MY_MAIL = "me@example.com"
OTHER_MAIL = "someone-else@example.com"
OPT_OFF_TEXT = "名冊上沒有你已驗證的信箱"


# ─────────────────────────────────────────────────────────────────────
# 共用工具
# ─────────────────────────────────────────────────────────────────────
def _email_of(**fields):
    """只解析一個人,回傳他的 `Person.email`。"""
    from app.directory import parse_directory

    user = {"sub": P_NEW, "username": "9001", "enabled": True, "shared": False, **fields}
    return parse_directory({"users": [user]}).people[0].email


def _mail_payload(verified: dict, emails: dict | None = None) -> dict:
    """T26 的虛構名冊 + 指定每個人的 `email` / `email_verified`。

    參數: verified — {sub: email_verified 的值};不在表上的人**不帶**這一欄(模擬舊版 portal)
          emails — {sub: email};覆寫 `_payload()` 原本的值
    """
    payload = copy.deepcopy(_payload())
    for u in payload["users"]:
        if emails and u["sub"] in emails:
            u["email"] = emails[u["sub"]]
        if u["sub"] in verified:
            u["email_verified"] = verified[u["sub"]]
    return payload


def _seed_directory(db_session, rows) -> None:
    """直接在名冊放人(設定頁測試不必走一次同步)。rows = [(sub, email 或 None), ...]"""
    from app.models import DirectoryPerson

    for sub, email in rows:
        db_session.add(DirectoryPerson(
            sub=sub, username=sub[:4], org_paths=["/org/HY/rf"], enabled=True, shared=False,
            present=True, email=email, synced_at=datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc),
        ))
    db_session.commit()


def _optouts(db_session) -> set[str]:
    from app.models import EmailOptout

    db_session.expire_all()
    return {r.sub for r in db_session.query(EmailOptout).all()}


def _csrf(http) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', http.get("/inbox/settings").text)
    assert m, "設定頁沒有 csrf_token"
    return m.group(1)


def _set(http, want: str, *, token=None, extra: dict | None = None):
    """送設定表單。token=None 取頁面上的;token=False 不帶(驗 CSRF)。"""
    data = {"want": want, **(extra or {})}
    if token is not False:
        data["csrf_token"] = token or _csrf(http)
    return http.post("/inbox/settings/email", data=data, follow_redirects=False)


# ═══════════════════════════════════════════════════════════════════
# 1. 解析:只有 `email_verified is True` 才存(驗收 1)
# ═══════════════════════════════════════════════════════════════════
def test_verified_email_is_kept():
    assert _email_of(email="x@example.com", email_verified=True) == "x@example.com"


def test_surrounding_whitespace_is_trimmed_case_is_kept():
    """去頭尾空白;大小寫原樣(寄信端不需要正規化,改了反而和 Keycloak 上的對不起來)。"""
    assert _email_of(email="  Mixed.Case@Example.com ", email_verified=True) == "Mixed.Case@Example.com"


@pytest.mark.parametrize("flag", [False, None, "true", 1, "1", [True]])
def test_anything_but_true_is_not_verified(flag):
    """🔴 `is True` 而不是 truthy:字串 `"true"`、`1` 都不算(拿不準就從嚴,同 `enabled`)。"""
    assert _email_of(email="x@example.com", email_verified=flag) is None


def test_missing_email_verified_means_none_and_is_not_malformed():
    """portal 還沒部署 0.2.25 → 沒有這一欄:一律 None,但**不**擋整份名冊(那是選填欄位)。"""
    assert _email_of(email="x@example.com") is None


@pytest.mark.parametrize("bad", [
    "", "   ", "no-at-sign", "a@@example.com", "a@b@example.com", "@example.com", "x@",
    "a b@example.com", "x@exa mple.com", "x@example.com\r\nBcc: a@example.com", "x\r@example.com", "x\x00@example.com",
    "x​@example.com", "x@" + "a" * 260 + ".com", "@", "a@",
    123, None, ["x@example.com"],
])
def test_malformed_address_is_dropped(bad):
    """形狀不對的信箱一律不存(寄給它只會退信,或寄到 relay 解讀成別的東西)。"""
    assert _email_of(email=bad, email_verified=True) is None


def test_email_is_part_of_change_detection():
    from app.directory import Person

    a = Person(sub="s", username="u", name_zh=None, name=None, org_label=None, org_paths=(),
               enabled=True, shared=False, email="a@example.com")
    b = Person(sub="s", username="u", name_zh=None, name=None, org_label=None, org_paths=(),
               enabled=True, shared=False, email=None)
    assert a.fields() != b.fields(), "🔴 信箱變了卻不算資料變更 → 寫入時不會覆寫,已撤銷驗證的信箱會一直留著"


# ═══════════════════════════════════════════════════════════════════
# 2. 同步:存、覆寫成 NULL、預覽人數(驗收 1–3)
# ═══════════════════════════════════════════════════════════════════
def test_sync_stores_only_verified_and_preview_counts_them(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    payload = _mail_payload({P_NEW: True, P_SHARED: False}, emails={P_SHARED: "lab@example.com"})
    preview = _sync_to_preview(http, transport, clock, payload)
    assert _count(preview.text, "email") == 1
    assert "x@example.com" not in preview.text, "🔴 預覽頁列出了信箱(只給人數)"
    _commit(http)
    people = _people(db_session)
    assert people[P_NEW].email == "x@example.com"
    assert people[P_SHARED].email is None, "🔴 未驗證的信箱被存下來了(契約 §4.2b 第 2 條)"
    assert people[SELF_SUB].email is None


def test_unverified_later_overwrites_to_null(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}))
    _commit(http)
    assert _people(db_session)[P_NEW].email == "x@example.com"

    preview = _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: False}))
    assert (_count(preview.text, "changed"), _count(preview.text, "email")) == (1, 0)
    _commit(http)
    assert _people(db_session)[P_NEW].email is None, "🔴 驗證被撤銷,舊信箱卻還留著"


def test_cleared_address_overwrites_to_null(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}))
    _commit(http)
    _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}, emails={P_NEW: ""}))
    _commit(http)
    assert _people(db_session)[P_NEW].email is None


def test_changed_address_counts_as_change(app_client_bootstrap, clock, db_session):
    http, transport = _admin(app_client_bootstrap)
    _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}))
    _commit(http)
    preview = _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}, emails={P_NEW: "y@example.com"}))
    assert _count(preview.text, "changed") == 1
    _commit(http)
    assert _people(db_session)[P_NEW].email == "y@example.com"


def test_old_portal_without_the_field_stores_nothing(app_client_bootstrap, clock, db_session):
    """portal 0.2.24(沒有 `email_verified`):同步照常,信箱一律 NULL —— cats-inbox 可以先上線(fail-closed)。"""
    http, transport = _admin(app_client_bootstrap)
    preview = _sync_to_preview(http, transport, clock, _mail_payload({}))
    assert _count(preview.text, "email") == 0
    _commit(http)
    assert all(p.email is None for p in _people(db_session).values())


def test_sync_log_never_contains_addresses(app_client_bootstrap, clock, capsys):
    http, transport = _admin(app_client_bootstrap)
    capsys.readouterr()
    _sync_to_preview(http, transport, clock, _mail_payload({P_NEW: True}))
    _commit(http)
    assert "x@example.com" not in capsys.readouterr().out, "🔴 信箱進了 log"


# ═══════════════════════════════════════════════════════════════════
# 3. 設定頁(驗收 5)
# ═══════════════════════════════════════════════════════════════════
def test_settings_requires_login(app_client):
    http, _transport = app_client
    assert http.get("/inbox/settings", follow_redirects=False).status_code == 401
    assert http.post("/inbox/settings/email", data={"want": "off"}, follow_redirects=False).status_code in (401, 403)


def test_settings_is_403_without_any_role(app_client_no_autogrant, db_session):
    http, transport = app_client_no_autogrant
    _login(http, transport)
    assert http.get("/inbox/settings", follow_redirects=False).status_code == 403


def test_reader_sees_own_address_only_and_nav_link(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    _seed_directory(db_session, [(SELF_SUB, MY_MAIL), (OTHER_SUB, OTHER_MAIL)])
    r = http.get("/inbox/settings")
    assert r.status_code == 200, r.text[:300]
    assert MY_MAIL in r.text
    assert OTHER_MAIL not in r.text, "🔴 設定頁出現別人的信箱"
    assert r.headers.get("cache-control") == "no-store"
    assert 'href="/inbox/settings"' in http.get("/inbox/").text, "導覽列沒有「設定」"
    # 預設收(計畫書 §8 ③):開關顯示為「收」
    assert 'data-state="on"' in r.text


def test_settings_says_when_there_is_no_verified_address(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    _seed_directory(db_session, [(SELF_SUB, None)])
    assert OPT_OFF_TEXT in http.get("/inbox/settings").text


def test_settings_page_states_the_department_scope(app_client, db_session):
    """只寄 CB、HY(Benny 2026-12-04「寄信只寄CB 與HY」)—— 其他部門的人要看得到自己為什麼收不到。"""
    http, transport = app_client
    _login(http, transport)
    text = http.get("/inbox/settings").text
    assert "CB" in text and "HY" in text


def test_opt_out_then_back_in_is_idempotent(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    for _ in range(2):
        r = _set(http, "off")
        assert r.status_code == 303 and r.headers["location"].endswith("/inbox/settings"), r.headers.get("location")
        assert _optouts(db_session) == {SELF_SUB}
    assert 'data-state="off"' in http.get("/inbox/settings").text
    for _ in range(2):
        assert _set(http, "on").status_code == 303
        assert _optouts(db_session) == set()


def test_opt_out_without_csrf_is_403_and_writes_nothing(app_client, db_session):
    http, transport = app_client
    _login(http, transport)
    r = _set(http, "off", token=False)
    assert r.status_code == 403
    assert _optouts(db_session) == set()


@pytest.mark.parametrize("want", ["", "x", "OFF", "yes", "0"])
def test_unknown_want_is_400_and_writes_nothing(app_client, db_session, want):
    http, transport = app_client
    _login(http, transport)
    assert _set(http, want).status_code == 400
    assert _optouts(db_session) == set()


def test_form_sub_is_ignored(app_client, db_session):
    """🔴 寫入的 `sub` 一律取 token:表單塞別人的 sub,動到的仍只有自己。"""
    http, transport = app_client
    _login(http, transport)
    _set(http, "off", extra={"sub": OTHER_SUB, "user_sub": OTHER_SUB})
    assert _optouts(db_session) == {SELF_SUB}


def test_settings_endpoint_has_no_identity_parameter(app_client):
    """端點簽章上沒有任何身分欄位(同 `sender_sub` 一律取 token 的守門寫法)。"""
    import inspect

    from fastapi import params as fastapi_params

    from tests.conftest import iter_routes

    http, _transport = app_client
    found = False
    for path, methods, endpoint in iter_routes(http.app):
        if path == "/inbox/settings/email" and "POST" in methods:
            found = True
            forms = [n for n, p in inspect.signature(endpoint).parameters.items()
                     if isinstance(p.default, fastapi_params.Form)]
            assert forms == ["want"], f"🔴 設定端點收了 {forms}"
    assert found, "沒有 POST /inbox/settings/email"


def test_opt_out_log_has_sub_and_choice_but_no_address(app_client, db_session, capsys):
    http, transport = app_client
    _login(http, transport)
    _seed_directory(db_session, [(SELF_SUB, MY_MAIL)])
    capsys.readouterr()
    http.get("/inbox/settings")
    _set(http, "off")
    out = capsys.readouterr().out
    assert MY_MAIL not in out, "🔴 信箱進了 log"
    events = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    hit = [e for e in events if e.get("event") == "email_optout_set"]
    assert hit and hit[-1].get("sub") == SELF_SUB and hit[-1].get("want") == "off", hit


# ═══════════════════════════════════════════════════════════════════
# 4. 源碼守門(驗收 6;契約 §4.2b 第 9 條:email 不是查詢鍵)
# ═══════════════════════════════════════════════════════════════════
_EMAIL_LOOKUPS = (
    r"DirectoryPerson\.email\s*(==|!=)",
    r"\.email\.(ilike|like|in_|contains|startswith|endswith)\(",
    r"filter_by\([^)]*\bemail\s*=",
    r"WHERE[^\"']*\bemail\b",
)


def test_no_query_uses_email_as_a_condition():
    hits = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pat in _EMAIL_LOOKUPS:
            for m in re.finditer(pat, text):
                hits.append(f"{path.relative_to(ROOT)}: {m.group(0)}")
    assert not hits, "🔴 以 email 當查詢條件(email 不是身分鍵):\n" + "\n".join(hits)


def test_email_guard_actually_matches():
    """守門自己要咬得到:四種寫法各餵一次,都要命中(否則上一支永遠綠)。"""
    samples = [
        "q.where(DirectoryPerson.email == x)",
        "DirectoryPerson.email.ilike('%a%')",
        "s.query(X).filter_by(sub=s, email=e)",
        'text("SELECT 1 FROM directory_person WHERE email = :e")',
    ]
    for sample in samples:
        assert any(re.search(p, sample) for p in _EMAIL_LOOKUPS), sample


def test_email_column_has_no_index_or_unique():
    from app.models import DirectoryPerson

    col = DirectoryPerson.__table__.c.email
    assert col.nullable and not col.index and not col.unique
    for idx in DirectoryPerson.__table__.indexes:
        assert "email" not in idx.columns, f"🔴 email 有索引:{idx.name}"


def test_authz_still_never_reads_directory_or_optout():
    for rel in ("app/authz.py", "app/deps.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for needle in ("EmailOptout", "email_optout", "DirectoryPerson", ".email"):
            assert needle not in text, f"🔴 {rel} 觸及 {needle}:授權只看本地角色"


def test_email_run_status_values_match_migration():
    """model 的 CHECK 與 `0006` 的 CHECK 是同一組值(migration 刻意不 import 應用程式碼,所以要對一次)。"""
    from app.models import EMAIL_RUN_STATUSES, AnnouncementEmailRun

    mig = (ROOT / "alembic" / "versions" / "0006_announcement_email.py").read_text(encoding="utf-8")
    m = re.search(r'_STATUS_CHECK = "status IN \(([^)]*)\)"', mig)
    assert m, "0006 沒有 _STATUS_CHECK"
    assert tuple(re.findall(r"'([a-z]+)'", m.group(1))) == EMAIL_RUN_STATUSES
    checks = [c for c in AnnouncementEmailRun.__table__.constraints if getattr(c, "name", "") == "ck_announcement_email_run_status"]
    assert checks and tuple(re.findall(r"'([a-z]+)'", str(checks[0].sqltext))) == EMAIL_RUN_STATUSES
