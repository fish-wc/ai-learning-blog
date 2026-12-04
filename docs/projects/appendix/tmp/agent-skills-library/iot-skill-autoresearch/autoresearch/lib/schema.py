"""JSON Schema 校验（标准库实现的受控子集）。

技能约定只使用 Python 标准库（方案 v0.10 §13 运行依赖），因此这里实现
六份核心契约实际用到的关键字子集，而不是完整 JSON Schema：

    type / required / properties / additionalProperties(仅 false 强制)
    items / enum / const / pattern / minimum / maximum
    minLength / maxLength / minItems / format: date-time

不实现：$ref、anyOf/oneOf/allOf、dependencies、format 全家族等。
schema 作者不得使用子集之外的关键字——本模块遇到未知关键字会忽略，
因此 schemas/ 下的契约只允许使用上述子集（golden 测试负责守住）。

校验失败抛 SchemaError，由 CLI 统一映射为 exit 2（契约 / 数据失败）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

SUPPORTED_KEYWORDS = {
    "$schema", "$id", "$comment", "title", "description",
    "type", "required", "properties", "additionalProperties",
    "items", "enum", "const", "pattern",
    "minimum", "maximum", "minLength", "maxLength", "minItems",
    "format",
}


class SchemaError(Exception):
    """契约 / 数据失败（exit 2）。"""


def load_json(path: str | Path):
    p = Path(path)
    if not p.is_file():
        raise SchemaError(f"缺少文件: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SchemaError(f"JSON 解析失败: {p}: {e}") from e


def _type_ok(instance, expected: str) -> bool:
    if expected == "object":
        return isinstance(instance, dict)
    if expected == "array":
        return isinstance(instance, list)
    if expected == "string":
        return isinstance(instance, str)
    # 注意 Python bool 是 int 子类，integer/number 必须先排除 bool
    if expected == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if expected == "boolean":
        return isinstance(instance, bool)
    if expected == "null":
        return instance is None
    raise SchemaError(f"schema 使用了不支持的 type: {expected!r}")


def _check_datetime(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def validate(instance, schema: dict, path: str = "$") -> None:
    """按受控子集校验 instance；失败抛 SchemaError（带 JSON 路径）。"""
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: schema 本身必须是对象")

    if "const" in schema and instance != schema["const"]:
        raise SchemaError(f"{path}: 期望常量 {schema['const']!r}，实际 {instance!r}")

    if "enum" in schema and instance not in schema["enum"]:
        raise SchemaError(f"{path}: 取值 {instance!r} 不在枚举 {schema['enum']!r} 内")

    if "type" in schema:
        expected = schema["type"]
        types = expected if isinstance(expected, list) else [expected]
        if not any(_type_ok(instance, t) for t in types):
            raise SchemaError(f"{path}: 类型不符，期望 {expected!r}，实际 {type(instance).__name__}")

    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            raise SchemaError(f"{path}: 字符串不匹配 pattern {schema['pattern']!r}")
        if "minLength" in schema and len(instance) < schema["minLength"]:
            raise SchemaError(f"{path}: 字符串长度小于 minLength={schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            raise SchemaError(f"{path}: 字符串长度超过 maxLength={schema['maxLength']}")
        if schema.get("format") == "date-time" and not _check_datetime(instance):
            raise SchemaError(f"{path}: 不是合法 date-time: {instance!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            raise SchemaError(f"{path}: 数值小于 minimum={schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            raise SchemaError(f"{path}: 数值超过 maximum={schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            raise SchemaError(f"{path}: 数组长度小于 minItems={schema['minItems']}")
        if "items" in schema:
            for i, item in enumerate(instance):
                validate(item, schema["items"], f"{path}[{i}]")

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                raise SchemaError(f"{path}: 缺少必需字段 {key!r}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(instance) - set(properties))
            if extra:
                raise SchemaError(f"{path}: 存在未声明字段 {extra!r}")
        for key, subschema in properties.items():
            if key in instance:
                validate(instance[key], subschema, f"{path}.{key}")


def validate_file(path: str | Path, schema: dict) -> None:
    """读取并校验 JSON 文件；缺文件 / 解析失败 / 校验失败统一 SchemaError。"""
    validate(load_json(path), schema, path=str(path))


def check_schema_subset(schema: dict, path: str = "$") -> None:
    """防御 schema 作者越出受控子集（golden 测试调用）。"""
    unknown = sorted(set(schema) - SUPPORTED_KEYWORDS)
    if unknown:
        raise SchemaError(f"{path}: schema 使用了子集外关键字 {unknown!r}")
    for key, sub in schema.get("properties", {}).items():
        check_schema_subset(sub, f"{path}.properties.{key}")
    if "items" in schema:
        check_schema_subset(schema["items"], f"{path}.items")
