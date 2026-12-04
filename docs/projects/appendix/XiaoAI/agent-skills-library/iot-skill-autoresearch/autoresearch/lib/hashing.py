"""哈希工具：统一 `sha256:<hex>` 引用形式。

- 文件 / 字节哈希用于快照、回执绑定和幂等比对；
- 规范化 JSON 哈希（键排序、紧凑分隔符）用于正式产物的内容指纹，
  同一语义内容必须得到同一哈希，否则断点恢复的"已存在且一致则跳过"
  判定会失去依据。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

PREFIX = "sha256:"
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def sha256_bytes(data: bytes) -> str:
    return PREFIX + hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return PREFIX + h.hexdigest()


def canonical_json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_canonical_json(obj) -> str:
    return sha256_bytes(canonical_json_bytes(obj))


def is_sha256_ref(value) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.match(value))


def directory_hash(root: str | Path, ignore=None) -> str:
    """目录内容哈希：排序后的 相对路径:sha256 映射的规范化哈希。

    作为幂等键与漂移检测：同一目录重算结果相同；任何文件增删改都会改变哈希。
    ignore: 可选谓词，对相对 POSIX 路径返回 True 表示排除（如 lint 的
    运行时临时文件规则）；规则必须稳定，否则哈希不稳定。
    """
    root = Path(root)
    files = sorted(p for p in root.rglob("*") if p.is_file())
    mapping = {}
    for p in files:
        rel = p.relative_to(root).as_posix()
        if ignore is not None and ignore(rel):
            continue
        mapping[rel] = sha256_file(p)
    return sha256_canonical_json(mapping)
