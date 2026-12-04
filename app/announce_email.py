# -*- coding: utf-8 -*-
"""公告寄 Email(O5):寄送範圍與共用常數。

計畫:`docs/plans/公告寄Email計畫書.md` v1.3(Benny 2026-12-04「照建議」+「寄信只寄CB 與HY」)。
T35b 只放範圍常數(設定頁要告訴使用者誰收得到);收件人查詢與寄信在 T35c 加在本模組。

🔴 範圍寫成**程式常數、不放 `.env`**(計畫書 §3.2 ④):改範圍是政策變更,要留在 git 歷史裡、
   經過測試與審查;放 `.env` 的話 VM 上改一個字就生效,而且沒有任何紀錄。
"""
from __future__ import annotations

# 公告 Email 只寄給這兩個部門(含其下所有子部門)的人;站內公告照舊給全員。
# ⚠ 比對以**路徑段**為準(T35c):`/org/CB` 本身或 `/org/CB/` 開頭才算 —— `/org/CBX` 不算。
EMAIL_ORG_ROOTS: tuple[str, ...] = ("/org/CB", "/org/HY")


def scope_label() -> str:
    """給人看的範圍說明,例「CB、HY」(取路徑最後一段;設定頁與發布頁共用,不在模板裡寫死)。"""
    return "、".join(root.rsplit("/", 1)[-1] for root in EMAIL_ORG_ROOTS)
