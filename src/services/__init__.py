"""服务层：给调用方（包括旧脚本）用的门面。

**旧脚本只允许通过这一层访问新包**（见 `README.md` 硬约束 6 与
`check_compliance.py` 的第 6 项）—— 旧脚本不该直接 import `domain/` / `adapters/`，
这样接口一变，要改的只有门面。
"""

from __future__ import annotations

from .local_eval import LocalEval, evaluate_recipe
from .local_candidates import (
    CandidateContext,
    MarketRef,
    TierRef,
    as_recipe_dicts,
    generate as generate_candidates,
    load_context as load_candidate_context,
    parse_contract,
    reload_context as reload_candidate_context,
    resolve_market_refs,
)
from .calibration import CostRatio, cost_ratio
from .tier_prices import (
    OutcomePricing,
    WearPricing,
    load_index,
    missing_variants,
    price_recipe,
    wear_price_head,
    wear_price_recipe,
)
from .wear_view import WearOutlook, wear_outlook
__all__ = [
    "CandidateContext",
    "LocalEval",
    "CostRatio",
    "MarketRef",
    "OutcomePricing",
    "TierRef",
    "WearOutlook",
    "WearPricing",
    "as_recipe_dicts",
    "cost_ratio",
    "evaluate_recipe",
    "generate_candidates",
    "load_candidate_context",
    "load_index",
    "missing_variants",
    "parse_contract",
    "price_recipe",
    "reload_candidate_context",
    "resolve_market_refs",
    "wear_outlook",
    "wear_price_head",
    "wear_price_recipe",
]
