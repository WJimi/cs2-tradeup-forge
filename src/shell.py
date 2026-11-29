#!/usr/bin/env python3
"""入口垫片：保持老命令 `python src\\shell.py` 可用。

真正的实现在 `app/shell.py`。重构后 src/ 顶层只有 paths.py、ui.py 与本垫片。
"""
from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from app.shell import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
