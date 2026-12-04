#!/usr/bin/env python3
"""Normalize IoT evaluation directories into the first skill's case format.

Supported input formats:

1. Native case-json format:
       cases/<case_id>/record.json
       cases/<case_id>/trajectory.json
       cases/<case_id>/raw.json
       optional review.xlsx / config.yaml

2. CSV export format:
       所有数据.csv
       optional 汇总指标.csv
       optional cases/<case_id>/eval_result.json
       optional cases/<case_id>/trajectory.json

The adapter deliberately treats ``review.xlsx`` as an optional write-back
target.  It does not synthesize a fake review workbook.  For CSV exports it
creates a generated compatibility tree (by default ``<eval_dir>/.analysis_compat``)
so the first skill's existing trajectory/statistics scripts can be reused
without changing the original input directory.

Outputs:
    <eval_dir>/analysis_manifest.json
    <eval_dir>/normalized_eval.json
    <compat_dir>/cases/<case_id>/{record.json,trajectory.json,raw.json}

Usage:
    python3 input_adapter.py <eval_dir>
    python3 input_adapter.py <eval_dir> --output /tmp/normalized_eval.json
    python3 input_adapter.py <eval_dir> --compat-dir /tmp/eval-compat
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from iot_tools import (
    IOT_TOOL_NAMES,
    STATUS_TOOL_NAMES,
    TOPOLOGY_TOOL_NAMES,
    exec_device_ids,
    exec_refined_request,
    exec_spec_ops,
    has_prev_execution_id,
    interaction_mode,
    is_exec_call,
    parse_status_snapshots,
)


csv.field_size_limit(sys.maxsize)


def _find_repo_root() -> Optional[Path]:
    candidates = [Path.cwd(), Path(__file__).resolve().parent]
    seen: set[Path] = set()
    for start in candidates:
        for parent in [start, *start.parents]:
            if parent in seen:
                continue
            seen.add(parent)
            if (parent / "rubric_evaluation" / "iot_taxonomy_registry.py").exists():
                return parent
    return None


def _load_registry():
    root = _find_repo_root()
    if root is None:
        return None
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from rubric_evaluation.iot_taxonomy_registry import get_default_registry

        return get_default_registry()
    except Exception:
        return None


REGISTRY = _load_registry()


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _safe_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    number = _safe_float(value)
    return int(number) if number is not None else None


def _short(value: Any, limit: int = 500) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _parse_json_text(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _unwrap_outputs(value: Any) -> dict[str, Any]:
    """Return the evaluator output object across known explanation shapes."""
    parsed = _parse_json_text(value)
    if not isinstance(parsed, dict):
        return {}

    candidates = [
        parsed.get("data", {}).get("outputs")
        if isinstance(parsed.get("data"), dict)
        else None,
        parsed.get("outputs"),
        parsed,
    ]
    for candidate in candidates:
        if isinstance(candidate, dict):
            # A wrapper is accepted only if it looks like evaluator output.
            if any(
                key in candidate
                for key in (
                    "score",
                    "reasoning",
                    "violations",
                    "metrics",
                    "problem_tags",
                )
            ):
                return candidate
    return {}


def _normalize_violation(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        raw_category = value
        result: dict[str, Any] = {"category": raw_category}
    elif isinstance(value, dict):
        result = dict(value)
        raw_category = (
            result.get("raw_category")
            or result.get("category")
            or result.get("type")
            or result.get("label")
            or ""
        )
    else:
        raw_category = ""
        result = {"details": _short(value)}

    raw_category = str(raw_category or "").strip()
    result["raw_category"] = raw_category

    if REGISTRY is not None and raw_category:
        try:
            normalized = REGISTRY.map_violation_category(raw_category)
            result["normalized_category"] = normalized
            result["category_label"] = REGISTRY.map_violation_category_to_label(
                raw_category
            )
            result["primary_category"] = REGISTRY.get_primary_category(normalized)
            result["owner"] = REGISTRY.get_owner(normalized)
        except Exception:
            result["normalized_category"] = raw_category
            result["category_label"] = raw_category
    else:
        result["normalized_category"] = raw_category
        result["category_label"] = raw_category

    if "confidence" in result:
        result["confidence"] = _safe_float(result.get("confidence"))
    if "details" in result:
        result["details"] = _short(result.get("details"), 1000)
    return result


def _extract_evaluator(
    name: str,
    score_value: Any,
    explanation_value: Any,
) -> dict[str, Any]:
    raw_explanation = (
        explanation_value
        if isinstance(explanation_value, str)
        else json.dumps(explanation_value, ensure_ascii=False)
        if explanation_value is not None
        else ""
    )
    outputs = _unwrap_outputs(explanation_value)
    score = _safe_float(score_value)
    if score is None:
        score = _safe_float(outputs.get("score"))

    raw_violations = outputs.get("violations")
    if not isinstance(raw_violations, list):
        raw_violations = []
    violations = [_normalize_violation(item) for item in raw_violations]
    reasoning = str(outputs.get("reasoning") or "").strip()
    metrics = outputs.get("metrics")
    if not isinstance(metrics, dict):
        metrics = {}

    return {
        "name": name,
        "score": score,
        "reasoning": reasoning,
        "violations": violations,
        "metrics": metrics,
        "intent_score": _safe_float(outputs.get("intent_score")),
        "device_score": _safe_float(outputs.get("device_score")),
        "clarify_score": _safe_float(outputs.get("clarify_score")),
        "problem_tags": outputs.get("problem_tags")
        if isinstance(outputs.get("problem_tags"), list)
        else [],
        "attribution_node": outputs.get("attribution_node", ""),
        "raw_explanation": raw_explanation,
        "explanation_parse_status": "parsed"
        if outputs
        else ("empty" if not raw_explanation.strip() else "unparsed"),
    }


def _normalize_criteria(
    criteria: Any,
    explanation_fallback: Optional[dict[str, Any]] = None,
) -> dict[str, dict[str, Any]]:
    """Normalize criteria list/dict into record.json's criteria dict."""
    result: dict[str, dict[str, Any]] = {}
    if isinstance(criteria, list):
        iterable: Iterable[tuple[str, Any]] = (
            (
                str(item.get("name") or f"criterion_{index}"),
                item,
            )
            for index, item in enumerate(criteria)
            if isinstance(item, dict)
        )
    elif isinstance(criteria, dict):
        iterable = criteria.items()
    else:
        iterable = []

    for name, info in iterable:
        if not isinstance(info, dict):
            info = {}
        explanation = info.get("explanation", info.get("explain", ""))
        evaluator = _extract_evaluator(
            name,
            info.get("score"),
            explanation,
        )
        evaluator.update(
            {
                "weight": info.get("weight"),
                "explain": str(explanation or ""),
            }
        )
        result[name] = evaluator

    if not result and explanation_fallback:
        name = str(explanation_fallback.get("name") or "IoT评测器")
        evaluator = dict(explanation_fallback)
        evaluator.setdefault("explain", evaluator.get("raw_explanation", ""))
        result[name] = evaluator
    return result


def _load_trajectory(value: Any) -> tuple[list[dict[str, Any]], str]:
    parsed = _parse_json_text(value)
    if isinstance(parsed, dict):
        trajectory = parsed.get("trajectory", [])
    else:
        trajectory = parsed
    if not isinstance(trajectory, list):
        return [], "invalid"
    return trajectory, "parsed"


def _normalize_tool_call(part: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw_name = str(part.get("name") or "")
    arguments = part.get("arguments")
    if isinstance(arguments, str):
        arguments = _parse_json_text(arguments) or {}
    if not isinstance(arguments, dict):
        arguments = {}

    name = raw_name
    params: dict[str, Any] = arguments
    if raw_name in {"xiaoai_web_call", "xiao_web_call", "xiaoai_webcall"}:
        nested_name = arguments.get("name")
        nested_params = arguments.get("params")
        if nested_name:
            name = str(nested_name)
        if isinstance(nested_params, dict):
            params = nested_params
    return name, params


def _extract_final_reply(trajectory: list[dict[str, Any]]) -> str:
    replies: list[str] = []
    for message in trajectory:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            replies.append(content.strip())
            continue
        if not isinstance(content, list):
            continue
        texts = [
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict)
            and item.get("type") == "text"
            and str(item.get("text", "")).strip()
        ]
        if texts:
            replies.append("\n".join(texts).strip())
    return replies[-1] if replies else ""


_EXPLANATION_TAG_RE = re.compile(r"<explanation>.*?</explanation>", re.DOTALL)


def _has_final_answer(agent_output: Any) -> bool:
    """agent_output 去掉 <explanation> 片段后仍有实质文本，视为存在最终回复。"""
    text = "" if agent_output is None else str(agent_output).strip()
    if not text:
        return False
    stripped = _EXPLANATION_TAG_RE.sub("", text).strip()
    return bool(stripped)


def _detect_flow_interruption(
    trajectory: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """检测流程中断：最后一条 assistant 消息含非 RequestUserInfo 工具调用，其后无后续动作。

    排除 RequestUserInfo：模型以反问用户收尾属于正常终态。
    """
    if not isinstance(trajectory, list) or not trajectory:
        return None
    last_assistant: Optional[dict[str, Any]] = None
    for message in trajectory:
        if isinstance(message, dict) and message.get("role") == "assistant":
            last_assistant = message
    if last_assistant is None:
        return None
    content = last_assistant.get("content")
    if not isinstance(content, list):
        return None
    tool_names: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "toolCall":
            continue
        name, _ = _normalize_tool_call(part)
        if name:
            tool_names.append(name)
    non_request_calls = [
        name for name in tool_names if name != "RequestUserInfo"
    ]
    if not non_request_calls:
        return None
    last_message = trajectory[-1]
    ends_with = (
        str(last_message.get("role"))
        if isinstance(last_message, dict)
        else "unknown"
    )
    return {
        "last_tool_names": non_request_calls,
        "ends_with": ends_with,
    }


def _parse_device_lookup(text: str) -> dict[str, dict[str, str]]:
    """从拓扑/合并查询返回中解析 real_did -> {name, category, room} 映射。

    兼容 SearchIoTDeviceTopology 与新版 SearchIoTDevice（结果同构：
    data.answer 内嵌 JSON，homes[].rooms[].devices[]）。解析失败返回空 dict。
    """
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    answer = (payload.get("data") or {}).get("answer")
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except (json.JSONDecodeError, ValueError):
            return {}
    if not isinstance(answer, dict):
        return {}

    lookup: dict[str, dict[str, str]] = {}
    for home in answer.get("homes") or []:
        if not isinstance(home, dict):
            continue
        for room in home.get("rooms") or []:
            if not isinstance(room, dict):
                continue
            room_name = str(room.get("name") or "")
            for dev in room.get("devices") or []:
                if not isinstance(dev, dict):
                    continue
                did = dev.get("real_did")
                if did is None:
                    continue
                entry = {
                    "name": str(dev.get("name") or ""),
                    "category": str(dev.get("category") or ""),
                    "room": room_name,
                }
                if dev.get("sub_category"):
                    entry["sub_category"] = str(dev.get("sub_category"))
                lookup[str(did)] = entry
    return lookup


def _trajectory_summary(trajectory: list[dict[str, Any]]) -> dict[str, Any]:
    tool_names: list[str] = []
    calls: list[dict[str, Any]] = []
    has_skill = False
    pending: dict[str, dict[str, Any]] = {}
    device_lookup: dict[str, dict[str, str]] = {}
    status_snapshots: list[dict[str, Any]] = []
    round_index = 0

    for message in trajectory:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            content = message.get("content")
            if not isinstance(content, list):
                continue
            if any(
                isinstance(part, dict) and part.get("type") == "toolCall"
                for part in content
            ):
                round_index += 1
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "toolCall":
                    continue
                name, params = _normalize_tool_call(part)
                if not name:
                    continue
                tool_names.append(name)
                if name == "read":
                    path = str(
                        params.get("path")
                        or params.get("file_path")
                        or params.get("filePath")
                        or params.get("file")
                        or params.get("filename")
                        or ""
                    )
                    if "iot-control/SKILL.md" in path:
                        has_skill = True
                elif name == "skill_read":
                    # 技能加载的另一标准信号：skill_read 工具调用且 name 为 iot-control
                    # （返回内容即 SKILL.md 全文；与 read iot-control/SKILL.md 等价）
                    skill_name = str(params.get("name") or "")
                    if "iot-control" in skill_name:
                        has_skill = True
                call_id = str(part.get("id") or part.get("toolCallId") or "")
                entry = {
                    "tool": name,
                    "params": params,
                    "result_preview": "",
                    "is_error": False,
                    "round_index": round_index,
                }
                calls.append(entry)
                if call_id:
                    pending[call_id] = entry
        elif message.get("role") == "toolResult":
            call_id = str(message.get("toolCallId") or "")
            text = message.get("content", "")
            if isinstance(text, list):
                text = "\n".join(
                    str(item.get("text", ""))
                    for item in text
                    if isinstance(item, dict)
                )
            text = str(text or "")
            if call_id and call_id in pending:
                pending[call_id]["result_preview"] = text[:500]
                pending[call_id]["is_error"] = bool(
                    message.get("isError") or message.get("error")
                )
                if pending[call_id].get("tool") in TOPOLOGY_TOOL_NAMES:
                    parsed_lookup = _parse_device_lookup(text)
                    if parsed_lookup:
                        device_lookup.update(parsed_lookup)
                if pending[call_id].get("tool") in STATUS_TOOL_NAMES:
                    status_snapshots.extend(parse_status_snapshots(text))

    exec_calls: list[dict[str, Any]] = []
    for item in calls:
        params = item.get("params") or {}
        if not is_exec_call(str(item.get("tool") or ""), params):
            continue
        ops = exec_spec_ops(params)
        exec_calls.append(
            {
                "tool": item.get("tool"),
                "device_id_list": exec_device_ids(params),
                "refined_request": exec_refined_request(params),
                "interaction_mode": interaction_mode(params),
                "exec_params": ops,
                "spec_ids": [str(op.get("spec_id") or "") for op in ops],
                "has_prev_execution_id": has_prev_execution_id(params),
                "round_index": item.get("round_index"),
            }
        )

    return {
        "tool_names": tool_names,
        "tool_call_count": len(calls),
        "has_iot_tool": bool(set(tool_names) & IOT_TOOL_NAMES),
        "has_exec_tool": bool(exec_calls),
        "exec_tool_names": sorted({str(c.get("tool")) for c in exec_calls}),
        "has_request_user_info": "RequestUserInfo" in tool_names,
        # 兼容旧字段名：iotagent_calls 现在同时承载 IoTAgent / OperateIoTDevice(operate)
        "iotagent_calls": exec_calls,
        "exec_calls": exec_calls,
        "device_lookup": device_lookup,
        "status_snapshots": status_snapshots,
        "skill_loaded": has_skill,
        "round_count": sum(
            1
            for message in trajectory
            if isinstance(message, dict)
            and message.get("role") == "assistant"
            and isinstance(message.get("content"), list)
            and any(
                isinstance(part, dict) and part.get("type") == "toolCall"
                for part in message.get("content", [])
            )
        ),
        "final_reply_excerpt": _short(_extract_final_reply(trajectory), 2000),
        "tool_calls_summary": calls,
    }


def _read_summary_csv(path: Path) -> dict[str, Any]:
    """Parse the multi-section 汇总指标.csv export."""
    if not path.exists():
        return {
            "available": False,
            "run_metadata": {},
            "overall_stats": {},
            "scoring_metrics": [],
            "efficiency_metrics": [],
        }

    lines = path.read_text(encoding="utf-8-sig").splitlines()
    sections: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if not line.strip():
            if current:
                sections.append(current)
                current = []
        else:
            current.append(line)
    if current:
        sections.append(current)

    result: dict[str, Any] = {
        "available": True,
        "run_metadata": {},
        "overall_stats": {},
        "scoring_metrics": [],
        "efficiency_metrics": [],
    }
    kv_index = 0
    kv_targets = ["run_metadata", "overall_stats"]
    for section in sections:
        first = section[0].strip() if section else ""
        if "评分指标汇总" in first:
            result["scoring_metrics"] = _parse_table(section[1:])
        elif "效率指标汇总" in first:
            result["efficiency_metrics"] = _parse_table(section[1:])
        elif kv_index < len(kv_targets):
            target = result[kv_targets[kv_index]]
            for line in section:
                if "," not in line:
                    continue
                key, value = line.split(",", 1)
                target[key.strip()] = value.strip()
            kv_index += 1
    return result


def _parse_table(lines: list[str]) -> list[dict[str, str]]:
    if len(lines) < 2:
        return []
    try:
        rows = list(csv.DictReader(lines))
    except csv.Error:
        return []
    return [
        {
            str(key or "").strip(): str(value or "").strip()
            for key, value in row.items()
        }
        for row in rows
        if any(str(value or "").strip() for value in row.values())
    ]


def _detect_score_thresholds(
    summary: dict[str, Any],
    scores: list[Optional[float]],
    full_override: Optional[float] = None,
    bad_override: Optional[float] = None,
) -> tuple[float, float]:
    """推断满分值与 bad 阈值（不同评测集可能用非二值刻度）。

    优先级：显式覆盖 > 汇总指标.csv「可用率 (≥N)」行（仅当该行取值 > 0；
    二值评测集该行恒为 0.0，不能据此取阈值）> 观测最高分。满分值取观测
    最高分（空集回退 1.0，旧二值口径默认）；bad 阈值无来源时取满分值，
    即 bad = 所有非满分 case。注意框架的「满足率 (=4)」行同理恒打印固定
    阈值，不可直接采用，满分值以观测分数为准。
    """
    overall = summary.get("overall_stats", {}) or {}
    observed = [score for score in scores if score is not None]
    full = full_override if full_override is not None else (
        float(max(observed)) if observed else 1.0
    )
    bad = bad_override
    if bad is None:
        for key, value in overall.items():
            if "可用率" not in str(key):
                continue
            rate = _safe_float(str(value).replace("%", "").strip())
            if rate is not None and rate > 0:
                match = re.search(r"≥\s*(\d+(?:\.\d+)?)", str(key))
                if match:
                    bad = _safe_float(match.group(1))
            break
    if bad is None:
        bad = full
    return float(full), float(bad)


def _summary_metrics(
    summary: dict[str, Any],
    rows: list[dict[str, str]],
    exclude_ids: Optional[set[str]] = None,
    full_score_value: Optional[float] = None,
    bad_threshold: Optional[float] = None,
) -> dict[str, Any]:
    overall = summary.get("overall_stats", {})
    run_metadata = summary.get("run_metadata", {})

    def value(*keys: str) -> Any:
        if exclude_ids is not None:
            # 过滤口径不引用汇总指标.csv 的聚合值（聚合值无法过滤），逐行重算。
            return None
        for key in keys:
            if key in overall and overall[key] != "":
                return overall[key]
            if key in run_metadata and run_metadata[key] != "":
                return run_metadata[key]
        return None

    # 汇总指标.csv stores the detailed aggregates in a separate table.
    # Flatten that table into aliases consumed by the first skill's report.
    efficiency_values: dict[str, Any] = {}
    for item in summary.get("efficiency_metrics", []) or []:
        if not isinstance(item, dict):
            continue
        metric_name = str(item.get("指标") or "").strip()
        if metric_name:
            efficiency_values[metric_name] = item.get("平均值")

    included_rows = (
        rows
        if exclude_ids is None
        else [row for row in rows if row.get("request_id") not in exclude_ids]
    )

    def metric_value(*keys: str) -> Any:
        if exclude_ids is None:
            direct = value(*keys)
            if direct is not None:
                return direct
            for key in keys:
                if key in efficiency_values and efficiency_values[key] != "":
                    return efficiency_values[key]
        values = [
            _safe_float(row.get(key))
            for row in included_rows
            for key in keys
            if _safe_float(row.get(key)) is not None
        ]
        if values:
            return round(sum(values) / len(values), 4)
        return None

    row_statuses: list[str] = []
    scores: list[Optional[float]] = []
    for row in included_rows:
        score = _safe_float(row.get("total_score"))
        scores.append(score)
        status = str(row.get("status") or "").strip().lower()
        if status not in {"completed", "failed", "unscored"}:
            status = (
                "failed"
                if str(row.get("error_message") or "").strip()
                else "unscored"
                if score is None
                else "completed"
            )
        row_statuses.append(status)

    # Failed pipeline records are not valid scored cases even if an exporter
    # happens to leave a stale numeric total_score on the row.
    scored = [
        score
        for score, status in zip(scores, row_statuses)
        if score is not None and status != "failed"
    ]
    statuses = Counter(row_statuses)

    def summary_int_or_fallback(fallback: int, *keys: str) -> int:
        raw = value(*keys)
        parsed = _safe_int(raw)
        return fallback if parsed is None else parsed

    def summary_float_or_fallback(
        fallback: Optional[float], *keys: str
    ) -> Optional[float]:
        raw = value(*keys)
        parsed = _safe_float(raw)
        return fallback if parsed is None else parsed

    fallback_score_avg = (
        round(sum(scored) / len(scored), 4) if scored else None
    )
    fallback_median = (
        round(float(statistics.median(scored)), 4) if scored else None
    )
    full_score_value, bad_threshold = _detect_score_thresholds(
        summary, scored, full_score_value, bad_threshold
    )
    fallback_bad_count = sum(
        float(score) < bad_threshold for score in scored
    )
    fallback_bad_pct = (
        round(fallback_bad_count / len(scored) * 100, 4) if scored else None
    )
    result = {
        "total_cases": summary_int_or_fallback(
            len(included_rows), "Total Cases"
        ),
        "completed": summary_int_or_fallback(
            statuses.get("completed", 0), "Completed"
        ),
        "failed": summary_int_or_fallback(statuses.get("failed", 0), "Failed"),
        "unscored": statuses.get("unscored", 0),
        "scored_cases": len(scored),
        "full_score_value": full_score_value,
        "bad_threshold": bad_threshold,
        "overall_score_avg": summary_float_or_fallback(
            fallback_score_avg, "Overall Score (avg)"
        ),
        "median_score": summary_float_or_fallback(
            fallback_median, "Median Score"
        ),
        "bad_case_count": summary_int_or_fallback(
            fallback_bad_count, "Bad Case Count"
        ),
        "bad_case_pct": summary_float_or_fallback(
            fallback_bad_pct, "Bad Case %"
        ),
        "steps_avg": _safe_float(metric_value("步数（steps）", "步数")),
        "rounds_avg": _safe_float(metric_value("轮次数（rounds）", "轮次数")),
        "tool_calls_avg": _safe_float(
            metric_value("工具调用次数（tool_calls）", "工具调用次数")
        ),
        "total_duration_ms_avg": _safe_float(
            metric_value(
                "总时长(端到端,ms)（total_duration_ms）",
                "总时长(端到端,ms)",
            )
        ),
        "first_step_time_ms_avg": _safe_float(
            metric_value("首步时长(ms)（first_step_time_ms）", "首步时长")
        ),
        "before_query_tokens_avg": _safe_float(
            metric_value(
                "query前输入token数（before_query_total_tokens）",
                "发送query前总token数",
            )
        ),
        "output_tokens_avg": _safe_float(
            metric_value("输出token数（total_output_tokens）", "输出token数")
        ),
        "after_response_tokens_avg": _safe_float(
            metric_value(
                "总token数（after_response_total_tokens）",
                "最终回复后总token数",
            )
        ),
        "token_method": (
            "所有数据.csv 逐 case 字段聚合（已排除流程中断 case）；tokenizer 未在结果中暴露"
            if exclude_ids is not None
            else (
                "汇总指标.csv / 评测框架原始统计；tokenizer 未在结果中暴露"
                if summary.get("available")
                else "所有数据.csv 逐 case 字段聚合；tokenizer 未在结果中暴露"
            )
        ),
    }
    full_count = sum(
        1
        for score in scored
        if math.isclose(float(score), full_score_value, abs_tol=1e-9)
    )
    zero_count = sum(1 for score in scored if float(score) == 0.0)
    result["full_rate"] = (
        round(full_count / len(scored), 4) if scored else None
    )
    result["zero_rate"] = (
        round(zero_count / len(scored), 4) if scored else None
    )
    result["score_distribution"] = {
        "full_score": full_count,
        "zero_score": zero_count,
        "other_scored": len(scored) - full_count - zero_count,
        "empty_or_failed": len(included_rows) - len(scored),
    }
    return result


def _case_metrics(
    cases: list[dict[str, Any]],
    full_score_value: Optional[float] = None,
    bad_threshold: Optional[float] = None,
) -> dict[str, Any]:
    """从 case 列表重算任务完成质量指标（用于流程中断过滤口径与影响对比）。"""
    total = len(cases)
    failed = sum(
        1 for case in cases if str(case.get("status") or "").strip() == "failed"
    )
    unscored = sum(
        1
        for case in cases
        if case.get("score") is None
        and str(case.get("status") or "").strip() != "failed"
    )
    scored = [
        case.get("score")
        for case in cases
        if case.get("score") is not None
        and str(case.get("status") or "").strip() != "failed"
    ]
    full_score_value, bad_threshold = _detect_score_thresholds(
        {}, scored, full_score_value, bad_threshold
    )
    full = sum(
        1
        for score in scored
        if math.isclose(float(score), full_score_value, abs_tol=1e-9)
    )
    zero = sum(1 for score in scored if float(score) == 0.0)
    bad = sum(1 for score in scored if float(score) < bad_threshold)
    result: dict[str, Any] = {
        "total_cases": total,
        "completed": total - failed - unscored,
        "failed": failed,
        "unscored": unscored,
        "scored_cases": len(scored),
        "full_score_value": full_score_value,
        "bad_threshold": bad_threshold,
        "overall_score_avg": (
            round(sum(scored) / len(scored), 4) if scored else None
        ),
        "median_score": (
            round(float(statistics.median(scored)), 4) if scored else None
        ),
        "bad_case_count": bad,
        "bad_case_pct": (round(bad / len(scored) * 100, 4) if scored else None),
        "full_rate": (round(full / len(scored), 4) if scored else None),
        "zero_rate": (round(zero / len(scored), 4) if scored else None),
        "score_distribution": {
            "full_score": full,
            "zero_score": zero,
            "other_scored": len(scored) - full - zero,
            "empty_or_failed": failed + unscored,
        },
    }
    return result


def _flow_interruption_summary(
    cases: list[dict[str, Any]],
    full_score_value: Optional[float] = None,
    bad_threshold: Optional[float] = None,
) -> dict[str, Any]:
    """汇总流程中断 case 的占比、子类型、末次工具分布与对整体指标的影响。"""
    flagged = [case for case in cases if case.get("flow_interruption")]
    kept = [case for case in cases if not case.get("flow_interruption")]
    all_metrics = _case_metrics(cases, full_score_value, bad_threshold)
    kept_metrics = _case_metrics(kept, full_score_value, bad_threshold)
    total = len(cases)

    def delta(unfiltered: Any, filtered: Any) -> Optional[float]:
        if unfiltered is None or filtered is None:
            return None
        return round(float(filtered) - float(unfiltered), 4)

    impact = {
        "avg_score_unfiltered": all_metrics.get("overall_score_avg"),
        "avg_score_filtered": kept_metrics.get("overall_score_avg"),
        "avg_score_delta": delta(
            all_metrics.get("overall_score_avg"),
            kept_metrics.get("overall_score_avg"),
        ),
        "full_rate_unfiltered": all_metrics.get("full_rate"),
        "full_rate_filtered": kept_metrics.get("full_rate"),
        "full_rate_delta": delta(
            all_metrics.get("full_rate"), kept_metrics.get("full_rate")
        ),
        "zero_rate_unfiltered": all_metrics.get("zero_rate"),
        "zero_rate_filtered": kept_metrics.get("zero_rate"),
        "zero_rate_delta": delta(
            all_metrics.get("zero_rate"), kept_metrics.get("zero_rate")
        ),
        "bad_pct_unfiltered": all_metrics.get("bad_case_pct"),
        "bad_pct_filtered": kept_metrics.get("bad_case_pct"),
        "bad_pct_delta": delta(
            all_metrics.get("bad_case_pct"), kept_metrics.get("bad_case_pct")
        ),
        "scored_unfiltered": all_metrics.get("scored_cases"),
        "scored_filtered": kept_metrics.get("scored_cases"),
    }
    if not flagged:
        return {
            "count": 0,
            "pct_of_total": 0.0,
            "pct_of_scored": 0.0,
            "impact": impact,
            "cases": [],
        }

    score_dist: Counter[str] = Counter()
    subtype_dist: Counter[str] = Counter()
    tool_dist: Counter[str] = Counter()
    detail_rows: list[dict[str, Any]] = []
    for case in flagged:
        score = case.get("score")
        score_dist[str(score)] += 1
        detail = case.get("flow_interruption_detail") or {}
        subtype = (
            "has_final_answer_in_agent_output"
            if detail.get("has_final_answer_in_agent_output")
            else "no_final_answer"
        )
        subtype_dist[subtype] += 1
        for tool in detail.get("last_tool_names", []):
            tool_dist[str(tool)] += 1
        detail_rows.append(
            {
                "case_id": case.get("case_id"),
                "request_id": case.get("request_id"),
                "query": _short(case.get("query"), 200),
                "score": score,
                "status": case.get("status"),
                "last_tool_names": detail.get("last_tool_names", []),
                "ends_with": detail.get("ends_with"),
                "has_final_answer_in_agent_output": detail.get(
                    "has_final_answer_in_agent_output"
                ),
            }
        )
    return {
        "count": len(flagged),
        "pct_of_total": round(len(flagged) / total * 100, 2) if total else None,
        "pct_of_scored": (
            round(len(flagged) / all_metrics["scored_cases"] * 100, 2)
            if all_metrics["scored_cases"]
            else None
        ),
        "score_distribution": dict(score_dist),
        "subtype_distribution": dict(subtype_dist),
        "last_tool_distribution": dict(tool_dist),
        "impact": impact,
        "cases": detail_rows,
    }


def _load_case_json_source(eval_dir: Path) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    cases_dir = eval_dir / "cases"
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        record_path = case_dir / "record.json"
        if not record_path.exists():
            # Native runs may have a failed.json + raw.json but no record.json.
            # Keep the failed case in the normalized inventory so total case
            # counts and Pipeline-failure reporting remain lossless.
            failed = _read_json(case_dir / "failed.json") or {}
            raw = _read_json(case_dir / "raw.json") or {}
            queries = raw.get("queries", []) if isinstance(raw, dict) else []
            extra = raw.get("extra_info", {}) if isinstance(raw, dict) else {}
            query = (
                str(queries[0] or "")
                if isinstance(queries, list) and queries
                else ""
            )
            cases.append(
                {
                    "case_id": case_dir.name,
                    "request_id": case_dir.name,
                    "query": query,
                    "status": "failed",
                    "score": None,
                    "agent_output": "",
                    "final_reply": "",
                    "error_message": str(
                        failed.get("message") or failed.get("error") or ""
                    ),
                    "stop_reason": "",
                    "trajectory_path": str(case_dir / "trajectory.json")
                    if (case_dir / "trajectory.json").exists()
                    else "",
                    "trajectory_summary": _trajectory_summary([]),
                    "flow_interruption": False,
                    "flow_interruption_detail": {},
                    "criteria": {},
                    "expected_result_summary": extra.get("expected_result"),
                    "raw_available": bool(raw),
                    "evidence_sources": [
                        str(case_dir / "failed.json"),
                        str(case_dir / "raw.json"),
                    ],
                }
            )
            continue
        record = _read_json(record_path) or {}
        result = record.get("result")
        if isinstance(result, list):
            score = _safe_float(result[0]) if result else None
            details = (
                result[1]
                if len(result) > 1 and isinstance(result[1], dict)
                else {}
            )
        elif isinstance(result, dict):
            score = _safe_float(result.get("final_score"))
            details = result
        else:
            score = None
            details = {}

        messages = (record.get("case_input") or {}).get("messages", [])
        query = (
            str(messages[0].get("content") or "")
            if messages and isinstance(messages[0], dict)
            else ""
        )
        trajectory_data = _read_json(case_dir / "trajectory.json") or {}
        trajectory = (
            trajectory_data.get("trajectory", [])
            if isinstance(trajectory_data, dict)
            else trajectory_data
        )
        if not isinstance(trajectory, list):
            trajectory = []
        criteria = _normalize_criteria(details.get("criteria", {}))
        raw = _read_json(case_dir / "raw.json") or {}
        extra = raw.get("extra_info", {}) if isinstance(raw, dict) else {}
        status = "failed" if (case_dir / "failed.json").exists() else "completed"
        if score is None:
            status = "failed" if status != "completed" else "unscored"

        agent_output = _extract_final_reply(trajectory)
        interruption = _detect_flow_interruption(trajectory)
        flow_interruption = bool(interruption)
        flow_interruption_detail: dict[str, Any] = {}
        if flow_interruption:
            flow_interruption_detail = {
                **(interruption or {}),
                "has_final_answer_in_agent_output": _has_final_answer(
                    agent_output
                ),
            }

        cases.append(
            {
                "case_id": str(record.get("case_id") or case_dir.name),
                "request_id": str(record.get("case_id") or case_dir.name),
                "query": query,
                "status": status,
                "score": score,
                "agent_output": agent_output,
                "final_reply": agent_output,
                "error_message": "",
                "stop_reason": "",
                "trajectory_path": str(case_dir / "trajectory.json"),
                "trajectory_summary": _trajectory_summary(trajectory),
                "flow_interruption": flow_interruption,
                "flow_interruption_detail": flow_interruption_detail,
                "criteria": criteria,
                "expected_result_summary": extra.get("expected_result"),
                "raw_available": bool(raw),
                "evidence_sources": [
                    str(record_path),
                    str(case_dir / "trajectory.json"),
                    str(case_dir / "raw.json"),
                ],
            }
        )

    full_score_value, bad_threshold = _detect_score_thresholds(
        {},
        [
            case.get("score")
            for case in cases
            if case.get("score") is not None
            and str(case.get("status") or "").strip() != "failed"
        ],
    )
    return {
        "source_format": "case-json",
        "eval_dir": str(eval_dir),
        "cases": cases,
        "summary": {},
        "summary_metrics": {},
        "summary_metrics_excluding_interruption": _case_metrics(
            [case for case in cases if not case.get("flow_interruption")],
            full_score_value,
            bad_threshold,
        ),
        "flow_interruption_summary": _flow_interruption_summary(
            cases, full_score_value, bad_threshold
        ),
        "data_quality": {
            "review_xlsx_available": (eval_dir / "review.xlsx").exists(),
            "raw_json_available": any(
                (Path(case["evidence_sources"][-1])).exists() for case in cases
            ),
            "trajectory_available": any(
                Path(case["trajectory_path"]).exists() for case in cases
            ),
            "summary_csv_available": False,
            "business_annotation_available": any(
                bool(case.get("expected_result_summary")) for case in cases
            ),
        },
    }


def _load_eval_result(case_dir: Path) -> dict[str, Any]:
    value = _read_json(case_dir / "eval_result.json")
    return value if isinstance(value, dict) else {}


def _discover_evaluators(headers: list[str]) -> list[str]:
    names: set[str] = set()
    for header in headers:
        if header.endswith("_score"):
            name = header[: -len("_score")]
        elif header.endswith("_explanation"):
            name = header[: -len("_explanation")]
        else:
            continue
        if name and name != "total":
            names.add(name)
    return sorted(names)


def _load_csv_source(eval_dir: Path) -> dict[str, Any]:
    csv_path = eval_dir / "所有数据.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"所有数据.csv 不存在: {csv_path}")
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = [str(header or "") for header in (reader.fieldnames or [])]
        for row in reader:
            rows.append({str(k or ""): str(v or "") for k, v in row.items()})

    evaluator_names = _discover_evaluators(headers)
    cases: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        request_id = str(row.get("request_id") or f"case_{index + 1:04d}")
        case_dir = eval_dir / "cases" / request_id
        eval_result = _load_eval_result(case_dir)
        result_obj = eval_result.get("result", {})
        if not isinstance(result_obj, dict):
            result_obj = {}
        score = _safe_float(row.get("total_score"))
        if score is None:
            score = _safe_float(result_obj.get("final_score"))

        trajectory_path = case_dir / "trajectory.json"
        trajectory_source = "cases"
        trajectory_data = _read_json(trajectory_path)
        if trajectory_data is None:
            trajectory_source = "csv"
            trajectory_data = _parse_json_text(row.get("trajectory"))
        trajectory, trajectory_status = _load_trajectory(trajectory_data)

        criteria: dict[str, dict[str, Any]] = {}
        for evaluator_name in evaluator_names:
            score_value = row.get(f"{evaluator_name}_score", "")
            explanation_value = row.get(f"{evaluator_name}_explanation", "")
            evaluator = _extract_evaluator(
                evaluator_name,
                score_value,
                explanation_value,
            )
            evaluator.update(
                {
                    "weight": 1.0,
                    "explain": str(explanation_value or ""),
                }
            )
            criteria[evaluator_name] = evaluator

        # If the CSV has no evaluator columns, recover criteria from eval_result.
        if not criteria:
            criteria = _normalize_criteria(
                result_obj.get("criteria", {}),
            )

        status = str(row.get("status") or "").strip() or (
            "failed" if score is None else "completed"
        )
        if status not in {"completed", "failed", "unscored"}:
            status = "failed" if score is None else "completed"
        error_message = str(row.get("error_message") or "")
        if error_message and status == "completed":
            status = "failed"

        interruption = _detect_flow_interruption(trajectory)
        flow_interruption = bool(interruption)
        flow_interruption_detail: dict[str, Any] = {}
        if flow_interruption:
            flow_interruption_detail = {
                **(interruption or {}),
                "has_final_answer_in_agent_output": _has_final_answer(
                    row.get("agent_output")
                ),
            }

        cases.append(
            {
                "case_id": request_id,
                "request_id": request_id,
                "query": str(row.get("query") or ""),
                "status": status,
                "score": score,
                "agent_output": str(row.get("agent_output") or ""),
                "final_reply": _extract_final_reply(trajectory)
                or str(row.get("agent_output") or ""),
                "error_message": error_message,
                "error_attribution": str(row.get("error_attribution") or ""),
                "stop_reason": "",
                "trajectory_path": str(trajectory_path)
                if trajectory_path.exists()
                else "",
                "trajectory_source": trajectory_source,
                "trajectory_parse_status": trajectory_status,
                "_trajectory_data": trajectory if not trajectory_path.exists() else None,
                "trajectory_summary": _trajectory_summary(trajectory),
                "flow_interruption": flow_interruption,
                "flow_interruption_detail": flow_interruption_detail,
                "criteria": criteria,
                "raw_available": False,
                "row_metrics": {
                    key: _safe_float(value)
                    for key, value in row.items()
                    if key
                    in {
                        "步数（steps）",
                        "轮次数（rounds）",
                        "工具调用次数（tool_calls）",
                        "工具返回次数（tool_results）",
                        "总时长(端到端,ms)（total_duration_ms）",
                        "首步时长(ms)（first_step_time_ms）",
                        "query前输入token数（before_query_total_tokens）",
                        "输出token数（total_output_tokens）",
                        "总token数（after_response_total_tokens）",
                    }
                },
                "evidence_sources": [
                    str(csv_path),
                    str(trajectory_path) if trajectory_path.exists() else "CSV:trajectory",
                    str(case_dir / "eval_result.json")
                    if (case_dir / "eval_result.json").exists()
                    else "",
                ],
            }
        )

    summary = _read_summary_csv(eval_dir / "汇总指标.csv")
    run_metadata = {
        **summary.get("run_metadata", {}),
        **summary.get("overall_stats", {}),
    }
    full_score_value, bad_threshold = _detect_score_thresholds(
        summary,
        [
            case.get("score")
            for case in cases
            if case.get("score") is not None
            and str(case.get("status") or "").strip() != "failed"
        ],
    )
    return {
        "source_format": "csv-export",
        "eval_dir": str(eval_dir),
        "cases": cases,
        "summary": summary,
        "summary_metrics": _summary_metrics(
            summary,
            rows,
            full_score_value=full_score_value,
            bad_threshold=bad_threshold,
        ),
        "summary_metrics_excluding_interruption": _summary_metrics(
            summary,
            rows,
            exclude_ids={
                str(case.get("request_id"))
                for case in cases
                if case.get("flow_interruption")
            },
            full_score_value=full_score_value,
            bad_threshold=bad_threshold,
        ),
        "flow_interruption_summary": _flow_interruption_summary(
            cases, full_score_value, bad_threshold
        ),
        "run_metadata": run_metadata,
        "evaluator_names": evaluator_names,
        "data_quality": {
            "review_xlsx_available": (eval_dir / "review.xlsx").exists(),
            "raw_json_available": False,
            "trajectory_available": any(
                case["trajectory_parse_status"] == "parsed" for case in cases
            ),
            "summary_csv_available": summary.get("available", False),
            "evaluator_result_available": any(bool(case["criteria"]) for case in cases),
            "business_annotation_available": False,
        },
    }


def detect_input_format(eval_dir: Path) -> str:
    cases_dir = eval_dir / "cases"
    if cases_dir.is_dir() and any(
        path.is_dir() and (path / "record.json").exists()
        for path in cases_dir.iterdir()
    ):
        return "case-json"
    if (eval_dir / "所有数据.csv").exists():
        return "csv-export"
    raise ValueError(
        f"无法识别评测目录格式：需要 cases/*/record.json 或 所有数据.csv：{eval_dir}"
    )


def _write_yaml_compat(path: Path, source: dict[str, Any]) -> None:
    """Write the small config subset used by legacy first-skill scripts."""
    metadata = source.get("run_metadata", {}) or {}
    model = metadata.get("Model") or metadata.get("model") or ""
    dataset = metadata.get("Dataset") or metadata.get("dataset") or ""
    agent_type = metadata.get("Agent Type") or metadata.get("agent_type") or ""
    content = "\n".join(
        [
            "batch:",
            f"  task_name: {json.dumps(str(metadata.get('Run Name') or dataset), ensure_ascii=False)}",
            f"  input_jsonl: {json.dumps(str(dataset), ensure_ascii=False)}",
            "xiaoaiclaw:",
            f"  base_model: {json.dumps(str(model), ensure_ascii=False)}",
            f"  agent_type: {json.dumps(str(agent_type), ensure_ascii=False)}",
            "eval:",
            "  eval_metrics: []",
            "",
        ]
    )
    path.write_text(content, encoding="utf-8")


def _make_compat_tree(
    normalized: dict[str, Any],
    eval_dir: Path,
    compat_dir: Path,
) -> Path:
    compat_dir.mkdir(parents=True, exist_ok=True)
    marker = compat_dir / ".generated-by-input-adapter"
    marker.write_text("analyze-xiaoaiclaw-eval-results\n", encoding="utf-8")
    cases_root = compat_dir / "cases"
    cases_root.mkdir(parents=True, exist_ok=True)

    for case in normalized.get("cases", []):
        case_id = str(case.get("case_id"))
        case_dir = cases_root / case_id
        case_dir.mkdir(parents=True, exist_ok=True)

        source_trajectory_text = str(case.get("trajectory_path") or "").strip()
        source_trajectory = (
            Path(source_trajectory_text) if source_trajectory_text else None
        )
        target_trajectory = case_dir / "trajectory.json"
        if target_trajectory.exists() or target_trajectory.is_symlink():
            target_trajectory.unlink()
        if source_trajectory is not None and source_trajectory.is_file():
            try:
                target_trajectory.symlink_to(source_trajectory)
            except OSError:
                shutil.copy2(source_trajectory, target_trajectory)
        else:
            trajectory = case.get("_trajectory_data") or []
            # The canonical persisted object keeps trajectory_summary but not
            # the full payload.  CSV-only fallback rows are materialized here.
            _write_json(
                target_trajectory,
                {"case_id": case_id, "trajectory": trajectory},
            )

        score = case.get("score")
        criteria: dict[str, Any] = {}
        for name, evaluator in (case.get("criteria") or {}).items():
            if not isinstance(evaluator, dict):
                evaluator = {}
            criteria[name] = {
                "score": evaluator.get("score"),
                "explain": evaluator.get("explain")
                or evaluator.get("raw_explanation")
                or evaluator.get("reasoning", ""),
                "weight": evaluator.get("weight", 1.0),
                "violations": evaluator.get("violations", []),
                "metrics": evaluator.get("metrics", {}),
            }

        record = {
            "case_id": case_id,
            "run_id": case_id,
            "status": case.get("status", ""),
            "errorMessage": case.get("error_message", ""),
            "case_input": {
                "messages": [
                    {"role": "user", "content": str(case.get("query") or "")}
                ],
                "extra_info": {},
            },
            "result": [
                score,
                {
                    "criteria": criteria,
                    "final_score": score,
                },
            ],
        }
        _write_json(case_dir / "record.json", record)
        _write_json(
            case_dir / "raw.json",
            {
                "request_id": case_id,
                "extra_info": {},
                "adapter_note": "CSV export has no raw.json/business annotation.",
            },
        )

    _write_yaml_compat(compat_dir / "config.yaml", normalized)
    return compat_dir


def normalize(
    eval_dir: str | Path,
    output_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    compat_dir: str | Path | None = None,
    create_compat: bool = True,
) -> dict[str, Any]:
    eval_path = Path(eval_dir).expanduser().resolve()
    if not eval_path.is_dir():
        raise FileNotFoundError(f"评测目录不存在: {eval_path}")

    source_format = detect_input_format(eval_path)
    if source_format == "case-json":
        normalized = _load_case_json_source(eval_path)
        normalized.setdefault("summary_metrics", {})
        normalized.setdefault("run_metadata", {})
        analysis_root = eval_path
    else:
        normalized = _load_csv_source(eval_path)
        if create_compat:
            target = (
                Path(compat_dir).expanduser().resolve()
                if compat_dir
                else eval_path / ".analysis_compat"
            )
            compat_eval_dir = _make_compat_tree(normalized, eval_path, target)
            normalized["compat_eval_dir"] = str(compat_eval_dir)
            # All downstream first-skill scripts expect a cases/<case_id>
            # tree.  Point analysis_root at the generated tree rather than
            # the original CSV directory; the latter intentionally remains
            # immutable and has no native case records.
            analysis_root = compat_eval_dir
        else:
            # --no-compat is useful when only normalized_eval.json is needed.
            # Keep the source directory visible in the manifest in that
            # explicit mode, but do not pretend it is compatible with the
            # trajectory/statistics scripts.
            analysis_root = eval_path

    normalized["adapter_version"] = "1.0.0"
    normalized["analysis_root"] = str(analysis_root)
    normalized["normalized_at"] = datetime.now().astimezone().isoformat()
    normalized["case_count"] = len(normalized.get("cases", []))
    normalized["data_quality"] = {
        **(normalized.get("data_quality") or {}),
        "review_xlsx_available": (eval_path / "review.xlsx").exists(),
    }

    normalized_path = (
        Path(output_path).expanduser().resolve()
        if output_path
        else eval_path / "normalized_eval.json"
    )
    manifest = {
        "adapter_version": normalized["adapter_version"],
        "source_format": source_format,
        "eval_dir": str(eval_path),
        "analysis_root": str(analysis_root),
        "compat_eval_dir": normalized.get("compat_eval_dir"),
        "normalized_eval": str(normalized_path),
        "case_count": normalized["case_count"],
        "data_quality": normalized["data_quality"],
        "summary_metrics": normalized.get("summary_metrics", {}),
        "summary_metrics_excluding_interruption": normalized.get(
            "summary_metrics_excluding_interruption", {}
        ),
        "flow_interruption_summary": normalized.get(
            "flow_interruption_summary", {}
        ),
    }
    manifest_file = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path
        else eval_path / "analysis_manifest.json"
    )
    # Do not persist full embedded trajectories in normalized_eval.json.  They
    # can be tens of megabytes; the compatibility tree keeps them in the
    # per-case trajectory.json files when no external file exists.
    persisted = dict(normalized)
    persisted["cases"] = [
        {key: value for key, value in case.items() if not key.startswith("_")}
        for case in normalized.get("cases", [])
    ]
    _write_json(normalized_path, persisted)
    _write_json(manifest_file, manifest)
    return {
        "normalized_eval": str(normalized_path),
        "manifest": str(manifest_file),
        **manifest,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Normalize native case-json and CSV IoT evaluation directories."
    )
    parser.add_argument("eval_dir")
    parser.add_argument("--output", default=None)
    parser.add_argument("--manifest", default=None)
    parser.add_argument(
        "--compat-dir",
        default=None,
        help="Generated compatibility tree for legacy first-skill scripts.",
    )
    parser.add_argument(
        "--no-compat",
        action="store_true",
        help="Only write normalized_eval.json and manifest.",
    )
    args = parser.parse_args()
    try:
        result = normalize(
            args.eval_dir,
            output_path=args.output,
            manifest_path=args.manifest,
            compat_dir=args.compat_dir,
            create_compat=not args.no_compat,
        )
    except Exception as exc:
        print(f"输入适配失败: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
