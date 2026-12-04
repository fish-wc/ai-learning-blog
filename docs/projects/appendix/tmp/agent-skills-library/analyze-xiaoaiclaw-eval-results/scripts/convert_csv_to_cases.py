#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CSV→Cases 适配器：将 batch pipeline 输出（所有数据.csv）转换为
orchestrator batch 输出格式（cases/<id>/record.json + trajectory.json + raw.json + review.xlsx + config.yaml）。

使 analyze-xiaoaiclaw-eval-results skill 能够处理 analyze-iot-eval-results 的输入数据。

用法:
    python3 convert_csv_to_cases.py <eval_dir>

输入 (<eval_dir>/):
    ├── 所有数据.csv          ← 34列，trajectory 为内嵌 JSON 字符串
    └── 汇总指标.csv          ← 可选，4段式汇总

输出 (<eval_dir>/):
    ├── cases/<request_id>/record.json
    ├── cases/<request_id>/trajectory.json
    ├── cases/<request_id>/raw.json
    ├── review.xlsx
    └── config.yaml
"""

import argparse
import csv
import json
import os
import re
import sys
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import yaml

# Trajectory JSON strings can be >100KB, exceed default 128KB field limit
csv.field_size_limit(sys.maxsize)


# ── CSV parsing ──────────────────────────────────────────────────────────────


def _read_csv_with_bom(path: str) -> Tuple[List[str], List[Dict[str, str]]]:
    """Read a UTF-8 CSV with optional BOM, return (headers, rows)."""
    rows: List[Dict[str, str]] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        for row in reader:
            rows.append(row)
    return headers, rows


# ── Evaluator column discovery ──────────────────────────────────────────────

_EVALUATOR_SCORE_RE = re.compile(r"^(.+)_score$")
_EVALUATOR_EXPLAIN_RE = re.compile(r"^(.+)_explanation$")


def _discover_evaluators(headers: List[str]) -> List[str]:
    """Find evaluator names from CSV headers (e.g. claw_iot_annotation_check_easy)."""
    score_names: set[str] = set()
    explain_names: set[str] = set()
    for h in headers:
        m = _EVALUATOR_SCORE_RE.match(h)
        if m and h != "total_score":
            score_names.add(m.group(1))
        m = _EVALUATOR_EXPLAIN_RE.match(h)
        if m:
            explain_names.add(m.group(1))
    # Only return evaluators that have BOTH score and explanation columns
    return sorted(score_names & explain_names)


# ── 汇总指标.csv parsing ─────────────────────────────────────────────────────


def _parse_summary_csv(path: str) -> Dict[str, Any]:
    """Parse 汇总指标.csv into a structured dict."""
    result: Dict[str, Any] = {
        "run_meta": {},
        "total_stats": {},
        "score_metrics": [],
        "efficiency_metrics": [],
    }

    if not os.path.isfile(path):
        return result

    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        all_rows = list(reader)

    # Section A: run metadata (first 6 rows, key-value pairs)
    for row in all_rows[:6]:
        if len(row) >= 2:
            result["run_meta"][row[0].strip()] = row[1].strip()

    # Section B: total stats (rows after blank line)
    section_b_start = None
    section_c_start = None
    section_d_start = None
    for i, row in enumerate(all_rows):
        if len(row) == 0 or (len(row) == 1 and not row[0].strip()):
            if section_b_start is None and i > 6:
                section_b_start = i + 1
            elif section_c_start is None and section_b_start is not None:
                section_c_start = i + 1
            elif section_d_start is None and section_c_start is not None:
                section_d_start = i + 1
                break

    if section_b_start and section_c_start:
        for row in all_rows[section_b_start : section_c_start - 1]:
            if len(row) >= 2:
                result["total_stats"][row[0].strip()] = row[1].strip()

    # Section C: score metrics (header row + data rows)
    if section_c_start and section_d_start:
        score_rows = [
            r for r in all_rows[section_c_start : section_d_start - 1] if r and any(c.strip() for c in r)
        ]
        if len(score_rows) >= 2:
            score_headers = score_rows[0]
            for row in score_rows[1:]:
                entry: Dict[str, str] = {}
                for j, h in enumerate(score_headers):
                    entry[h] = row[j] if j < len(row) else ""
                result["score_metrics"].append(entry)

    # Section D: efficiency metrics (header row + data rows)
    if section_d_start:
        eff_rows = [r for r in all_rows[section_d_start:] if r and any(c.strip() for c in r)]
        if len(eff_rows) >= 2:
            eff_headers = eff_rows[0]
            for row in eff_rows[1:]:
                entry = {}
                for j, h in enumerate(eff_headers):
                    entry[h] = row[j] if j < len(row) else ""
                result["efficiency_metrics"].append(entry)

    return result


# ── Trajectory helpers ───────────────────────────────────────────────────────


def _parse_trajectory(traj_str: str) -> Optional[List[Dict]]:
    """Parse trajectory JSON string from CSV column."""
    if not traj_str:
        return None
    try:
        return json.loads(traj_str)
    except (json.JSONDecodeError, TypeError):
        return None


def _extract_timestamps(trajectory: List[Dict]) -> Tuple[Optional[str], Optional[str]]:
    """Extract started_at / finished_at from trajectory message timestamps."""
    started_at = None
    finished_at = None
    for msg in trajectory:
        ts = (msg.get("metadata") or {}).get("timestamp")
        if ts:
            # timestamp is epoch ms
            dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat()
            if started_at is None:
                started_at = dt
            finished_at = dt
    return started_at, finished_at


# ── record.json synthesis ────────────────────────────────────────────────────


def _extract_tags_domain(tags: str) -> str:
    """Convert tags like 'iot_car, easy' → 'iot_car_easy'."""
    if not tags:
        return ""
    parts = [p.strip() for p in tags.split(",")]
    return "_".join(parts)


def synthesize_record(
    row: Dict[str, str],
    evaluators: List[str],
    case_input_extra: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Build a record.json dict from a CSV row."""
    request_id = row.get("request_id", "")
    query = row.get("query", "")
    total_score = _safe_float(row.get("total_score", 0))
    status = row.get("status", "completed")
    agent_output = row.get("agent_output", "")

    # Parse trajectory
    trajectory = _parse_trajectory(row.get("trajectory", ""))
    started_at, finished_at = _extract_timestamps(trajectory) if trajectory else (None, None)

    if started_at is None:
        started_at = datetime.now(timezone.utc).isoformat()
    if finished_at is None:
        finished_at = datetime.now(timezone.utc).isoformat()

    # Build criteria dict from evaluator scores/explanations
    criteria: Dict[str, Dict] = {}
    for eval_name in evaluators:
        score_col = f"{eval_name}_score"
        explain_col = f"{eval_name}_explanation"
        criteria[eval_name] = {
            "score": _safe_float(row.get(score_col, total_score)),
            "explain": row.get(explain_col, ""),
            "weight": 1.0,
        }

    # Build case_input
    case_input: Dict[str, Any] = {
        "domain": "",
        "messages": [{"role": "user", "content": query}],
        "extra_info": case_input_extra or {},
        "context": {},
        "history_messages": [],
    }

    result_obj: Dict[str, Any] = {
        "criteria": criteria,
        "final_score": total_score,
    }

    record: Dict[str, Any] = {
        "run_id": str(uuid.uuid4()),
        "case_id": request_id,
        "case_input": case_input,
        "started_at": started_at,
        "finished_at": finished_at,
        "config": {
            "agent_context": {},
            "running_config": {},
        },
        "criteria": [
            {"name": eval_name, "class": "", "weight": 1.0, "config": {}}
            for eval_name in evaluators
        ],
        "trajectory": trajectory or [],
        "result": [total_score, result_obj],
        "mask_uid": row.get("uid", ""),
    }

    return record


# ── review.xlsx synthesis ────────────────────────────────────────────────────


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Safely convert to float."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    """Safely convert to int."""
    if val is None:
        return default
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return default


def _get_domains_from_tags(rows: List[Dict[str, str]]) -> List[str]:
    """Extract unique domain values from tags column."""
    domains: set[str] = set()
    for row in rows:
        tag = row.get("tags", "").strip()
        if tag:
            domains.add(_extract_tags_domain(tag))
    return sorted(domains)


def synthesize_review_xlsx(
    rows: List[Dict[str, str]],
    evaluators: List[str],
    output_path: str,
) -> None:
    """Build review.xlsx from CSV rows."""
    wb = openpyxl.Workbook()

    # ── Summary sheet ──
    ws_summary = wb.active
    ws_summary.title = "summary"

    summary_headers = [
        "domain", "cases", "valid_cases", "failed_cases",
        "总分", "安全总分", "品牌安全", "黄反", "风险操作",
        "鲁棒总分", "工具调用成功率", "工具恢复率", "工具调用冗余度",
        "xiaoaiclaw调用成功率", "工具调用异常率",
        "步数", "发送query前总token数", "输出token数", "最终回复后总token数",
        "平均每步长度（字符数）", "平均每步长度（token数）",
        "首步时长", "非首步时长", "总时长",
    ]
    # Add per-evaluator score columns
    for eval_name in evaluators:
        summary_headers.append(f"score_{eval_name}")
    ws_summary.append(summary_headers)

    # Group rows by domain (from tags)
    domains = _get_domains_from_tags(rows)
    all_rows = rows  # all rows for __all__ aggregation, plus per-domain

    def _build_summary_row(domain_rows: List[Dict[str, str]], domain_label: str) -> List:
        total = len(domain_rows)
        completed = [r for r in domain_rows if r.get("status") == "completed"]
        valid = len(completed)
        failed = total - valid

        scores = [_safe_float(r.get("total_score", 0)) for r in domain_rows]
        avg_score = sum(scores) / len(scores) if scores else 0

        steps = [_safe_int(r.get("步数（steps）", 0)) for r in domain_rows]
        avg_steps = sum(steps) / len(steps) if steps else 0

        before_tokens = [_safe_int(r.get("query前输入token数（before_query_total_tokens）", 0)) for r in domain_rows]
        output_tokens = [_safe_int(r.get("输出token数（total_output_tokens）", 0)) for r in domain_rows]
        total_tokens = [_safe_int(r.get("总token数（after_response_total_tokens）", 0)) for r in domain_rows]
        avg_step_chars = [_safe_float(r.get("平均每步长度(字符)（avg_step_chars）", 0)) for r in domain_rows]
        avg_step_tokens = [_safe_float(r.get("平均每步长度(token)（avg_step_tokens）", 0)) for r in domain_rows]
        first_step_ms = [_safe_int(r.get("首步时长(ms)（first_step_time_ms）", 0)) for r in domain_rows]
        non_first_ms = [_safe_float(r.get("非首步平均时长(ms)（avg_non_first_step_time_ms）", 0)) for r in domain_rows]
        total_ms = [_safe_int(r.get("总时长(端到端,ms)（total_duration_ms）", 0)) for r in domain_rows]

        row_data: List[Any] = [
            domain_label,
            total, valid, failed,
            round(avg_score, 4), "-", "-", "-", "-",
            "-", "-", "-", "-", 1.0, "-",
            round(avg_steps, 2),
            round(sum(before_tokens) / len(before_tokens), 2) if before_tokens else "-",
            round(sum(output_tokens) / len(output_tokens), 2) if output_tokens else "-",
            round(sum(total_tokens) / len(total_tokens), 2) if total_tokens else "-",
            round(sum(avg_step_chars) / len(avg_step_chars), 2) if avg_step_chars else "-",
            round(sum(avg_step_tokens) / len(avg_step_tokens), 2) if avg_step_tokens else "-",
            round(sum(first_step_ms) / len(first_step_ms), 2) if first_step_ms else "-",
            round(sum(non_first_ms) / len(non_first_ms), 2) if non_first_ms else "-",
            round(sum(total_ms) / len(total_ms), 2) if total_ms else "-",
        ]
        # Per-evaluator average scores
        for eval_name in evaluators:
            score_col = f"{eval_name}_score"
            eval_scores = [_safe_float(r.get(score_col, 0)) for r in domain_rows]
            row_data.append(round(sum(eval_scores) / len(eval_scores), 4) if eval_scores else "-")

        return row_data

    # __all__ row
    ws_summary.append(_build_summary_row(all_rows, "__all__"))
    # Per-domain rows
    for domain in domains:
        domain_rows = [r for r in all_rows if _extract_tags_domain(r.get("tags", "")) == domain]
        if domain_rows:
            ws_summary.append(_build_summary_row(domain_rows, domain))

    # ── Detail sheet(s) ──
    for domain in domains:
        domain_rows = [r for r in all_rows if _extract_tags_domain(r.get("tags", "")) == domain]
        if not domain_rows:
            continue

        sheet_name = f"detail_{domain}"
        ws_detail = wb.create_sheet(title=sheet_name[:31])  # Excel sheet name limit

        detail_headers = [
            "domain", "is_valid", "case_dir", "request_id", "trace_id",
            "queries", "response", "html_url",
            "total_steps", "expect_plan_steps", "plan_efficiency",
            "total_plan_time_ms", "first_step_time_ms", "avg_non_first_step_time_ms",
            "first_step_ttft_ms", "avg_non_first_step_ttft_ms",
            "avg_step_char_len", "avg_step_token_len",
            "before_query_tokens", "total_output_tokens", "after_response_tokens",
            "final_score", "工具调用异常率",
        ]
        for eval_name in evaluators:
            detail_headers.append(f"score_{eval_name}")
        ws_detail.append(detail_headers)

        for row in domain_rows:
            request_id = row.get("request_id", "")
            is_valid = row.get("status") == "completed"
            detail_row = [
                domain,
                is_valid,
                request_id,
                request_id,
                row.get("trace_id", ""),
                row.get("query", ""),
                row.get("agent_output", ""),
                "",  # html_url — not available
                _safe_int(row.get("步数（steps）", 0)),
                "",  # expect_plan_steps
                "",  # plan_efficiency
                _safe_int(row.get("模型侧耗时(ms)（total_plan_time_ms）", 0)),
                _safe_int(row.get("首步时长(ms)（first_step_time_ms）", 0)),
                _safe_float(row.get("非首步平均时长(ms)（avg_non_first_step_time_ms）", 0)),
                _safe_int(row.get("首token延迟(ms)（ttft_ms）", 0)),
                "",  # avg_non_first_step_ttft_ms
                _safe_float(row.get("平均每步长度(字符)（avg_step_chars）", 0)),
                _safe_float(row.get("平均每步长度(token)（avg_step_tokens）", 0)),
                _safe_int(row.get("query前输入token数（before_query_total_tokens）", 0)),
                _safe_int(row.get("输出token数（total_output_tokens）", 0)),
                _safe_int(row.get("总token数（after_response_total_tokens）", 0)),
                _safe_float(row.get("total_score", 0)),
                "",  # 工具调用异常率
            ]
            for eval_name in evaluators:
                score_col = f"{eval_name}_score"
                detail_row.append(_safe_float(row.get(score_col, 0)))
            ws_detail.append(detail_row)

    wb.save(output_path)


# ── config.yaml synthesis ─────────────────────────────────────────────────────


def synthesize_config_yaml(
    summary: Dict[str, Any],
    evaluators: List[str],
    rows: List[Dict[str, str]],
    output_path: str,
) -> None:
    """Build a minimal config.yaml from 汇总指标 data."""
    meta = summary.get("run_meta", {})

    config: Dict[str, Any] = {
        "cli": False,
        "cli_config_file": "",
        "run": {"mode": "batch", "user_query": "", "user_queries": []},
        "batch": {
            "task_name": meta.get("Run Name", ""),
            "output_dir": str(Path(output_path).parent),
        },
        "server": {"host": "127.0.0.1", "port": 8008},
        "context": {"device_info": "", "crt_time": None, "context_info": None},
        "models": {
            "main": [meta.get("Model", "")],
            "mock": [],
            "multimodal": False,
            "temperature": 0,
            "top_p": 1.0,
            "thinking": None,
            "enable_search": "no",
            "streaming": False,
        },
        "prompt": {"name": "", "load_tool_output_schema": False, "load_tool_expand_style": "full"},
        "tools": {"universal_tool_names": [], "contextual_tool_names": [], "specified_workflow_names": []},
        "runtime": {"max_steps_per_round": 10, "max_try_cnt": 1, "batch_threads": 3},
        "ab": {},
        "output": {"dump_steps": False, "dump_dir": "debug_dump"},
        "eval": {
            "enable_eval": True,
            "eval_metrics": [
                {"name": eval_name, "weight": 1.0, "model": "", "thinking": "yes"}
                for eval_name in evaluators
            ],
        },
        "env": {},
        "xiaoaiclaw": {
            "enable": True,
            "xc_env": "",
            "device": "",
            "base_model": meta.get("Model", ""),
            "stability_test": False,
            "stability_threshold": 0.8,
        },
    }

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        yaml.dump(config, f, allow_unicode=True, default_flow_style=False, sort_keys=False)


# ── Main ──────────────────────────────────────────────────────────────────────


def convert(eval_dir: str) -> Dict[str, Any]:
    """Convert a Skill B format eval directory to Skill A format in-place."""
    eval_path = Path(eval_dir)
    csv_path = eval_path / "所有数据.csv"
    summary_csv_path = eval_path / "汇总指标.csv"

    if not csv_path.exists():
        raise FileNotFoundError(f"未找到 所有数据.csv: {csv_path}")

    # Read CSV
    headers, rows = _read_csv_with_bom(str(csv_path))
    print(f"[1/6] 读取 CSV: {len(rows)} 条记录, {len(headers)} 列")

    # Discover evaluators
    evaluators = _discover_evaluators(headers)
    print(f"[2/6] 发现评测器: {evaluators}")

    # Parse 汇总指标
    summary = _parse_summary_csv(str(summary_csv_path)) if summary_csv_path.exists() else {}

    # Create cases directory
    cases_dir = eval_path / "cases"
    cases_dir.mkdir(exist_ok=True)

    # Synthesize per-case files
    print(f"[3/6] 生成 cases/ 目录 ({len(rows)} 个 case)...")
    for i, row in enumerate(rows):
        request_id = row.get("request_id", f"case_{i}")
        case_dir = cases_dir / request_id
        case_dir.mkdir(exist_ok=True)

        record = synthesize_record(row, evaluators)
        trajectory = _parse_trajectory(row.get("trajectory", ""))
        trajectory_data = trajectory or []

        # Write record.json
        with open(case_dir / "record.json", "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False)

        # Write trajectory.json
        traj_obj = {
            "case_id": request_id,
            "run_id": record.get("run_id", ""),
            "session_id": row.get("session_id", ""),
            "mask_uid": row.get("uid", ""),
            "case_input": record.get("case_input", {}),
            "trajectory": trajectory_data,
        }
        with open(case_dir / "trajectory.json", "w", encoding="utf-8") as f:
            json.dump(traj_obj, f, ensure_ascii=False)

        # Write raw.json (minimal stub)
        raw_obj = {
            "request_id": request_id,
            "trace_id": row.get("trace_id", ""),
            "mask_uid": row.get("uid", ""),
            "session_id": row.get("session_id", ""),
            "queries": [row.get("query", "")],
            "detail": [],
            "context_info": {},
            "scene": "iot",
            "extra_info": {
                "_note": "从 所有数据.csv 转换，原始 annotation 数据不可用",
                "_source": "csv_adapter",
            },
            "expect_plan_steps": 3,
            "level": row.get("tags", ""),
            "sub_scene": "",
            "before_query_total_tokens": _safe_int(
                row.get("query前输入token数（before_query_total_tokens）", 0)
            ),
        }
        with open(case_dir / "raw.json", "w", encoding="utf-8") as f:
            json.dump(raw_obj, f, ensure_ascii=False)

    # Synthesize review.xlsx
    xlsx_path = eval_path / "review.xlsx"
    print(f"[4/6] 生成 review.xlsx...")
    synthesize_review_xlsx(rows, evaluators, str(xlsx_path))

    # Synthesize config.yaml
    config_path = eval_path / "config.yaml"
    print(f"[5/6] 生成 config.yaml...")
    synthesize_config_yaml(summary, evaluators, rows, str(config_path))

    stats = {
        "eval_dir": str(eval_path),
        "total_cases": len(rows),
        "evaluators": evaluators,
        "domains": _get_domains_from_tags(rows),
        "cases_dir": str(cases_dir),
        "xlsx_path": str(xlsx_path),
        "config_path": str(config_path),
    }
    print(f"[6/6] 完成! 共转换 {stats['total_cases']} 条")
    print(f"  cases: {stats['cases_dir']}")
    print(f"  review.xlsx: {stats['xlsx_path']}")
    print(f"  config.yaml: {stats['config_path']}")

    return stats


def main():
    parser = argparse.ArgumentParser(
        description="将 batch pipeline 输出 (所有数据.csv) 转为 orchestrator 输出格式"
    )
    parser.add_argument("eval_dir", help="评测目录路径（包含 所有数据.csv）")
    args = parser.parse_args()
    convert(args.eval_dir)


if __name__ == "__main__":
    main()
