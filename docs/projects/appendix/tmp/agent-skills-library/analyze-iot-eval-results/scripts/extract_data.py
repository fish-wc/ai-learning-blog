#!/usr/bin/env python3
"""Extract and parse IoT multi-round evaluation CSV data into structured JSON.

Reads 汇总指标.csv and 所有数据.csv from an evaluation directory,
parses embedded JSON columns (trajectory, IoT多轮评测器_explanation),
and outputs a pre-extracted JSON file for downstream analysis.

Usage:
    python3 extract_data.py <eval_dir> [--output <output.json>]
"""

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from taxonomy_registry import get_default_registry


def _find_project_root() -> Path:
    """Find the project root (AgentLoopEval) from this script's location."""
    script_dir = Path(__file__).resolve().parent
    # Walk up to find AgentLoopEval
    for parent in [script_dir] + list(script_dir.parents):
        if (parent / "rubric_evaluation").exists():
            return parent
    return script_dir.parent.parent.parent  # fallback


def _safe_float(val: Any) -> Optional[float]:
    """Convert value to float, returning None on failure."""
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    """Convert value to int, returning None on failure."""
    if val is None:
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def read_summary_csv(eval_dir: Path) -> Dict[str, Any]:
    """Read 汇总指标.csv and return structured summary metrics.

    The CSV has four sections separated by blank lines:
      A: Metadata (key-value pairs)
      B: Overall stats (key-value pairs)
      C: 评分指标汇总 (scoring metrics table)
      D: 效率指标汇总 (efficiency metrics table)

    Returns a dict with keys: run_metadata, overall_stats, scoring_metrics, efficiency_metrics.
    """
    summary_path = eval_dir / "汇总指标.csv"
    if not summary_path.exists():
        raise FileNotFoundError(f"汇总指标.csv not found in {eval_dir}")

    with open(summary_path, "r", encoding="utf-8-sig") as f:
        content = f.read()

    sections = content.strip().split("\n\n")

    result: Dict[str, Any] = {
        "run_metadata": {},
        "overall_stats": {},
        "scoring_metrics": {},
        "efficiency_metrics": {},
    }

    # Parse key-value sections (A and B)
    kv_section_keys = ["run_metadata", "overall_stats"]
    kv_idx = 0
    for section in sections:
        section = section.strip()
        if not section:
            continue

        lines = section.split("\n")
        first_line = lines[0].strip()

        # Check if this is a table section (has header with commas)
        if "评分指标汇总" in first_line:
            result["scoring_metrics"] = _parse_csv_table(lines[1:])
            continue
        elif "效率指标汇总" in first_line:
            result["efficiency_metrics"] = _parse_csv_table(lines[1:])
            continue

        # Key-value section
        if kv_idx < len(kv_section_keys):
            key_name = kv_section_keys[kv_idx]
            for line in lines:
                line = line.strip()
                if not line or "," not in line:
                    continue
                # Split on first comma only (value may contain commas)
                parts = line.split(",", 1)
                if len(parts) == 2:
                    result[key_name][parts[0].strip()] = parts[1].strip()
            kv_idx += 1

    return result


def _parse_csv_table(lines: List[str]) -> List[Dict[str, str]]:
    """Parse a CSV table section (header + data rows)."""
    if len(lines) < 2:
        return []

    reader = csv.DictReader(lines)
    rows = []
    for row in reader:
        # Filter out empty rows
        if any(v and v.strip() for v in row.values() if v is not None):
            rows.append({
                (k.strip() if k else ""): (v.strip() if v else "")
                for k, v in row.items()
            })
    return rows


def read_detail_csv(eval_dir: Path) -> List[Dict[str, Any]]:
    """Read 所有数据.csv and parse embedded JSON columns.

    Returns a list of case dicts with parsed fields.
    """
    detail_path = eval_dir / "所有数据.csv"
    if not detail_path.exists():
        raise FileNotFoundError(f"所有数据.csv not found in {eval_dir}")

    cases = []
    csv.field_size_limit(sys.maxsize)

    with open(detail_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            case = _parse_detail_row(row, eval_dir)
            cases.append(case)

    return cases


def _discover_iot_evaluator_name(row: Dict[str, str]) -> str:
    """Discover the IoT evaluator column prefix from the CSV row.

    Scans column names for ``<name>_score`` / ``<name>_explanation`` pairs
    where ``<name>`` contains "IoT" (case-insensitive) and is not
    ``total_score``. Returns the first match, falling back to the legacy
    hardcoded ``IoT多轮评测器`` name so downstream lookups still resolve.
    """
    candidates = set()
    for key in row.keys():
        if key.endswith("_score") and key != "total_score":
            prefix = key[: -len("_score")]
            if "iot" in prefix.lower() and f"{prefix}_explanation" in row:
                candidates.add(prefix)
    if candidates:
        # Prefer the legacy name if present, else the first sorted candidate
        if "IoT多轮评测器" in candidates:
            return "IoT多轮评测器"
        return sorted(candidates)[0]
    return "IoT多轮评测器"


def _parse_detail_row(row: Dict[str, str], eval_dir: Path) -> Dict[str, Any]:
    """Parse a single row from 所有数据.csv into a structured case dict."""
    case: Dict[str, Any] = {}

    # Basic fields
    case["request_id"] = row.get("request_id", "").strip()
    case["query"] = row.get("query", "").strip()
    case["status"] = row.get("status", "").strip()

    # Score
    score_str = row.get("total_score", "").strip()
    case["total_score"] = _safe_float(score_str) if score_str else None

    # Dynamically discover the IoT evaluator column name.
    # Supports both legacy "IoT多轮评测器" and other IoT evaluators (e.g.
    # "IoT查询扩展场景评测器") by scanning for a *_score / *_explanation
    # column pair whose name contains "IoT" (case-insensitive), excluding
    # total_score. Falls back to the hardcoded legacy name for compatibility.
    iot_evaluator_name = _discover_iot_evaluator_name(row)
    case["iot_evaluator_name"] = iot_evaluator_name
    iot_score_str = row.get(f"{iot_evaluator_name}_score", "").strip()
    case["iot_evaluator_score"] = _safe_float(iot_score_str) if iot_score_str else None

    # Text fields
    case["agent_output"] = (row.get("agent_output", "") or "")[:500]
    case["error_message"] = row.get("error_message", "").strip()
    case["error_attribution"] = row.get("error_attribution", "").strip()
    case["tags"] = row.get("tags", "").strip()

    # Numeric efficiency fields
    case["steps"] = _safe_int(row.get("步数（steps）", ""))
    case["rounds"] = _safe_int(row.get("轮次数（rounds）", ""))
    case["tool_calls"] = _safe_int(row.get("工具调用次数（tool_calls）", ""))
    case["tool_results"] = _safe_int(row.get("工具返回次数（tool_results）", ""))
    case["total_duration_ms"] = _safe_float(row.get("总时长(端到端)（total_duration_ms）", ""))
    case["total_plan_time_ms"] = _safe_float(row.get("模型侧耗时（total_plan_time_ms）", ""))
    case["total_tool_time_ms"] = _safe_float(row.get("工具侧耗时（total_tool_time_ms）", ""))
    case["total_user_wait_ms"] = _safe_float(row.get("用户侧耗时（total_user_wait_ms）", ""))
    case["first_step_time_ms"] = _safe_float(row.get("首步时长（first_step_time_ms）", ""))
    case["avg_non_first_step_time_ms"] = _safe_float(row.get("非首步平均时长（avg_non_first_step_time_ms）", ""))
    case["before_query_total_tokens"] = _safe_int(row.get("query前输入token数（before_query_total_tokens）", ""))
    case["total_output_tokens"] = _safe_int(row.get("输出token数（total_output_tokens）", ""))
    case["after_response_total_tokens"] = _safe_int(row.get("总token数（after_response_total_tokens）", ""))
    case["avg_step_tokens"] = _safe_float(row.get("平均每步长度(token)（avg_step_tokens）", ""))
    case["avg_step_chars"] = _safe_float(row.get("平均每步长度(字符)（avg_step_chars）", ""))

    # Parse IoT evaluator explanation (dynamically discovered column)
    explanation_str = row.get(f"{iot_evaluator_name}_explanation", "").strip()
    case["iot_evaluator_explanation"] = None
    case["violations"] = []
    case["reasoning"] = ""
    case["intent_score"] = None
    case["device_score"] = None
    case["clarify_score"] = None
    case["empty_score_reason"] = ""

    if explanation_str:
        parsed = _parse_iot_explanation(explanation_str)
        case["iot_evaluator_explanation"] = parsed
        if parsed:
            case["violations"] = _extract_violations(parsed)
            case["reasoning"] = _extract_reasoning(parsed)
            case["intent_score"] = _safe_float(_get_nested(parsed, "data", "outputs", "intent_score"))
            case["device_score"] = _safe_float(_get_nested(parsed, "data", "outputs", "device_score"))
            case["clarify_score"] = _safe_float(_get_nested(parsed, "data", "outputs", "clarify_score"))

    # Classify empty-score cases
    if case["total_score"] is None:
        case["empty_score_reason"] = _classify_empty_case(case)
    elif case["status"] == "failed":
        case["empty_score_reason"] = "pipeline_failure"

    # Extract trajectory summary (only key fields, not full JSON)
    trajectory_str = row.get("trajectory", "").strip()
    case["trajectory_summary"] = _extract_trajectory_summary(trajectory_str)

    return case


def _parse_iot_explanation(explanation_str: str) -> Optional[Dict[str, Any]]:
    """Parse IoT多轮评测器_explanation JSON blob, handling edge cases."""
    if not explanation_str:
        return None
    try:
        return json.loads(explanation_str)
    except json.JSONDecodeError:
        # Try to extract JSON from error-like messages
        # e.g., "工作流输出缺少score字段: {...}"
        json_match = re.search(r"\{.*\}", explanation_str, re.DOTALL)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass
        return None


def _extract_violations(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract and normalize violations from parsed explanation.

    Handles both the nested path (data.outputs.violations) and direct paths.
    Keeps the raw evaluator category and adds taxonomy-normalized fields.
    """
    violations = _get_nested(parsed, "data", "outputs", "violations")
    if violations is None:
        violations = _get_nested(parsed, "violations")
    if violations is None:
        return []

    if not isinstance(violations, list):
        return []

    registry = get_default_registry()
    normalized = []
    for v in violations:
        if isinstance(v, dict):
            raw_cat = v.get("category", "Unclassified")
            norm_cat = registry.map_violation_category(raw_cat)
            norm = {
                # Backward-compatible field used by existing report code.
                "category": norm_cat,
                "raw_category": raw_cat,
                "normalized_category": norm_cat,
                "category_label": registry.get_label(norm_cat, raw_cat),
                "confidence": _safe_float(v.get("confidence", 0.5)) or 0.5,
                "device_ids": v.get("device_ids", []) or [],
                "details": v.get("details", ""),
                "taxonomy_version": registry.version,
            }
            norm["primary_category"] = registry.get_primary_category(norm_cat)
            norm["owner"] = registry.get_owner(norm_cat)
            normalized.append(norm)

    return normalized


def _map_to_primary(category: str) -> str:
    """Map a raw or normalized violation category to its primary attribution category."""
    registry = get_default_registry()
    norm_cat = registry.map_violation_category(category)
    return registry.get_primary_category(norm_cat)


def _get_nested(d: Dict[str, Any], *keys: str) -> Any:
    """Safely get a nested value from a dict."""
    current = d
    for key in keys:
        if isinstance(current, dict):
            current = current.get(key)
        else:
            return None
    return current


def _extract_reasoning(parsed: Dict[str, Any]) -> str:
    """Extract reasoning text from parsed explanation."""
    reasoning = _get_nested(parsed, "data", "outputs", "reasoning")
    if reasoning is None:
        reasoning = _get_nested(parsed, "reasoning")
    if reasoning is None:
        return ""
    text = str(reasoning)
    # Truncate to 3000 chars for pre-extracted output
    if len(text) > 3000:
        text = text[:3000] + "..."
    return text


def _classify_empty_case(case: Dict[str, Any]) -> str:
    """Determine why a case has no score."""
    error_msg = case.get("error_message", "")

    if error_msg:
        if "轨迹以 toolResult 结尾" in error_msg or "Hera 重试" in error_msg:
            return "pipeline_tool_result_interrupt"
        if "trajectory验证问题" in error_msg:
            return "trajectory_validation_empty_content"
        if "429" in error_msg:
            return "rate_limit_429"

    # Check if IoT evaluator returned null outputs
    explanation = case.get("iot_evaluator_explanation")
    if explanation and isinstance(explanation, dict):
        # Check both nested (data.outputs.score) and flat (score) paths
        score = _get_nested(explanation, "data", "outputs", "score")
        if score is None:
            score = explanation.get("score")
        # Also check violations/reasoning for null values
        violations = _get_nested(explanation, "data", "outputs", "violations")
        if violations is None:
            violations = explanation.get("violations")
        reasoning = _get_nested(explanation, "data", "outputs", "reasoning")
        if reasoning is None:
            reasoning = explanation.get("reasoning")

        if score is None and violations is None and reasoning is None:
            return "evaluator_null_output"

    # Default: no clear reason
    if error_msg:
        return f"other: {error_msg[:80]}"

    # If no explanation and no score, the evaluator was never invoked
    if not case.get("iot_evaluator_explanation"):
        return "evaluator_not_run"

    return "unknown"


# Tool names that wrap an inner IoT/tool call. xiaoaiclaw eval trajectories nest
# the real tool name under xiaoai_web_call.arguments.name (params under .params).
_WEB_CALL_WRAPPERS = {"xiaoai_web_call", "xiao_web_call", "web_call"}

# Substrings that mark a tool call as IoT-related (matched against the unwrapped
# real tool name, so SearchIoTDeviceTopology matches the SearchIoTDeviceTopo prefix).
_IOT_TOOL_PATTERNS = [
    "IoTAgent", "SearchIoTDeviceStatus", "SearchIoTDeviceMetaData",
    "SearchIoTDeviceTopo", "ControlIoTDevice", "RequestUserInfo",
]


def _normalize_tool_call(item: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a trajectory toolCall item into real name + params.

    Unwraps xiaoaiiclaw web-call nesting so downstream logic sees the actual
    tool (e.g. IoTAgent / SearchIoTDeviceTopology / RequestUserInfo) instead of
    the opaque ``xiaoai_web_call`` wrapper. Mirrors the handling in
    analyze_parallel_metrics.py and extract_simplified_csv.py.
    """
    raw_name = item.get("name", "") or ""
    args = item.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        args = {}

    real_name = raw_name
    params: Any = None
    if raw_name in _WEB_CALL_WRAPPERS:
        real_name = str(args.get("name", "") or raw_name)
        params = args.get("params")
    else:
        params = args.get("params") if "params" in args else args

    if isinstance(params, str):
        try:
            params = json.loads(params)
        except json.JSONDecodeError:
            params = {}
    if not isinstance(params, dict):
        params = params if isinstance(params, dict) else {}

    return {"real_name": real_name, "raw_name": raw_name, "params": params}


def _extract_trajectory_summary(trajectory_str: str) -> Dict[str, Any]:
    """Parse trajectory JSON and extract key summary fields only.

    Does NOT include the full trajectory data - just extracts:
    - tool_names: list of unique *unwrapped* tool names called (real IoT tools,
      not the xiaoai_web_call wrapper)
    - tool_call_count: number of tool calls
    - has_iot_tool: whether any IoT tool was called
    - has_request_user_info: whether RequestUserInfo was used
    - iotagent_calls: list of {device_id_list, refined_request} for each IoTAgent call
    - skill_loaded: whether iot-control skill was loaded via read
    - round_count: number of rounds
    - final_reply_excerpt: last assistant text content (truncated to 500 chars)
    - error_details: any errors found in trajectory
    """
    summary: Dict[str, Any] = {
        "tool_names": [],
        "tool_call_count": 0,
        "has_iot_tool": False,
        "has_request_user_info": False,
        "iotagent_calls": [],
        "skill_loaded": False,
        "round_count": 0,
        "final_reply_excerpt": "",
        "error_details": [],
    }

    if not trajectory_str:
        return summary

    try:
        trajectory = json.loads(trajectory_str)
    except json.JSONDecodeError:
        summary["error_details"].append("trajectory_json_parse_failed")
        return summary

    if not isinstance(trajectory, list):
        return summary

    # Track rounds
    max_round = -1
    tool_names_set = set()

    for msg in trajectory:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "")
        metadata = msg.get("metadata", {}) or {}
        round_idx = metadata.get("roundIndex")
        if isinstance(round_idx, (int, float)) and round_idx > max_round:
            max_round = int(round_idx)

        # Extract content
        content = msg.get("content", [])
        if isinstance(content, str):
            # For string content in toolResult or system messages
            pass
        elif isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type", "")
                if item_type != "toolCall":
                    continue

                norm = _normalize_tool_call(item)
                real_name = norm["real_name"]
                params = norm["params"]
                if not real_name:
                    continue

                tool_names_set.add(real_name)
                summary["tool_call_count"] += 1

                for pattern in _IOT_TOOL_PATTERNS:
                    if pattern in real_name:
                        summary["has_iot_tool"] = True
                        break
                if "RequestUserInfo" in real_name:
                    summary["has_request_user_info"] = True

                # IoTAgent calls: capture device selection + intent for verification
                if real_name == "IoTAgent" and len(summary["iotagent_calls"]) < 10:
                    summary["iotagent_calls"].append({
                        "device_id_list": params.get("device_id_list", []) or [],
                        "refined_request": str(params.get("refined_request", "") or "")[:200],
                    })

                # Skill loading via read of iot-control SKILL.md
                if real_name == "read":
                    path = str(params.get("file_path", "") or params.get("path", "") or "")
                    if "iot-control" in path and "SKILL.md" in path:
                        summary["skill_loaded"] = True

    summary["tool_names"] = sorted(tool_names_set)
    summary["round_count"] = max_round + 1 if max_round >= 0 else 0

    # Extract final reply from last assistant message
    final_reply = _extract_final_reply(trajectory)
    summary["final_reply_excerpt"] = final_reply[:500]

    return summary


def _extract_final_reply(trajectory: List[Dict]) -> str:
    """Extract final user-facing reply from the trajectory."""
    # Find the last assistant message
    for msg in reversed(trajectory):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "assistant":
            continue

        content = msg.get("content", [])
        if isinstance(content, str):
            return content
        elif isinstance(content, list):
            # Collect all text blocks, prioritizing non-thinking content
            texts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get("text", "")
                    if text:
                        texts.append(text)

            if texts:
                return "\n".join(texts)
    return ""


def build_output(eval_dir: Path) -> Dict[str, Any]:
    """Main extraction pipeline: read CSVs and build pre-extracted JSON output."""
    # Read summary
    summary = read_summary_csv(eval_dir)

    # Extract key metrics from summary
    scoring_metrics = summary.get("scoring_metrics", [])
    efficiency_metrics = summary.get("efficiency_metrics", [])

    # Build summary metrics
    summary_metrics = {
        "run_name": summary["run_metadata"].get("Run Name", ""),
        "dataset": summary["run_metadata"].get("Dataset", ""),
        "model": summary["run_metadata"].get("Model", ""),
        "agent_type": summary["run_metadata"].get("Agent Type", ""),
        "created_at": summary["run_metadata"].get("Created At", ""),
        "finished_at": summary["run_metadata"].get("Finished At", ""),
        "total_cases": _safe_int(summary["overall_stats"].get("Total Cases", "")),
        "completed": _safe_int(summary["overall_stats"].get("Completed", "")),
        "failed": _safe_int(summary["overall_stats"].get("Failed", "")),
        "overall_score_avg": _safe_float(summary["overall_stats"].get("Overall Score (avg)", "")),
        "median_score": _safe_float(summary["overall_stats"].get("Median Score", "")),
        "bad_case_count": _safe_int(summary["overall_stats"].get("Bad Case Count", "")),
        "bad_case_pct": _safe_float(summary["overall_stats"].get("Bad Case %", "")),
    }

    # Extract scoring metrics
    for sm in scoring_metrics:
        evaluator = sm.get("评分器", "")
        if evaluator:
            summary_metrics[f"evaluator_{evaluator}_avg"] = _safe_float(sm.get("平均分", ""))
            summary_metrics[f"evaluator_{evaluator}_samples"] = _safe_int(sm.get("样本数", ""))
            summary_metrics[f"evaluator_{evaluator}_min"] = _safe_float(sm.get("最小值", ""))
            summary_metrics[f"evaluator_{evaluator}_max"] = _safe_float(sm.get("最大值", ""))

    # Extract key efficiency metrics
    for em in efficiency_metrics:
        metric_name = em.get("指标", "")
        if not metric_name:
            continue
        avg_val = _safe_float(em.get("平均值", ""))
        samples = _safe_int(em.get("样本数", ""))
        if avg_val is not None:
            key = metric_name.replace("（", "(").replace("）", ")")
            summary_metrics[f"eff_{key}_avg"] = avg_val
            if samples is not None:
                summary_metrics[f"eff_{key}_samples"] = samples

    # Read all cases
    cases = read_detail_csv(eval_dir)

    # Build score distribution
    score_distribution = {
        "full_score": {"count": 0, "cases": []},
        "zero_score_scored": {"count": 0, "cases": []},
        "empty_score": {"count": 0, "cases": []},
        "failed": {"count": 0, "cases": []},
    }

    empty_score_cases = []
    failed_cases = []

    for case in cases:
        cid = case["request_id"]
        if case["status"] == "failed":
            score_distribution["failed"]["count"] += 1
            score_distribution["failed"]["cases"].append(cid)
            failed_cases.append(case)
        elif case["total_score"] == 1.0:
            score_distribution["full_score"]["count"] += 1
            score_distribution["full_score"]["cases"].append(cid)
        elif case["total_score"] == 0.0:
            score_distribution["zero_score_scored"]["count"] += 1
            score_distribution["zero_score_scored"]["cases"].append(cid)
        else:
            score_distribution["empty_score"]["count"] += 1
            score_distribution["empty_score"]["cases"].append(cid)
            empty_score_cases.append(case)

    registry = get_default_registry()
    output = {
        "eval_dir": str(eval_dir),
        "eval_dir_name": eval_dir.name,
        **registry.metadata(),
        "summary_metrics": summary_metrics,
        "score_distribution": score_distribution,
        "cases": cases,
        "empty_score_cases": empty_score_cases,
        "failed_cases": failed_cases,
        "case_count": len(cases),
    }

    return output


def _write_json(data: Dict[str, Any], output_path: Path) -> str:
    """Write data to JSON file, returning the path."""
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return str(output_path)


def main(eval_dir: str, output_path: Optional[str] = None) -> str:
    """Main entry point."""
    eval_path = Path(eval_dir).resolve()
    if not eval_path.is_dir():
        raise NotADirectoryError(f"Directory not found: {eval_path}")

    if output_path is None:
        output_path = str(eval_path / "pre_extracted_data.json")
    else:
        output_path = str(Path(output_path).resolve())

    output = build_output(eval_path)
    result_path = _write_json(output, Path(output_path))
    print(f"Pre-extracted data written to: {result_path}")
    print(f"  Total cases: {output['case_count']}")
    print(f"  Full score: {output['score_distribution']['full_score']['count']}")
    print(f"  Zero score (scored): {output['score_distribution']['zero_score_scored']['count']}")
    print(f"  Empty score: {output['score_distribution']['empty_score']['count']}")
    print(f"  Failed: {output['score_distribution']['failed']['count']}")

    return result_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Extract IoT multi-round evaluation CSV data into structured JSON"
    )
    parser.add_argument("eval_dir", help="Path to evaluation directory with CSVs")
    parser.add_argument(
        "--output", "-o", default=None,
        help="Output JSON path (default: <eval_dir>/pre_extracted_data.json)"
    )
    args = parser.parse_args()

    try:
        main(args.eval_dir, args.output)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
