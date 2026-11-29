r"""纯文本解析：从「皮肤名（含磨损档/展示注解）」里拆出稳定的数据字段。

为什么要有这个模块（2026-11 评审发现的三处漂移）：

* **同一件事有三份实现**：`store/ledger_md.split_wear_suffix` 只认中文档位，
  `app/shell.split_wear` 能拆英文，`catalog/tier_index` 又各写一套——
  不同入口解析同一份清单会得到不同档位；
* **展示注解被当成数据**：回填表格里的 `久经沙场 ⚠（原估 略有磨损）`、
  价格列 `¥4.70 ⚠（原估档 ¥11.00）` / `≈¥X` / `—（该档无在售）`，
  以前会被原样拼进 `cn` 或让 `float()` 失败丢行；
* **归档层反向依赖**：`catalog/*` 为了这个函数 import `store.ledger_md`，
  而依赖方向应是 `catalog → domain`。

放在 `domain/` 里（纯函数、不读文件、不打印），让 catalog / store / services
都从这里取，三处实现合一。
"""

from __future__ import annotations

import re

# 中文档位（清单、配方站用）
TIER_ZH: tuple[str, ...] = ("崭新出厂", "略有磨损", "久经沙场", "破损不堪", "战痕累累")
# 英文档位（BUFF / CSQAQ 的 market_hash_name 用）
TIER_EN: tuple[str, ...] = ("Factory New", "Minimal Wear", "Field-Tested",
                            "Well-Worn", "Battle-Scarred")
TIER_EN_TO_ZH: dict[str, str] = dict(zip(TIER_EN, TIER_ZH))

# 尾部的 `(久经沙场)` / `(Field-Tested)`；允许括号里带展示注解
# （`(久经沙场 ⚠（原估 略有磨损）)`）、也允许右括号被注解吃掉。
_TAIL_TIER_RE = re.compile(
    r"\s*[（(]\s*(" + "|".join(map(re.escape, TIER_ZH + TIER_EN)) + r")"
    r"\s*(?:⚠.*)?[)）]?\s*$")
# 展示注解：`⚠（原估 略有磨损）`、`⚠（原估档 ¥11.00）`、` ⚠`
_ANNOTATION_RE = re.compile(r"\s*⚠.*$")
# 价格单元格里的第一个金额
_MONEY_RE = re.compile(r"[¥￥]\s*([0-9]+(?:\.[0-9]+)?)")


def split_wear_suffix(text: str) -> tuple[str, str]:
    """`"M4A4 | 变频器 (久经沙场)"` → `("M4A4 | 变频器", "久经沙场")`。

    英文档位会被归一成中文（`Field-Tested` → `久经沙场`），
    这样清单、BUFF、cs2up 三个来源的名字在项目里只有一种档位写法。
    没有档位时返回 `(原名, "")`；展示注解（⚠ 之后）一律先剥掉。
    """
    s = str(text or "").strip()
    m = _TAIL_TIER_RE.search(s)
    if not m:
        return _ANNOTATION_RE.sub("", s).strip(), ""
    tier = TIER_EN_TO_ZH.get(m.group(1), m.group(1))
    base = _ANNOTATION_RE.sub("", s[:m.start()]).strip()
    return base, tier


def clean_wear_cell(text: str) -> str:
    """磨损品质单元格 → 纯档位名（去掉 ⚠ / 括号注解 / 英文）。"""
    raw = _ANNOTATION_RE.sub("", str(text or "")).strip()
    # 单元格本身可能就是 `(久经沙场)` 或 `久经沙场`
    for t in TIER_ZH + TIER_EN:
        if t in raw:
            return TIER_EN_TO_ZH.get(t, t)
    return raw


def parse_price_cell(text) -> float | None:
    """价格单元格 → 数值；读不出返回 `None`（不猜）。

    认得：`¥12.34`、`≈¥12.34`、`¥4.70 ⚠（原估档 ¥11.00）`（取第一个金额）、
    `—（该档无在售）`、`—`、空串、纯数字。
    """
    s = str(text or "").strip()
    if not s or s.startswith("—") or s in ("-", "—"):
        return None
    m = _MONEY_RE.search(s)
    if m:
        return float(m.group(1))
    try:
        return float(s)
    except ValueError:
        return None


__all__ = [
    "TIER_EN",
    "TIER_EN_TO_ZH",
    "TIER_ZH",
    "clean_wear_cell",
    "parse_price_cell",
    "split_wear_suffix",
]
