#!/usr/bin/env python3
"""Compute IoT tool parallelism metrics from eval 所有数据.csv.

Outputs two headline metrics:
- case_parallel_compliance_rate: cases with no S1/S2/S3 parallel split / IoT cases
- redundant_serial_rounds: sum of avoidable extra tool-call groups from S1/S2/S3 splits

The parser is intentionally trajectory-based and does not require evaluator annotations.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ToolCall = Dict[str, Any]
Group = Dict[str, Any]


def _safe_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _load_csv(eval_dir: Path) -> Iterable[Dict[str, str]]:
    detail_path = eval_dir / "所有数据.csv"
    if not detail_path.exists():
        raise FileNotFoundError(f"所有数据.csv not found in {eval_dir}")
    csv.field_size_limit(sys.maxsize)
    with open(detail_path, "r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def _json_dumps_short(value: Any, limit: int = 300) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except TypeError:
        text = str(value)
    return text[:limit]


def _normalize_tool_call(item: Dict[str, Any]) -> Optional[ToolCall]:
    raw_name = item.get("name", "")
    args = item.get("arguments") or {}
    label = raw_name
    params: Any = None
    refined_request = ""
    has_prev_execution_id = False

    if raw_name == "read":
        path = str(args.get("path", ""))
        if "iot-control/SKILL.md" in path:
            label = "read:SKILL"
        elif "tool-spec.md" in path:
            label = "read:tool-spec"
        elif "scene-inference-strategy.md" in path:
            label = "read:scene"
        else:
            label = "read:other"
    elif raw_name in {"xiaoai_web_call", "xiao_web_call", "web_call"}:
        web_name = args.get("name", "")
        label = str(web_name or raw_name)
        params = args.get("params") or {}
    else:
        # Some runtimes expose the underlying tool name directly.
        label = raw_name
        params = args.get("params") if isinstance(args, dict) else None

    if isinstance(params, str):
        try:
            params = json.loads(params)
        except json.JSONDecodeError:
            params = {}
    if isinstance(params, dict):
        refined_request = str(params.get("refined_request", "") or "")
        has_prev_execution_id = bool(params.get("prev_execution_id"))

    return {
        "label": label,
        "raw_name": raw_name,
        "arguments": args,
        "params": params,
        "refined_request": refined_request,
        "has_prev_execution_id": has_prev_execution_id,
    }


def _extract_tool_groups(trajectory: Any) -> List[Group]:
    groups: List[Group] = []
    if not isinstance(trajectory, list):
        return groups

    for message_index, msg in enumerate(trajectory):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content") or []
        if not isinstance(content, list):
            continue
        calls: List[ToolCall] = []
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "toolCall":
                continue
            call = _normalize_tool_call(item)
            if call:
                calls.append(call)
        if calls:
            groups.append({
                "group_index": len(groups),
                "message_index": message_index,
                "labels": [c["label"] for c in calls],
                "calls": calls,
            })
    return groups


def _first_group(groups: Sequence[Group], label: str) -> Optional[int]:
    for group in groups:
        if label in group["labels"]:
            return int(group["group_index"])
    return None


def _all_groups(groups: Sequence[Group], labels: Sequence[str]) -> List[int]:
    label_set = set(labels)
    out: List[int] = []
    for group in groups:
        if any(label in label_set for label in group["labels"]):
            out.append(int(group["group_index"]))
    return out


def _has_label(groups: Sequence[Group], label: str) -> bool:
    return _first_group(groups, label) is not None


def _is_iot_case(groups: Sequence[Group]) -> bool:
    iot_labels = {
        "read:SKILL",
        "SearchIoTDeviceTopology",
        "SearchIoTDeviceMetaData",
        "SearchIoTDeviceStatus",
        "IoTAgent",
        "RequestUserInfo",
    }
    return any(label in iot_labels for group in groups for label in group["labels"])


def _stage_extra(group_ids: Sequence[int]) -> int:
    unique = sorted(set(group_ids))
    if len(unique) <= 1:
        return 0
    return len(unique) - 1


def _calc_s1(groups: Sequence[Group]) -> Dict[str, Any]:
    tool_spec = _first_group(groups, "read:tool-spec")
    topology = _first_group(groups, "SearchIoTDeviceTopology")
    scene = _first_group(groups, "read:scene")
    members: List[int] = []
    missing: List[str] = []

    if topology is None:
        return {
            "applicable": False,
            "pass": True,
            "extra_rounds": 0,
            "groups": [],
            "missing": ["SearchIoTDeviceTopology"],
        }

    if tool_spec is not None:
        members.append(tool_spec)
    else:
        missing.append("read:tool-spec")
    members.append(topology)
    if scene is not None:
        members.append(scene)

    extra = _stage_extra(members)
    return {
        "applicable": len(members) > 1,
        "pass": extra == 0,
        "extra_rounds": extra,
        "groups": sorted(set(members)),
        "missing": missing,
        "has_scene": scene is not None,
    }


def _calc_s2(groups: Sequence[Group]) -> Dict[str, Any]:
    meta_groups = _all_groups(groups, ["SearchIoTDeviceMetaData"])
    status_groups = _all_groups(groups, ["SearchIoTDeviceStatus"])
    if not meta_groups and not status_groups:
        return {"applicable": False, "pass": True, "extra_rounds": 0, "groups": []}

    # S2 normally happens before the first execution/confirmation group. Later status/meta
    # calls may be retries or follow-up sub-tasks, so keep the metric conservative.
    terminal_groups = _all_groups(groups, ["IoTAgent", "RequestUserInfo"])
    first_terminal = min(terminal_groups) if terminal_groups else math.inf
    s2_groups = sorted(set(g for g in meta_groups + status_groups if g < first_terminal))
    if not s2_groups:
        s2_groups = sorted(set(meta_groups + status_groups))

    extra = _stage_extra(s2_groups)
    return {
        "applicable": len(s2_groups) > 0,
        "pass": extra == 0,
        "extra_rounds": extra,
        "groups": s2_groups,
        "meta_groups": sorted(set(meta_groups)),
        "status_groups": sorted(set(status_groups)),
    }


def _calc_s3(groups: Sequence[Group]) -> Dict[str, Any]:
    iot_groups: List[int] = []
    iot_call_count = 0
    continuation_count = 0
    for group in groups:
        group_has_first_attempt = False
        for call in group["calls"]:
            if call["label"] != "IoTAgent":
                continue
            if call.get("has_prev_execution_id"):
                continuation_count += 1
                continue
            iot_call_count += 1
            group_has_first_attempt = True
        if group_has_first_attempt:
            iot_groups.append(int(group["group_index"]))

    if iot_call_count == 0:
        return {"applicable": False, "pass": True, "extra_rounds": 0, "groups": []}

    extra = _stage_extra(iot_groups)
    return {
        "applicable": iot_call_count > 0,
        "pass": extra == 0,
        "extra_rounds": extra,
        "groups": sorted(set(iot_groups)),
        "iot_agent_calls": iot_call_count,
        "continuation_calls_excluded": continuation_count,
    }


def _classify_patterns(s1: Dict[str, Any], s2: Dict[str, Any], s3: Dict[str, Any]) -> List[str]:
    patterns: List[str] = []
    if s1.get("extra_rounds", 0) > 0:
        patterns.append("S1_split")
    if s2.get("extra_rounds", 0) > 0:
        patterns.append("S2_split")
    if s3.get("extra_rounds", 0) > 0:
        patterns.append("S3_split")
    return patterns


def analyze_case(row: Dict[str, str]) -> Dict[str, Any]:
    request_id = row.get("request_id", "")
    query = row.get("query", "")
    status = row.get("status", "")
    total_score = _safe_float(row.get("total_score", ""))
    total_duration_ms = _safe_float(row.get("总时长(端到端)（total_duration_ms）", ""))

    trajectory_raw = row.get("trajectory", "") or ""
    parse_error = ""
    try:
        trajectory = json.loads(trajectory_raw) if trajectory_raw else []
    except json.JSONDecodeError as exc:
        trajectory = []
        parse_error = str(exc)

    groups = _extract_tool_groups(trajectory)
    is_iot = _is_iot_case(groups)
    s1 = _calc_s1(groups)
    s2 = _calc_s2(groups)
    s3 = _calc_s3(groups)
    redundant = int(s1["extra_rounds"] + s2["extra_rounds"] + s3["extra_rounds"])
    compliant = is_iot and redundant == 0

    return {
        "request_id": request_id,
        "query": query,
        "status": status,
        "total_score": total_score,
        "total_duration_ms": total_duration_ms,
        "trajectory_parse_error": parse_error,
        "is_iot_case": is_iot,
        "case_parallel_compliant": compliant if is_iot else None,
        "redundant_serial_rounds": redundant if is_iot else 0,
        "stage_extra_rounds": {
            "S1": s1["extra_rounds"],
            "S2": s2["extra_rounds"],
            "S3": s3["extra_rounds"],
        },
        "stage_pass": {
            "S1": s1["pass"],
            "S2": s2["pass"],
            "S3": s3["pass"],
        },
        "stage_details": {"S1": s1, "S2": s2, "S3": s3},
        "violation_patterns": _classify_patterns(s1, s2, s3),
        "tool_groups": [
            {
                "group_index": g["group_index"],
                "message_index": g["message_index"],
                "labels": g["labels"],
            }
            for g in groups
        ],
    }


def _pct(numer: int, denom: int) -> float:
    return round(numer / denom * 100, 2) if denom else 0.0


def build_metrics(eval_dir: Path) -> Dict[str, Any]:
    cases = [analyze_case(row) for row in _load_csv(eval_dir)]
    parseable_cases = [c for c in cases if not c["trajectory_parse_error"]]
    iot_cases = [c for c in parseable_cases if c["is_iot_case"]]
    compliant_cases = [c for c in iot_cases if c["case_parallel_compliant"]]
    noncompliant_cases = [c for c in iot_cases if not c["case_parallel_compliant"]]

    stage_totals = {
        stage: sum(c["stage_extra_rounds"][stage] for c in iot_cases)
        for stage in ["S1", "S2", "S3"]
    }
    stage_split_counts = {
        stage: sum(1 for c in iot_cases if c["stage_extra_rounds"][stage] > 0)
        for stage in ["S1", "S2", "S3"]
    }
    total_redundant = sum(c["redundant_serial_rounds"] for c in iot_cases)

    pattern_counter = Counter(pattern for c in iot_cases for pattern in c["violation_patterns"])
    worst_cases = sorted(
        [c for c in iot_cases if c["redundant_serial_rounds"] > 0],
        key=lambda c: (-c["redundant_serial_rounds"], c["request_id"]),
    )[:20]

    return {
        "eval_dir": str(eval_dir),
        "summary": {
            "total_cases": len(cases),
            "parseable_cases": len(parseable_cases),
            "iot_cases": len(iot_cases),
            "parallel_compliant_cases": len(compliant_cases),
            "parallel_noncompliant_cases": len(noncompliant_cases),
            "case_parallel_compliance_rate": _pct(len(compliant_cases), len(iot_cases)),
            "redundant_serial_rounds_total": total_redundant,
            "redundant_serial_rounds_avg_per_iot_case": round(total_redundant / len(iot_cases), 3) if iot_cases else 0,
            "redundant_serial_rounds_avg_per_noncompliant_case": round(total_redundant / len(noncompliant_cases), 3) if noncompliant_cases else 0,
            "stage_redundant_serial_rounds": stage_totals,
            "stage_split_case_counts": stage_split_counts,
            "stage_split_case_rates": {
                stage: _pct(count, len(iot_cases)) for stage, count in stage_split_counts.items()
            },
            "violation_pattern_counts": dict(pattern_counter.most_common()),
        },
        "worst_cases": [
            {
                "request_id": c["request_id"],
                "query": c["query"],
                "total_score": c["total_score"],
                "total_duration_ms": c["total_duration_ms"],
                "redundant_serial_rounds": c["redundant_serial_rounds"],
                "stage_extra_rounds": c["stage_extra_rounds"],
                "violation_patterns": c["violation_patterns"],
                "tool_groups": c["tool_groups"],
            }
            for c in worst_cases
        ],
        "cases": cases,
        "notes": [
            "case_parallel_compliance_rate = parallel_compliant_cases / iot_cases.",
            "redundant_serial_rounds_total sums avoidable extra tool-call groups from S1/S2/S3 splits.",
            "S2/S3 classification is trajectory-based and intentionally conservative; retries, continuations, explicit order, and condition dependencies may need manual review for borderline cases.",
        ],
    }


def write_case_csv(metrics: Dict[str, Any], path: Path) -> None:
    rows = metrics.get("cases", [])
    fieldnames = [
        "request_id",
        "is_iot_case",
        "case_parallel_compliant",
        "redundant_serial_rounds",
        "S1_extra",
        "S2_extra",
        "S3_extra",
        "violation_patterns",
        "total_score",
        "total_duration_ms",
        "query",
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for case in rows:
            writer.writerow({
                "request_id": case["request_id"],
                "is_iot_case": case["is_iot_case"],
                "case_parallel_compliant": case["case_parallel_compliant"],
                "redundant_serial_rounds": case["redundant_serial_rounds"],
                "S1_extra": case["stage_extra_rounds"]["S1"],
                "S2_extra": case["stage_extra_rounds"]["S2"],
                "S3_extra": case["stage_extra_rounds"]["S3"],
                "violation_patterns": ";".join(case["violation_patterns"]),
                "total_score": case["total_score"],
                "total_duration_ms": case["total_duration_ms"],
                "query": case["query"],
            })


def print_summary(metrics: Dict[str, Any]) -> None:
    summary = metrics["summary"]
    print("IoT Parallel Metrics")
    print("====================")
    print(f"Total cases: {summary['total_cases']}")
    print(f"Parseable cases: {summary['parseable_cases']}")
    print(f"IoT cases: {summary['iot_cases']}")
    print(f"Case parallel compliance rate: {summary['case_parallel_compliance_rate']}% "
          f"({summary['parallel_compliant_cases']}/{summary['iot_cases']})")
    print(f"Redundant serial rounds total: {summary['redundant_serial_rounds_total']}")
    print(f"Redundant serial rounds avg / IoT case: {summary['redundant_serial_rounds_avg_per_iot_case']}")
    print(f"Redundant serial rounds avg / noncompliant case: {summary['redundant_serial_rounds_avg_per_noncompliant_case']}")
    print("Stage redundant serial rounds:", summary["stage_redundant_serial_rounds"])
    print("Stage split case counts:", summary["stage_split_case_counts"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze IoT tool parallelism metrics from eval CSV files.")
    parser.add_argument("eval_dir", help="Evaluation result directory containing 所有数据.csv")
    parser.add_argument("--output", help="Output JSON path. Defaults to <eval_dir>/parallel_metrics.json")
    parser.add_argument("--case-csv", help="Output per-case CSV path. Defaults to <eval_dir>/parallel_metrics_cases.csv")
    args = parser.parse_args()

    eval_dir = Path(args.eval_dir).expanduser().resolve()
    metrics = build_metrics(eval_dir)

    output_path = Path(args.output).expanduser().resolve() if args.output else eval_dir / "parallel_metrics.json"
    case_csv_path = Path(args.case_csv).expanduser().resolve() if args.case_csv else eval_dir / "parallel_metrics_cases.csv"

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    write_case_csv(metrics, case_csv_path)
    print_summary(metrics)
    print(f"Wrote JSON: {output_path}")
    print(f"Wrote case CSV: {case_csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
