"""正式产物的原子写入与幂等恢复（方案 v0.10 §15 读写方矩阵的 resume / 覆盖规则）。

统一语义：
- 目标不存在 → 原子写入（临时文件 + os.replace），返回 "written"；
- 已存在且语义哈希一致 → 跳过，返回 "skipped_identical"
  （断点恢复不改写已完成产物）；
- 已存在但哈希不一致 → ArtifactConflictError（exit 2，禁止覆盖）。

语义哈希忽略易变时间戳字段（decided_at / created_at / updated_at 等）：
同一事实内容在不同时刻重建，必须判定为"同一产物"，否则断点恢复会
因时间戳抖动退化成哈希冲突。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .hashing import sha256_canonical_json
from .schema import load_json

VOLATILE_FIELDS = ("decided_at", "created_at", "updated_at", "captured_at")


class ArtifactConflictError(Exception):
    """产物已存在且内容不一致（exit 2）。"""


def semantic_hash(obj, volatile_fields=VOLATILE_FIELDS) -> str:
    """剥离易变字段后的规范化 JSON 哈希。"""
    stripped = {k: v for k, v in obj.items() if k not in volatile_fields}
    return sha256_canonical_json(stripped)


def write_json_atomic(path: str | Path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_artifact_idempotent(path: str | Path, obj,
                              volatile_fields=VOLATILE_FIELDS) -> str:
    """按 resume 规则写正式产物，返回 written / skipped_identical。"""
    p = Path(path)
    if p.exists():
        existing = load_json(p)
        if semantic_hash(existing, volatile_fields) == semantic_hash(obj, volatile_fields):
            return "skipped_identical"
        raise ArtifactConflictError(
            f"产物已存在且语义哈希不一致，禁止覆盖: {p}"
            f"（如需重做，请先人工归档旧产物）"
        )
    write_json_atomic(p, obj)
    return "written"


def write_text_idempotent(path: str | Path, content: str) -> str:
    """文本派生产物（JSONL / Markdown）的同规则写入：一致跳过、不一致拒绝。"""
    p = Path(path)
    if p.exists():
        existing = p.read_text(encoding="utf-8")
        if existing == content:
            return "skipped_identical"
        raise ArtifactConflictError(
            f"产物已存在且内容不一致，禁止覆盖: {p}（如需重做，请先人工归档旧产物）"
        )
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return "written"
