"""网易 BUFF 适配器：**包住现有实现**，不重写它。

BUFF 这条链路已经跑通了（`src/adapters/focus_buy.py` 读页面行、点关注、
`src/adapters/recipe_ids.py: buff_url` 拼筛选链接）。这里做的事只有一件：
把那套经验装进 `MarketAdapter` 的形状，于是"要不要接第二个平台"变成了
"再写一个适配器"，而不是动既有代码。

链接拼装**直接复用** `recipe_ids.buff_url`，一个字都不重写 ——
避免两处参数名/顺序漂移（那正是"同一个商品两套链接"的来源）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Sequence

from domain.models import Material, PricePoint
from .base import Listing, PurchaseTarget, TargetKind, UnsupportedOperation

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def _legacy_buff_url(buff_id: int, bin_lo: float, bin_hi: float,
                     max_price: float | None) -> str:
    """复用现有 `recipe_ids.buff_url`（BUFF 的筛选参数在 URL 的 `#` 后面）。"""
    from adapters import recipe_ids

    return recipe_ids.buff_url(buff_id, {"bin_lo": bin_lo, "bin_hi": bin_hi},
                              max_price)


class BuffAdapter:
    """BUFF：目前唯一的实际采购平台。"""

    name = "buff"
    supports_automation = True

    def __init__(self, buff_id_of: Callable[[int], int | None] | None = None):
        # item_id → BUFF 的 buff_id。真实实现里来自数据集里的 `ids.buff`
        # （csqaq 的 `get_goods_template` / `info/good` 都给这个字段）；
        # 注入的方式让适配器在测试里不依赖数据集。
        self._buff_id_of = buff_id_of or (lambda _item_id: None)

    def search_url(self, material: Material, *,
                   max_price: float | None = None) -> str:
        bid = self._buff_id_of(material.item.item_id)
        if not bid:
            raise ValueError(f"{material.item.cn_name} 没有 buff_id，拼不出链接")
        return _legacy_buff_url(int(bid), material.bin_lo, material.bin_hi, max_price)

    def targets(self, materials: Sequence[Material], *,
                kind: TargetKind | None = None,
                max_price: float | None = None) -> list[PurchaseTarget]:
        out: list[PurchaseTarget] = []
        for m in materials:
            try:
                url = self.search_url(m, max_price=max_price)
                note = ""
            except ValueError as e:
                url, note = None, str(e)
            out.append(PurchaseTarget(
                platform=self.name,
                item_id=m.item.item_id,
                market_hash_name=m.item.market_hash_name,
                cn_name=m.item.cn_name,
                wear_lo=m.bin_lo,
                wear_hi=m.bin_hi,
                count=m.count,
                url=url,
                kind=kind,
                note=note,
                external={"buff_id": self._buff_id_of(m.item.item_id)}))
        return out

    def read_rows(self, target: PurchaseTarget, *, max_pages: int = 3) -> list[Listing]:
        """读在售行。会真的开浏览器 —— 所以只在"执行"那一步调用。"""
        try:
            from adapters.focus_buy import bookmark_items  # noqa: F401
        except ImportError as e:
            raise UnsupportedOperation(
                f"读在售行需要 playwright（{e}）。装法：python -m pip install playwright"
            ) from None
        raise NotImplementedError(
            "批量读行请走 focus_buy.run_material（它已经处理了 429 退避与翻页）；"
            "这里保持接口形状，不做第二套 DOM 逻辑。")

    def bookmark(self, listing: Listing) -> tuple[bool, str]:
        raise NotImplementedError(
            "关注请走 focus_buy.click_bookmark（含状态回读与复核）。")

    def price_of(self, item_id: int, *, wear_lo: float | None = None,
                 wear_hi: float | None = None) -> PricePoint | None:
        raise NotImplementedError(
            "现价走 csqaq 适配器（BUFF 的盘口数据由 CSQAQ 提供）。")


__all__ = ["BuffAdapter"]


# --------------------------------------------------------------- 公开报价接口

SELL_ORDER = "https://buff.163.com/api/market/goods/sell_order"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120 Safari/537.36")


def sell_order_lowest(buff_id: int, *, timeout: float = 20.0) -> dict | None:
    """查 BUFF 商品页当前在售的最低价（公开接口，无需登录）。

    返回 `{"price": float, "count": int | None, "items": [{price, paintwear}]}`；
    失败返回 `None`（调用方回退 CSQAQ / 标缺价，不猜）。
    429 时同样返回 `None` 并带 `"reason": "429"`，让上层能区分“限速”和“真没货”。
    """
    import json
    import urllib.error
    import urllib.request

    url = (f"{SELL_ORDER}?game=csgo&goods_id={int(buff_id)}"
           f"&page_num=1&sort_by=default")
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA, "Accept": "application/json",
        "Referer": f"https://buff.163.com/goods/{int(buff_id)}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return {"reason": "429" if e.code == 429 else f"http_{e.code}"}
    except Exception as e:                            # noqa: BLE001
        return {"reason": type(e).__name__}
    # 200 不代表结构正确：顶层可能是 null/数组，data/items 也可能不是预期形状。
    # 这里全部在 try 里做形状校验，畸形响应只返回原因，绝不让异常冒到 k 的整轮。
    try:
        if not isinstance(data, dict):
            return {"reason": "bad_shape"}
        payload = data.get("data")
        if not isinstance(payload, dict):
            return {"reason": "no_listing" if payload is None else "bad_shape"}
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            return {"reason": "no_listing"}
        first = items[0]
        if not isinstance(first, dict):
            return {"reason": "bad_shape"}
        raw_price = first.get("price")
        if raw_price is None:
            return {"reason": "bad_shape"}
        price = float(raw_price)
        out_items = []
        for it in items[:5]:
            if not isinstance(it, dict):
                continue
            asset = it.get("asset_info")
            out_items.append({
                "price": it.get("price"),
                "paintwear": (asset or {}).get("paintwear")
                if isinstance(asset, dict) else None,
            })
        return {"price": price, "count": payload.get("total_count"),
                "items": out_items, "reason": "ok"}
    except (TypeError, ValueError, AttributeError):
        return {"reason": "bad_shape"}
