"""简易 JSONC 解析：// 行注释、/* 块注释 */、尾随逗号。"""

from __future__ import annotations

import json
import re
from typing import Any


# 去除 JSONC 注释与尾随逗号
def strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escape = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    # 尾随逗号：,\s*} 或 ,\s*]
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    return cleaned


# 解析 JSONC 文本
def loads_jsonc(text: str) -> Any:
    return json.loads(strip_jsonc(text))
