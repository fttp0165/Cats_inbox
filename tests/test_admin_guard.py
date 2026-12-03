# -*- coding: utf-8 -*-
"""T20:管理後台防呆(計畫書 U3;稽核 UXF-03、A11Y-07、SAZ-01、SDP-06 等)。

🔴 起因:管理員按自己那列 admin 欄,一鍵就失去後台;而 bootstrap 清單走的 `grant_role`
   刻意不復活已停用的角色 —— 重新登入也救不回來,唯一的路是對正式庫下 SQL。
"""
from __future__ import annotations

import re
import subprocess
import sys

from tests.conftest import ROOT, _login

SELF_SUB = "11111111-2222-3333-4444-555555555555"     # bootstrap 管理員(替身簽出的 sub)
OTHER_SUB = "22222222-3333-4444-5555-666666666666"
GHOST_SUB = "99999999-0000-0000-0000-000000000000"     # 本地不存在的人
ROLES = "/inbox/admin/users/roles"
PURGE = "/inbox/admin/users/purge-display-names"


def _admin(app_client_bootstrap):
    http, transport = app_client_bootstrap
    _login(http, transport)
    return http


def _csrf(http) -> str:
    html = http.get("/inbox/admin/users").text
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "角色後台沒有 csrf_token"
    return m.group(1)


def _roles_of(db_session, sub) -> list[str]:
    from app.models import AppUser

    db_session.expire_all()
    u = db_session.get(AppUser, sub)
    return u.active_roles() if u else []


def _add_user(db_session, sub, *roles):
    from app.models import AppUser
    from app.repo import grant_role

    db_session.add(AppUser(sub=sub))
    db_session.flush()
    for r in roles:
        grant_role(db_session, sub, r, granted_by="test")
    db_session.commit()


# ═══════════════════════════════════════════════════════════════════
# 1. 不能停用自己的 admin
# ═══════════════════════════════════════════════════════════════════
def test_admin_cannot_disable_own_admin_role(app_client_bootstrap, db_session):
    """停用自己的 admin → 400,而且角色仍啟用(一鍵鎖死後台,救回要動正式庫)。"""
    http = _admin(app_client_bootstrap)
    r = http.post(ROLES, data={"csrf_token": _csrf(http), "sub": SELF_SUB, "role": "admin", "enabled": "0"},
                  follow_redirects=False)
    assert r.status_code == 400, f"預期 400,實得 {r.status_code}"
    assert "admin" in _roles_of(db_session, SELF_SUB), "🔴 400 卻真的停用了自己的 admin"


def test_admin_can_disable_another_admin(app_client_bootstrap, db_session):
    """反向:兩位 admin 時,停用**另一位**照常成功 —— 防呆不得擋到正常管理。"""
    http = _admin(app_client_bootstrap)
    _add_user(db_session, OTHER_SUB, "reader", "admin")
    r = http.post(ROLES, data={"csrf_token": _csrf(http), "sub": OTHER_SUB, "role": "admin", "enabled": "0"},
                  follow_redirects=False)
    assert r.status_code == 303, f"預期 303,實得 {r.status_code}"
    assert "admin" not in _roles_of(db_session, OTHER_SUB)


def test_admin_can_still_disable_own_reader(app_client_bootstrap, db_session):
    """反向:只擋 admin 這一格。停用自己的 reader 不會鎖住後台(admin 不含 read_own),照常成功。"""
    http = _admin(app_client_bootstrap)
    r = http.post(ROLES, data={"csrf_token": _csrf(http), "sub": SELF_SUB, "role": "reader", "enabled": "0"},
                  follow_redirects=False)
    assert r.status_code == 303, f"預期 303,實得 {r.status_code}"


# ═══════════════════════════════════════════════════════════════════
# 2. 對不存在的人派角色
# ═══════════════════════════════════════════════════════════════════
def test_set_role_on_unknown_sub_is_404_and_writes_nothing(app_client_bootstrap, db_session):
    """本地不存在的 sub → 404,零列(SQLite 原本回成功,PostgreSQL 上是外鍵違反 500)。"""
    from sqlalchemy import select

    from app.models import UserRole

    http = _admin(app_client_bootstrap)
    r = http.post(ROLES, data={"csrf_token": _csrf(http), "sub": GHOST_SUB, "role": "reader", "enabled": "1"},
                  follow_redirects=False)
    assert r.status_code == 404, f"預期 404,實得 {r.status_code}"
    assert db_session.scalars(select(UserRole).where(UserRole.sub == GHOST_SUB)).first() is None


# ═══════════════════════════════════════════════════════════════════
# 3. 整批清除要明確確認
# ═══════════════════════════════════════════════════════════════════
def _set_name(db_session, sub, name):
    from app.models import AppUser

    db_session.expire_all()
    db_session.get(AppUser, sub).display_name = name
    db_session.commit()


def _name(db_session, sub):
    from app.models import AppUser

    db_session.expire_all()
    return db_session.get(AppUser, sub).display_name


def test_purge_all_without_confirmation_is_400_and_keeps_cache(app_client_bootstrap, db_session):
    """sub 留空而沒勾「確認整批」→ 400,快取原封不動(原本留空即整批清掉)。"""
    http = _admin(app_client_bootstrap)
    _set_name(db_session, SELF_SUB, "陳測試")
    r = http.post(PURGE, data={"csrf_token": _csrf(http), "sub": ""}, follow_redirects=False)
    assert r.status_code == 400, f"預期 400,實得 {r.status_code}"
    assert _name(db_session, SELF_SUB) == "陳測試", "🔴 沒確認卻整批清掉了"


def test_purge_all_with_confirmation_clears(app_client_bootstrap, db_session):
    """勾了「確認整批」→ 303,快取清空(契約 §4.2a L1 第 7 條的整批清除工具仍然可用)。"""
    http = _admin(app_client_bootstrap)
    _set_name(db_session, SELF_SUB, "陳測試")
    r = http.post(PURGE, data={"csrf_token": _csrf(http), "sub": "", "confirm_all": "1"},
                  follow_redirects=False)
    assert r.status_code == 303, f"預期 303,實得 {r.status_code}"
    assert _name(db_session, SELF_SUB) is None


def test_purge_page_has_explicit_confirmation_and_labels(app_client_bootstrap):
    """表單上有「確認整批」勾選框,兩個輸入都有 label(A11Y-07)。"""
    http = _admin(app_client_bootstrap)
    html = http.get("/inbox/admin/users").text
    form = html.split(f'action="/inbox/admin/users/purge-display-names"', 1)[1].split("</form>", 1)[0]
    assert 'name="confirm_all"' in form and 'type="checkbox"' in form, "缺「確認整批清除」勾選框"
    for name in ("sub", "confirm_all"):
        m = re.search(rf'id="([^"]+)"[^>]*name="{name}"|name="{name}"[^>]*id="([^"]+)"', form)
        assert m, f"{name} 輸入框沒有 id"
        assert f'for="{m.group(1) or m.group(2)}"' in form, f"{name} 輸入框沒有對應的 <label>"


# ═══════════════════════════════════════════════════════════════════
# 4. 按鈕寫動作,不寫狀態
# ═══════════════════════════════════════════════════════════════════
def test_role_buttons_say_the_action_not_the_state(app_client_bootstrap):
    """角色按鈕的文字是「停用」/「啟用」(動作),不是「已啟用」(看起來像徽章,一按就生效)。"""
    http = _admin(app_client_bootstrap)
    html = http.get("/inbox/admin/users").text
    buttons = re.findall(r'<button[^>]*class="role-toggle[^"]*"[^>]*>(.*?)</button>', html, re.S)
    assert buttons, "找不到角色按鈕"
    texts = {re.sub(r"<[^>]+>", "", b).strip() for b in buttons}
    assert texts <= {"停用", "啟用"}, f"按鈕文字應為動作:{texts}"


# ═══════════════════════════════════════════════════════════════════
# 5. 救回工具
# ═══════════════════════════════════════════════════════════════════
def test_grant_admin_tool_revives_a_disabled_admin(sqlite_url, db_session):
    """`tools/grant_admin.py --sub` 把停用的 admin 復活,並印出實際變更了幾列。

    🔴 bootstrap 清單救不回來(`grant_role` 刻意不復活),所以需要一個明確啟用的工具;
       它不需要任何人登得進後台 —— 那正是它被需要的時刻。
    """
    from app.repo import set_role_enabled

    _add_user(db_session, OTHER_SUB, "admin")
    set_role_enabled(db_session, OTHER_SUB, "admin", enabled=False)
    db_session.commit()
    assert "admin" not in _roles_of(db_session, OTHER_SUB)

    r = subprocess.run([sys.executable, str(ROOT / "tools" / "grant_admin.py"), "--sub", OTHER_SUB],
                       env={"INBOX_DB_URL": sqlite_url, "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    assert "admin" in _roles_of(db_session, OTHER_SUB), f"工具沒有復活 admin;輸出:{r.stdout}{r.stderr}"
    assert "1" in r.stdout, f"工具沒有印出變更數:{r.stdout!r}"


def test_grant_admin_tool_refuses_unknown_sub(sqlite_url, db_session):
    """本地不存在的 sub → 非零結束、不寫入(打錯一個字元不得憑空建出一個 admin)。"""
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "grant_admin.py"), "--sub", GHOST_SUB],
                       env={"INBOX_DB_URL": sqlite_url, "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode != 0
    # ⚠ 只斷言「非零結束」會**假綠**:工具不存在時 python 也是非零結束(第一版就是這樣綠的)。
    #   要求它說出拒絕的理由,才證明是工具自己擋下的。
    assert "查無此人" in (r.stdout + r.stderr), f"工具沒有說明拒絕理由:{r.stdout}{r.stderr}"
    assert _roles_of(db_session, GHOST_SUB) == []


def test_image_ships_the_tools():
    """映像要帶 `tools/`:救回與清除工具只能在正式機的容器裡跑(SIS-10:原本不在映像內)。"""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^COPY --chown=appuser:appuser tools/ \./tools/$", text, re.M), "Dockerfile 沒有 COPY tools/"
