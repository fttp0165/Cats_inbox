# -*- coding: utf-8 -*-
"""D07 紅測試:推送來源後台(T14a)接上介面改版(T08b/T08c)的共用版面。

🔴 為什麼需要這一檔:
   `/inbox/admin/sources` 寫於 2026-09-23(T14a 分支),介面改版在 2026-10-08(另一條分支)。
   兩條分支互不知道對方 —— 這一頁因此是**全站唯一**還在用手寫 `<style>`、沒有導覽列、
   時間顯示 ISO UTC 的頁面。2026-11-27 整併(D07)時:

   - 介面線用 glob 列舉模板的兩條守門**當場抓到**它(沒有 extends 共用版面);
   - 而逐頁的守門用**固定清單**,那幾條**根本沒去看它** —— 已把它補進清單
     (`test_ui_design.py` 的 `SIGNED_IN_PAGES`、`test_templates_bootstrap.py` 的 `PAGES`);
   - 本檔釘住清單式守門**不涵蓋**、而這一頁該有的性質:入口、導覽列狀態、台北時間、
     手機寬不橫向捲動、頁尾零人名、不再自帶整頁樣式。

⚠ 推送線自己對這一頁的守門(CSP nonce、零行內樣式、每個表單帶 CSRF、標籤跳脫)
  在 `tests/test_push.py`,本檔不重複。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from tests.conftest import _login

SUB = "11111111-2222-3333-4444-555555555555"
SOURCES = "/inbox/admin/sources"
USERS = "/inbox/admin/users"
NAV_OPEN = '<nav class="app-nav'
_RAW_ISO = re.compile(r"\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00")


def _admin(app_client_bootstrap):
    """登入成 bootstrap 管理員(同時具 manage_roles 與 manage_sources)。"""
    http, transport = app_client_bootstrap
    _login(http, transport)
    return http


def _body(html: str) -> str:
    """只看 <body>:head 裡的東西不是畫面。"""
    return html.split("<body", 1)[1]


def _register(db_session, azp="compliance-sa", label="TRF 系統"):
    from app.repo import register_source_app

    row = register_source_app(db_session, azp=azp, label=label, created_by=SUB)
    db_session.commit()
    return row


# ── 1. 入口:T14a 加的那個連結,整併時不得丟掉 ───────────────────────────────

def test_nav_context_exposes_manage_sources():
    """`nav_context` 要算出 `can_manage_sources` —— 模板據此決定要不要顯示入口。

    🔴 與既有三個旗標同一個原則(T09b):**只在真的有能力時才顯示入口**;
       顯示一個點下去會 403 的連結比不顯示更糟。
    """
    from app.templating import nav_context

    assert nav_context({"admin"}, active="admin").get("can_manage_sources") is True
    assert nav_context({"reader"}, active="inbox").get("can_manage_sources") is False
    assert nav_context({"announcer"}, active="publish").get("can_manage_sources") is False


def test_admin_page_links_to_sources_page(app_client_bootstrap):
    """角色後台要有往「推送來源登記」的入口。

    🔴 這個入口是 T14a 分支加的(`<p class="nav"><a …>推送來源登記 →</a></p>`),
       而整併時角色後台整頁採改版後的版本 —— **衝突解法若只是「選一邊」,這個入口就消失了**,
       來源登記頁從此沒有任何入口(導覽列不列它),只能手打網址,而每一層都回 200。
    """
    http = _admin(app_client_bootstrap)
    body = _body(http.get(USERS).text)
    assert f'href="{SOURCES}"' in body, "🔴 角色後台沒有往推送來源登記頁的入口(T14a 加的連結在整併時掉了)"


# ── 2. 來源後台本身:與另外五頁同一套版面 ─────────────────────────────────────

def test_sources_page_marks_admin_nav_active_and_links_back(app_client_bootstrap):
    """來源頁屬於後台區:導覽列的「角色後台」要是作用中狀態,且點得回角色後台。"""
    http = _admin(app_client_bootstrap)
    html = http.get(SOURCES).text
    assert NAV_OPEN in html, "來源頁沒有共用的導覽列"
    nav = html.split(NAV_OPEN, 1)[1].split("</nav>", 1)[0]
    m = re.search(r'<a class="([^"]*)" href="/inbox/admin/users"', nav)
    assert m, "來源頁的導覽列沒有「角色後台」"
    assert "is-active" in m.group(1), "來源頁上「角色後台」沒有標成作用中(人會不知道自己在後台的哪一區)"


def test_sources_page_shows_taipei_time_not_raw_iso(app_client_bootstrap, db_session):
    """登記時間顯示**台北時間到分**,畫面上不得出現 ISO UTC。

    ⚠ 介面線的原則(T08c):畫面給人看,人在台北;API 給程式看,程式要時區。
      這一頁改版前直接印 `iso_utc()` 的結果(`2026-09-23T07:20:11.123456+00:00`)。
    """
    http = _admin(app_client_bootstrap)
    row = _register(db_session)
    row.created_at = datetime(2026, 9, 23, 7, 20, 11, 123456, tzinfo=timezone.utc)
    db_session.commit()
    body = _body(http.get(SOURCES).text)
    assert "2026-09-23 15:20" in body, "登記時間沒有轉成台北時間到分"
    assert not _RAW_ISO.search(body), "🔴 來源頁畫面上出現 ISO UTC"


def test_sources_table_is_responsive(app_client_bootstrap, db_session):
    """來源清單的表格包在 `.table-responsive` 裡:手機寬只捲表格,不捲整頁。

    ⚠ `azp` 最長 255 字元、後面還有四欄 —— 與角色後台同一個理由(T08b 實測 390px 寬整頁橫向捲動)。
    """
    http = _admin(app_client_bootstrap)
    _register(db_session)
    body = _body(http.get(SOURCES).text)
    assert re.search(r'<div class="table-responsive">\s*<table', body), "來源清單的表格沒有包在 .table-responsive 裡"


def test_source_label_cell_does_not_wrap_per_character(app_client_bootstrap, db_session):
    """「標籤」那一格不得折行(`text-nowrap`):寬度不夠時讓**表格自己捲**,不是把字擠成直的。

    🔴 這一條是**截圖量出來的**,不是想出來的(2026-11-27,Chromium 390px 寬):
       `azp` 那欄不折行,於是它吃掉幾乎全部寬度,「標籤」欄被擠到只剩 **35px** ——
       「報告產生系統」變成一行一個字,那一列高 **139px**(正常約 50px)。
    ⚠ 上一條 `.table-responsive` 的守門**當時是綠的**:它釘的是「整頁不橫向捲動」,
      而這個缺陷發生在**被捲到畫面外的那幾欄**,整頁寬度完全正常。
      與角色後台的 `.sub-code { white-space: nowrap }`(T08b)是同一個理由。
    """
    http = _admin(app_client_bootstrap)
    _register(db_session, label="報告產生系統")
    body = _body(http.get(SOURCES).text)
    m = re.search(r'<td class="([^"]*)">報告產生系統</td>', body)
    assert m and "text-nowrap" in m.group(1), "「標籤」那一格沒有 text-nowrap(手機寬會被擠成一行一個字)"


def test_sources_page_footer_shows_own_sub_not_name(app_client_bootstrap):
    """頁尾顯示本人的 `sub`(全站零人名,§4.2a L1);改版前這一頁沒有頁尾。"""
    http = _admin(app_client_bootstrap)
    html = http.get(SOURCES).text
    footer = html.split('<footer class="app-footer">', 1)
    assert len(footer) == 2, "來源頁沒有共用的頁尾"
    assert SUB in footer[1], "頁尾沒有顯示本人的 sub"


def test_sources_page_has_no_page_level_stylesheet(app_client_bootstrap):
    """這一頁不得再自帶整頁樣式:`<style>` 只能有共用版面那一個。

    🔴 T08b 的教訓:各頁各寫一份 CSS 的結果是「三頁長得不一樣、手機寬各自壞法不同」。
       樣式的唯一來源是同源的 `app.css`;頁面只加 class。
    """
    http = _admin(app_client_bootstrap)

    def styles(path: str) -> list[str]:
        """頁面上每個 <style> 的內容(空白正規化)。"""
        return [" ".join(s.split()) for s in re.findall(r"<style\b[^>]*>(.*?)</style>", http.get(path).text, re.S)]

    # 🔴 比的是**內容**,不是 `<style>` 的個數:這一頁改版前「剛好也只有一個 <style>」——
    #    只是那一個是它自己的整頁樣式。第一版斷言數個數,**在還沒改的頁面上就是綠的**
    #    (本專案記過多次的形狀:斷言的粒度比它宣稱保護的性質粗)。
    #    以角色後台為基準:它只有共用版面那一個 `:root{color-scheme}`。
    assert styles(SOURCES) == styles(USERS), (
        "來源頁的 <style> 與其他頁不同 —— 它還自帶整頁樣式(樣式的唯一來源應是 app.css)"
    )


def test_empty_sources_page_says_everything_is_denied(app_client_bootstrap):
    """沒有任何來源時,頁面要明講「目前一律拒絕」—— deny-by-default 必須看得見。

    ⚠ 空白表格會讓人以為是頁面壞了;而這個狀態的實際意義是**推送端點對所有呼叫方 403**。
    """
    http = _admin(app_client_bootstrap)
    body = _body(http.get(SOURCES).text)
    assert "尚未登記任何來源" in body and "403" in body, "空狀態沒有說明目前推送端點一律 403"
    assert "<table" not in body, "沒有來源時不該印一個空表格"
