#!/usr/bin/env python3
"""把你在 cs2up 的登录态取出来，交给命令行程序用。

原理（先讲清楚，免得像黑魔法）：

  cs2up 登录之后，浏览器会把一个令牌存进 localStorage，键名是 `csgoup_auth_token_v1`；
  之后每次请求接口，它都在请求头里带上 `Authorization: Bearer <那个令牌>`。
  订阅状态就挂在这个令牌对应的账号上——
  **所以「把权限给程序」= 把这个令牌交给程序。**

这个脚本做的事：用和你跑 focus_buy.py 一样的那个浏览器配置打开 cs2up，
你登录一次，它把令牌读出来写进 cs2up_token.txt；
之后 recipe_ids.py 请求 cs2up 时会自动带上这个头。

用法（Windows PowerShell）：

    python cs2up_login.py

提醒：这个令牌等于你账号的钥匙（比密码还直接），别外传。
不想要了就删掉 cs2up_token.txt；想作废就去 cs2up 退出登录。
"""

from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright  # pyright: ignore[reportMissingImports]

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from paths import CS2UP_TOKEN as TOKEN_FILE
from paths import PROFILE as PROFILE_DIR

# 和网页脚本里用的是同一个键名（见它自己的 js/core/api.js）
TOKEN_KEY = "csgoup_auth_token_v1"


def mask(t: str) -> str:
    return (t[:6] + "…" + t[-4:]) if len(t) > 12 else "…"


def main() -> int:
    print("[1/3] 打开 cs2up（用和 focus_buy 同一个浏览器配置）")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://cs2up.cn/tradeup.html",
                  wait_until="domcontentloaded", timeout=60000)

        print("[2/3] 在这个窗口里登录 cs2up（没账号就注册一个）")
        print("      登录成功后回到这里按回车 ...")
        try:
            input()
        except EOFError:
            pass

        token = (page.evaluate("key => localStorage.getItem(key)", TOKEN_KEY) or "").strip()
        if not token:
            print("      没读到令牌：可能没登录成功，或者页面还没跳转完。")
            print("      在这个窗口刷新一下、确认右上角能看到自己的账号，再重跑本脚本。")
            try:
                input("      按回车关闭 ...")
            except EOFError:
                page.wait_for_timeout(3000)
            ctx.close()
            return 1

        TOKEN_FILE.write_text(token, encoding="utf-8")
        print(f"[3/3] 令牌已写入 {TOKEN_FILE}")
        print(f"      长得像 {mask(token)}（长度 {len(token)}）")
        print()
        print("      现在试试之前打不开的那份配方：")
        print("        python src\\tools\\evaluate_recipe.py --recipe <配方ID>")
        print()
        print("      验证程序确实会带上它：")
        print("        python -c \"import recipe_ids; print(bool(recipe_ids.cs2up_token()))\"")
        try:
            input("      按回车关闭浏览器 ...")
        except EOFError:
            page.wait_for_timeout(3000)
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
