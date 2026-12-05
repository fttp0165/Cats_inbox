#!/usr/bin/env bash
# =============================================================================
# test_docs.sh — 文件層測試(T00 的紅測試)
#
# 為什麼有這支測試:
#   本 repo 的憲法(CLAUDE.md)第四條要求正式文件 md+HTML 並存、light 主題、
#   第七條要求 metadata 與版本歷史。文件不合格不會有任何錯誤訊息——
#   只會在幾週後變成「分不清哪份是現況」。這支測試把那些要求釘成可執行的斷言。
#
# 用法: bash tests/test_docs.sh   (在 repo 根目錄或 tests/ 下皆可)
# 回傳: 全過 exit 0;任一失敗 exit 1,並以「位置/原因」格式列出失敗項。
# =============================================================================
set -u
cd "$(dirname "$0")/.."   # 一律回到 repo 根目錄執行,路徑斷言才穩定

# 直譯器由 run_all.sh 傳入(export PY);單獨執行本檔時自己找一次。
# 理由同 run_all.sh:Windows 的 Git Bash 通常只有 `python`,寫死 `python3` 會讓
# 「HTML 是否漂移」這條檢查在 Windows 上永遠失敗,而症狀看起來像文件真的漂移了。
if [ -z "${PY:-}" ]; then
  for c in python3 python py; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi

PASS=0
FAIL=0

# ok/ng:統一的斷言輸出格式(位置/原因,對齊憲法第九條的錯誤格式要求)
ok()  { PASS=$((PASS+1)); echo "  ✅ $1"; }
ng()  { FAIL=$((FAIL+1)); echo "  ❌ $1 — $2"; }

# check_meta <檔案>:驗第七條 metadata 三行與版本歷史表
check_meta() {
  local f="$1"
  grep -q "^\*\*建立日期:\*\*" "$f" && grep -q "^\*\*最後更新:\*\*" "$f" \
    && grep -q "^\*\*版本:\*\*" "$f" \
    && ok "$f metadata 三行齊" || ng "$f" "缺 建立日期/最後更新/版本 之一(第七條1)"
  grep -q "^## 版本歷史" "$f" \
    && ok "$f 有版本歷史表" || ng "$f" "缺「## 版本歷史」(第七條2)"
}

echo "[1] 憲法存在且附錄 A 已特化"
if [ -f CLAUDE.md ]; then
  ok "CLAUDE.md 存在"
  grep -q "cats-inbox" CLAUDE.md && ok "附錄 A 已填 cats-inbox" \
    || ng "CLAUDE.md" "附錄 A 未特化(找不到 cats-inbox)"
  # 憲法自己也是文件,第七條一體適用——改憲法時忘了升版是最容易發生的事
  check_meta CLAUDE.md
  # 第九條 11/12/13:指令必須標明在哪執行、改哪個檔、動到誰的東西(v1.5 改版)
  # 🔴 三行分開驗,不合成一次 grep —— 合起來的話,少了其中一種標示時
  #    錯誤訊息只會說「格式不在案」,而讀的人不知道少的是哪一個。
  grep -q "在哪執行" CLAUDE.md \
    && ok "第九條11「在哪執行」格式在案" \
    || ng "CLAUDE.md" "缺第九條11 的「🖥️ 在哪執行:<平台> · 工作目錄 <路徑>」格式"
  grep -q "編輯哪個檔" CLAUDE.md \
    && ok "第九條11「編輯哪個檔」格式在案" \
    || ng "CLAUDE.md" "缺第九條11 的「📄 編輯哪個檔:<完整路徑>」格式(檔名藏在指令裡=讀的人要自己推)"
  grep -q "動到誰的東西" CLAUDE.md \
    && ok "第九條13「動到誰的東西」在案" \
    || ng "CLAUDE.md" "缺第九條13 —— 對別的專案擁有的資源下指令時無處標示"
  # 第九條14(v1.17 立;v1.18 改格式):問題必須編號、交付的文件標題號
  grep -q "每一個問題都要有編號" CLAUDE.md \
    && ok "第九條14「問題必須編號」在案" \
    || ng "CLAUDE.md" "缺第九條14 —— 回「選 A」看不出是哪一題的 A"
  # v1.18(Q005-A):格式與 cats-portal v1.46 / PLM_HY 第四條10 同一套 —— 同一題跨專案才對得上號
  grep -q 'Q-YYYYMMDD-HHMM' CLAUDE.md && grep -q 'cats-portal 憲法 v1.46' CLAUDE.md \
    && ok "第九條14 編號格式 Q-YYYYMMDD-HHMM(與 cats-portal / PLM_HY 一致)在案" \
    || ng "CLAUDE.md" "第九條14 的編號格式未對齊 cats-portal v1.46(Q-YYYYMMDD-HHMM)—— 跨專案的同一題會對不上號"
  grep -q "Cats VM" CLAUDE.md \
    && ok "A.4 已填指令位置的實際值" \
    || ng "CLAUDE.md" "A.4 未填平台/工作目錄實際值(條文無法執行)"
else
  ng "CLAUDE.md" "檔案不存在"
fi

# ── 正式文件鏈:清單**自 render_docs.py 的 TARGETS 自動產生** ─────────
# 🔴 為什麼不手寫:D01 已經記過一次 —— **新文件不登記進守門的清單,`--check`
#    會全綠**,因為它根本沒去看那個檔。而那份清單原本手寫了三次,
#    也就是新增一份文件要記得改四個地方(TARGETS + 這裡三處)。
#    自動產生之後,「新增文件」與「納入守門」變成同一個動作。
# ⚠ 解析失敗會讓清單變空,而**空清單的迴圈是全綠的** —— 所以下面立刻
#    斷言數量下限;數量對不上就紅,而不是靜靜地什麼都沒驗。
# ⚠ D08(2026-12-02):原解析式只認 `ROOT / "docs" / "X.md"` 兩段式路徑 ——
#    第一份放在子目錄的正式文件(`docs/plans/優化計畫書.md`)被拆成三個不存在的檔名而紅。
#    改為通用解析:取 `ROOT / "a" / "b" / … ,` 這種行,把各段以 `/` 接起來。
#    (這次是紅得出來的那種錯;反方向 —— 解析漏掉而不報 —— 由下面的數量下限擋。)
DOC_MD=$(sed -n '/^ *ROOT \/ ".*",$/{s|^ *ROOT / ||; s|,$||; s|" / "|/|g; s|"||g; p;}' tools/render_docs.py)
DOC_COUNT=$(printf '%s\n' "$DOC_MD" | grep -c '\.md$' || true)
if [ "$DOC_COUNT" -ge 7 ]; then
  ok "文件鏈清單自 TARGETS 產生($DOC_COUNT 份)"
else
  ng "tools/render_docs.py" "只解析到 $DOC_COUNT 份文件(清單可能沒解析成功;守門會變成空檢查)"
fi
DOC_HTML=$(printf '%s\n' "$DOC_MD" | sed 's|\.md$|.html|')

echo "[2] 正式文件鏈:md 權威版存在且合第七條"
for f in $DOC_MD; do
  if [ -f "$f" ]; then check_meta "$f"; else ng "$f" "檔案不存在"; fi
done

echo "[3] 正式文件 HTML 發布版存在(第四條4)"
for f in $DOC_HTML; do
  [ -f "$f" ] && ok "$f 存在" || ng "$f" "HTML 版不存在(第四條4:md+HTML 並存)"
done

echo "[4] HTML 為 light 主題、無外部依賴(第四條1/2、契約 §4.10 精神)"
for f in $DOC_HTML; do
  [ -f "$f" ] || continue
  if grep -q "prefers-color-scheme: *dark" "$f"; then
    ng "$f" "含 prefers-color-scheme: dark(第四條2 禁止)"
  else
    ok "$f 無深色自動切換"
  fi
  if grep -qE 'src="https?://|href="https?://(cdn|fonts|unpkg|jsdelivr)' "$f"; then
    ng "$f" "引用外部 CDN/字型(單檔離線可開被破壞)"
  else
    ok "$f 無外部資源引用"
  fi
done

echo "[5] md ↔ HTML 未漂移(第四條6:HTML 由 render_docs.py 產生)"
if [ -f tools/render_docs.py ]; then
  if [ -z "${PY:-}" ]; then
    ng "tools/render_docs.py --check" "找不到 python3 / python / py,無法驗證 HTML 是否同步"
  elif "$PY" tools/render_docs.py --check >/dev/null 2>&1; then
    ok "render_docs.py --check 通過(HTML 與 md 同步)"
  else
    ng "tools/render_docs.py --check" "HTML 與 md 內容漂移,重跑 $PY tools/render_docs.py"
  fi
else
  ng "tools/render_docs.py" "工具不存在"
fi

echo "[6] 開發日誌與紅線"
ls docs/dev-logs/*T00* >/dev/null 2>&1 && ok "T00 開發日誌存在" \
  || ng "docs/dev-logs/" "缺 T00 日誌(第六條)"
grep -q "^\.env$" .gitignore 2>/dev/null && ok ".gitignore 含 .env" \
  || ng ".gitignore" "未忽略 .env(共通紅線)"
# ── 🔴 進度表與任務表的狀態必須一致(D04)────────────────────────────
# 進度表**複製**了任務表的狀態欄,而複製會漂移。更麻煩的是進度表是唯一一份
# **設計上就要給人掃一眼就信**的文件 —— 它錯的時候傷害最大。
# 🔴 這條擋的是「更新了一邊忘了另一邊」,而那是實際會發生的形狀。
#    ⚠ 它擋不住「兩邊一起寫錯」,那條路仍然靠人。
#    ⚠ 它在寫的當天就抓到三個錯的數字(以為 17 個 T 任務 / 完成 14 / 未動工 5,
#      實際 23 個 T 列 / 完成 21 / 未完成 6)—— 拆分出來的
#      T03b、T09b、T10b、T10c、T11a、T11b 六列被漏數。
echo "[7] 進度表與任務表的狀態一致(D04)"
STATUS_CMP="$("$PY" - <<'PY'
import re, pathlib
root = pathlib.Path(".")

def rows():
    """自任務表抽出 (編號, 是否完成)。以最後一欄有沒有 ✅ 判定。"""
    for ln in (root / "docs" / "任務表.md").read_text(encoding="utf-8").splitlines():
        if not ln.startswith("|") or set(ln) <= set("|-: "):
            continue
        c = [x.strip() for x in ln.strip("|").split("|")]
        if len(c) < 7 or c[0] in ("編號", "版本"):
            continue
        num = re.sub(r"[*`]", "", c[0])
        if re.match(r"^(T\d|D\d)", num):
            yield num, ("✅" in c[-1])

table = list(rows())
# 🔴 抽取壞掉時清單會變空,而**空清單的比對是全綠的** —— 先斷言數量下限。
if len(table) < 20:
    print(f"NG 只從任務表抽到 {len(table)} 列 —— 抽取壞了,這條等於沒測")
    raise SystemExit
want_done = [n for n, d in table if d]
want_todo = [n for n, d in table if not d]

prog = (root / "docs" / "進度表.md").read_text(encoding="utf-8")

def listed(label):
    m = re.search(rf"^\*\*{label}:\*\*(.+)$", prog, re.M)
    if not m:
        return None
    return [x.strip() for x in m.group(1).replace("`", "").split("·") if x.strip()]

got_done, got_todo = listed("已完成"), listed("未完成")
if got_done is None or got_todo is None:
    print("NG 進度表缺「已完成:」或「未完成:」那一行(守門靠它比對)")
    raise SystemExit
for label, want, got in (("已完成", want_done, got_done), ("未完成", want_todo, got_todo)):
    if want != got:
        miss = [x for x in want if x not in got]
        extra = [x for x in got if x not in want]
        print(f"NG 進度表的「{label}」與任務表不符 —— 少了 {miss or '無'};多了 {extra or '無'}")
        raise SystemExit
print(f"OK 進度表與任務表逐項相符(完成 {len(want_done)} / 未完成 {len(want_todo)})")
PY
)"
case "$STATUS_CMP" in
  OK*) ok "${STATUS_CMP#OK }" ;;
  *)   ng "docs/進度表.md" "${STATUS_CMP#NG }" ;;
esac

echo "[8] 可貼指令的靜默失敗形狀"

# 🔴 `docker exec <容器> <cmd> - <<'X'` 少了 `-i` 會**靜默做不到事**:
#    沒有 `-i` 就不會接上 stdin,heredoc 的內容根本沒進到容器 ——
#    直譯器讀到空輸入、執行空程式、**exit 0、零輸出、零錯誤**。
#    ⚠ 2026-09-01 實測:B-6 的 ① 一片空白而 ② 正常(② 走 `python -c` 不需 stdin),
#    看起來像「① 沒問題」,而它根本沒跑。
#    這道守門逐行掃 docs/*.md 與 tests/*.sh:某行同時有那個指令與 heredoc 起手、
#    而旗標裡沒有 i,即紅。
EXEC_NO_I="$(python3 - <<'GATE'
import pathlib, re

# 🔴 關鍵字**拼出來**,不寫成字面 —— 否則本檔自己這一行就會被自己掃到而永遠紅。
#    ⚠ 第一版真的踩到了(守門抓到的第一個「缺陷」是它自己)。
TOK = "docker" + " " + "exec"
HEREDOC = re.compile(r"<<-?['\"]?[A-Za-z_]")     # <<PY / <<'PY' / <<-"PY"
HAS_I = re.compile(r"\s-[a-zA-Z]*i[a-zA-Z]*(?=\s|$)")   # -i / -it / -ti 都算

bad = []
for p in sorted(pathlib.Path("docs").glob("*.md")) + sorted(pathlib.Path("tests").glob("*.sh")):
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        # 🔴 `#` 開頭的行跳過 —— **註解不是指令**,講解這個坑的說明文字
        #    本身一定會含有它要找的字樣。⚠ 第一版沒跳,於是這道守門抓到的
        #    第一個「缺陷」是它自己上面那行註解(本專案「量測工具自己出問題」
        #    的第六次)。
        if line.lstrip().startswith("#"):
            continue
        if TOK in line and HEREDOC.search(line) and not HAS_I.search(line):
            bad.append(f"{p}:{n}")
print("\n".join(bad))
GATE
)"
if [ -n "$EXEC_NO_I" ]; then
  ng "docker exec heredoc" "少了 -i,heredoc 不會進到容器(靜默 exit 0):
$EXEC_NO_I"
else
  ok "🔴 每個餵 heredoc 的 docker exec 都帶 -i"
fi

# IdP 已定案 Keycloak(portal D1);任何殘留 Authentik 都是過期文案
if grep -riq "authentik" --include="*.md" --include="*.py" --include="*.html" . 2>/dev/null; then
  ng "repo" "殘留 Authentik 字樣(IdP 已定案 Keycloak)"
else
  ok "零 Authentik 殘留"
fi

echo "[9] 文件時間戳不得晚於現在"

# 🔴 「建立日期 / 最後更新」寫的是**當下**(開發機的 `date`),不是預估的完工時刻。
#    這個錯在紀錄上是第三次:SSO 契約 v2.16;本 repo T14a(2026-09-23:回寫的七份文件有六份
#    寫成 15:25~15:55,而它們 15:21 就 commit 了);2026-11-27 D07 —— **又是六份**,
#    最遠的那一個在實測當下仍比現在晚 154 分。
#    前兩次都是事後發現、事後更正、然後記一筆 —— 記了兩次而沒有一個會紅的東西,於是有第三次。
#    它不會有任何錯誤訊息:文件照樣合第七條(三行齊、有版本歷史),只是時間是假的;
#    而跨系統對時靠的正是這些時間(portal 憲法第四條7 記過:標錯會把同一秒的兩件事讀成不相干)。
# ⚠ 這道守門**只擋得住還在未來的戳記**:寫完隔很久才跑測試,時間追上了它就是綠的;
#    寫成「過去的錯誤時間」它也看不出來。它擋的是「動工時順手寫下預估完工時刻」——
#    那個當下跑 `bash tests/run_all.sh` 就會紅,而那正是實際發生三次的形狀。
# ⚠ 文件上的時間一律視為 **UTC+8**(本專案慣例)。CI 的機器是 UTC,所以不能拿執行機的本地時區去比;
#    用固定位移而不是 zoneinfo,理由同 `app/templating.py::TAIPEI`(tzdata 不保證存在)。
# ⚠ 容許 2 分鐘:戳記只到分,加上「寫的那台」與「跑測試的那台」之間的時鐘差。
# ⚠ 清單用 glob(`docs/**/*.md` + 兩份根目錄文件),不手寫 —— 日誌是最容易寫錯時間的地方
#    (這次最遠的那一個就在日誌上),而日誌每個任務長一份。
#    沒有可解析戳記的檔案**算紅**,不是跳過:跳過會讓「沒驗」看起來像「驗過」。
STAMP_CMP="$("${PY:-python3}" - <<'GATE'
import datetime as dt
import pathlib
import re

TPE = dt.timezone(dt.timedelta(hours=8))
now = dt.datetime.now(TPE)
SLACK = dt.timedelta(minutes=2)
STAMP = re.compile(r"^\*\*(建立日期|最後更新):\*\*\s*(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2}))?", re.M)

files = [p for p in [pathlib.Path("CLAUDE.md"), pathlib.Path("README.md")] if p.is_file()]
files += sorted(pathlib.Path("docs").rglob("*.md"))

bad, unparsed, n = [], [], 0
for p in files:
    # 戳記在檔頭;只看前 15 行,內文引用別份文件的戳記(例如日誌裡貼的範例)不算
    head = "\n".join(p.read_text(encoding="utf-8").splitlines()[:15])
    found = STAMP.findall(head)
    if not found:
        unparsed.append(str(p))
        continue
    for label, day, hm in found:
        n += 1
        # 只有日期沒有時分的當成當天 00:00 —— 只要求「不是未來的日子」
        t = dt.datetime.strptime(f"{day} {hm or '00:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=TPE)
        if t > now + SLACK:
            ahead = int((t - now).total_seconds() // 60)
            bad.append(f"{p}:{label} {day} {hm} 比現在晚 {ahead} 分")

problems = []
# 🔴 數量下限:解析不到任何檔案時迴圈是空的,而**空迴圈是全綠的**(本檔 [2] 記過同一個形狀)
if len(files) < 20:
    problems.append(f"只列舉到 {len(files)} 份 md(清單可能沒展開;守門會變成空檢查)")
problems += [f"{x}:檔頭沒有可解析的「建立日期 / 最後更新」(第七條1),無從驗起" for x in unparsed]
problems += bad
if problems:
    print(f"NG 現在是 {now:%Y-%m-%d %H:%M}(UTC+8);以開發機的 date 為準,不寫預估的完工時刻:")
    print("\n".join(problems))
else:
    print(f"OK 🔴 {len(files)} 份文件、{n} 個時間戳都不晚於現在({now:%Y-%m-%d %H:%M} UTC+8)")
GATE
)"
case "$STAMP_CMP" in
  OK*) ok "${STAMP_CMP#OK }" ;;
  # 🔴 空輸出 = 守門自己沒跑起來(找不到直譯器、腳本出錯)。沒驗不算通過 —— 一律紅。
  "")  ng "文件時間戳" "守門自己沒跑起來(找不到直譯器或腳本出錯)" ;;
  *)   ng "文件時間戳" "${STAMP_CMP#NG }" ;;
esac

echo "[10] 問題編號:文件標的題號必須在問題清單上(憲法第九條14)"

# 🔴 文件檔頭的 `**對應問題:** Qnnn` 是給人回頭找「這是哪一題的決定」用的;
#    題號若沒登記(打錯號、忘了登記),那一行看起來完整,而它指向的東西不存在 ——
#    不會有任何錯誤訊息。清單上的題號重複也一樣:同一個號兩個意思,正是第九條14 要解的事。
# ⚠ 兩個數量下限(清單至少一題、至少一份文件標了題號):解析失敗會讓兩邊都空,
#    而**空集合的「全部都有登記」是真的** —— 本檔 [2] [9] 記過同一個形狀。
QNO_CMP="$("${PY:-python3}" - <<'GATE'
import pathlib
import re

reg_file = pathlib.Path("docs/問題清單.md")
if not reg_file.is_file():
    print("NG docs/問題清單.md 不存在")
    raise SystemExit
# v1.18 起新題用 `Q-YYYYMMDD-HHMM`(批次 `-1`、`-2`;同分鐘撞號 `-b`);v1.17 的 `Qnnn` 是舊號,照原號引用。
#   新格式放在交替式的前面:`Q\d{3}` 不會吃到 `Q-…`(Q 後面是 `-`),但順序寫明比較不會被改壞。
QRE = r"Q-\d{8}-\d{4}(?:-\d+)?(?:-b)?|Q\d{3}"
rows = re.findall(r"^\| (" + QRE + r") \|", reg_file.read_text(encoding="utf-8"), re.M)
# 🔴 新格式的號碼就是時間:月份 13、25 點這種號碼對不回「哪一天問的」,等於打錯號
import datetime
bad_time = []
for q in rows:
    m = re.match(r"Q-(\d{8})-(\d{4})", q)
    if m:
        try:
            datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
        except ValueError:
            bad_time.append(q)
dup = sorted({q for q in rows if rows.count(q) > 1})

files = [p for p in [pathlib.Path("CLAUDE.md"), pathlib.Path("README.md")] if p.is_file()]
files += sorted(pathlib.Path("docs").rglob("*.md"))
REF = re.compile(r"^\*\*對應問題:\*\*(.*)$", re.M)
refs, missing = 0, []
for p in files:
    for line in REF.findall(p.read_text(encoding="utf-8")):
        for q in re.findall(QRE, line):
            refs += 1
            if q not in rows:
                missing.append(f"{p}:{q} 不在 docs/問題清單.md")

problems = []
if not rows:
    problems.append("docs/問題清單.md 解析不到任何題號列(守門會變成空檢查)")
if refs == 0:
    problems.append("沒有任何文件標 **對應問題:**(解析可能失敗;守門會變成空檢查)")
problems += [f"題號重複:{q}" for q in dup]
problems += [f"題號不是有效的日期時間:{q}" for q in bad_time]
problems += missing
if problems:
    print("NG " + ";".join(problems))
else:
    print(f"OK 清單 {len(rows)} 題;文件標的 {refs} 個題號都已登記、無重號")
GATE
)"
case "$QNO_CMP" in
  OK*) ok "${QNO_CMP#OK }" ;;
  "")  ng "問題編號" "守門自己沒跑起來(找不到直譯器或腳本出錯)" ;;
  *)   ng "問題編號" "${QNO_CMP#NG }" ;;
esac

echo ""
echo "結果: ${PASS} 過 / ${FAIL} 敗"
[ "$FAIL" -eq 0 ] || exit 1
