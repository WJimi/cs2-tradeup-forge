"""适配层：程序里唯一与"某个平台长什么样"绑在一起的地方。

现有的 `src/adapters/focus_buy.py` 已经在注释里给出了正确的抽象（四个操作：拼筛选链接、
读在售行、点关注、取现价）。这里把那四件事写成接口，于是**接第二个采购平台**
是"再写一个适配器"，而不是重写项目。
"""

from __future__ import annotations

from .base import Listing, MarketAdapter, PurchaseTarget, TargetKind

__all__ = ["Listing", "MarketAdapter", "PurchaseTarget", "TargetKind"]
