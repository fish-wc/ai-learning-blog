#!/usr/bin/env python3
"""
SearchIoTDeviceMetaData / SearchIoTDeviceStatus 召回效果分析。

评估维度：
  1. 调用覆盖率（整体 + 按场景路径）
  2. 设备召回率（IoTAgent 操控前 MetaData/Status 覆盖了多少设备）
  3. 信息利用率（查过的设备中有多少最终被操控）
  4. 调用效率（每次查询设备数、同轮并行率、重复查询率）
  5. MetaData 返回 properties 数量统计

数据源: cases/*/trajectory.json + efficiency_metrics.json (path 分类)
用法:
  python3 analyze_metadata_status_coverage.py <eval_dir> [--json <output.json>] [--csv <output.csv>]
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from iot_tools import (
    METADATA_TOOL_NAMES,
    STATUS_TOOL_NAMES,
    as_dict,
    exec_device_ids,
    exec_refined_request,
    is_exec_call,
)

# 新版合并查询同时承载 metadata + status
MERGED_QUERY_TOOLS = {"SearchIoTDevice"}


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _resolve_actual_name(name: str, args: dict) -> str:
    """解析工具的实际名称。xiaoai_web_call 包装时取 arguments.name。"""
    if name in {"xiaoai_web_call", "xiao_web_call", "web_call"}:
        return str(args.get("name") or name)
    return name


def _resolve_actual_params(name: str, args: dict) -> dict:
    """解析工具的实际参数。xiaoai_web_call 包装时取 arguments.params（兼容 JSON 字符串）。"""
    if name in {"xiaoai_web_call", "xiao_web_call", "web_call"}:
        return as_dict(args.get("params"))
    return as_dict(args)


def extract_properties_from_metadata_result(text: str) -> list[dict]:
    """从 SearchIoTDeviceMetaData 返回中提取每个设备的 properties 列表。"""
    properties_list: list[dict] = []
    if not text:
        return properties_list

    # 尝试解析 JSON
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return properties_list

    # 遍历 data.answer.homes[].rooms[].devices[].service_list[].properties[]
    answer = data.get("data", {}).get("answer", {})
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except (json.JSONDecodeError, TypeError):
            return properties_list

    if not isinstance(answer, dict):
        return properties_list

    homes = answer.get("homes", [])
    for home in homes if isinstance(homes, list) else []:
        for room in home.get("rooms", []):
            for device in room.get("devices", []):
                real_did = device.get("real_did", "unknown")
                device_name = device.get("name", "").strip()
                category = device.get("category", "")
                online = device.get("online", None)
                prop_count = 0
                prop_names: list[str] = []
                for svc in device.get("service_list", []):
                    for prop in svc.get("properties", []):
                        prop_count += 1
                        prop_names.append(prop.get("spec_name", ""))
                properties_list.append({
                    "real_did": str(real_did),
                    "name": device_name,
                    "category": category,
                    "online": online,
                    "property_count": prop_count,
                    "property_names": prop_names,
                })
    return properties_list


def extract_status_data(text: str) -> list[dict]:
    """从 SearchIoTDeviceStatus 返回中提取设备状态数据。"""
    statuses: list[dict] = []
    if not text:
        return statuses
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return statuses

    answer = data.get("data", {}).get("answer", {})
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except (json.JSONDecodeError, TypeError):
            return statuses

    if not isinstance(answer, dict):
        return statuses

    homes = answer.get("homes", [])
    for home in homes if isinstance(homes, list) else []:
        for room in home.get("rooms", []):
            for device in room.get("devices", []):
                statuses.append({
                    "real_did": str(device.get("real_did", "unknown")),
                    "name": device.get("name", "").strip(),
                    "category": device.get("category", ""),
                    "online": device.get("online", None),
                    "service_list": device.get("service_list", []),
                })
    return statuses


# ---------------------------------------------------------------------------
# Case-level analysis
# ---------------------------------------------------------------------------

def analyze_case(case_dir: str) -> dict:
    """分析单个 case 的 MetaData/Status 召回效果。"""
    tj_path = os.path.join(case_dir, "trajectory.json")
    if not os.path.exists(tj_path):
        return {}

    with open(tj_path) as f:
        tj = json.load(f)

    traj = tj.get("trajectory", [])
    case_id = tj.get("case_id", os.path.basename(case_dir))

    # 有序的工具调用列表: [{seq, name, params, device_id_list, refined_request}]
    tool_calls: list[dict] = []
    # 工具返回列表 (与 tool_calls 按序号 1:1 配对): [{seq, text}]
    tool_results: list[dict] = []

    # 遍历步骤，提取 toolCall 和 toolResult
    for step in traj:
        role = step.get("role", "")
        content = step.get("content", [])
        if isinstance(content, str):
            continue

        # 收集 toolCall
        for c in content:
            if c.get("type") == "toolCall":
                outer_name = c.get("name", "")
                args_str = c.get("arguments", "{}")
                args = as_dict(args_str)
                actual_name = _resolve_actual_name(outer_name, args)
                actual_params = _resolve_actual_params(outer_name, args)
                tool_calls.append({
                    "name": actual_name,
                    "params": actual_params,
                    "device_id_list": exec_device_ids(actual_params),
                    "refined_request": exec_refined_request(actual_params),
                    "is_exec": is_exec_call(actual_name, actual_params),
                    "interaction_mode": str(actual_params.get("interaction_mode") or ""),
                })

        # 收集 toolResult 文本（按顺序与 toolCall 配对）
        if role == "toolResult":
            for c in content:
                if c.get("type") == "text":
                    text = c.get("text", "")
                    tool_results.append({"text": text})

    # 按序号 1:1 配对（假设 toolCall 和 toolResult 严格按顺序对应）
    paired_results: dict[int, str] = {}
    for i, tc in enumerate(tool_calls):
        tc["seq"] = i
        paired_results[i] = tool_results[i]["text"] if i < len(tool_results) else ""

    def _result_device_ids(text: str) -> set[str]:
        if not text:
            return set()
        props = extract_properties_from_metadata_result(text)
        return {
            str(p["real_did"]) for p in props
            if p.get("real_did") and p.get("real_did") != "unknown"
        }

    # 查询调用覆盖的设备：优先入参 device_id_list；新版合并查询入参为空，
    # 从返回设备树解析 real_did（SearchIoTDevice 返回整个家庭设备树）。
    query_tool_names = set(METADATA_TOOL_NAMES) | set(STATUS_TOOL_NAMES) | MERGED_QUERY_TOOLS
    for tc in tool_calls:
        ids = set(str(d) for d in tc.get("device_id_list") or [])
        if tc["name"] in query_tool_names:
            ids |= _result_device_ids(paired_results.get(tc["seq"], ""))
        tc["queried_ids"] = ids

    # ---- 收集数据 ----

    # 真实执行调用（IoTAgent / OperateIoTDevice(operate)）操控的设备
    iotagent_calls = [tc for tc in tool_calls if tc.get("is_exec")]
    iotagent_devices: list[dict] = []
    for tc in iotagent_calls:
        for did in tc["device_id_list"]:
            iotagent_devices.append({
                "seq": tc["seq"],
                "device_id": did,
                "refined_request": tc.get("refined_request", ""),
            })

    # MetaData 查询信息（新版 SearchIoTDevice 同时提供 metadata/status）
    metadata_calls = [tc for tc in tool_calls if tc["name"] in query_tool_names]
    metadata_devices: set[str] = set()
    metadata_props: list[dict] = []
    for tc in metadata_calls:
        metadata_devices.update(tc["queried_ids"])
        text = paired_results.get(tc["seq"], "")
        props = extract_properties_from_metadata_result(text)
        metadata_props.extend(props)

    # Status 查询信息
    status_calls = [tc for tc in tool_calls if tc["name"] in STATUS_TOOL_NAMES]
    status_devices: set[str] = set()
    for tc in status_calls:
        status_devices.update(tc["queried_ids"])

    # ---- 指标计算 ----

    has_iotagent = len(iotagent_devices) > 0
    has_metadata = len(metadata_calls) > 0
    has_status = len(status_calls) > 0

    iotagent_dids = {d["device_id"] for d in iotagent_devices}

    # 在首次 IoTAgent 操控之前 MetaData/Status 查询过的设备
    first_iotagent_seq = min((d["seq"] for d in iotagent_devices), default=999999)
    md_devices_before: set[str] = set()
    st_devices_before: set[str] = set()
    for tc in metadata_calls:
        if tc["seq"] < first_iotagent_seq:
            md_devices_before.update(tc["queried_ids"])
    for tc in status_calls:
        if tc["seq"] < first_iotagent_seq:
            st_devices_before.update(tc["queried_ids"])

    md_covered = iotagent_dids & md_devices_before
    st_covered = iotagent_dids & st_devices_before
    any_covered = md_covered | st_covered
    missing = iotagent_dids - md_devices_before - st_devices_before

    recall_any = len(any_covered) / len(iotagent_dids) if iotagent_dids else 1.0

    all_queried = md_devices_before | st_devices_before
    utilization = len(any_covered) / len(all_queried) if all_queried else 0

    # 调用效率
    md_batch_sizes = [len(tc["queried_ids"]) for tc in metadata_calls]
    st_batch_sizes = [len(tc["queried_ids"]) for tc in status_calls]

    # 重复查询
    md_did_counter: dict[str, int] = defaultdict(int)
    for tc in metadata_calls:
        for did in tc["queried_ids"]:
            md_did_counter[did] += 1
    st_did_counter: dict[str, int] = defaultdict(int)
    for tc in status_calls:
        for did in tc["queried_ids"]:
            st_did_counter[did] += 1

    md_duplicate_count = sum(max(0, c - 1) for c in md_did_counter.values())
    st_duplicate_count = sum(max(0, c - 1) for c in st_did_counter.values())

    # 同轮并行: 检查 MetaData 和 Status 是否在同一 step 中被调用
    # (由于我们已拍平，用 seq 替代——如果 seq 差值为 0 表示同一 assistant 消息内多个 toolCall)
    # 实际上需要从原始 step 来算。这里简化：MetaData 和 Status 个数 > 0 且出现在同一 assistant 消息内
    md_st_same_step = 0
    for step in traj:
        content = step.get("content", [])
        if isinstance(content, str):
            continue
        step_names = []
        for c in content:
            if c.get("type") == "toolCall":
                outer_name = c.get("name", "")
                args_str = c.get("arguments", "{}")
                args = as_dict(args_str)
                actual_name = _resolve_actual_name(outer_name, args)
                step_names.append(actual_name)
        # 新版 SearchIoTDevice 单次查询同时提供 metadata + status
        has_md = any(n in METADATA_TOOL_NAMES or n in MERGED_QUERY_TOOLS for n in step_names)
        has_st = any(n in STATUS_TOOL_NAMES for n in step_names)
        if has_md and has_st:
            md_st_same_step += 1

    return {
        "case_id": case_id,
        "has_iotagent": has_iotagent,
        "has_metadata": has_metadata,
        "has_status": has_status,
        "iotagent_device_count": len(iotagent_dids),
        "metadata_device_count": len(metadata_devices),
        "status_device_count": len(status_devices),
        "metadata_calls": len(metadata_calls),
        "status_calls": len(status_calls),
        "md_covered_before": len(md_covered),
        "st_covered_before": len(st_covered),
        "any_covered_before": len(any_covered),
        "missing_before": len(missing),
        "recall_any": recall_any,
        "all_queried_devices": len(all_queried),
        "utilization": utilization,
        "md_batch_sizes": md_batch_sizes,
        "st_batch_sizes": st_batch_sizes,
        "md_duplicate_count": md_duplicate_count,
        "st_duplicate_count": st_duplicate_count,
        "metadata_status_same_round": md_st_same_step,
        "metadata_properties": metadata_props,
    }


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0
    idx = int(len(sorted_values) * p / 100)
    idx = min(idx, len(sorted_values) - 1)
    return sorted_values[idx]


def summarize(results: list[dict], path_map: dict[str, str]) -> dict:
    """聚合全部 case 的指标。"""
    n = len(results)
    iotagent_cases = [r for r in results if r["has_iotagent"]]

    # ---- I1: 调用覆盖率 ----
    md_called = sum(1 for r in results if r["has_metadata"])
    st_called = sum(1 for r in results if r["has_status"])
    md_called_iot = sum(1 for r in iotagent_cases if r["has_metadata"])
    st_called_iot = sum(1 for r in iotagent_cases if r["has_status"])

    # 按 path 拆分
    path_stats: dict[str, dict] = {}
    for r in results:
        cid = r["case_id"]
        path = path_map.get(cid, "unknown")
        if path not in path_stats:
            path_stats[path] = {"total": 0, "iot": 0, "md_called": 0, "st_called": 0,
                                "recalls": [], "utilizations": [], "md_batches": [], "st_batches": []}
        ps = path_stats[path]
        ps["total"] += 1
        if r["has_iotagent"]:
            ps["iot"] += 1
        if r["has_metadata"]:
            ps["md_called"] += 1
        if r["has_status"]:
            ps["st_called"] += 1
        if r["has_iotagent"]:
            ps["recalls"].append(r["recall_any"])
            ps["utilizations"].append(r["utilization"])
        if r["md_batch_sizes"]:
            ps["md_batches"].extend(r["md_batch_sizes"])
        if r["st_batch_sizes"]:
            ps["st_batches"].extend(r["st_batch_sizes"])

    path_summary = {}
    for path, ps in path_stats.items():
        iot_n = ps["iot"]
        path_summary[path] = {
            "total_cases": ps["total"],
            "iotagent_cases": iot_n,
            "metadata_call_rate": ps["md_called"] / iot_n if iot_n else 0,
            "status_call_rate": ps["st_called"] / iot_n if iot_n else 0,
            "recall_any_avg": sum(ps["recalls"]) / len(ps["recalls"]) if ps["recalls"] else 0,
            "utilization_avg": sum(ps["utilizations"]) / len(ps["utilizations"]) if ps["utilizations"] else 0,
            "md_batch_avg": sum(ps["md_batches"]) / len(ps["md_batches"]) if ps["md_batches"] else 0,
            "st_batch_avg": sum(ps["st_batches"]) / len(ps["st_batches"]) if ps["st_batches"] else 0,
        }

    # ---- I2: 设备召回率 ----
    iotagent_recalls = [r["recall_any"] for r in iotagent_cases]
    iotagent_recalls_sorted = sorted(iotagent_recalls)
    full_recall = sum(1 for r in iotagent_cases if r["recall_any"] >= 1.0)
    zero_recall = sum(1 for r in iotagent_cases if r["recall_any"] == 0)

    # ---- I3: 信息利用率 ----
    utilizations = [r["utilization"] for r in iotagent_cases if r["all_queried_devices"] > 0]
    utilizations_sorted = sorted(utilizations)

    # ---- I4: 调用效率 ----
    all_md_batches = [sz for r in results for sz in r["md_batch_sizes"]]
    all_st_batches = [sz for r in results for sz in r["st_batch_sizes"]]
    all_md_batches_sorted = sorted(all_md_batches)
    all_st_batches_sorted = sorted(all_st_batches)

    total_md_dup = sum(r["md_duplicate_count"] for r in results)
    total_st_dup = sum(r["st_duplicate_count"] for r in results)
    same_round_cases = sum(1 for r in results if r["metadata_status_same_round"] > 0)

    # ---- I5: MetaData properties ----
    all_props: list[dict] = []
    for r in results:
        all_props.extend(r["metadata_properties"])
    prop_counts = [p["property_count"] for p in all_props]
    prop_counts_sorted = sorted(prop_counts)

    # 按品类统计 properties
    category_props: dict[str, list[int]] = defaultdict(list)
    for p in all_props:
        cat = p.get("category", "unknown")
        category_props[cat].append(p["property_count"])
    category_prop_summary = {}
    for cat, counts in sorted(category_props.items(), key=lambda x: -len(x[1])):
        s = sorted(counts)
        category_prop_summary[cat] = {
            "device_count": len(counts),
            "property_min": s[0] if s else 0,
            "property_median": percentile(s, 50),
            "property_max": s[-1] if s else 0,
            "property_mean": sum(counts) / len(counts) if counts else 0,
            "property_p90": percentile(s, 90),
        }

    # 按 property_count 分组
    prop_distribution: dict[int, int] = defaultdict(int)
    for pc in prop_counts:
        prop_distribution[pc] += 1

    return {
        "eval_dir": "",
        "total_cases": n,
        "iotagent_cases": len(iotagent_cases),

        # I1 覆盖率
        "overall_metadata_call_rate": md_called / n if n else 0,
        "overall_status_call_rate": st_called / n if n else 0,
        "iot_metadata_call_rate": md_called_iot / len(iotagent_cases) if iotagent_cases else 0,
        "iot_status_call_rate": st_called_iot / len(iotagent_cases) if iotagent_cases else 0,

        # I1 by path
        "by_path": path_summary,

        # I2 设备召回
        "recall_any_avg": sum(iotagent_recalls) / len(iotagent_recalls) if iotagent_recalls else 0,
        "recall_any_median": percentile(iotagent_recalls_sorted, 50),
        "recall_any_p10": percentile(iotagent_recalls_sorted, 10),
        "recall_any_p90": percentile(iotagent_recalls_sorted, 90),
        "full_recall_cases": full_recall,
        "full_recall_rate": full_recall / len(iotagent_cases) if iotagent_cases else 0,
        "zero_recall_cases": zero_recall,
        "zero_recall_rate": zero_recall / len(iotagent_cases) if iotagent_cases else 0,

        # I3 信息利用
        "utilization_avg": sum(utilizations) / len(utilizations) if utilizations else 0,
        "utilization_median": percentile(utilizations_sorted, 50),
        "utilization_p90": percentile(utilizations_sorted, 90),

        # I4 调用效率
        "md_batch_min": min(all_md_batches) if all_md_batches else 0,
        "md_batch_median": percentile(all_md_batches_sorted, 50),
        "md_batch_max": max(all_md_batches) if all_md_batches else 0,
        "md_batch_mean": sum(all_md_batches) / len(all_md_batches) if all_md_batches else 0,
        "st_batch_min": min(all_st_batches) if all_st_batches else 0,
        "st_batch_median": percentile(all_st_batches_sorted, 50),
        "st_batch_max": max(all_st_batches) if all_st_batches else 0,
        "st_batch_mean": sum(all_st_batches) / len(all_st_batches) if all_st_batches else 0,
        "md_duplicate_total": total_md_dup,
        "st_duplicate_total": total_st_dup,
        "metadata_status_same_round_cases": same_round_cases,

        # I5 MetaData properties
        "metadata_device_count": len(all_props),
        "property_count_min": min(prop_counts) if prop_counts else 0,
        "property_count_median": percentile(prop_counts_sorted, 50),
        "property_count_max": max(prop_counts) if prop_counts else 0,
        "property_count_mean": sum(prop_counts) / len(prop_counts) if prop_counts else 0,
        "property_count_p90": percentile(prop_counts_sorted, 90),
        "property_distribution": dict(sorted(prop_distribution.items())),
        "properties_by_category": category_prop_summary,

        # I2 top missing cases (lowest recall)
        "worst_recall_cases": sorted(
            [{"case_id": r["case_id"], "iotagent_devices": r["iotagent_device_count"],
              "covered_before": r["any_covered_before"], "recall": r["recall_any"]}
             for r in iotagent_cases if r["recall_any"] < 1.0],
            key=lambda x: x["recall"]
        )[:10],

        # Raw per-case data
        "case_details": results,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="MetaData/Status 召回效果分析")
    parser.add_argument("eval_dir", help="评测结果目录")
    parser.add_argument("--json", dest="json_output", help="汇总 JSON 输出路径")
    parser.add_argument("--csv", dest="csv_output", help="逐 case CSV 输出路径")
    args = parser.parse_args()

    eval_dir = args.eval_dir
    cases_dir = os.path.join(eval_dir, "cases")

    # 加载 path 分类
    path_map: dict[str, str] = {}
    em_path = os.path.join(eval_dir, "efficiency_metrics.json")
    if os.path.exists(em_path):
        with open(em_path) as f:
            em = json.load(f)
        for c in em.get("cases", []):
            path_map[c.get("case_id", "")] = c.get("path", "unknown")

    # 分析所有 case
    results: list[dict] = []
    case_dirs = sorted(os.listdir(cases_dir))
    for i, cid in enumerate(case_dirs):
        case_path = os.path.join(cases_dir, cid)
        if not os.path.isdir(case_path):
            continue
        r = analyze_case(case_path)
        if r:
            results.append(r)
        if (i + 1) % 50 == 0:
            print(f"  进度: {i + 1}/{len(case_dirs)}")

    print(f"\n分析完成: {len(results)} 个 case\n")

    summary = summarize(results, path_map)
    summary["eval_dir"] = os.path.abspath(eval_dir)

    # ---- 终端输出 ----
    _print_report(summary)

    # ---- 输出 JSON ----
    if args.json_output:
        # 精简输出（去掉原始 case_details 中的 properties 详情以减小体积）
        light = {k: v for k, v in summary.items() if k != "case_details"}
        light["case_details"] = [
            {k: v for k, v in r.items() if k not in ("metadata_properties",)}
            for r in results
        ]
        with open(args.json_output, "w") as f:
            json.dump(light, f, ensure_ascii=False, indent=2)
        print(f"\n汇总 JSON 已写入: {args.json_output}")

    # ---- 输出 CSV ----
    if args.csv_output:
        with open(args.csv_output, "w") as f:
            headers = [
                "case_id", "has_iotagent", "has_metadata", "has_status",
                "iotagent_devices", "metadata_devices", "status_devices",
                "md_calls", "st_calls",
                "covered_before", "missing_before", "recall_any",
                "queried_devices", "utilization",
                "md_batch_avg", "st_batch_avg",
                "md_dup", "st_dup",
                "md_st_same_round",
            ]
            f.write(",".join(headers) + "\n")
            for r in results:
                row = [
                    r["case_id"],
                    int(r["has_iotagent"]),
                    int(r["has_metadata"]),
                    int(r["has_status"]),
                    r["iotagent_device_count"],
                    r["metadata_device_count"],
                    r["status_device_count"],
                    r["metadata_calls"],
                    r["status_calls"],
                    r["any_covered_before"],
                    r["missing_before"],
                    f"{r['recall_any']:.4f}",
                    r["all_queried_devices"],
                    f"{r['utilization']:.4f}",
                    f"{sum(r['md_batch_sizes'])/len(r['md_batch_sizes']):.2f}" if r["md_batch_sizes"] else "0",
                    f"{sum(r['st_batch_sizes'])/len(r['st_batch_sizes']):.2f}" if r["st_batch_sizes"] else "0",
                    r["md_duplicate_count"],
                    r["st_duplicate_count"],
                    int(r["metadata_status_same_round"] > 0),
                ]
                f.write(",".join(str(x) for x in row) + "\n")
        print(f"逐 case CSV 已写入: {args.csv_output}")


def _print_report(s: dict):
    """打印格式化报告到终端。"""
    print("=" * 72)
    print("  SearchIoTDeviceMetaData / SearchIoTDeviceStatus 召回效果分析")
    print("=" * 72)

    # ---- I1: 调用覆盖率 ----
    print(f"\n{'─' * 60}")
    print("  I1. 调用覆盖率")
    print(f"{'─' * 60}")
    print(f"  总 case 数:           {s['total_cases']}")
    print(f"  含 IoTAgent 的 case:  {s['iotagent_cases']}")
    print(f"  MetaData 整体调用率:  {s['overall_metadata_call_rate']:.1%} ({int(s['overall_metadata_call_rate']*s['total_cases'])}/{s['total_cases']})")
    print(f"  Status 整体调用率:    {s['overall_status_call_rate']:.1%} ({int(s['overall_status_call_rate']*s['total_cases'])}/{s['total_cases']})")
    print(f"  MetaData IoT内调用率: {s['iot_metadata_call_rate']:.1%}")
    print(f"  Status IoT内调用率:   {s['iot_status_call_rate']:.1%}")

    print(f"\n  按场景路径拆分:")
    print(f"  {'路径':<20s} {'case数':>6s} {'IoT数':>6s} {'MD调用率':>9s} {'ST调用率':>9s} {'召回率':>7s} {'利用率':>7s} {'MD批量':>7s}")
    print(f"  {'-'*20} {'-'*6} {'-'*6} {'-'*9} {'-'*9} {'-'*7} {'-'*7} {'-'*7}")
    for path, ps in s['by_path'].items():
        print(f"  {path:<20s} {ps['total_cases']:>6d} {ps['iotagent_cases']:>6d} "
              f"{ps['metadata_call_rate']:>8.1%} {ps['status_call_rate']:>8.1%} "
              f"{ps['recall_any_avg']:>6.1%} {ps['utilization_avg']:>6.1%} "
              f"{ps['md_batch_avg']:>6.1f}")

    # ---- I2: 设备召回率 ----
    print(f"\n{'─' * 60}")
    print("  I2. 设备召回率（IoTAgent 操控前 MetaData/Status 覆盖了多少设备）")
    print(f"{'─' * 60}")
    print(f"  平均召回率:   {s['recall_any_avg']:.1%}")
    print(f"  中位召回率:   {s['recall_any_median']:.1%}")
    print(f"  P10 召回率:   {s['recall_any_p10']:.1%}")
    print(f"  P90 召回率:   {s['recall_any_p90']:.1%}")
    print(f"  完全覆盖 case: {s['full_recall_cases']} ({s['full_recall_rate']:.1%})")
    print(f"  零覆盖 case:   {s['zero_recall_cases']} ({s['zero_recall_rate']:.1%})")

    if s["worst_recall_cases"]:
        print(f"\n  召回率最低的 10 个 case:")
        for r in s["worst_recall_cases"][:5]:
            print(f"    {r['case_id'][:16]} IoT设备={r['iotagent_devices']} 覆盖={r['covered_before']} 召回={r['recall']:.0%}")

    # ---- I3: 信息利用率 ----
    print(f"\n{'─' * 60}")
    print("  I3. 信息利用率（查过的设备中有多少最终被操控）")
    print(f"{'─' * 60}")
    print(f"  平均利用率:   {s['utilization_avg']:.1%}")
    print(f"  中位利用率:   {s['utilization_median']:.1%}")
    print(f"  P90 利用率:   {s['utilization_p90']:.1%}")

    # ---- I4: 调用效率 ----
    print(f"\n{'─' * 60}")
    print("  I4. 调用效率")
    print(f"{'─' * 60}")
    print(f"  MetaData 每次查询设备数: min={s['md_batch_min']} 中位={s['md_batch_median']} max={s['md_batch_max']} 均值={s['md_batch_mean']:.1f}")
    print(f"  Status 每次查询设备数:   min={s['st_batch_min']} 中位={s['st_batch_median']} max={s['st_batch_max']} 均值={s['st_batch_mean']:.1f}")
    print(f"  MetaData 重复查询:       {s['md_duplicate_total']} 次")
    print(f"  Status 重复查询:         {s['st_duplicate_total']} 次")
    print(f"  MetaData+Status 同轮并行: {s['metadata_status_same_round_cases']} 个 case")

    # ---- I5: MetaData properties 统计 ----
    print(f"\n{'─' * 60}")
    print("  I5. MetaData 返回的 properties 数量统计")
    print(f"{'─' * 60}")
    print(f"  累计查询设备数: {s['metadata_device_count']}")
    print(f"  每设备 properties 数:")
    print(f"    min={s['property_count_min']}  中位={s['property_count_median']}  max={s['property_count_max']}")
    print(f"    均值={s['property_count_mean']:.1f}  P90={s['property_count_p90']}")

    print(f"\n  properties 数量分布:")
    for pc, cnt in s['property_distribution'].items():
        bar = "█" * max(1, cnt // 5)
        print(f"    {pc:>3d} 个: {cnt:>4d} 设备 {bar}")

    print(f"\n  按品类统计（Top 15）:")
    print(f"  {'品类':<16s} {'设备数':>6s} {'min':>5s} {'中位':>5s} {'均值':>6s} {'max':>5s} {'P90':>5s}")
    print(f"  {'-'*16} {'-'*6} {'-'*5} {'-'*5} {'-'*6} {'-'*5} {'-'*5}")
    for i, (cat, ps) in enumerate(s['properties_by_category'].items()):
        if i >= 15:
            break
        print(f"  {cat:<16s} {ps['device_count']:>6d} {ps['property_min']:>5d} {ps['property_median']:>5.0f} "
              f"{ps['property_mean']:>6.1f} {ps['property_max']:>5d} {ps['property_p90']:>5.0f}")


if __name__ == "__main__":
    main()
