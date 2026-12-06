#!/usr/bin/env python3
r"""合规自检：把 `README.md` 里**能机器校验**的规则逐条检查。

为什么要有它：一份写在对话里的提示词，只能靠"自觉遵守"；
写成仓库规则 + 自检脚本之后，违反会**立刻变红**，而不是等到出问题才发现。

检查项：

1. 保密性 —— 令牌/私钥的字面值不得出现在仓库任何文本文件里；
2. 概率本地算 —— `domain/` 不得读取第三方的概率字段；
3. 口径随行 —— 价格三级精度、整档价兜底可见、查不到价返回 None；
4. 磨损除零 —— 归一化必须有 `maxWear == minWear` 特判；
5. 无功能外扩 —— 包内每个 .py 都登记在 `MANIFEST.txt`；
6. 不打断旧脚本 —— `src/*.py` 只能用已登记的门面 `services`；
7. 规则文档结构 —— 底层定义包含核心规则章节；
8. 规则文档无版本号 —— 不再保留历史版本文件和版本引用；
9. 测试全绿。
10. 文档随代码更新 —— 核心底稿存在，项目内引用不是死链；
11. 引用不漂移 —— 全仓库的项目内路径都能解析；
12. 业务表契约 —— 七张逻辑表、schema 文件与业务库完整性。

用法：

    python src\tools\check_compliance.py
"""

from __future__ import annotations

import ast
import re
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]             # src/
PKG = SRC                                             # 内核根目录（沿用旧变量名）
ROOT = SRC.parent                                     # 项目根
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
KERNEL_DIRS = ("domain", "catalog", "adapters", "store", "services", "tools",
               "app")
KERNEL_MODULES: tuple[str, ...] = ()                  # src/ 顶层不再有内核模块

TEXT_EXT = {".py", ".md", ".txt", ".json", ".jsonl", ".sql", ".cfg", ".toml"}
SKIP_DIRS = {".git", ".browser-profile", ".browser-profile-eco", "private-inventory",
             "private-data", "__pycache__", "node_modules"}
SECRET_FILES = ("token.txt", "cs2up_token.txt", ".csqaq_token")
# 私钥头标记**拼出来**而不是写成字面量：否则扫描器会把自己的源码当成泄露
_H = "-----"
_A = "BEGIN "
_RSA = "RSA PRIVATE KEY"
_PK = "PRIVATE KEY"
KEY_MARKERS = (_H + _A + _RSA + _H, _H + _A + _PK + _H, _A + _RSA)
REQUIRED_SECTIONS = ("总原则", "汰换规则", "冷却", "配方评估", "数据源", "验证")

# 文档"常态化更新"要能被机器盯住，否则只会在我记得的时候更新
DOCS = ("README.md",
        "docs/接手.md",
        "docs/库存与业务表.md",
        "docs/WEB接口.md",
        "docs/CS2 汰换系统底层定义.md",
        "docs/cs2up_api.md",
        "docs/csqaq_api.md")
# 文档里出现的项目内路径（`docs/xxx.md`、`src/xxx.py`）都要真存在 —— 死链会变红
LINK_RE = re.compile(r"(?<![\w/])((?:docs|src|tests|lists)/[^\s`|）)，。；:：]+\.(?:md|py))")

# 全仓库的引用（**含 `tools/…` 与反斜杠写法**）。
# 为什么单独一条：原来只查 `docs|src|tests|lists` 开头的正斜杠引用，于是
# "5 个实现件搬进 tools/_impl/ 之后，文档和代码注释里 25 处 `tools/xxx.py`
#  全成了死链"这件事，门禁一点都没察觉 —— 用户照着文档跑命令，直接报
# `can't open file ...\tools\xxx.py`。
REF_RE = re.compile(
    r"(?<![\w/\\.-])"
    r"((?:src|tests|docs|lists|tools)[\\/][^\s`|）)，。；:：\"'()\[\]]*?\.(?:py|md))")
# 引用可能相对项目根、或相对 src/ 写
REF_BASES = ("", "src")
# 举例用的占位符，不当引用（`docs/xxx.md`、`src/<名字>.py`、`src/*.py`）
REF_PLACEHOLDER = ("xxx", "yyy", "<", ">", "…", "*", "?", "[", "]", "{", "}", "$")


def iter_text_files():
    """遍历仓库里的文本文件。

    用 os.walk 并在**进目录之前**剪掉 SKIP_DIRS：以前是先 rglob 再逐文件过滤，
    等于把 .browser-profile（179MB、上万个文件）整个走一遍才丢掉——在 /mnt/c 上
    光这一步就够把自检拖到超时。
    """
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() in TEXT_EXT:
                yield p


def check_secrets() -> tuple[bool, str]:
    """令牌/私钥的字面值不得出现在任何文本文件里。**报告里不回显密文**。"""
    secrets: list[tuple[str, str]] = []
    for name in SECRET_FILES:
        f = ROOT / name
        if f.is_file():
            val = f.read_text(encoding="utf-8", errors="replace").strip()
            if len(val) >= 8:
                secrets.append((name, val))
    hits: list[str] = []
    for p in iter_text_files():
        text = p.read_text(encoding="utf-8", errors="replace")
        for name, val in secrets:
            if val and val in text and p.name != name:
                hits.append(f"{p.relative_to(ROOT)}（含 {name} 的值）")
        for marker in KEY_MARKERS:
            if marker in text:
                hits.append(f"{p.relative_to(ROOT)}（出现私钥头 {marker}）")
    if hits:
        return False, "疑似泄露：" + "；".join(sorted(set(hits))[:6])
    return True, f"扫了 {len(list(iter_text_files()))} 个文本文件，{len(secrets)} 个凭据值均未外泄"


def check_probability_is_local() -> tuple[bool, str]:
    """`domain/` 不得读取第三方的概率/输出字段。"""
    bad = []
    for p in (PKG / "domain").glob("*.py"):
        text = p.read_text(encoding="utf-8")
        for pat in ('["probability"]', ".get('probability')", '.get("probability")',
                    '["outputs"]', "[\\\"outputs\\\"]"):
            if pat in text:
                bad.append(f"{p.name}: {pat}")
    if bad:
        return False, "领域层读了第三方字段：" + "；".join(bad)
    return True, "domain/ 未出现第三方 probability/outputs 字段"


def check_price_precision() -> tuple[bool, str]:
    """价格三级精度 + 整档兜底可见 + 查不到价返回 None。"""
    pricing = (PKG / "domain" / "pricing.py").read_text(encoding="utf-8")
    models = (PKG / "domain" / "models.py").read_text(encoding="utf-8")
    ok = ('return "bin"' in models and 'return "quality"' in models
          and 'return "item"' in models
          and "aggregate_share" in pricing
          and "return Valuation(net=None" in pricing)
    if not ok:
        return False, "价格精度分级 / 整档兜底 / 缺价返回 None 有一处缺失"
    return True, "bin|quality|item 三级精度、兜底可见、缺价返回 None"


def check_wear_guard() -> tuple[bool, str]:
    wear = (PKG / "domain" / "wear.py").read_text(encoding="utf-8")
    if "max_wear - float(min_wear)" not in wear and "span <= EPS" not in wear:
        return False, "归一化缺少 maxWear == minWear 的除零特判"
    return True, "归一化有除零特判（§6.9）"


BUSINESS_TABLES = frozenset({"条件状态表", "候选配方表", "配方材料需求表", "配方可能产物表", "采购清单表", "库存单件表", "饰品数据表"})
MANIFEST_GOALS = frozenset({"概率准确", "库存流转闭环", "可落地重构"})


def validate_manifest(manifest: str, actual: set[str]) -> list[str]:
    """登记双向校验：每个真实模块恰有一行，职责与服务表可解析。"""
    registered: set[str] = set()
    errors: list[str] = []
    for n, raw in enumerate(manifest.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        path, sep, value = line.partition("=")
        path = path.strip().replace(chr(92), "/")
        fields = [f.strip() for f in value.split("|")]
        if not sep or len(fields) != 3 or not path.endswith(".py"):
            errors.append(f"第 {n} 行格式错误")
            continue
        if path in registered:
            errors.append(f"重复登记 {path}")
        registered.add(path)
        goal, purpose, refs = fields
        tables = [t.strip() for t in refs.removeprefix("服务表：").split("、")]
        if goal not in MANIFEST_GOALS or not purpose:
            errors.append(f"{path} 无有效目标/职责")
        if (not refs.startswith("服务表：") or len(set(tables)) != len(tables)
                or (tables != ["公共支撑"] and not set(tables) <= BUSINESS_TABLES)):
            errors.append(f"{path} 的服务表无效")
    errors.extend(f"未登记 {p}" for p in sorted(actual - registered))
    errors.extend(f"登记已失效 {p}" for p in sorted(registered - actual))
    return errors


def check_no_scope_creep() -> tuple[bool, str]:
    manifest = (PKG / "MANIFEST.txt").read_text(encoding="utf-8")
    actual = {p.relative_to(PKG).as_posix()
              for d in KERNEL_DIRS for p in (PKG / d).rglob("*.py")
              if "__pycache__" not in p.parts}
    actual.update(m for m in KERNEL_MODULES if (PKG / m).is_file())
    errors = validate_manifest(manifest, actual)
    if errors:
        return False, "；".join(errors[:6])
    return True, f"{len(actual)} 个模块与登记逐一对应；目标、职责和服务表均有效"


# src/ 顶层的平铺脚本访问包内代码必须**登记**。
# 2026-11-06 重构后平铺脚本已收进 app/ services/ adapters/ store/ tools/，
# 顶层只剩 paths.py、ui.py 和 shell.py 垫片；白名单机制保留，
# 挡住以后再往顶层加脚本悄悄绕过分层。
LEGACY_ALLOWED_IMPORTERS = {"shell.py": "app"}        # 入口垫片 → app.shell


KERNEL_ROOTS = frozenset({"services", "domain", "catalog", "adapters", "store",
                          "tools", "app"})


def check_legacy_untouched() -> tuple[bool, str]:
    """旧脚本访问内核必须**登记且只经门面**。

    迁移是一个一个做的：每放开一个旧脚本，都要写清它用哪一层。
    未登记就 import，或绕过门面直接 import `domain/` / `catalog/` / `adapters/`，
    都判 FAIL —— 这样"顺手接一处"不会悄悄发生，接口变更的影响面始终可数。
    """
    bad: list[str] = []
    for p in sorted(SRC.glob("*.py")):
        text = p.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            bad.append(f"{p.name}（语法错误：{e.msg}）")
            continue
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:                 # 旧脚本是顶层模块，不该用相对导入
                    continue
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".")[0] in KERNEL_ROOTS:
                    imports.add(name)
        if not imports:
            continue
        allowed = LEGACY_ALLOWED_IMPORTERS.get(p.name)
        if allowed is None:
            bad.append(f"{p.name}（未登记）")
        elif not all(m == allowed or m.startswith(allowed + ".")
                     for m in imports):
            bad.append(f"{p.name}（绕过了门面 {allowed}）")
    if bad:
        return False, "旧脚本访问新包不合规：" + "、".join(bad)
    if LEGACY_ALLOWED_IMPORTERS:
        allowed = "、".join(f"{k}→{v}" for k, v in LEGACY_ALLOWED_IMPORTERS.items())
        return True, f"仅登记过的旧脚本经门面访问：{allowed}"
    return True, f"src/ 下 {len(list(SRC.glob('*.py')))} 个旧脚本均未引用新包"


def check_doc_structure() -> tuple[bool, str]:
    doc = ROOT / "docs" / "CS2 汰换系统底层定义.md"
    if not doc.is_file():
        return False, "缺 docs/CS2 汰换系统底层定义.md"
    text = doc.read_text(encoding="utf-8")
    miss = [s for s in REQUIRED_SECTIONS if s not in text]
    if miss:
        return False, "缺少核心规则章节：" + "、".join(miss)
    # 接手文档是"下一个 AI/人十分钟上手"的入口：缺了就说明交接成本又高了
    hand = ROOT / "docs" / "接手.md"
    if not hand.is_file():
        return False, "缺 docs/接手.md（下一位 AI 的入口）"
    ht = hand.read_text(encoding="utf-8")
    need = ("一分钟上手", "分层与文件", "常用命令", "改代码前", "提交前自查")
    hmiss = [s for s in need if s not in ht]
    if hmiss:
        return False, "接手文档缺少章节：" + "、".join(hmiss)
    return True, "核心规则章节齐全；接手文档齐全"


def check_no_versioned_definition() -> tuple[bool, str]:
    """规则文档只保留当前定义，不保留历史版本文件和版本号。"""
    old = sorted(p.name for p in (ROOT / "docs").glob("CS2 汰换系统底层定义v*.md"))
    if old:
        return False, "仍有历史版本文件：" + "、".join(old)
    doc = ROOT / "docs" / "CS2 汰换系统底层定义.md"
    if not doc.is_file():
        return False, "缺 docs/CS2 汰换系统底层定义.md"
    found = re.findall(r"\bv\d+(?:\.\d+)*\b", doc.read_text(encoding="utf-8"))
    if found:
        return False, "规则文档仍有版本号：" + "、".join(sorted(set(found)))
    return True, "无历史版本文件和版本号"


def check_tests() -> tuple[bool, str]:
    """跑 `tests/` 下**全部** test_*.py（以前只跑 test_domain，其余回归没人管）。"""
    tests = sorted((ROOT / "tests").rglob("test_*.py"))
    if not tests:
        return False, "tests/ 下一个测试都没有"
    failed: list[str] = []
    total = 0
    for test in tests:
        r = subprocess.run([sys.executable, "-X", "utf8", str(test)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        m = re.search(r"Ran (\d+) tests", r.stderr or "")
        if m:
            total += int(m.group(1))
        ok = r.returncode == 0 and (
            "OK" in (r.stderr or "") or "全部通过" in (r.stdout or ""))
        if not ok:
            tail = ((r.stderr or "").strip().splitlines()[-1:] or [""])[0]
            failed.append(f"{test.relative_to(ROOT)}：{tail[:80]}")
    if failed:
        return False, f"{len(failed)} 个测试文件未通过：" + "；".join(failed[:3])
    return True, f"{len(tests)} 个测试文件、{total} 项全绿"


def check_docs_current() -> tuple[bool, str]:
    """文档随代码更新：核心底稿必须在，且文档里的项目内路径不能是死链。

    为什么做成检查项：文档过时不会有任何报错，所以只会"在我记得的时候更新"。
    这里盯两件能机械判定的：

    ① 该有的文档在不在；
    ② 文档里提到的 `docs/xxx.md` / `src/xxx.py` 是否**真的存在** ——
       改名、挪目录、删文件之后忘了改文档，这一步立刻报出来。

    它管不了"内容是否过时"，但能挡住最常见的一种腐烂：**引用漂移**。
    （上一轮就出现过：README 写着"接第二个平台不急着抽"，而实现早就做了。）
    """
    missing = [d for d in DOCS if not (ROOT / d).is_file()]
    if missing:
        return False, "文档缺失：" + "、".join(missing)

    dead: list[str] = []
    checked = 0
    # 私有数据目录不进 Git：CI 干净检出里没有 lists/，不能把
    # `lists/*.md` 当成死链。只有目录存在时才按 glob 检查。
    private_dirs = ("lists", "tmp", "reports", "private-data", "private-inventory")
    for doc in DOCS:
        text = (ROOT / doc).read_text(encoding="utf-8")
        for hit in set(LINK_RE.findall(text)):
            # 占位写法（`docs/xxx.md`、`src/<名字>.py`）是举例，不是引用，跳过
            if any(tok in hit for tok in ("xxx", "<", "…", "*")):
                if "*" not in hit and "?" not in hit and "[" not in hit:
                    continue
            top = hit.split("/", 1)[0]
            if top in private_dirs and not (ROOT / top).exists():
                continue
            checked += 1
            if any(ch in hit for ch in "*?["):
                # 通配符写法（如 `src/*.py`）按 glob 判：至少要能匹配到东西
                if not list(ROOT.glob(hit)):
                    dead.append(f"{doc} → {hit}（通配符没匹配到任何文件）")
            elif not (ROOT / hit).exists():
                dead.append(f"{doc} → {hit}")
    if dead:
        return False, f"文档里有 {len(dead)} 处死链：" + "；".join(sorted(dead)[:5])

    return True, f"{len(DOCS)} 份底稿齐全；检查了 {checked} 处项目内引用，无死链"


def check_references_resolve() -> tuple[bool, str]:
    """引用不漂移：文档与代码注释里提到的项目内文件，必须真的存在。

    为什么要有它（2026-10-16 的真实事故）：5 个工具实现件被搬进 `tools/_impl/`，
    但文档、AGENTS、以及若干代码注释里的 `tools/xxx.py` 没跟着改 ——
    25 处引用全成了死链。用户照着文档跑探针，得到的是
    `can't open file '<项目目录>\\src\\tools\\xxx.py'`。
    第 10 项没抓到，因为它只查 `docs|src|tests|lists` 开头的正斜杠引用。

    这一项把范围放宽到**全仓库文本**，并支持三种写法基准
    （相对项目根 / 相对 `src/` / 相对 `src/`）与反斜杠。
    """
    dead: list[str] = []
    checked = 0
    for path in iter_text_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(("lists/", "reports/", "tmp/")):
            continue                       # 用户数据与临时产物不当作引用来源
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for hit in sorted(set(REF_RE.findall(text))):
            if any(tok in hit for tok in REF_PLACEHOLDER):
                continue
            ref = hit.replace("\\", "/")
            checked += 1
            if not any((ROOT / base / ref).exists() for base in REF_BASES if base or True):
                dead.append(f"{rel} → {hit}")
    if dead:
        head = "；".join(sorted(dead)[:5])
        more = f"（其余 {len(dead) - 5} 处从略）" if len(dead) > 5 else ""
        return False, f"{len(dead)} 处引用的文件不存在：{head}{more}"
    return True, f"扫了全仓库，{checked} 处项目内引用都能解析到真实文件"


def check_business_tables() -> tuple[bool, str]:
    """七张逻辑表、schema 文件与业务库完整性。业务库不存在时只查契约。"""
    from domain import business_tables

    errors = business_tables.validate()
    if errors:
        return False, "；".join(errors[:4])
    names = set(business_tables.table_names())
    if names != BUSINESS_TABLES:
        return False, f"契约与白名单不一致：{sorted(names ^ BUSINESS_TABLES)}"

    schema = PKG / "store" / "business_schema.sql"
    if not schema.is_file():
        return False, "缺少 store/business_schema.sql"
    text = schema.read_text(encoding="utf-8")
    for table in ("item", "price_snapshot", "price_quote",
                  "recipe_version", "recipe_material_req", "recipe_outcome",
                  "purchase", "purchase_item",
                  "purchase_outcome_snapshot", "purchase_result",
                  "condition_state", "search_run", "candidate"):
        if not re.search(rf"CREATE TABLE IF NOT EXISTS\s+{table}\b", text, re.I):
            return False, f"schema 缺少表 {table}"
    if not re.search(r"CREATE VIEW IF NOT EXISTS\s+item_current\b", text, re.I):
        return False, "schema 缺少视图 item_current"

    db = ROOT / "private-data" / "forge.sqlite3"
    if not db.is_file():
        return True, f"{len(names)} 张逻辑表契约就绪；业务库未建（可选）"
    from store.business_db import SCHEMA_VERSION
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            integrity = str(con.execute("PRAGMA integrity_check").fetchone()[0])
            fk = con.execute("PRAGMA foreign_key_check").fetchall()
            version = con.execute(
                "SELECT MAX(version) FROM schema_version").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        return False, f"业务库打不开：{type(e).__name__}: {e}"
    if integrity != "ok":
        return False, f"业务库 integrity_check: {integrity}"
    if fk:
        return False, f"业务库外键异常 {len(fk)} 行"
    if int(version or 0) != SCHEMA_VERSION:
        return False, f"业务库 schema v{version}，期望 v{SCHEMA_VERSION}"
    return True, f"{len(names)} 张逻辑表契约；schema v{version}；业务库完整性通过"


CHECKS = (
    ("1 保密性", check_secrets),
    ("2 概率本地算", check_probability_is_local),
    ("3 价格口径随行", check_price_precision),
    ("4 磨损除零", check_wear_guard),
    ("5 无功能外扩", check_no_scope_creep),
    ("6 旧脚本未被打断", check_legacy_untouched),
    ("7 规则文档结构", check_doc_structure),
    ("8 规则文档无版本号", check_no_versioned_definition),
    ("9 测试全绿", check_tests),
    ("10 文档随代码更新", check_docs_current),
    ("11 引用不漂移", check_references_resolve),
    ("12 业务表契约", check_business_tables),
)


def main() -> int:
    failed = 0
    print("README.md 合规自检")
    print("-" * 66)
    for name, fn in CHECKS:
        try:
            ok, detail = fn()
        except Exception as e:                       # noqa: BLE001
            ok, detail = False, f"检查本身报错：{type(e).__name__}: {e}"
        print(f"{'PASS' if ok else 'FAIL'}  {name:<20} {detail}")
        failed += 0 if ok else 1
    print("-" * 66)
    if failed:
        print(f"未通过 {failed} 项 —— 按 README.md「完成标准」，这一轮不算完成。")
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
