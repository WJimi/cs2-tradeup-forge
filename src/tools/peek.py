#!/usr/bin/env python3
"""打开一个真实的浏览器窗口，把页面"看"下来。

用途：我们现在还不知道 BUFF 商品页里那个「关注」按钮长什么样。
与其猜 DOM，不如让程序打开页面，把渲染后的 HTML 和一张截图存下来，
然后照着真实结构去写点击。

它会用一个**专用浏览器配置目录**（.browser-profile/），
第一次运行需要你在弹出的窗口里手动登录 BUFF；之后就一直复用这份登录态，
不会动你平时用的浏览器。

用法（Windows PowerShell 里）：

    python peek.py "https://buff.163.com/goods/35689?from=market#tab=selling&min_paintwear=0.18&max_paintwear=0.21&page_num=1&sort_by=price.asc"

    # 想用系统里的 Edge，省掉下载 chromium 那一步
    python peek.py --channel msedge "<链接>"

跑完会在当前目录生成 page_dump.html 和 page_dump.png。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright  # pyright: ignore[reportMissingImports]

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from paths import PROFILE as PROFILE_DIR


def main() -> int:
    ap = argparse.ArgumentParser(description="打开页面并保存 HTML + 截图")
    ap.add_argument("url", help="要打开的页面地址")
    ap.add_argument("--channel", default=None,
                    help="用系统已装的浏览器：edge / chrome；不填就用 playwright 自带的 chromium")
    ap.add_argument("--out", default="tmp/page_dump",
                    help="输出文件名前缀（默认 tmp/page_dump）")
    ap.add_argument("--settle", type=float, default=4.0, help="登录完成后再等几秒让页面加载（默认 4 秒）")
    args = ap.parse_args()

    out_html = Path(args.out + ".html")
    out_png = Path(args.out + ".png")
    out_html.parent.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] 打开浏览器（配置目录：{PROFILE_DIR}）")
    with sync_playwright() as p:
        launch_kwargs = {
            "user_data_dir": str(PROFILE_DIR),
            "headless": False,
            "viewport": {"width": 1440, "height": 900},
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if args.channel:
            launch_kwargs["channel"] = args.channel
        ctx = p.chromium.launch_persistent_context(**launch_kwargs)

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        print(f"[2/4] 打开页面：{args.url}")
        page.goto(args.url, wait_until="domcontentloaded", timeout=60000)

        print("[3/4] 如果窗口里显示未登录，就在那个窗口里登录一次。")
        print("      （登录完别忘了：有的站点会弹验证码，慢慢来）")
        print("      弄好之后，回到这个终端，按回车继续 ...")
        try:
            input()
        except EOFError:
            print("      （这里没法读输入，直接等 {} 秒后继续）".format(args.settle))

        page.wait_for_timeout(int(args.settle * 1000))

        html = page.content()
        out_html.write_text(html, encoding="utf-8")
        page.screenshot(path=str(out_png), full_page=True)

        print(f"[4/4] 已保存：")
        print(f"       {out_html.resolve()}  （{len(html)} 字符）")
        print(f"       {out_png.resolve()}")
        print(f"       当前页面标题：{page.title()}")

        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
