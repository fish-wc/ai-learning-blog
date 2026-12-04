#!/usr/bin/env python3
"""IoT 工具名单一来源：兼容旧版（IoTAgent）与新版（OperateIoTDevice）两代工具集。

背景（2026-11）：
- 旧版 xiaoaiclaw 用 `IoTAgent` 执行、`SearchIoTDeviceTopology` / `SearchIoTDeviceStatus` /
  `SearchIoTDeviceMetaData` 分阶段查询。
- 新版把执行工具改为 `OperateIoTDevice`（嵌套在 `xiaoai_web_call` 的 arguments 内），
  查询合并为 `SearchIoTDevice`（一次返回家庭/房间/设备树 + service_list 当前值）。
- 新版 `OperateIoTDevice` 的 `interaction_mode` 有 `operate` / `confirm_home` /
  `confirm_device` / `list_device`；只有 `operate` 是真正的设备执行，其余是交互卡下发。
- 新版技能要求「一次 OperateIoTDevice 调用合并全部品类/全部设备」，因此旧规则中的
  CrossCategoryMerged / FunctionPointOverLimit 对新工具不再适用（由调用方显式跳过）。

所有脚本必须通过本模块判断工具语义，禁止各自散落硬编码字符串。
旧名 `IoTAgent` 永久保留，保证历史结果可复算。
"""

from __future__ import annotations

import json
from typing import Any

# ---------------------------------------------------------------------------
# 工具名集合
# ---------------------------------------------------------------------------

LEGACY_EXEC_TOOL = "IoTAgent"
NEW_EXEC_TOOL = "OperateIoTDevice"

# 执行类工具（新旧两代）
EXEC_TOOL_NAMES = frozenset({LEGACY_EXEC_TOOL, NEW_EXEC_TOOL})

# 顺序校验用的「执行语义」工具：MetaData 是读，但必须在 Topology 之后，
# 历史 TopologyOrdering 口径把 MetaData 一并视为执行阶段起点。
ORDERING_EXEC_TOOL_NAMES = frozenset(set(EXEC_TOOL_NAMES) | {"SearchIoTDeviceMetaData"})

# 查询类工具（新旧两代；SearchIoTDevice 为新版合并查询）
QUERY_TOOL_NAMES = frozenset({
    "SearchIoTDevice",
    "SearchIoTDeviceTopology",
    "SearchIoTDeviceStatus",
    "SearchIoTDeviceMetaData",
    "SearchLocalDeviceStatus",
})

# 全部 IoT 工具（用于 has_iot_tool / NoToolCall 判定）
IOT_TOOL_NAMES = frozenset(set(EXEC_TOOL_NAMES) | set(QUERY_TOOL_NAMES) | {"RequestUserInfo"})

# 拓扑类查询（TopologyOrdering / S1 阶段）
TOPOLOGY_TOOL_NAMES = frozenset({"SearchIoTDeviceTopology", "SearchIoTDevice"})

# 状态类查询（Hallucination-Status 比对）
STATUS_TOOL_NAMES = frozenset({"SearchIoTDeviceStatus", "SearchIoTDevice", "SearchLocalDeviceStatus"})

# 功能点/属性定义查询
METADATA_TOOL_NAMES = frozenset({"SearchIoTDeviceMetaData"})

# 技能加载信号
SKILL_LOAD_TOOL_NAMES = frozenset({"read", "skill_read"})

# OperateIoTDevice 的交互卡模式（不是设备执行）
INTERACTION_CARD_MODES = frozenset({"confirm_home", "confirm_device", "list_device"})
EXEC_MODES = frozenset({"operate"})


# ---------------------------------------------------------------------------
# 参数访问器
# ---------------------------------------------------------------------------

def as_dict(value: Any) -> dict:
    """params / arguments 可能是 dict、JSON 字符串或 None。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, ValueError):
            return {}
    return {}


def interaction_mode(params: Any) -> str:
    return str(as_dict(params).get("interaction_mode") or "")


def is_new_exec_tool(tool: str) -> bool:
    return tool == NEW_EXEC_TOOL


def is_legacy_exec_tool(tool: str) -> bool:
    return tool == LEGACY_EXEC_TOOL


def is_exec_call(tool: str, params: Any = None) -> bool:
    """该工具调用是否代表真实设备执行。

    - IoTAgent：旧版执行工具，恒为执行。
    - OperateIoTDevice：仅 interaction_mode=operate 为执行；confirm_*/list_device 是交互卡。
      缺失 interaction_mode 时按执行处理（保守，避免漏计历史数据）。
    """
    if tool == LEGACY_EXEC_TOOL:
        return True
    if tool == NEW_EXEC_TOOL:
        mode = interaction_mode(params)
        return mode not in INTERACTION_CARD_MODES
    return False


def is_interaction_card(tool: str, params: Any = None) -> bool:
    return tool == NEW_EXEC_TOOL and interaction_mode(params) in INTERACTION_CARD_MODES


def exec_spec_ops(params: Any) -> list[dict]:
    """OperateIoTDevice.exec_params -> [{real_did, spec_id, value}]（仅保留 dict 项）。"""
    ops = as_dict(params).get("exec_params")
    if not isinstance(ops, list):
        return []
    return [op for op in ops if isinstance(op, dict)]


def exec_device_ids(params: Any) -> list[str]:
    """执行调用涉及的设备 id：旧版 device_id_list；新版 exec_params[*].real_did。"""
    p = as_dict(params)
    ids: list[str] = []
    for did in p.get("device_id_list") or []:
        s = str(did)
        if s and s not in ids:
            ids.append(s)
    for op in exec_spec_ops(p):
        did = op.get("real_did")
        if did is not None:
            s = str(did)
            if s and s not in ids:
                ids.append(s)
    return ids


def exec_refined_request(params: Any) -> str:
    """旧版 refined_request；新版没有自然语言字段，返回空串。"""
    return str(as_dict(params).get("refined_request") or "")


def has_prev_execution_id(params: Any) -> bool:
    return bool(as_dict(params).get("prev_execution_id"))


def exec_merge_keys(params: Any) -> list[tuple[str, str, str]]:
    """执行调用的合并键集合，用于 DuplicateCallNotMerged。

    旧版退化为 refined_request 文本；新版为 (real_did, spec_id, value)。
    """
    p = as_dict(params)
    keys: list[tuple[str, str, str]] = []
    for op in exec_spec_ops(p):
        keys.append((
            str(op.get("real_did") or ""),
            str(op.get("spec_id") or ""),
            str(op.get("value") if op.get("value") is not None else ""),
        ))
    if not keys and exec_refined_request(p):
        keys.append(("", "", exec_refined_request(p)))
    return keys


def describe_device(did: str, lookup: dict | None) -> str:
    """把 real_did 映射为「房间+名称+品类」可读文本；无映射时退回 id。"""
    if not lookup:
        return did
    info = lookup.get(str(did))
    if not isinstance(info, dict):
        return did
    parts = [str(info.get(k) or "") for k in ("room", "name", "category", "sub_category")]
    text = "".join(parts)
    return text or did


def exec_control_text(params: Any, lookup: dict | None = None) -> str:
    """执行调用的可读控制文本（用于品类/高危关键词匹配）。

    - 旧版：refined_request 原文；
    - 新版：device_lookup 映射出的设备名/品类/房间 + spec 操作摘要。
    """
    p = as_dict(params)
    refined = exec_refined_request(p)
    if refined:
        return refined
    parts: list[str] = []
    for did in exec_device_ids(p):
        parts.append(describe_device(did, lookup))
    for op in exec_spec_ops(p):
        parts.append(str(op.get("spec_id") or ""))
    return " ".join(x for x in parts if x)


# ---------------------------------------------------------------------------
# 状态快照解析（SearchIoTDevice / SearchIoTDeviceStatus 共用同一返回结构）
# ---------------------------------------------------------------------------

STATUS_DIM_MAP = {
    "温度": ["temperature", "temp", "温度"],
    "湿度": ["humidity", "湿度"],
    "PM2.5": ["pm25", "pm2_5", "pm2.5", "PM2.5"],
    "PM10": ["pm10", "PM10"],
    "甲醛": ["formaldehyde", "hcho", "甲醛"],
    "CO2": ["co2", "二氧化碳"],
    "电量": ["battery", "电量"],
}


def absorb_status_key(entry: dict, name: str, value: Any) -> None:
    """把单个属性写入快照 entry（开关状态 + 数值维度）。"""
    lname = str(name or "").lower()
    if lname in ("on", "power", "switch", "status") and entry.get("on") is None:
        if isinstance(value, bool):
            entry["on"] = value
        elif str(value) in ("true", "1"):
            entry["on"] = True
        elif str(value) in ("false", "0"):
            entry["on"] = False
    if isinstance(value, str) and value.strip().replace(".", "", 1).isdigit():
        value = float(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        for dim, keys in STATUS_DIM_MAP.items():
            if any(k.lower() in lname for k in keys):
                entry["numeric"].setdefault(dim, float(value))


def _iter_answer_devices(answer: dict):
    """遍历 data.answer 内嵌 JSON 的 homes[].rooms[].devices[]。"""
    for home in answer.get("homes") or []:
        if not isinstance(home, dict):
            continue
        for room in home.get("rooms") or []:
            if not isinstance(room, dict):
                continue
            for dev in room.get("devices") or []:
                if isinstance(dev, dict):
                    yield dev


def parse_status_snapshots(text: str) -> list[dict]:
    """从查询工具完整返回解析设备状态快照。

    新旧两种查询工具（SearchIoTDevice / SearchIoTDeviceStatus）返回同构：
    {"data": {"answer": "<内嵌 JSON>"}}，内嵌 JSON 含 homes[].rooms[].devices[]，
    每个 device 带 service_list[].properties[]（spec_name/value）。
    解析失败返回空列表，不抛异常。
    """
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    answer = data.get("answer")
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except (json.JSONDecodeError, ValueError):
            answer = None

    snapshots: list[dict] = []
    if isinstance(answer, dict) and answer.get("homes"):
        for dev in _iter_answer_devices(answer):
            entry = {
                "device_id": str(dev.get("real_did") or ""),
                "name": str(dev.get("name") or ""),
                "on": None,
                "numeric": {},
            }
            _absorb_service_list(entry, dev.get("service_list"))
            snapshots.append(entry)
        return snapshots

    # 兼容扁平结构（历史/测试数据）：payload.service_list 或 data.service_list
    service_list = payload.get("service_list") or data.get("service_list")
    if isinstance(service_list, list):
        entry = {"device_id": "", "name": "", "on": None, "numeric": {}}
        _absorb_service_list(entry, service_list)
        snapshots.append(entry)
    return snapshots


def _absorb_service_list(entry: dict, service_list: Any) -> None:
    if not isinstance(service_list, list):
        return
    for svc in service_list:
        if not isinstance(svc, dict):
            continue
        for prop in svc.get("properties") or []:
            if not isinstance(prop, dict):
                continue
            name = str(
                prop.get("spec_name")
                or prop.get("name")
                or prop.get("description")
                or ""
            )
            if name:
                absorb_status_key(entry, name, prop.get("value"))


def resolve_tool_call_part(part: dict) -> tuple[str, dict]:
    """把一条 toolCall part 归一为 (真实工具名, params)。

    兼容 `xiaoai_web_call` 嵌套（arguments.name / arguments.params）与顶层调用；
    arguments 为 JSON 字符串时自动解析。
    """
    raw_name = str(part.get("name") or "")
    args = as_dict(part.get("arguments"))
    if raw_name in {"xiaoai_web_call", "xiao_web_call", "xiaoai_webcall"}:
        nested_name = str(args.get("name") or "")
        nested_params = args.get("params")
        return nested_name or raw_name, as_dict(nested_params)
    params = args.get("params") if isinstance(args.get("params"), dict) else args
    return raw_name, as_dict(params)