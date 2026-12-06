#!/usr/bin/env python3
"""会话状态：条件文件读写、现金脏标记、退出收尾。

只收「这一次进程里才成立」的东西：

    conf        条件的读写；默认值由调用方按条件菜单传进来
    cash_dirty  本次会话确认过购买 → 退出时问一次实际现金
    buys        本次会话确认购买了几份（收尾摘要用）

现金先扣在内存里的 `conf`，`finish()` 才写回 `filters.json`——这是用户口径
「会话里扣预算、退出前只填一次」。`stamp_balance()` 只记填数时间，不参与算现金。
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import ui
from paths import ROOT

CONF = ROOT / "filters.json"


class Session:
    """一次进程内的会话状态；共享状态显式挂在这个对象上。"""

    def __init__(self, conf_path: Path | None = None) -> None:
        self.conf_path = Path(conf_path) if conf_path else CONF
        self.cash_dirty = False   # 本次会话确认过购买；退出前问一次当前现金
        self.buys = 0             # 本次会话确认购买了几份（收尾摘要用）

    # —— 条件文件 ——

    def load_conf(self, defaults: dict) -> dict:
        conf = dict(defaults)
        if self.conf_path.is_file():
            try:
                saved = json.loads(self.conf_path.read_text(encoding="utf-8"))
                conf.update({k: v for k, v in saved.items() if k in defaults})
            except (OSError, json.JSONDecodeError) as e:
                print(ui.yellow(f"读取 {self.conf_path.name} 失败，用默认值：{e}"))
        return conf

    def save_conf(self, conf: dict) -> None:
        self.conf_path.write_text(
            json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")
        # 真实配置才镜像业务库；测试用临时 conf_path 时不碰 private-data。
        if self.conf_path.resolve() == CONF.resolve():
            try:
                from services import business_state
                business_state.record_condition(conf)
            except Exception as e:                # noqa: BLE001 - 文件已保存，库失败不拖住
                print(ui.yellow(
                    f"业务库条件镜像失败（filters.json 已保存）："
                    f"{type(e).__name__}: {e}"))

    def stamp_balance(self, conf: dict) -> None:
        """记下"这个现金是什么时候填的"。

        它**不参与**算现金（现金以你填的为准，只在下单时扣一次），
        只用来提示"自那以后又买了多少、回款多少"。
        """
        conf["balance_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    # —— 现金状态 ——

    def mark_cash_dirty(self, bought: int = 0) -> None:
        """确认过购买：记脏，并把本次份数累加（收尾摘要用）。"""
        self.cash_dirty = True
        self.buys += max(0, int(bought))

    def mark_cash_clean(self) -> None:
        """用户自己改过现金：退出时不再重复问。"""
        self.cash_dirty = False

    def finish(self, conf: dict) -> int:
        """退出前收尾：本次确认过购买，就问一次当前现金并写回。"""
        if not self.cash_dirty:
            return 0
        print()
        print(ui.bold(f"收尾：本次确认购买 {self.buys} 份，填一次当前现金"))
        try:
            bal = float(conf.get("balance") or 0)
        except (TypeError, ValueError):
            bal = 0.0
        try:
            raw = input(ui.bold(f"当前现金（回车=按程序估算 ¥{bal:.2f}）> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if raw:
            try:
                conf["balance"] = float(raw)
            except ValueError:
                print(ui.yellow("不是数字，保持程序估算值。"))
        self.stamp_balance(conf)
        self.save_conf(conf)
        self.cash_dirty = False
        print(ui.green(f"现金已写入 ¥{float(conf.get('balance') or 0):.2f}"))
        return 0


SESSION = Session()


# ——— 模块级门面：迁移期调用点仍写 `load_conf()` / `finish(conf)` ———

def load_conf(defaults: dict) -> dict:
    return SESSION.load_conf(defaults)


def save_conf(conf: dict) -> None:
    SESSION.save_conf(conf)


def stamp_balance(conf: dict) -> None:
    SESSION.stamp_balance(conf)


def mark_cash_clean() -> None:
    SESSION.mark_cash_clean()


def finish(conf: dict) -> int:
    return SESSION.finish(conf)
