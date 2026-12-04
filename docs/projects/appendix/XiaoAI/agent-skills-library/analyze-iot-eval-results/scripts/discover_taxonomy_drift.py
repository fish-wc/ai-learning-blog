#!/usr/bin/env python3
"""Discover taxonomy drift in IoT eval results.

The script scans pre_extracted_data.json and/or 评测结果简表.csv to find raw
problem labels that are not covered by the taxonomy registry, cases that remain
under manual-review attribution, and categories that may be too broad.

Usage:
    python3 discover_taxonomy_drift.py <eval_dir>
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from taxonomy_registry import get_default_registry


def _safe_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct(num: int, den: int) -> float:
    return round(num / den * 100, 1) if den else 0.0


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def _extract_problem_tags_from_explanation(raw: str) -> List[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    outputs = data
    nested = data.get("data", {})
    if isinstance(nested, dict) and isinstance(nested.get("outputs"), dict):
        outputs = nested["outputs"]
    elif isinstance(data.get("outputs"), dict):
        outputs = data["outputs"]
    tags = outputs.get("problem_tags", []) if isinstance(outputs, dict) else []
    return [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []


def _extract_violations_from_text(raw: str) -> List[Dict[str, Any]]:
    """Best-effort extraction of violations from JSON or text explanation."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            outputs = data
            nested = data.get("data", {})
            if isinstance(nested, dict) and isinstance(nested.get("outputs"), dict):
                outputs = nested["outputs"]
            elif isinstance(data.get("outputs"), dict):
                outputs = data["outputs"]
            violations = outputs.get("violations", []) if isinstance(outputs, dict) else []
            return [v for v in violations if isinstance(v, dict)] if isinstance(violations, list) else []
    except Exception:
        pass

    match = re.search(r"违规分类[:\s]*\n", raw)
    if not match:
        return []
    start = match.end()
    if start >= len(raw) or raw[start] != "[":
        return []
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(raw)):
        char = raw[i]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                try:
                    arr = json.loads(raw[start:i + 1])
                    return [v for v in arr if isinstance(v, dict)] if isinstance(arr, list) else []
                except Exception:
                    return []
    return []


def _discover_evaluator_explanation_cols(fieldnames: Iterable[str]) -> List[str]:
    return [f for f in fieldnames if f.endswith("_explanation")]


def _scan_pre_extracted(data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Counter, Counter, Dict[str, List[Dict[str, str]]]]:
    raw_category_counts: Counter = Counter()
    raw_tag_counts: Counter = Counter()
    samples: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    cases = data.get("cases", []) or []
    for case in cases:
        if not isinstance(case, dict):
            continue
        request_id = str(case.get("request_id", ""))
        query = str(case.get("query", ""))
        for violation in case.get("violations", []) or []:
            if not isinstance(violation, dict):
                continue
            raw = str(violation.get("raw_category") or violation.get("category") or "").strip()
            if not raw:
                continue
            raw_category_counts[raw] += 1
            if len(samples[raw]) < 5:
                samples[raw].append({"request_id": request_id, "query": query[:120]})
    return cases, raw_category_counts, raw_tag_counts, samples


def _scan_simplified_csv(path: Path) -> Tuple[Counter, Counter, Dict[str, List[Dict[str, str]]]]:
    raw_category_counts: Counter = Counter()
    raw_tag_counts: Counter = Counter()
    samples: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    if not path.exists():
        return raw_category_counts, raw_tag_counts, samples
    csv.field_size_limit(sys.maxsize)
    with open(path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        exp_cols = _discover_evaluator_explanation_cols(reader.fieldnames or [])
        for row in reader:
            rid = row.get("request_id", "")
            query = row.get("query", "")[:120]
            for col in exp_cols:
                raw = row.get(col, "") or ""
                for violation in _extract_violations_from_text(raw):
                    cat = str(violation.get("raw_category") or violation.get("category") or "").strip()
                    if not cat:
                        continue
                    raw_category_counts[cat] += 1
                    if len(samples[cat]) < 5:
                        samples[cat].append({"request_id": rid, "query": query})
                for tag in _extract_problem_tags_from_explanation(raw):
                    raw_tag_counts[tag] += 1
                    if len(samples[tag]) < 5:
                        samples[tag].append({"request_id": rid, "query": query})
    return raw_category_counts, raw_tag_counts, samples


def _case_is_nonfull(case: Dict[str, Any]) -> bool:
    score = _safe_float(case.get("total_score"))
    status = case.get("status")
    return status == "failed" or score is None or score < 1.0


def analyze(eval_dir: Path) -> Dict[str, Any]:
    registry = get_default_registry()
    pre_path = eval_dir / "pre_extracted_data.json"
    simplified_path = eval_dir / "评测结果简表.csv"
    summary_path = eval_dir / "violation_summary.json"

    pre_data = _read_json(pre_path)
    summary_data = _read_json(summary_path)
    cases, raw_cat_counts, raw_tag_counts, samples = _scan_pre_extracted(pre_data)

    csv_cat_counts, csv_tag_counts, csv_samples = _scan_simplified_csv(simplified_path)
    raw_cat_counts.update(csv_cat_counts)
    raw_tag_counts.update(csv_tag_counts)
    for key, vals in csv_samples.items():
        samples[key].extend(vals)
        samples[key] = samples[key][:5]

    unknown_categories = []
    for raw, count in raw_cat_counts.most_common():
        if registry.is_unknown_violation_category(raw):
            unknown_categories.append({
                "raw_label": raw,
                "source": "violations.category",
                "count": count,
                "samples": samples.get(raw, [])[:5],
                "suggested_action": "新增 alias 到已有分类，或新增 candidate category",
            })

    unknown_problem_tags = []
    for raw, count in raw_tag_counts.most_common():
        if registry.is_unknown_problem_tag(raw):
            unknown_problem_tags.append({
                "raw_label": raw,
                "source": "problem_tags",
                "count": count,
                "samples": samples.get(raw, [])[:5],
                "suggested_action": "新增 problem_tags 映射，或新增 candidate category",
            })

    nonfull_cases = [c for c in cases if isinstance(c, dict) and _case_is_nonfull(c)]
    manual_review_cases = []
    for case in nonfull_cases:
        violations = case.get("violations", []) or []
        if not violations:
            continue
        if any(v.get("primary_category") == "待人工复核" for v in violations if isinstance(v, dict)):
            manual_review_cases.append({
                "request_id": case.get("request_id", ""),
                "query": str(case.get("query", ""))[:120],
                "score": case.get("total_score"),
                "raw_categories": [v.get("raw_category") or v.get("category") for v in violations if isinstance(v, dict)],
            })

    category_counts = Counter()
    if summary_data.get("violation_distribution"):
        for item in summary_data.get("violation_distribution", []):
            cat = item.get("category")
            if cat and cat != "满分-无违规":
                category_counts[cat] += int(item.get("count") or 0)
    else:
        for case in cases:
            for v in case.get("violations", []) or []:
                if isinstance(v, dict):
                    category_counts[registry.map_violation_category(v.get("raw_category") or v.get("category") or "")] += 1

    thresholds = registry.drift_thresholds
    wide_threshold = float(thresholds.get("wide_category_rate_warn", 0.30))
    total_nonfull = len(nonfull_cases)
    wide_categories = []
    for cat, count in category_counts.most_common():
        rate = count / total_nonfull if total_nonfull else 0
        if total_nonfull and rate >= wide_threshold:
            wide_categories.append({
                "category": cat,
                "category_label": registry.get_label(cat, cat),
                "count": count,
                "rate": round(rate, 3),
                "suggested_action": "检查是否分类过宽；如 root cause/owner/修复方案分叉，建议拆分",
            })

    unmapped_case_rate = len(manual_review_cases) / total_nonfull if total_nonfull else 0
    warn_rate = float(thresholds.get("unmapped_case_rate_warn", 0.05))

    return {
        "eval_dir": str(eval_dir),
        **registry.metadata(),
        "summary": {
            "total_cases": len(cases),
            "nonfull_cases": total_nonfull,
            "unknown_violation_category_count": len(unknown_categories),
            "unknown_problem_tag_count": len(unknown_problem_tags),
            "manual_review_case_count": len(manual_review_cases),
            "manual_review_case_rate": round(unmapped_case_rate, 4),
            "manual_review_rate_threshold": warn_rate,
            "needs_taxonomy_review": bool(unknown_categories or unknown_problem_tags or unmapped_case_rate > warn_rate or wide_categories),
        },
        "unknown_violation_categories": unknown_categories,
        "unknown_problem_tags": unknown_problem_tags,
        "manual_review_cases": manual_review_cases[:50],
        "wide_categories": wide_categories,
    }


def _sample_ids(samples: List[Dict[str, str]]) -> str:
    ids = [s.get("request_id", "") for s in samples if s.get("request_id")]
    return ", ".join(ids[:5]) or "-"


def render_markdown(report: Dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 分类体系漂移检测报告",
        "",
        f"评测目录：`{report.get('eval_dir', '')}`",
        f"taxonomy_version：`{report.get('taxonomy_version', '')}`",
        f"taxonomy_hash：`{report.get('taxonomy_hash', '')}`",
        "",
        "## 总览",
        "",
        "| 指标 | 数值 | 阈值/说明 | 状态 |",
        "|---|---:|---|---|",
        f"| 总 case 数 | {summary['total_cases']} | - | - |",
        f"| 非满分 case 数 | {summary['nonfull_cases']} | - | - |",
        f"| 未映射 violation category 数 | {summary['unknown_violation_category_count']} | 0 | {'❌' if summary['unknown_violation_category_count'] else '✅'} |",
        f"| 未映射 problem_tags 数 | {summary['unknown_problem_tag_count']} | 0 | {'❌' if summary['unknown_problem_tag_count'] else '✅'} |",
        f"| 待人工复核 case 数 | {summary['manual_review_case_count']} | - | {'⚠️' if summary['manual_review_case_count'] else '✅'} |",
        f"| 待人工复核占比 | {_pct(summary['manual_review_case_count'], summary['nonfull_cases'])}% | {summary['manual_review_rate_threshold'] * 100:.1f}% | {'❌' if summary['manual_review_case_rate'] > summary['manual_review_rate_threshold'] else '✅'} |",
        f"| 是否需要 taxonomy review | {'是' if summary['needs_taxonomy_review'] else '否'} | - | {'❌' if summary['needs_taxonomy_review'] else '✅'} |",
        "",
    ]

    lines.extend(["## 未映射 violation categories", ""])
    if report["unknown_violation_categories"]:
        lines.extend(["| raw label | case数 | 示例 request_id | 建议 |", "|---|---:|---|---|"])
        for item in report["unknown_violation_categories"]:
            lines.append(f"| `{item['raw_label']}` | {item['count']} | {_sample_ids(item.get('samples', []))} | {item['suggested_action']} |")
    else:
        lines.append("未发现。")
    lines.append("")

    lines.extend(["## 未映射 problem_tags", ""])
    if report["unknown_problem_tags"]:
        lines.extend(["| raw tag | case数 | 示例 request_id | 建议 |", "|---|---:|---|---|"])
        for item in report["unknown_problem_tags"]:
            lines.append(f"| `{item['raw_label']}` | {item['count']} | {_sample_ids(item.get('samples', []))} | {item['suggested_action']} |")
    else:
        lines.append("未发现。")
    lines.append("")

    lines.extend(["## 疑似过宽分类", ""])
    if report["wide_categories"]:
        lines.extend(["| 分类 | case数 | 非满分占比 | 建议 |", "|---|---:|---:|---|"])
        for item in report["wide_categories"]:
            lines.append(f"| `{item['category']}` / {item['category_label']} | {item['count']} | {item['rate'] * 100:.1f}% | {item['suggested_action']} |")
    else:
        lines.append("未发现。")
    lines.append("")

    lines.extend(["## 待人工复核 case 样例", ""])
    if report["manual_review_cases"]:
        lines.extend(["| request_id | 分数 | raw categories | query |", "|---|---:|---|---|"])
        for item in report["manual_review_cases"][:20]:
            cats = ", ".join(str(c) for c in item.get("raw_categories", []) if c)
            query = str(item.get("query", "")).replace("|", "\\|")
            lines.append(f"| {item.get('request_id', '')} | {item.get('score', '')} | `{cats}` | {query} |")
    else:
        lines.append("未发现。")
    lines.append("")
    return "\n".join(lines)


def main(eval_dir: str) -> None:
    eval_path = Path(eval_dir).resolve()
    if not eval_path.is_dir():
        raise NotADirectoryError(f"Directory not found: {eval_path}")
    report = analyze(eval_path)
    json_path = eval_path / "taxonomy_drift_report.json"
    md_path = eval_path / "taxonomy_drift_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(f"Taxonomy drift JSON written to: {json_path}")
    print(f"Taxonomy drift report written to: {md_path}")
    print(f"Needs taxonomy review: {report['summary']['needs_taxonomy_review']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Discover IoT eval taxonomy drift")
    parser.add_argument("eval_dir", help="Path to evaluation directory")
    args = parser.parse_args()
    try:
        main(args.eval_dir)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise
