# -*- coding: utf-8 -*-
"""環境設定讀取。

用途:把所有外部設定集中在一處,讓「程式讀了哪些環境變數」可被機器掃描
      (`tests/test_skeleton.py` 據此比對 `.env.example`,缺漏即 CI 失敗)。
副作用:無。只讀 `os.environ`,不連線、不寫檔。

🔴 刻意的設計限制:secret 類變數**沒有預設值**。
   寫死的預設值會一路跟著跑進正式環境,而且不會有任何錯誤訊息;
   讓它是空的,啟動時就會明確失敗(fail-closed)。
"""

import os
from dataclasses import dataclass
from functools import lru_cache


def _env(name: str, default: str = "") -> str:
    """讀取環境變數。

    參數: name — 變數名(全大寫);default — 找不到時的值,secret 一律不給預設
    回傳: 字串(未設定時為 default)
    副作用: 無
    包成函式而非直接呼叫 os.getenv,是為了讓變數名可被靜態掃描到——
    `.env.example` 的完整性檢查靠的就是這個形狀。
    """
    return os.getenv(name, default)


@dataclass(frozen=True)
class Settings:
    """一次載入的設定快照(frozen:執行中不得被改寫)。"""

    # ── 服務本身 ──
    base_path: str          # 掛載子路徑;D2″ 之下本服務固定為 /inbox
    log_level: str          # log 走 stdout 單行 JSON(紅線:不記個資)
    db_url: str             # PostgreSQL 15 連線字串;健康檢查刻意不碰它

    # 對外站台位址(D2″ 單一 hostname)。
    # 🔴 用途:組 `redirect_uri`。它**必須逐字等於** client 的登記值,
    #    所以刻意是一個明確的設定值,而不是從請求的 Host header 推導——
    #    Host 可以被代理改寫,而契約 v2.14 記載的 PLM 事故就是實際送出值
    #    與登記值不同,錯誤停在 Keycloak 頁面、自家 log 一片空白。
    public_base_url: str

    # ── OIDC(契約 §2.4:伺服器端走內部位址,但 iss 維持對外)──
    oidc_issuer: str            # 驗 token 的 iss,**必須是對外網址**,不得改成內部位址
    oidc_internal_base: str     # 容器內實際連線用的 base(discovery/JWKS/token 端點)
    oidc_client_id: str         # 同時是驗 aud 的預期值(契約 §3.1:aud == client_id)
    oidc_client_secret: str     # confidential client;走 env,不進 git

    # ── session(契約 §10.2 聲明形態=cookie/伺服器 session)──
    session_secret: str         # 簽 session cookie 用;無預設值

    # ── 首登開通(契約 §4.3:bootstrap 管理員清單,每次登入比對)──
    bootstrap_admin_subs: str   # 以逗號分隔的 sub 清單;空=無 bootstrap 管理員

    # 🔴 DEC-16 的全域開關(portal 核可條件 **C4** 的落點:portal 得單方撤回)。
    #    關掉之後首登得到**零角色**,回到全 deny。
    #    ⚠ 這是 env,**需重啟才生效**。撤回是罕見且刻意的動作,可接受;
    #      但這是已知限制,不是沒想到——要「即時撤回」需一張設定表(另案)。
    auto_grant_reader: bool

    # 🔴 T16b:「預設全員可寄」的全域開關(契約 §6 ③ v4.20;portal 得單方撤回)。
    #    開著:名冊上有、啟用、在名冊、非共用帳號的人,在登入時與名冊寫入時自動拿到 `sender`。
    #    關掉:兩個時點都不再授;**已授的不收回**(收回走角色後台,一人一筆可稽核)。
    #    ⚠ 與 `auto_grant_reader` 互相獨立;同樣是 env,需重啟才生效。
    auto_grant_sender: bool = True

    # ── T26:平台名冊端點(契約 §11.10 使用者代辦)──
    # 🔴 **只能由部署設定決定**,不接受任何 request 參數改寫(否則就是 SSRF:
    #    拿管理員剛 step-up 換到、能讀全公司名冊的 token 去打任意網址)。
    directory_url: str = "http://portal-admin:8080/v1/s2s/directory"

    # ── T35c:公告寄 Email 的 SMTP relay(《公告寄 Email 計畫書》§3.8)──
    # 🔴 原樣保留字串;檢查(裸位址、HELO 不得是平台網域、FQDN)在 `app/announce_email.py::mail_config`,
    #    不通過就不寄(誠實標示:不假裝寄了)。四個都留空 = 不寄 Email,站內公告照常。
    # 🔴 relay 位址是內網資訊:只放 VM 上的 `.env`,不寫進公開 repo。
    smtp_host: str = ""
    smtp_port: str = ""
    smtp_from: str = ""
    smtp_helo: str = ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """回傳設定快照(整個行程只讀一次)。

    回傳: Settings
    副作用: 無(僅讀環境變數並快取)
    測試需要重新讀取時,`importlib.reload(config)` 會連同快取一起重建。
    """
    return Settings(
        base_path=_env("INBOX_BASE_PATH", "/inbox"),
        log_level=_env("INBOX_LOG_LEVEL", "INFO"),
        db_url=_env("INBOX_DB_URL"),
        public_base_url=_env("INBOX_PUBLIC_BASE_URL", "https://catsapp.sporton.com.tw"),
        oidc_issuer=_env("INBOX_OIDC_ISSUER"),
        oidc_internal_base=_env("INBOX_OIDC_INTERNAL_BASE"),
        oidc_client_id=_env("INBOX_OIDC_CLIENT_ID"),
        oidc_client_secret=_env("INBOX_OIDC_CLIENT_SECRET"),
        session_secret=_env("INBOX_SESSION_SECRET"),
        bootstrap_admin_subs=_env("INBOX_BOOTSTRAP_ADMIN_SUBS"),
        # 預設開啟(portal 2026-08-18 已核可);設 "0"/"false" 即回到全 deny
        auto_grant_reader=_env("INBOX_AUTO_GRANT_READER", "1").lower()
        not in ("0", "false", "no", "off"),
        # T16b:預設開啟(契約 §6 ③ v4.20 核可);設 "0"/"false" 即停止自動授 sender
        auto_grant_sender=_env("INBOX_AUTO_GRANT_SENDER", "1").lower()
        not in ("0", "false", "no", "off"),
        # 空字串視同未設(`.env.example` 留空 = 用預設)
        directory_url=_env("INBOX_DIRECTORY_URL") or "http://portal-admin:8080/v1/s2s/directory",
        smtp_host=_env("INBOX_SMTP_HOST", ""),
        smtp_port=_env("INBOX_SMTP_PORT", ""),
        smtp_from=_env("INBOX_SMTP_FROM", ""),
        smtp_helo=_env("INBOX_SMTP_HELO", ""),
    )
