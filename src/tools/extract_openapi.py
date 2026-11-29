#!/usr/bin/env python3
"""从本地保存的 BUFF 开发者接口文档页面里提取 OpenAPI spec。

那个页面是 Swagger UI，整份 spec 以内嵌 JS 对象的形式写在
`SwaggerUIBundle({ spec: {...}, ...})` 里。这里用括号配对把它抠出来，
不依赖任何第三方库。

用法：
    python3 extract_openapi.py ~/Downloads/开发者API-接口文档.htm -o buff_openapi.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def extract_spec(html: str) -> dict:
    marker = "spec: {"
    i = html.find(marker)
    if i < 0:
        raise ValueError("没找到 `spec: {`，页面结构可能变了")

    start = html.index("{", i + len(marker) - 1)
    depth = 0
    in_string = False
    escaped = False

    for k in range(start, len(html)):
        ch = html[k]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[start : k + 1])

    raise ValueError("括号没有配对，spec 被截断了")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("html", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=None)
    args = ap.parse_args()

    spec = extract_spec(args.html.read_text(encoding="utf-8"))

    out = args.out or args.html.with_suffix(".openapi.json")
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"title: {spec['info']['title']} v{spec['info']['version']}")
    print(f"server: {spec.get('servers')}")
    print(f"paths: {len(spec['paths'])}  ->  {out}")
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method in ("get", "post", "put", "delete"):
                print(f"  {method.upper():6} {path:58} {op.get('summary', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
