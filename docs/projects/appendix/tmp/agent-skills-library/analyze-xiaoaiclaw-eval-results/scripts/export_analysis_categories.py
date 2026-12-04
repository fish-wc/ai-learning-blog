#!/usr/bin/env python3
"""Export unified case-level classifications when review.xlsx is unavailable.

The first skill writes classifications to review.xlsx when that workbook exists.
CSV-export runs do not have that write-back target, so this helper joins the
classification JSON produced during analysis with normalized case metadata and
writes a review-compatible, but explicitly named, CSV.

Usage:
    python3 export_analysis_categories.py \
        --normalized <eval_dir>/normalized_eval.json \
        --analysis <eval_dir>/analysis_categories.json \
        --output <eval_dir>/评测结果分类.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _text(value: Any, limit: int = 2000) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _evaluator_reasoning(base: dict, limit: int = 2000) -> str:
    """Extract evaluator reasoning from normalized criteria.

    Preference: adapter-extracted ``reasoning`` field, then ``explain`` JSON's
    ``data.outputs.reasoning``, then ``raw_explanation``. Multi-evaluator runs
    prefix each block with the evaluator name.
    """
    criteria = base.get("criteria") or {}
    if isinstance(criteria, list):
        items = [(c.get("name", ""), c) for c in criteria if isinstance(c, dict)]
    else:
        items = list(criteria.items())
    parts: list[str] = []
    for name, crit in items:
        if not isinstance(crit, dict):
            continue
        reasoning = str(crit.get("reasoning") or "").strip()
        if not reasoning:
            explain = crit.get("explain")
            if isinstance(explain, str) and explain.strip():
                try:
                    parsed = json.loads(explain)
                    outputs = parsed.get("data", {}).get("outputs") or parsed.get(
                        "outputs"
                    ) or {}
                    reasoning = str(outputs.get("reasoning") or "").strip()
                except Exception:
                    reasoning = explain.strip()
        if not reasoning:
            reasoning = str(crit.get("raw_explanation") or "").strip()
        if reasoning:
            label = f"{name}: " if (name and len(items) > 1) else ""
            parts.append(label + reasoning)
    return _text("\n".join(parts), limit)


def _analysis_cases(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("cases", value.get("data", []))
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def export(
    normalized_path: str | Path,
    analysis_path: str | Path,
    output_path: str | Path,
) -> str:
    normalized = _load(Path(normalized_path))
    analysis = _load(Path(analysis_path))
    normalized_cases = normalized.get("cases", [])
    normalized_by_id = {
        str(case.get("case_id") or case.get("request_id")): case
        for case in normalized_cases
        if isinstance(case, dict)
    }
    analysis_by_id = {
        str(case.get("case_id") or case.get("request_id")): case
        for case in _analysis_cases(analysis)
        if case.get("case_id") or case.get("request_id")
    }

    fields = [
        "request_id",
        "query",
        "status",
        "total_score",
        "primary_attribution",
        "primary_category",
        "secondary_categories",
        "raw_violation_categories",
        "evaluator_reasoning",
        "evidence_summary",
        "verification_status",
        "confidence",
        "owner",
        "needs_human_review",
        "evidence_sources",
    ]
    rows: list[dict[str, str]] = []
    for case_id, base in normalized_by_id.items():
        result = analysis_by_id.get(case_id, {})
        raw_categories = result.get("raw_violation_categories")
        if raw_categories is None:
            raw_categories = result.get("raw_categories", [])
        secondary = result.get("secondary_categories", [])
        evidence_sources = result.get("evidence_sources") or base.get(
            "evidence_sources", []
        )
        rows.append(
            {
                "request_id": str(base.get("request_id") or case_id),
                "query": _text(base.get("query"), 500),
                "status": str(base.get("status") or ""),
                "total_score": ""
                if base.get("score") is None
                else str(base.get("score")),
                "primary_attribution": str(
                    result.get("primary_attribution")
                    or result.get("primary_category")
                    or ("满分" if base.get("score") == 1.0 else "待人工复核")
                ),
                "primary_category": str(
                    result.get("primary_category")
                    or ("满分" if base.get("score") == 1.0 else "")
                ),
                "secondary_categories": json.dumps(
                    secondary if isinstance(secondary, list) else [secondary],
                    ensure_ascii=False,
                ),
                "raw_violation_categories": json.dumps(
                    raw_categories
                    if isinstance(raw_categories, list)
                    else [raw_categories],
                    ensure_ascii=False,
                ),
                "evaluator_reasoning": _evaluator_reasoning(base, 2000),
                "evidence_summary": _text(
                    result.get("evidence_summary")
                    or result.get("evidence")
                    or base.get("error_message")
                    or "",
                    2000,
                ),
                "verification_status": str(
                    result.get("verification_status")
                    or result.get("verified")
                    or "未验证"
                ),
                "confidence": str(result.get("confidence") or ""),
                "owner": str(result.get("owner") or result.get("suggested_owner") or ""),
                "needs_human_review": str(
                    result.get("needs_human_review")
                    if result.get("needs_human_review") is not None
                    else ("否" if base.get("score") == 1.0 else "是")
                ),
                "evidence_sources": json.dumps(
                    evidence_sources
                    if isinstance(evidence_sources, list)
                    else [evidence_sources],
                    ensure_ascii=False,
                ),
            }
        )

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return str(destination)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export unified classifications to 评测结果分类.csv."
    )
    parser.add_argument("--normalized", required=True)
    parser.add_argument("--analysis", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        output = export(args.normalized, args.analysis, args.output)
    except Exception as exc:
        print(f"分类 CSV 输出失败: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
