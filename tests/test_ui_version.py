# -*- coding: utf-8 -*-
"""T29:頁尾標示目前跑的版本(Benny 2026-12-03「頁面標註版本」)。

為什麼要有:同一天換了兩次版(0.1.5 → 0.1.7),從畫面上分不出正式站跑的是哪一版。
🔴 版號唯一來源是 `app.__version__`(第八條4 的常數;`release-image` 驗它 = tag = compose)。
   模板寫死的話,下一次換版頁面就會說謊,而且沒有任何測試會紅 —— 第 3 支釘的就是這個。
"""
from __future__ import annotations

import re

import app
from tests.conftest import ROOT, _login


def _brand(page: str) -> str:
    """頁尾品牌那一格的純文字(共用版面 `app-footer-brand`)。"""
    m = re.search(r'<span class="app-footer-brand">(.*?)</span>', page, re.S)
    assert m, "頁面沒有共用版面的頁尾品牌格"
    return " ".join(re.sub(r"<[^>]+>", "", m.group(1)).split())


def test_inbox_footer_shows_running_version(app_client, db_session):
    """登入後的收件匣:頁尾品牌格以 `v<版號>` 結尾。"""
    http, transport = app_client
    _login(http, transport)
    page = http.get("/inbox/").text
    assert _brand(page) == f"Sporton 統一入口 · 站內信 · v{app.__version__}", _brand(page)


def test_logged_out_page_shows_same_version(app_client):
    """不需登入的頁也顯示同一個版號(`/inbox/health` 本來就公開回傳 version,不是新的揭露)。"""
    http, _ = app_client
    r = http.get("/inbox/logged-out/")
    assert r.status_code == 200
    assert _brand(r.text).endswith(f"v{app.__version__}"), _brand(r.text)


def test_version_not_hardcoded_in_templates():
    """模板原始碼不得出現版號字面值 —— 只准經 `app_version` 取常數。"""
    hits = [p.relative_to(ROOT).as_posix()
            for p in (ROOT / "app" / "templates").rglob("*.html")
            if app.__version__ in p.read_text(encoding="utf-8")]
    assert not hits, f"模板寫死了版號 {app.__version__}:{hits}"
    base = (ROOT / "app" / "templates" / "layout" / "base.html").read_text(encoding="utf-8")
    assert "{{ app_version }}" in base, "共用版面沒有經 `app_version` 取版號"
