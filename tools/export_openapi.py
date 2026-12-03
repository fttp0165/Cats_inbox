# -*- coding: utf-8 -*-
"""把本服務的 OpenAPI schema 匯出成 repo 內的檔案(T23)。

用法:
    python3 tools/export_openapi.py            # 寫入 docs/api/openapi.json
    python3 tools/export_openapi.py --check    # 只比對,不一致即 exit 1(CI 用)

為什麼要有這支:
  T23 關閉了線上的 `/inbox/openapi.json`(免登入可讀、Swagger UI 引用外部 CDN —— SAS-14 等)。
  而推送來源的對接文件(`docs/來源接入指南.md`)以 OpenAPI 為規格權威 —— 端點關了,
  權威就得換個地方放:repo 內的匯出檔,跟著版本走、隨 Release 交付。
  🔴 匯出檔會漂移(改了端點忘了重匯),所以 `--check` 與 `tests/test_security.py`
     的同步守門比對「程式現在產生的 schema」與檔案內容,不一致即紅。

副作用: 寫 `docs/api/openapi.json`(非 --check 時)。
⚠ 建 app 需要 OIDC 設定才會掛上全部路由;這裡在**未設定時**填入明顯的佔位值
  (只用來產生 schema,不連任何主機、不是真的 secret)。已設定的環境變數一律不覆寫。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "api" / "openapi.json"

_PLACEHOLDERS = {
    "INBOX_OIDC_ISSUER": "https://idp.example.invalid/auth/realms/sporton",
    "INBOX_OIDC_INTERNAL_BASE": "http://idp.example.invalid/auth",
    "INBOX_OIDC_CLIENT_ID": "cats-inbox",
    "INBOX_OIDC_CLIENT_SECRET": "export-only-placeholder",
    "INBOX_SESSION_SECRET": "export-only-placeholder-session-secret",
    "INBOX_PUBLIC_BASE_URL": "https://catsapp.sporton.com.tw",
}


def render_schema(app=None) -> str:
    """產生 schema 的正規化文字(排序鍵、固定縮排),讓比對與 diff 都穩定。

    參數: app — 已建好的 FastAPI app(測試傳入);None 則自己建一個
    回傳: JSON 字串(結尾換行)
    """
    if app is None:
        for k, v in _PLACEHOLDERS.items():
            os.environ.setdefault(k, v)
        sys.path.insert(0, str(ROOT))
        from app.main import create_app

        app = create_app()
    return json.dumps(app.openapi(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    text = render_schema()
    if "--check" in argv:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"❌ {OUT.relative_to(ROOT)} 與程式產生的 schema 不一致 —— 請跑 python3 tools/export_openapi.py")
            return 1
        print(f"✅ {OUT.relative_to(ROOT)} 與程式一致")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"✍ 已寫入 {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
