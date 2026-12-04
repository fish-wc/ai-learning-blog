#!/usr/bin/env python3
"""Classify violations from pre-extracted IoT eval data into report-ready summaries.

Reads pre_extracted_data.json (output by extract_data.py) and produces:
- Violation distribution by category
- Empty-score case classification
- Score bucket organization
- Typical case selection per problem category
- 6-dimension evaluation analysis

Usage:
    python3 classify_violations.py <pre_extracted.json> [--output <output.json>]
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from taxonomy_registry import get_default_registry


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _norm_category(v: Dict[str, Any]) -> str:
    """Return normalized taxonomy category id for a violation dict."""
    registry = get_default_registry()
    raw = v.get("normalized_category") or v.get("category") or v.get("raw_category") or "Unclassified"
    # If extract_data already normalized category, this is idempotent for known ids.
    return registry.map_violation_category(str(raw))


def build_violation_distribution(cases: List[Dict]) -> List[Dict[str, Any]]:
    """Aggregate violations by category with counts, percentages, score ranges."""
    cat_counter: Dict[str, Dict] = {}

    for case in cases:
        # Only consider cases that actually have a score (0.0 or 1.0)
        if case["total_score"] is None:
            continue

        violations = case.get("violations", [])
        if not violations:
            # Full-score cases with no violations
            if case["total_score"] == 1.0:
                cat_name = "满分-无违规"
                if cat_name not in cat_counter:
                    cat_counter[cat_name] = {
                        "category": cat_name,
                        "primary_category": "-",
                        "count": 0,
                        "case_ids": [],
                        "confidences": [],
                        "score_values": [],
                        "details_samples": [],
                    }
                cat_counter[cat_name]["count"] += 1
                cat_counter[cat_name]["case_ids"].append(case["request_id"])
                cat_counter[cat_name]["score_values"].append(case["total_score"])
            continue

        registry = get_default_registry()
        for v in violations:
            cat = _norm_category(v)
            if cat not in cat_counter:
                cat_counter[cat] = {
                    "category": cat,
                    "category_label": registry.get_label(cat, cat),
                    "primary_category": registry.get_primary_category(cat, v.get("primary_category", "待人工复核")),
                    "raw_categories": set(),
                    "count": 0,
                    "case_ids": [],
                    "confidences": [],
                    "score_values": [],
                    "details_samples": [],
                }
            raw_cat = v.get("raw_category") or v.get("category") or cat
            cat_counter[cat]["raw_categories"].add(raw_cat)
            cat_counter[cat]["count"] += 1
            cat_counter[cat]["case_ids"].append(case["request_id"])
            cat_counter[cat]["confidences"].append(v.get("confidence", 0))
            cat_counter[cat]["score_values"].append(case["total_score"])
            # Keep up to 5 sample details per category
            details = v.get("details", "")
            if len(cat_counter[cat]["details_samples"]) < 5 and details:
                cat_counter[cat]["details_samples"].append({
                    "request_id": case["request_id"],
                    "query": case["query"],
                    "details": details,
                })

    total_scored = sum(
        1 for c in cases if c["total_score"] is not None and c["status"] != "failed"
    )

    distribution = []
    for cat_name, info in sorted(cat_counter.items(), key=lambda x: -x[1]["count"]):
        count = info["count"]
        confs = info["confidences"]
        scores = info["score_values"]
        avg_confidence = sum(confs) / len(confs) if confs else 0
        score_range = (
            f"{min(scores):.1f}~{max(scores):.1f}"
            if scores
            else "-"
        )

        distribution.append({
            "category": cat_name,
            "category_label": info.get("category_label", cat_name),
            "primary_category": info["primary_category"],
            "raw_categories": sorted(info.get("raw_categories", [])),
            "count": count,
            "pct": round(count / total_scored * 100, 1) if total_scored else 0,
            "score_range": score_range,
            "avg_confidence": round(avg_confidence, 2),
            "case_ids": info["case_ids"],
            "details_samples": info["details_samples"],
        })

    return distribution


def classify_empty_score_cases(empty_cases: List[Dict]) -> List[Dict[str, Any]]:
    """Group empty-score cases by failure reason."""
    reason_counter: Dict[str, Dict] = {}

    for case in empty_cases:
        reason = case.get("empty_score_reason", "unknown")
        if reason not in reason_counter:
            reason_counter[reason] = {
                "reason": reason,
                "count": 0,
                "case_ids": [],
                "query_samples": [],
            }
        reason_counter[reason]["count"] += 1
        reason_counter[reason]["case_ids"].append(case["request_id"])
        if len(reason_counter[reason]["query_samples"]) < 5:
            reason_counter[reason]["query_samples"].append({
                "request_id": case["request_id"],
                "query": case["query"],
                "error_message": case.get("error_message", ""),
            })

    total_empty = len(empty_cases)
    classification = []
    for reason, info in sorted(reason_counter.items(), key=lambda x: -x[1]["count"]):
        classification.append({
            "reason": reason,
            "reason_label": _get_reason_label(reason),
            "count": info["count"],
            "pct": round(info["count"] / total_empty * 100, 1) if total_empty else 0,
            "case_ids": info["case_ids"],
            "query_samples": info["query_samples"],
        })

    return classification


def _get_reason_label(reason: str) -> str:
    """Get a human-readable label for an empty-score reason."""
    labels = {
        "evaluator_not_run": "评测器未执行",
        "trajectory_validation_empty_content": "轨迹验证失败(消息内容为空)",
        "evaluator_null_output": "评测器返回空结果",
        "pipeline_tool_result_interrupt": "Pipeline中断(轨迹以toolResult结尾)",
        "rate_limit_429": "429限流",
        "unknown": "未知原因",
    }
    if reason.startswith("other:"):
        return f"其他: {reason[6:]}"
    return labels.get(reason, reason)


def build_score_buckets(cases: List[Dict]) -> Dict[str, Any]:
    """Organize cases into score buckets with key info."""
    buckets = {
        "full_score": [],
        "zero_score_scored": [],
        "empty_score": [],
        "failed": [],
    }

    for case in cases:
        entry = {
            "request_id": case["request_id"],
            "query": case["query"],
            "status": case["status"],
            "total_score": case["total_score"],
            "error_message": case.get("error_message", ""),
            "empty_score_reason": case.get("empty_score_reason", ""),
            "violations": case.get("violations", []),
            "steps": case.get("steps"),
            "rounds": case.get("rounds"),
            "tool_calls": case.get("tool_calls"),
        }

        if case["status"] == "failed":
            buckets["failed"].append(entry)
        elif case["total_score"] == 1.0:
            buckets["full_score"].append(entry)
        elif case["total_score"] == 0.0:
            buckets["zero_score_scored"].append(entry)
        else:
            buckets["empty_score"].append(entry)

    return {
        "full_score": {"count": len(buckets["full_score"]), "cases": buckets["full_score"]},
        "zero_score_scored": {"count": len(buckets["zero_score_scored"]), "cases": buckets["zero_score_scored"]},
        "empty_score": {"count": len(buckets["empty_score"]), "cases": buckets["empty_score"]},
        "failed": {"count": len(buckets["failed"]), "cases": buckets["failed"]},
    }


def select_typical_cases(
    cases: List[Dict], violation_distribution: List[Dict], n: int = 2
) -> Dict[str, List[Dict]]:
    """Select representative cases for each violation category.

    Priority: cases with higher confidence violations, richer reasoning text.
    """
    # Build case lookup
    case_lookup = {c["request_id"]: c for c in cases}

    typical_by_category: Dict[str, List[Dict]] = {}

    for dist in violation_distribution:
        cat = dist["category"]
        if cat == "满分-无违规":
            continue

        case_ids = dist["case_ids"]
        selected = []

        # Sort candidates by confidence (higher first)
        candidates = []
        for cid in case_ids:
            case = case_lookup.get(cid)
            if not case:
                continue
            violations = case.get("violations", [])
            max_conf = max(
                (v.get("confidence", 0) for v in violations
                 if _norm_category(v) == cat),
                default=0,
            )
            reasoning_len = len(case.get("reasoning", ""))
            candidates.append((max_conf, reasoning_len, case))

        candidates.sort(key=lambda x: (-x[0], -x[1]))

        for _, _, case in candidates[:n]:
            selected.append({
                "request_id": case["request_id"],
                "query": case["query"],
                "score": case["total_score"],
                "reasoning_excerpt": case.get("reasoning", "")[:800],
                "violations": [
                    v for v in case.get("violations", [])
                    if _norm_category(v) == cat
                ],
                "trajectory_summary": case.get("trajectory_summary", {}),
            })

        typical_by_category[cat] = selected

    return typical_by_category


def analyze_scored_cases(cases: List[Dict]) -> Dict[str, Any]:
    """Analyze the 31 scored cases (12 pass + 19 fail) for patterns.

    Extracts:
    - Scoring dimension analysis (from reasoning text 6-dim pattern)
    - Correlation between violations and scores
    - Common tool usage patterns in failed cases
    """
    scored = [c for c in cases if c["total_score"] is not None and c["status"] != "failed"]
    fail_cases = [c for c in scored if c["total_score"] == 0.0]
    pass_cases = [c for c in scored if c["total_score"] == 1.0]

    # Analyze reasoning for 6-dimension patterns
    dim_failures = defaultdict(list)
    for case in fail_cases:
        reasoning = case.get("reasoning", "")
        # Parse the 6 dimensions from reasoning text
        # Dimension patterns in reasoning: "N) dimension_name：conclusion"
        dim_patterns = [
            (r"技能加载", "skill_loading"),
            (r"死循环", "dead_loop"),
            (r"意图追踪", "intent_tracking"),
            (r"设备选择", "device_selection"),
            (r"反问合理", "clarification"),
            (r"最终判定", "final_verdict"),
        ]
        for pattern, dim_name in dim_patterns:
            if pattern in reasoning:
                # Extract the conclusion for this dimension
                idx = reasoning.find(pattern)
                snippet = reasoning[idx:idx + 150] if idx >= 0 else ""
                dim_failures[dim_name].append({
                    "request_id": case["request_id"],
                    "snippet": snippet,
                })

    # Tool usage patterns in failed cases
    fail_tool_counter = Counter()
    for case in fail_cases:
        traj = case.get("trajectory_summary", {})
        for tool in traj.get("tool_names", []):
            fail_tool_counter[tool] += 1

    # Violation category mapping
    violation_categories = Counter()
    for case in fail_cases:
        for v in case.get("violations", []):
            violation_categories[_norm_category(v)] += 1

    return {
        "total_scored": len(scored),
        "pass_count": len(pass_cases),
        "fail_count": len(fail_cases),
        "accuracy": round(len(pass_cases) / len(scored) * 100, 1) if scored else 0,
        "dimension_failures": {
            dim: len(failures) for dim, failures in dim_failures.items()
        },
        "violation_counts": dict(violation_categories.most_common()),
        "fail_tool_usage": dict(fail_tool_counter.most_common(10)),
        "pass_tool_usage": dict(
            Counter(
                tool for case in pass_cases
                for tool in case.get("trajectory_summary", {}).get("tool_names", [])
            ).most_common(10)
        ),
    }


def main(input_path: str, output_path: Optional[str] = None) -> str:
    """Main entry point."""
    input_file = Path(input_path)
    if not input_file.is_file():
        raise FileNotFoundError(f"Input file not found: {input_file}")

    with open(input_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    cases = data["cases"]
    empty_score_cases = data.get("empty_score_cases", [])

    # Build distributions
    violation_dist = build_violation_distribution(cases)
    empty_classification = classify_empty_score_cases(empty_score_cases)
    score_buckets = build_score_buckets(cases)
    typical_cases = select_typical_cases(cases, violation_dist, n=2)
    scored_analysis = analyze_scored_cases(cases)

    registry = get_default_registry()
    output = {
        "eval_dir": data["eval_dir"],
        "eval_dir_name": data["eval_dir_name"],
        **registry.metadata(),
        "violation_distribution": violation_dist,
        "empty_score_classification": empty_classification,
        "score_buckets": score_buckets,
        "typical_cases": typical_cases,
        "scored_analysis": scored_analysis,
        "summary_metrics": data.get("summary_metrics", {}),
        "score_distribution": data.get("score_distribution", {}),
    }

    if output_path is None:
        output_path = str(input_file.parent / "violation_summary.json")
    else:
        output_path = str(Path(output_path).resolve())

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"Violation summary written to: {output_path}")
    print(f"\nViolation distribution ({len(violation_dist)} categories):")
    for dist in violation_dist:
        print(f"  {dist['category']}: {dist['count']} cases ({dist['pct']}%)")

    print(f"\nEmpty-score classification:")
    for cls in empty_classification:
        print(f"  {cls['reason_label']}: {cls['count']} ({cls['pct']}%)")

    print(f"\nScored case analysis:")
    print(f"  Accuracy: {scored_analysis['accuracy']}%")
    print(f"  Violation counts: {scored_analysis['violation_counts']}")

    return output_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Classify IoT eval violations into report-ready summaries"
    )
    parser.add_argument("pre_extracted_json", help="Path to pre_extracted_data.json")
    parser.add_argument(
        "--output", "-o", default=None,
        help="Output JSON path (default: <input_dir>/violation_summary.json)"
    )
    args = parser.parse_args()

    try:
        main(args.pre_extracted_json, args.output)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)
