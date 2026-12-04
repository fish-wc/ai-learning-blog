"""类型化 JSON 读取：缺失 / 损坏（含编码错误）/ 读取失败是三类不同问题。

阶段 1（normalize）与阶段 2（analyze）共用的唯一实现；任何模块不得再写
"裸 except 返回 None" 的文件读取。错误摘要限长且不含文件内容。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ERROR_DIGEST_MAX = 120


def bounded_digest(exc: Exception, max_len: int = ERROR_DIGEST_MAX) -> str:
    """安全、有限长度的错误摘要：异常类型 + 截断信息，不含文件内容。"""
    digest = f"{type(exc).__name__}: {exc}"
    return digest[:max_len]


def load_typed_json(path: str | Path, *, kind: str
                    ) -> tuple[Any, str | None, str | None]:
    """读取 JSON 文件并分类：(值, 质量标记|None, 错误摘要|None)。

    区分三类问题：文件缺失（missing_<kind>）、JSON 损坏或编码错误
    （invalid_<kind>_json）、其他读取失败（<kind>_read_error）。
    损坏的 JSON 绝不误报为缺失。
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, f"missing_{kind}", None
    except UnicodeDecodeError as e:
        return None, f"invalid_{kind}_json", bounded_digest(e)
    except OSError as e:
        return None, f"{kind}_read_error", bounded_digest(e)
    try:
        return json.loads(text), None, None
    except json.JSONDecodeError as e:
        return None, f"invalid_{kind}_json", bounded_digest(e)
