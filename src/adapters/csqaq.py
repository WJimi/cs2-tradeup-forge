r"""CSQAQ 统一客户端：唯一一处直接说 HTTP 的地方（重构方案 §3.2.1）。

为什么要有它：原来 `recipe_ids` 与 `verify` 各写了一套请求 + 各自一套限速，
两个限速器打同一个"单 IP 1 次/秒"的接口 —— 只有碰巧安全。
这里把配额、退避、缓存、错误分类收成一处。

接口要点（实测）：

* 鉴权：请求头 `ApiToken`；账号绑定 IP 白名单，出口 IP 不符会返回
  `401 当前环境IP与账户所绑定的IP不符` —— 官方给了 `sys/bind_local_ip` 自助绑定。
* 限速：文档写 1 次/秒，但实测很容易踩 429；这里默认按 **2.5 秒**间隔。
* 返回：`{code, msg, data}`，`code != 200` 视为失败。

令牌与密钥都从环境变量或项目根的凭据文件读取，**不进日志、不进数据集**。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Sequence

BASE = "https://api.csqaq.com"
GAME_CS2 = "730"

# 单 IP 1 次/秒是文档值；实测 1.3 秒仍频繁 429，取 2.5 秒更稳。
DEFAULT_INTERVAL = 2.5
_ROOT = Path(__file__).resolve().parents[2]
_TOKEN_FILES = ("token.txt", ".csqaq_token", "csqaq_token.txt")


class CsqaqError(RuntimeError):
    """接口返回了失败（带上 code / msg / 路径，便于定位）。"""

    def __init__(self, code: Any, msg: str, path: str = ""):
        super().__init__(f"[code {code}] {msg}  ({path})")
        self.code = code
        self.msg = msg
        self.path = path


class MissingToken(CsqaqError):
    """没找到令牌 —— 不猜、不匿名硬试。"""

    def __init__(self, hint: str = ""):
        super().__init__(0, "没找到 CSQAQ 令牌" + (f"（{hint}）" if hint else ""))


def find_token(root: Path | None = None) -> str:
    """按 环境变量 → 项目根的凭据文件 的顺序找令牌。"""
    token = (os.environ.get("CSQAQ_TOKEN") or "").strip()
    if token:
        return token
    base = root or _ROOT
    for name in _TOKEN_FILES:
        p = Path(base) / name
        if p.is_file():
            t = p.read_text(encoding="utf-8").strip()
            if t:
                return t
    raise MissingToken(f"把令牌放进 {base / _TOKEN_FILES[0]}，或设环境变量 CSQAQ_TOKEN")


class CsqaqClient:
    """一个有节奏、会退避、能自绑 IP 的客户端。"""

    def __init__(self, token: str | None = None, *, interval: float = DEFAULT_INTERVAL,
                 timeout: float = 40.0, root: Path | None = None,
                 log=None):
        self._token = token
        self.interval = float(interval)
        self.timeout = float(timeout)
        self._root = root
        self._log = log or (lambda _m: None)
        self._last = 0.0
        self._bound = False

    # ------------------------------------------------------------------ 令牌

    @property
    def token(self) -> str:
        if self._token is None:
            self._token = find_token(self._root)
        return self._token

    # ------------------------------------------------------------------ 传输

    def _pace(self) -> None:
        wait = self.interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def _send(self, path: str, payload: dict | None) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"ApiToken": self.token, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{BASE}{path}", data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def call(self, path: str, payload: dict | None = None, *, tries: int = 4) -> Any:
        """请求一次，返回 `data`。429 退避重试；IP 不符时自助绑定后重试一次。"""
        last = ""
        for attempt in range(tries):
            self._pace()
            try:
                resp = self._send(path, payload)
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")[:180]
                last = f"HTTP {e.code}: {text}"
                if e.code == 429:
                    wait = 20 * (attempt + 1)
                    self._log(f"    · 429 被限速，等 {wait}s（{attempt + 1}/{tries}）")
                    time.sleep(wait)
                    continue
                if e.code == 401 and "IP" in text and not self._bound:
                    self._log("    · 出口 IP 未绑定，尝试自助绑定")
                    self.bind_local_ip()
                    continue
                raise CsqaqError(e.code, text, path) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = f"{type(e).__name__}: {e}"
                time.sleep(3 * (attempt + 1))
                continue
            code = resp.get("code")
            if code != 200:
                raise CsqaqError(code, str(resp.get("msg") or ""), path)
            return resp.get("data")
        raise CsqaqError(0, f"重试 {tries} 次仍失败：{last}", path)

    def bind_local_ip(self) -> str:
        """把当前出口 IP 绑进白名单（官方接口，**限速 30 秒 1 次**）。

        先等满 35 秒：触发绑定往往正是因为刚刚连着打了几个请求，立刻再打只会吃 429。
        """
        self._bound = True
        body = json.dumps({}).encode()
        for attempt in range(3):
            time.sleep(35)
            req = urllib.request.Request(
                f"{BASE}/api/v1/sys/bind_local_ip", data=body,
                headers={"ApiToken": self.token, "Content-Type": "application/json",
                         "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    resp = json.loads(r.read().decode("utf-8", "replace"))
                msg = str(resp.get("msg") or "")
                self._log(f"    · 绑定结果：{msg} {resp.get('data')}")
                return msg
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    self._log(f"    · 绑定被限速，再等 35 秒（{attempt + 1}/3）")
                    continue
                raise CsqaqError(e.code, e.read().decode("utf-8", "replace")[:140],
                                 "sys/bind_local_ip") from None
        raise CsqaqError(0, "绑定连续被限速", "sys/bind_local_ip")

    # ------------------------------------------------------------ 目录与查询

    def search_good_id(self, text: str, *, page_size: int = 50,
                       page_index: int = 1) -> list[dict]:
        """按名称模糊搜索（支持中文与英文），返回 `[{id, name, market_hash_name}]`。

        **单页条数有限**，长收藏品的材料可能不在首页结果里 —— 调用方该翻页
        （见 `tools/_impl/verify_pool_index.py: find_good`）。
        """
        data = self.call("/api/v1/info/get_good_id",
                         {"page_index": max(1, int(page_index)),
                          "page_size": page_size, "search": text})
        rows = (data or {}).get("data") or {}
        out = [dict(v) for v in rows.values()]
        out.sort(key=lambda r: r.get("id") or 0)
        return out

    def good_info(self, good_id: int) -> dict:
        """单件详情。**注意 `min_float`/`max_float` 是该变体所在的磨损档位区间**，
        不是这款皮肤的整体区间 —— 整体区间要把同款各档位取并集（见
        `variants_of_finish` 与 `validate_wear_formula`）。"""
        data = self.call(f"/api/v1/info/good?id={int(good_id)}")
        return (data or {}).get("goods_info") or {}

    def good(self, good_id: int) -> dict:
        """单件详情的**完整 data**（含 `container` / `button_list` / `dpl` 等兄弟字段）。

        为什么单独留一个：`goods_info` 之外还有几样东西是跨源对齐的关键 ——
        `container`（这件物品属于哪些收藏品/武器箱，**带站内 id**）就是其中之一，
        有了它才能把 cs2up 的英文收藏品名对到我们的池索引上。
        """
        return self.call(f"/api/v1/info/good?id={int(good_id)}") or {}

    def containers_of(self, good_id: int) -> list[tuple[int, str]]:
        """这件物品所属的收藏品/武器箱：`[(id, 名称)]`。"""
        data = self.good(good_id)
        out: list[tuple[int, str]] = []
        for c in data.get("container") or []:
            cid = c.get("id")
            if cid is not None:
                out.append((int(cid), str(c.get("name") or "")))
        return out

    def price_batch(self, names: Sequence[str]) -> dict:
        """批量按 market_hash_name 查价格（单次 ≤50）。"""
        out: dict = {}
        names = [n for n in names if n]
        for i in range(0, len(names), 50):
            data = self.call("/api/v1/goods/getPriceByMarketHashName",
                             {"marketHashNameList": list(names[i:i + 50])})
            out.update((data or {}).get("success") or {})
        return out

    def chart(self, good_id: int, key: str, *, platform: int = 1, period: int = 30,
              style: str = "all_style") -> dict:
        """多平台、多周期序列（`sell_price` / `buy_num` / `turnover_number` …）。"""
        return self.call("/api/v1/info/chart", {
            "good_id": int(good_id), "key": key, "platform": platform,
            "period": period, "style": style}) or {}

    def container_list(self) -> list[dict]:
        return list(self.call("/api/v1/info/container_data_info") or [])

    def container_detail(self, container_id: int) -> list[dict]:
        return list(self.call(f"/api/v1/info/good/container_detail?id={int(container_id)}") or [])
