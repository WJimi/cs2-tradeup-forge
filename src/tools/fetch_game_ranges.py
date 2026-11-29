#!/usr/bin/env python3
r"""用**游戏本体**的 `items_game.txt` 校正「皮肤整款磨损区间」——权威数据源。

为什么需要它（2026-11-24 的真实事故）：

    同一份配方，ECOSteam 模拟出 5 件「略有磨损」，我们算出来 5 件「崭新出厂」；
    CSQAQ 给 FN57 | 午夜喷涂 的战痕累累档报 `[0.45, 1.0]`，于是"整款区间"
    被并成 `[0.0, 1.0]`；而游戏里这款皮肤的 `wear_remap_max` 是 **0.5**。
    区间错一倍 → 归一化磨损错一倍 → 产物档位整批错一档 → 价格也跟着错档。

权威来源：CS2 的 `scripts/items/items_game.txt` 里 `paint_kits` 的
`wear_remap_min` / `wear_remap_max`（Valve 写死在游戏里的映射区间）。
它藏在 `pak01_*.vpk` 里；本工具自动定位、解出、解析，并写回数据集。

用法（Windows）：

    python src\tools\fetch_game_ranges.py                  # 自动找 Steam 目录 + 应用
    python src\tools\fetch_game_ranges.py --game-dir "D:\Steam\...\game\csgo"
    python src\tools\fetch_game_ranges.py --only-write      # 只生成 game_ranges.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

DATA = _SRC / "data"
CATALOG_PATH = DATA / "catalog.json"
GAME_RANGES_PATH = DATA / "game_ranges.json"

DEFAULT_GAME_DIRS = (
    r"C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive\game\csgo",
    r"C:\Program Files\Steam\steamapps\common\Counter-Strike Global Offensive\game\csgo",
    r"D:\Steam\steamapps\common\Counter-Strike Global Offensive\game\csgo",
    r"E:\Steam\steamapps\common\Counter-Strike Global Offensive\game\csgo",
    # WSL / Linux 下常见的挂载路径
    "/mnt/c/Program Files (x86)/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo",
    "/mnt/c/Program Files/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo",
    "/mnt/d/Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo",
)
MARKER = b"\x00scripts/items\x00items_game\x00"


# ------------------------------------------------------------- 取 items_game.txt

def _extract_from_vpk(game_dir: Path) -> bytes | None:
    """从 `pak01_dir.vpk` 里定位并解出 items_game.txt（未压缩，直接可读）。

    这里不做通用 VPK 解析：已知目标文件，直接在目录里找它的名字串，
    读取紧随其后的 18 字节元数据（crc / preload / archive / offset / length /
    terminator），再从对应 `pak01_<archive>.vpk` 截取。找不到返回 None。
    """
    dirp = game_dir / "pak01_dir.vpk"
    if not dirp.is_file():
        return None
    raw = dirp.read_bytes()
    at = raw.find(MARKER)
    if at < 0:
        return None
    p = at + len(MARKER)
    crc = int.from_bytes(raw[p:p + 4], "little")
    preload = int.from_bytes(raw[p + 4:p + 6], "little")
    archive = int.from_bytes(raw[p + 6:p + 8], "little")
    offset = int.from_bytes(raw[p + 8:p + 12], "little")
    length = int.from_bytes(raw[p + 12:p + 16], "little")
    chunk = game_dir / f"pak01_{archive:03d}.vpk"
    if not chunk.is_file():
        return None
    with open(chunk, "rb") as f:
        f.seek(offset)
        data = f.read(length)
    if not data.lstrip().startswith(b'"items_game"'):
        return None
    return data


def find_items_game(game_dir: Path | None) -> bytes | None:
    candidates = []
    if game_dir:
        candidates.append(Path(game_dir))
    for d in DEFAULT_GAME_DIRS:
        candidates.append(Path(d))
    for d in candidates:
        loose = d / "scripts" / "items" / "items_game.txt"
        if loose.is_file():
            print(f"  用散装文件：{loose}")
            return loose.read_bytes()
        data = _extract_from_vpk(d)
        if data:
            print(f"  从 VPK 解出：{d / 'pak01_dir.vpk'}（{len(data) / 1e6:.1f} MB）")
            return data
    return None


# ------------------------------------------------------------------ KV 解析

def _tokens(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            buf = []
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j:j + 2])
                    j += 2
                    continue
                if text[j] == '"':
                    break
                buf.append(text[j])
                j += 1
            yield "s", "".join(buf)
            i = j + 1
        elif c in "{}":
            yield c, c
            i += 1
        else:
            i += 1


def parse_paint_kits(text: str) -> dict[int, dict]:
    """`paint_kits` 段 → `{paint_index: {name, min, max}}`。"""
    kits: dict[int, dict] = {}
    stack: list[str] = []
    pending = None
    for kind, value in _tokens(text):
        if kind == "s":
            if pending is None:
                pending = value
            else:
                # 键值对：pending=键，value=值
                if len(stack) >= 2 and stack[-2] == "paint_kits":
                    idx = stack[-1]
                    if idx.isdigit():
                        kits.setdefault(int(idx), {})[pending] = value
                pending = None
        elif kind == "{":
            stack.append(pending if isinstance(pending, str) else "")
            pending = None
        else:  # }
            if stack:
                stack.pop()
            pending = None
    out: dict[int, dict] = {}
    for idx, body in kits.items():
        try:
            lo = float(body.get("wear_remap_min") or 0.0)
            hi = float(body.get("wear_remap_max") or 1.0)
        except (TypeError, ValueError):
            continue
        if hi > lo:
            out[idx] = {"name": body.get("name") or "", "min": lo, "max": hi}
    return out


# ------------------------------------------------------------------ 应用

def apply_to_datasets(kits: dict[int, dict]) -> tuple[int, int]:
    """把游戏区间写进 `float_ranges.json` / `range_sources.json`（按 paint_index 匹配）。

    返回 (覆盖的物品数, 其中区间发生变化的物品数)。缺 paint_index 的物品（刀/手套等）不动。
    """
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    ranges = json.loads((DATA / "float_ranges.json").read_text(encoding="utf-8"))
    sources = json.loads((DATA / "range_sources.json").read_text(encoding="utf-8"))
    covered = changed = 0
    for row in catalog:
        pi = row.get("paint_index")
        if pi is None:
            continue
        kit = kits.get(int(pi))
        if not kit:
            continue
        iid = str(row.get("item_id"))
        new = [float(kit["min"]), float(kit["max"])]
        if ranges.get(iid) != new:
            changed += 1
        ranges[iid] = new
        cn = str(row.get("cn_name") or "")
        tier = cn.rsplit("(", 1)[-1].rstrip(") ") if "(" in cn else ""
        finish = cn.rsplit(" (", 1)[0] if " (" in cn else cn
        sources[iid] = {"source": "游戏 wear_remap（items_game）",
                        "trusted": True, "finish": finish, "tier": tier,
                        "paint_index": int(pi)}
        covered += 1
    (DATA / "float_ranges.json").write_text(json.dumps(ranges, sort_keys=True),
                                            encoding="utf-8")
    (DATA / "range_sources.json").write_text(
        json.dumps(sources, ensure_ascii=False, sort_keys=True, indent=1),
        encoding="utf-8")
    return covered, changed


def main() -> int:
    ap = argparse.ArgumentParser(description="用游戏 items_game 校正皮肤整款磨损区间")
    ap.add_argument("--game-dir", default=None,
                    help="CS2 的 game/csgo 目录（含 pak01_dir.vpk）")
    ap.add_argument("--only-write", action="store_true",
                    help="只生成 game_ranges.json，不改 float_ranges/range_sources")
    args = ap.parse_args()

    data = find_items_game(Path(args.game_dir) if args.game_dir else None)
    if not data:
        raise SystemExit(
            "没找到 items_game.txt。请用 --game-dir 指向 CS2 的 game/csgo 目录，\n"
            "  例如：--game-dir \"D:\\Steam\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\"")
    text = data.decode("utf-8", "replace")
    kits = parse_paint_kits(text)
    if not kits:
        raise SystemExit("解析 paint_kits 失败（游戏文件格式可能变了）")
    GAME_RANGES_PATH.write_text(
        json.dumps({str(k): v for k, v in sorted(kits.items())},
                   ensure_ascii=False, sort_keys=True),
        encoding="utf-8")
    print(f"  paint_kits {len(kits)} 个 → {GAME_RANGES_PATH.name}")
    if args.only_write:
        return 0
    covered, changed = apply_to_datasets(kits)
    print(f"  已应用到数据集：覆盖 {covered} 件，其中 {changed} 件区间被修正")
    return 0


if __name__ == "__main__":
    sys.exit(main())
