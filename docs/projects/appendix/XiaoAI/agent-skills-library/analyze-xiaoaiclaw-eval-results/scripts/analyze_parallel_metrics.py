#!/usr/bin/env python3
"""Compute IoT tool parallelism metrics from xiaoaiclaw eval directories.

This mirrors the parallel-metric 口径 of
`analyze-iot-eval-results/scripts/analyze_parallel_metrics.py`, but reads
per-case `cases/<case_id>/trajectory.json` + `record.json` instead of a single
`所有数据.csv` (xiaoaiclaw eval dirs do not ship that CSV).

Outputs two headline metrics:
- case_parallel_compliance_rate: IoT cases with no S1/S2/S3 parallel split / IoT cases
- redundant_serial_rounds: sum of avoidable extra tool-call groups from S1/S2/S3 splits

The parser is intentionally trajectory-based and does not require evaluator annotations.

S1/S2/S3 stage definitions (same as analyze-iot-eval-results):
- S1: `read:tool-spec` + `SearchIoTDeviceTopology` (+ `read:scene`) should land in one
  assistant response (one tool-call group).
- S2: `SearchIoTDeviceMetaData` / `SearchIoTDeviceStatus` calls before the first
  execution/confirmation group should be a single group.
- S3: first-attempt `IoTAgent` control calls (excluding `prev_execution_id` continuations)
  should be a single group.

A "group" = the set of toolCall parts inside one assistant message (those calls are
issued in parallel by the runtime). Extra groups beyond the first in a stage count as
redundant serial rounds.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from iot_tools import (
    EXEC_TOOL_NAMES,
    STATUS_TOOL_NAMES,
    TOPOLOGY_TOOL_NAMES,
    as_dict,
    has_prev_execution_id,
    is_exec_call,
)

ToolCall = Dict[str, Any]
Group = Dict[str, Any]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _load_cases(eval_dir: Path) -> Iterable[Dict[str, Any]]:
    """Yield one dict per case: {case_id, query, score, total_duration_ms, trajectory}."""
    cases_dir = eval_dir / "cases"
    if not cases_dir.exists():
        raise FileNotFoundError(f"cases/ not found in {eval_dir}")
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        case_id = case_dir.name
        traj_path = case_dir / "trajectory.json"
        record_path = case_dir / "record.json"
        if not traj_path.exists():
            continue
        try:
            with open(traj_path, "r", encoding="utf-8") as f:
                traj_data = json.load(f)
        except (json.JSONDecodeError, OSError):
            yield {
                "case_id": case_id,
                "query": "",
                "score": None,
                "total_duration_ms": None,
                "trajectory": [],
                "parse_error": "trajectory.json unreadable",
            }
            continue

        trajectory = traj_data.get("trajectory", []) if isinstance(traj_data, dict) else (traj_data if isinstance(traj_data, list) else [])
        query = ""
        score: Optional[float] = None
        total_duration_ms: Optional[float] = None
        parse_error = ""

        if record_path.exists():
            try:
                with open(record_path, "r", encoding="utf-8") as f:
                    rec = json.load(f)
            except (json.JSONDecodeError, OSError):
                rec = {}
            result = rec.get("result")
            if isinstance(result, list) and result:
                try:
                    score = float(result[0])
                except (TypeError, ValueError):
                    score = None
            msgs = (rec.get("case_input") or {}).get("messages", [])
            if msgs and isinstance(msgs, list):
                query = str(msgs[0].get("content", "") or "")
            total_duration_ms = _duration_ms(rec.get("started_at"), rec.get("finished_at"))

        yield {
            "case_id": case_id,
            "query": query,
            "score": score,
            "total_duration_ms": total_duration_ms,
            "trajectory": trajectory,
            "parse_error": parse_error,
        }


def _duration_ms(started_at: Any, finished_at: Any) -> Optional[float]:
    if not started_at or not finished_at:
        return None
    try:
        start = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(finished_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    delta = (end - start).total_seconds() * 1000
    return round(delta) if delta >= 0 else None


# ---------------------------------------------------------------------------
# Tool-call normalization & grouping (same logic as analyze-iot-eval-results)
# ---------------------------------------------------------------------------

def _normalize_tool_call(item: Dict[str, Any]) -> Optional[ToolCall]:
    raw_name = item.get("name", "")
    args = as_dict(item.get("arguments"))
    label = raw_name
    params: Any = None
    refined_request = ""
    has_prev_id = False
    interaction_mode = ""

    if raw_name == "read":
        path = str(
            args.get("path")
            or args.get("file_path")
            or args.get("filePath")
            or args.get("file")
            or args.get("filename")
            or ""
        )
        if "iot-control/SKILL.md" in path:
            label = "read:SKILL"
        elif "tool-spec.md" in path:
            label = "read:tool-spec"
        elif "scene-inference-strategy.md" in path:
            label = "read:scene"
        else:
            label = "read:other"
    elif raw_name == "skill_read":
        # 新版技能加载信号：skill_read(name=iot-control)
        skill_name = str(args.get("name") or "")
        label = "read:SKILL" if "iot-control" in skill_name else "read:other"
    elif raw_name in {"xiaoai_web_call", "xiao_web_call", "web_call"}:
        web_name = args.get("name", "")
        label = str(web_name or raw_name)
        params = as_dict(args.get("params"))
    else:
        label = raw_name
        if isinstance(args.get("params"), (dict, str)):
            params = as_dict(args.get("params"))
        else:
            params = args or None

    if isinstance(params, str):
        params = as_dict(params)
    if isinstance(params, dict):
        refined_request = str(params.get("refined_request", "") or "")
        has_prev_id = has_prev_execution_id(params)
        interaction_mode = str(params.get("interaction_mode") or "")

    return {
        "label": label,
        "raw_name": raw_name,
        "arguments": args,
        "params": params,
        "refined_request": refined_request,
        "has_prev_execution_id": has_prev_id,
        "interaction_mode": interaction_mode,
        "is_exec": is_exec_call(label, params),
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


def _first_group_any(groups: Sequence[Group], labels: Iterable[str]) -> Optional[int]:
    label_set = set(labels)
    for group in groups:
        if any(label in label_set for label in group["labels"]):
            return int(group["group_index"])
    return None


def _all_groups(groups: Sequence[Group], labels: Sequence[str]) -> List[int]:
    label_set = set(labels)
    out: List[int] = []
    for group in groups:
        if any(label in label_set for label in group["labels"]):
            out.append(int(group["group_index"]))
    return out


def _is_iot_case(groups: Sequence[Group]) -> bool:
    iot_labels = {
        "read:SKILL",
        "SearchIoTDevice",
        "SearchIoTDeviceTopology",
        "SearchIoTDeviceMetaData",
        "SearchIoTDeviceStatus",
        "SearchLocalDeviceStatus",
        "IoTAgent",
        "OperateIoTDevice",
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
    topology = _first_group_any(groups, TOPOLOGY_TOOL_NAMES)
    scene = _first_group(groups, "read:scene")
    members: List[int] = []
    missing: List[str] = []

    if topology is None:
        return {
            "applicable": False,
            "pass": True,
            "extra_rounds": 0,
            "groups": [],
            "missing": ["SearchIoTDeviceTopology|SearchIoTDevice"],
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
    # 新版 SearchIoTDevice 同时承载 status/metadata 查询
    status_groups = _all_groups(groups, sorted(STATUS_TOOL_NAMES))
    if not meta_groups and not status_groups:
        return {"applicable": False, "pass": True, "extra_rounds": 0, "groups": []}

    # S2 normally happens before the first execution/confirmation group. Later status/meta
    # calls may be retries or follow-up sub-tasks, so keep the metric conservative.
    # 只把真实执行（operate）与 RequestUserInfo 视为终止组；交互卡不算执行。
    terminal_groups: List[int] = []
    for group in groups:
        if any(
            call.get("is_exec") or call["label"] == "RequestUserInfo"
            for call in group["calls"]
        ):
            terminal_groups.append(int(group["group_index"]))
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
            if call["label"] not in EXEC_TOOL_NAMES or not call.get("is_exec"):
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


def analyze_case(case: Dict[str, Any]) -> Dict[str, Any]:
    trajectory = case.get("trajectory", [])
    groups = _extract_tool_groups(trajectory)
    is_iot = _is_iot_case(groups)
    s1 = _calc_s1(groups)
    s2 = _calc_s2(groups)
    s3 = _calc_s3(groups)
    redundant = int(s1["extra_rounds"] + s2["extra_rounds"] + s3["extra_rounds"])
    compliant = is_iot and redundant == 0

    return {
        "case_id": case.get("case_id", ""),
        "query": case.get("query", ""),
        "score": case.get("score"),
        "total_duration_ms": case.get("total_duration_ms"),
        "trajectory_parse_error": case.get("parse_error", ""),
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
    cases = [analyze_case(c) for c in _load_cases(eval_dir)]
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
        key=lambda c: (-c["redundant_serial_rounds"], c["case_id"]),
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
                "case_id": c["case_id"],
                "query": c["query"],
                "score": c["score"],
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
            "Data source: cases/<case_id>/trajectory.json + record.json (no 所有数据.csv in xiaoaiclaw eval dirs).",
        ],
    }


def write_case_csv(metrics: Dict[str, Any], path: Path) -> None:
    rows = metrics.get("cases", [])
    fieldnames = [
        "case_id",
        "is_iot_case",
        "case_parallel_compliant",
        "redundant_serial_rounds",
        "S1_extra",
        "S2_extra",
        "S3_extra",
        "violation_patterns",
        "score",
        "total_duration_ms",
        "query",
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for case in rows:
            writer.writerow({
                "case_id": case["case_id"],
                "is_iot_case": case["is_iot_case"],
                "case_parallel_compliant": case["case_parallel_compliant"],
                "redundant_serial_rounds": case["redundant_serial_rounds"],
                "S1_extra": case["stage_extra_rounds"]["S1"],
                "S2_extra": case["stage_extra_rounds"]["S2"],
                "S3_extra": case["stage_extra_rounds"]["S3"],
                "violation_patterns": ";".join(case["violation_patterns"]),
                "score": case["score"],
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
    print("Stage split case rates (%):", summary["stage_split_case_rates"])
    print("Violation pattern counts:", summary["violation_pattern_counts"])


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Analyze IoT tool parallelism metrics from xiaoaiclaw eval directories."
    )
    parser.add_argument("eval_dir", help="Evaluation result directory containing cases/")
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
