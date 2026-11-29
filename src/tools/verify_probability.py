#!/usr/bin/env python3
r"""概率模型的两道验收 —— 一个入口，两种模式（合并自原来两个脚本）。

    --mode formula   验**公式**：拿真实配方反推 n_c，与第三方概率逐项比对
    --mode pools     验**池数据**：用我们自己的池算 n_c，与反推值比对（默认）

为什么合并：这两件事原来各是一个脚本（`check_probability_model.py`、
`verify_pool_index.py`），回答的是同一个问题的两面 —— "概率模型对不对"。
分成两个入口的代价是每次都要想"我该跑哪个"，而它们 90% 的参数是一样的。

用法：

    python src\tools\verify_probability.py --mode pools  --per-rarity 4
    python src\tools\verify_probability.py --mode formula --top 20
    python src\tools\verify_probability.py --mode pools --offline

（参数原样透传给对应的实现，`--help` 也一样；实现文件保留在 `tools/` 下，
名字以 `verify_` / `check_` 开头的即为内部件，不必直接跑。）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))


def main() -> int:
    ap = argparse.ArgumentParser(description="概率模型验收（公式 / 池数据）")
    ap.add_argument("--mode", choices=("pools", "formula"), default="pools",
                    help="pools=验我们的池数据（默认）；formula=验公式本身")
    args, rest = ap.parse_known_args()
    if args.mode == "formula":
        from tools._impl import check_probability_model as impl
    else:
        from tools._impl import verify_pool_index as impl
    sys.argv = [impl.__name__, *rest]
    return impl.main()


if __name__ == "__main__":
    sys.exit(main())
