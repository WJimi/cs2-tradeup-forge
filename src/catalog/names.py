"""跨源名字归一：把"游戏/BUFF 的写法"与"CSQAQ 的写法"对起来。

单独抽一层，是因为这套规则**踩过三个坑**，而且不止一个工具要用：

1. **武器名跨源不同**：游戏/BUFF 叫 `CZ75自动型`，CSQAQ 叫 `CZ75`（实测），
   所以要比"互相是前缀"；
2. **同名皮肤在多把枪上**：`夜半棕榈` 在 `CZ75` 与 `M249` 上都有 ——
   只比皮肤名会把别的枪的变体混进来，取出来的区间是错的；
3. **纪念品与普通是两套独立变体**，磨损区间可能不同，混在一起取并集会算错
   （实测：赭色大马士革 普通版 [0, 0.6]，纪念品版 CSQAQ 报 [0, 1.0]）。

这一层是**纯函数**：不联网、不读文件，所以能直接测。
"""

from __future__ import annotations

import re
from typing import NamedTuple

from domain.text import split_wear_suffix

# 名字里的标记（纪念品 / 刀手套星号 / 暗金）与空白，比对时都要抹掉
MARK_RE = re.compile(r"[（(](?:纪念品|★)[）)]|★|StatTrak™")
SPACE_RE = re.compile(r"\s+")
SOUVENIR_MARK_RE = re.compile(r"[（(]纪念品[）)]")

SOUVENIR = "纪念品"


class NameParts(NamedTuple):
    """归一后的名字三分量。可直接按 `(weapon, finish, souvenir)` 解包。"""

    weapon: str
    finish: str
    souvenir: bool


def is_souvenir(text: str) -> bool:
    return SOUVENIR in (text or "")


def plain_name(text: str) -> str:
    """去掉「纪念品」标记（用于去查同款的普通版）。"""
    return SOUVENIR_MARK_RE.sub("", text or "").strip()


def souvenir_alias(text: str) -> str:
    """由普通写法造出纪念品写法：`MAC-10 | 赭色大马士革` → `MAC-10（纪念品） | 赭色大马士革`。

    需要它是因为 CSQAQ 的模糊搜索把「（纪念品）」当筛选条件：
    搜普通名只回普通变体，搜纪念品名只回纪念品变体。要覆盖两种变体就得两个名字都搜。
    """
    w, f, sv = core_parts(text)
    if sv or not f or not w:
        return text
    return f"{w}（纪念品） | {f}"


def search_name(text: str) -> str:
    """拿去 CSQAQ **搜索**用的名字：去掉磨损档位与所有标记，保留 `武器 | 皮肤` 结构。

    为什么要抹掉标记：**磨损区间是皮肤（finish）的属性**，普通 / 纪念品 / 暗金
    三种版本共享同一套区间。所以查区间时不该让标记参与搜索 ——
    否则像 `MAG-7（StatTrak™） | 先见之明` 这种名字会搜不到。
    """
    t = split_wear_suffix(text)[0]
    t = MARK_RE.sub("", t)
    return SPACE_RE.sub(" ", t).strip()


def core_parts(text: str) -> NameParts:
    """`"MAC-10（纪念品） | 赭色大马士革 (略有磨损)"` → `(MAC-10, 赭色大马士革, True)`。

    先摘磨损档位后缀，再抹掉标记与空白，最后按 `|` 分武器与皮肤。
    """
    t = split_wear_suffix(text)[0]
    souvenir = is_souvenir(t)
    t = SPACE_RE.sub("", MARK_RE.sub("", t))
    if "|" in t:
        weapon, _, finish = t.partition("|")
        return NameParts(weapon.strip(), finish.strip(), souvenir)
    return NameParts(t.strip(), "", souvenir)


def weapon_matches(want: str, got: str) -> bool:
    """武器名是否算同一把（允许互为前缀，处理 `CZ75自动型` / `CZ75`）。"""
    if not want or not got:
        return True
    return want == got or want.startswith(got) or got.startswith(want)


def num_or_none(value) -> float | None:
    """接口里的数值字段可能是字符串、空串或 None。"""
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "MARK_RE",
    "SOUVENIR",
    "SOUVENIR_MARK_RE",
    "SPACE_RE",
    "NameParts",
    "core_parts",
    "is_souvenir",
    "num_or_none",
    "plain_name",
    "search_name",
    "souvenir_alias",
    "weapon_matches",
]
