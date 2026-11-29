"""账本存储层：SQLite 是唯一持久化真相，Markdown 清单降级为视图。

重构方案阶段 3。为什么要动这一步 —— 一个真实例子：

用户手动从库存挑材料放进取汰换，两个方案的清单里有**同款皮肤、磨损只差 0.0003**
的货（实测：MAC-10（纪念品）| 赭色大马士革 在两个清单里各 8 件，磨损区间高度重叠），
结果有一件被放进了另一个方案。这件事在 Markdown 里**看不出来**，
而在库里只要一句 SQL 就能查出来：同一款皮肤、磨损相近的件，出现在几个方案里。

所以这一层不是"换个存储"，是为了让**账实一致性**可查询、可校验。
"""

from __future__ import annotations

from .db import Ledger, MaterialRef, open_ledger

__all__ = ["Ledger", "MaterialRef", "open_ledger"]
