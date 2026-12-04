#!/usr/bin/env python3
"""Utilities for xiaoaiclaw review.xlsx summary reading and category writeback."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

import openpyxl


def _extract_judge_reasoning(explain: str) -> tuple[str, bool]:
    """Extract judge_reasoning from explain text using '打分依据:' as separator.

    Returns (judge_reasoning, is_segmented).
    - If '打分依据:' exists, returns content after the LAST occurrence as-is
      (no truncation at section markers — preserves full reasoning).
      is_segmented=True.
    - If not found, returns the full explain text. is_segmented=False.
    """
    if not explain:
        return "", False

    marker = "打分依据:"
    last_idx = explain.rfind(marker)
    if last_idx == -1:
        return explain, False

    reasoning = explain[last_idx + len(marker):].strip()
    return reasoning, True

def _extract_violations_from_explain(explain: str) -> list[dict[str, Any]]:
    """Parse violations JSON embedded in explain text after the '违规分类:' marker.

    Returns a list of violation dicts, or an empty list if not found or parse fails.
    """
    if not explain:
        return []

    marker = "违规分类:"
    idx = explain.find(marker)
    if idx == -1:
        return []

    json_text = explain[idx + len(marker):].strip()
    if not json_text:
        return []

    try:
        parsed = json.loads(json_text)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass

    # Fallback: try to extract just the JSON array (from '[' to matching ']')
    start = json_text.find("[")
    if start == -1:
        return []
    depth = 0
    for i, ch in enumerate(json_text[start:], start):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(json_text[start : i + 1])
                    if isinstance(parsed, list):
                        return parsed
                except (json.JSONDecodeError, ValueError):
                    pass
                break

    return []


OUTPUT_FIELDS = [
    "问题分类",
    "一级归因",
    "二级分类",
    "证据摘要",
    "置信度",
    "建议Owner",
    "是否需人工复核",
]


def read_summary(eval_dir: str | Path) -> dict[str, Any] | None:
    """Read the __all__ summary row from <eval_dir>/review.xlsx."""
    xlsx_path = Path(eval_dir) / "review.xlsx"
    if not xlsx_path.exists():
        return None

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    if "summary" not in wb.sheetnames:
        return None

    ws = wb["summary"]
    headers = [cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1))]
    for row in ws.iter_rows(min_row=2, values_only=True):
        row_dict = dict(zip(headers, row))
        if row_dict.get("domain") == "__all__":
            return row_dict
    return None


def _select_detail_sheet(wb, detail_sheet: str | None):
    """Pick the target detail worksheet.

    Priority: explicit ``detail_sheet`` name → else the ``detail_*`` sheet with
    the most rows (avoids the old bug of picking the first small residual sheet).
    """
    if detail_sheet:
        if detail_sheet in wb.sheetnames:
            return wb[detail_sheet]
        raise ValueError(f"detail sheet not found: {detail_sheet}")
    candidates = [wb[sn] for sn in wb.sheetnames if sn.startswith("detail")]
    if not candidates:
        return None
    return max(candidates, key=lambda ws: ws.max_row or 0)


def write_back_categories(
    eval_dir: str | Path,
    case_categories: dict[str, Any],
    full_score_value: float,
    detail_sheet: str | None = None,
) -> dict[str, Any]:
    """Write root-cause classification fields into the detail sheet.

    ``detail_sheet`` explicitly targets a named sheet. When omitted, the
    ``detail_*`` sheet with the most rows is chosen (robust against residual
    small sheets like ``detail_iot_car_hard``).
    """
    xlsx_path = Path(eval_dir) / "review.xlsx"
    bak_path = Path(str(xlsx_path) + ".bak")
    if not xlsx_path.exists():
        raise FileNotFoundError(f"review.xlsx not found: {xlsx_path}")

    if not bak_path.exists():
        shutil.copy2(xlsx_path, bak_path)

    wb = openpyxl.load_workbook(xlsx_path)
    detail_ws = _select_detail_sheet(wb, detail_sheet)
    if detail_ws is None:
        raise ValueError(f"detail sheet not found: {xlsx_path}")

    headers = [cell.value for cell in next(detail_ws.iter_rows(min_row=1, max_row=1))]
    case_dir_col = _find_col(headers, "case_dir")
    score_col = _find_col(headers, "final_score")
    if case_dir_col is None:
        raise ValueError("detail sheet missing required column: case_dir")

    field_to_col = {h: i for i, h in enumerate(headers)}
    for field in OUTPUT_FIELDS:
        if field not in field_to_col:
            field_to_col[field] = len(headers)
            detail_ws.cell(row=1, column=field_to_col[field] + 1).value = field
            headers.append(field)

    written = 0
    full_score_rows = 0
    for row_idx, row in enumerate(detail_ws.iter_rows(min_row=2), start=2):
        cells = list(row)
        case_dir = cells[case_dir_col].value
        is_full_score = _is_full_score(cells, score_col, full_score_value)

        if case_dir in case_categories:
            info = case_categories[case_dir]
            if isinstance(info, str):
                info = {"问题分类": info}
            for field in OUTPUT_FIELDS:
                if field in info:
                    detail_ws.cell(row=row_idx, column=field_to_col[field] + 1).value = info[field]
            written += 1
        elif is_full_score:
            for field in OUTPUT_FIELDS:
                value = "满分" if field in ("问题分类", "一级归因") else ""
                detail_ws.cell(row=row_idx, column=field_to_col[field] + 1).value = value
            full_score_rows += 1

    wb.save(xlsx_path)
    return {
        "xlsx_path": str(xlsx_path),
        "backup_path": str(bak_path),
        "written": written,
        "full_score_rows": full_score_rows,
    }


def write_analysis(
    eval_dir: str | Path,
    analysis_json_path: str | Path,
    full_score_value: float,
    detail_sheet: str | None = None,
) -> dict[str, Any]:
    """Read analysis JSON and write classifications to review.xlsx.

    Accepts analysis JSON with format:
    {"cases": [{"case_id", "primary_category", "secondary_category",
                "evidence_summary", "confidence", "needs_human_review"}, ...]}

    ``detail_sheet`` explicitly targets a named sheet (recommended when the
    workbook has multiple ``detail_*`` sheets); otherwise the largest is used.
    """
    with open(analysis_json_path, "r", encoding="utf-8") as f:
        analysis = json.load(f)

    case_categories: Dict[str, Dict[str, str]] = {}
    for case in analysis.get("cases", []):
        case_id = case.get("case_id")
        if not case_id:
            continue

        primary = case.get("primary_category", "")
        secondary = case.get("secondary_category", "")

        if primary and secondary:
            problem_category = f"{primary} - {secondary}"
        elif primary:
            problem_category = primary
        else:
            problem_category = secondary

        confidence = case.get("confidence", "中")
        needs_review = case.get("needs_human_review", False)
        if needs_review and confidence != "低":
            confidence = f"{confidence}(需复核)"

        owner = _derive_owner(secondary, primary)

        case_categories[case_id] = {
            "问题分类": problem_category,
            "一级归因": primary,
            "二级分类": secondary,
            "证据摘要": case.get("evidence_summary", ""),
            "置信度": confidence,
            "建议Owner": owner,
            "是否需人工复核": "是" if needs_review else "否",
        }

    return write_back_categories(eval_dir, case_categories, full_score_value, detail_sheet)


_SECONDARY_OWNER_MAP: dict[str, str] = {
    # Agent执行问题
    "Hallucination-Status": "Model/Prompt",
    "Hallucination-Device": "Model/Prompt",
    "StateConfusion": "Model/Prompt",
    "DataDenial": "Model/Prompt",
    "WrongDevice": "Model/Prompt",
    "LogicGap": "Model/Prompt",
    "MissingHighConf": "Model/Prompt",
    "NoToolCall": "Model/Prompt",
    "NoEffectiveExec": "Model/Prompt",
    "AtomicViolation": "Model/Prompt",
    "WrongSkill": "Model/Prompt",
    "OverRecall": "Model/Prompt",
    "ParamError": "Model/Prompt",
    # 新增规则锚定子类（v2.0.0）
    "RequestUserInfoParamMissing": "Model/Prompt",
    "TrueDisambiguationNotAsked": "Model/Prompt",
    "FunctionPointOverLimit": "Model/Prompt",
    "DuplicateCallNotMerged": "Model/Prompt",
    "CrossCategoryMerged": "Model/Prompt",
    "ParallelSplit": "Model/Prompt",
    "TopologyOrdering": "Model/Prompt",
    "ParamValueVague": "Model/Prompt",
    # Prompt/业务策略缺口
    "HighRiskDirectControl": "Prompt/Workflow",
    "SceneIncomplete": "Prompt/Workflow",
    # 运行环境问题
    "EnvFailure": "Infra",
    "Pipeline-MessageEmpty": "Infra",
    # 框架问题（非规则，编排路由层）
    "SkillRoutingError": "Framework",
    "EnglishInResponse": "Model/Prompt",
    "ProactiveSuggestion": "Model/Prompt",
    "FormatViolation": "Model/Prompt",
    "Agent运行异常": "Infra",
    "Agent运行异常(token截断)": "Infra",
    "429限流失败": "Infra",
    "超时/异常中断": "Infra",
    # 评测器问题 — owner is Model/Prompt because the "fix" is to
    # improve prompt so the agent meets the evaluator's bar
    "ConclusionLag": "Model/Prompt",
    "LackInsight": "Model/Prompt",
    "ExpressionFlaw": "Model/Prompt",
    "EvaluatorTooStrict": "Evaluator",
    # Case数据问题
    "AnnotationMismatch": "Data",
    # EasyTask
    "EasyTask-IntentUnresolved": "Model/Prompt",
    "EasyTask-ClarifyNoAction": "Model/Prompt",
    "EasyTask-NegativeCmdNoAction": "Model/Prompt",
    "EasyTask-UnsupportedNoAction": "Infra",
    "EasyTask-NoActionWithCorrectIntent": "Model/Prompt",
    "EasyTask-ParamOmission": "Model/Prompt",
    "EasyTask-IntentOmission": "Model/Prompt",
    "EasyTask-SemanticDeviation": "Model/Prompt",
}

_PRIMARY_OWNER_MAP: dict[str, str] = {
    "Agent执行问题": "Model/Prompt",
    "Prompt/业务策略缺口": "Prompt/Workflow",
    "评测器问题": "Evaluator",
    "Case数据问题": "Data",
    "运行环境问题": "Infra",
    "业务流程定义问题": "Workflow",
    "框架问题": "Framework",
    "混合问题": "Mixed",
    "待人工复核": "Manual",
}


def _derive_owner(secondary: str, primary: str = "") -> str:
    """Derive suggested owner from secondary category, falling back to primary."""
    if secondary and secondary in _SECONDARY_OWNER_MAP:
        return _SECONDARY_OWNER_MAP[secondary]
    return _PRIMARY_OWNER_MAP.get(primary, "Unknown")


def pre_extract_cases(eval_dir: str | Path, output_path: str | Path | None = None) -> str:
    """Batch-extract key fields from all non-full-score cases into a single JSON."""
    eval_dir = Path(eval_dir)
    cases_dir = eval_dir / "cases"
    if not cases_dir.exists():
        raise FileNotFoundError(f"Cases directory not found: {cases_dir}")
    total_case_count = sum(
        1 for item in cases_dir.iterdir() if item.is_dir()
    )

    # First pass: determine full score
    scores: List[float] = []
    for case_id_dir in sorted(cases_dir.iterdir()):
        if not case_id_dir.is_dir():
            continue
        rec_path = case_id_dir / "record.json"
        if not rec_path.exists():
            continue
        with open(rec_path, "r", encoding="utf-8") as f:
            rec = json.load(f)
        result = rec.get("result")
        if result and isinstance(result, list) and len(result) > 0:
            try:
                score = float(result[0])
            except (TypeError, ValueError):
                score = None
            if score is not None:
                scores.append(score)

    full_score = max(scores) if scores else 1.0

    # Second pass: extract non-full-score cases
    case_data: List[Dict[str, Any]] = []
    for case_id_dir in sorted(cases_dir.iterdir()):
        if not case_id_dir.is_dir():
            continue
        case_id = case_id_dir.name
        rec_path = case_id_dir / "record.json"
        if not rec_path.exists():
            failed_path = case_id_dir / "failed.json"
            if failed_path.exists():
                failed = {}
                try:
                    with open(failed_path, "r", encoding="utf-8") as f:
                        failed = json.load(f)
                except (json.JSONDecodeError, OSError):
                    failed = {}
                raw_extracted = _extract_raw_fields(case_id_dir / "raw.json")
                query = ""
                raw_path = case_id_dir / "raw.json"
                try:
                    with open(raw_path, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    queries = raw.get("queries", []) if isinstance(raw, dict) else []
                    if isinstance(queries, list) and queries:
                        query = str(queries[0] or "")
                except (json.JSONDecodeError, OSError):
                    pass
                case_data.append(
                    {
                        "case_id": case_id,
                        "user_query": query,
                        "score": None,
                        "status": "failed",
                        "criteria": {},
                        "stopReason": None,
                        "errorMessage": str(
                            failed.get("message") or failed.get("error") or ""
                        ),
                        "final_reply": "",
                        "tool_calls_summary": [],
                        **raw_extracted,
                    }
                )
            continue
        with open(rec_path, "r", encoding="utf-8") as f:
            rec = json.load(f)

        result = rec.get("result")
        if not result or not isinstance(result, list) or len(result) < 1:
            continue
        try:
            score = float(result[0])
        except (TypeError, ValueError):
            score = None
        # Failed/unscored records are retained for the report.  They must not
        # be silently dropped or coerced to 0.0.
        if score is not None and score >= full_score:
            continue

        # Extract from record.json
        user_query = ""
        msgs = rec.get("case_input", {}).get("messages", [])
        if msgs:
            user_query = msgs[0].get("content", "")

        criteria: Dict[str, Any] = {}
        result_data = result[1] if len(result) > 1 else {}
        if isinstance(result_data, dict):
            for cname, cinfo in result_data.get("criteria", {}).items():
                if not isinstance(cinfo, dict):
                    cinfo = {}
                explain_text = cinfo.get("explain", "")
                reasoning, is_segmented = _extract_judge_reasoning(explain_text)
                criteria[cname] = {
                    "score": cinfo.get("score"),
                    "explain": explain_text,
                    "weight": cinfo.get("weight"),
                    "judge_reasoning": reasoning,
                    "judge_reasoning_segmented": is_segmented,
                    "violations": cinfo.get("violations", []) or _extract_violations_from_explain(explain_text),
                }

        # Extract from trajectory.json
        stop_reason = None
        error_message = None
        final_reply = ""
        tool_calls_summary: List[Dict[str, Any]] = []

        traj_path = case_id_dir / "trajectory.json"
        if traj_path.exists():
            with open(traj_path, "r", encoding="utf-8") as f:
                traj_data = json.load(f)
            steps = traj_data.get("trajectory", []) if isinstance(traj_data, dict) else (traj_data if isinstance(traj_data, list) else [])

            for step in steps:
                if step.get("errorMessage"):
                    error_message = str(step["errorMessage"])

            if steps:
                stop_reason = steps[-1].get("stopReason")

            tool_calls_summary = _extract_tool_calls_paired(steps)

            # Extract final reply (prioritize tagged content over raw text)
            final_reply = _extract_final_reply(steps)

        # Extract from raw.json
        raw_extracted = _extract_raw_fields(case_id_dir / "raw.json")

        case_entry: Dict[str, Any] = {
            "case_id": case_id,
            "user_query": user_query,
            "score": score,
            "status": rec.get("status")
            or ("failed" if score is None else "completed"),
            "criteria": criteria,
            "stopReason": stop_reason or rec.get("stopReason"),
            "errorMessage": error_message or rec.get("errorMessage"),
            "final_reply": final_reply[:2000],
            "tool_calls_summary": tool_calls_summary,
        }
        case_entry.update(raw_extracted)
        case_data.append(case_entry)

    output = {
        "eval_dir": str(eval_dir),
        "full_score": full_score,
        "total_cases": total_case_count,
        "non_full_score_cases": len(case_data),
        "cases": case_data,
    }

    if output_path is None:
        output_path = eval_dir / "pre_extracted_cases.json"
    else:
        output_path = Path(output_path)

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    return str(output_path)


_REPLY_TAG_RE = re.compile(
    r"<(?:concise_summary|detailed_answer|details_answer)>(.*?)</(?:concise_summary|detailed_answer|details_answer)>",
    re.DOTALL,
)
_EXPLANATION_RE = re.compile(r"<explanation>.*?</explanation>", re.DOTALL)


def _extract_final_reply(steps: list[dict]) -> str:
    """Extract the final user-facing reply from trajectory steps.

    Priority (highest to lowest):
    1. Content within <concise_summary> / <detailed_answer> tags
       (handles typo <details_answer> too) — scans all assistant text
       blocks and concatenates tagged content from the LAST turn that
       contains any tags.
    2. Last assistant text block that is NOT an <explanation> tag.
    3. Empty string if nothing found.
    """
    # Collect all assistant text blocks in order
    assistant_texts: list[str] = []
    for step in steps:
        if step.get("role") != "assistant":
            continue
        content = step.get("content", [])
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    assistant_texts.append(str(item.get("text", "")))
        elif isinstance(content, str):
            assistant_texts.append(content)

    if not assistant_texts:
        return ""

    # Strategy 1: find tagged content in the LAST text block first,
    # then scan backwards until we find one with reply tags.
    for text in reversed(assistant_texts):
        tagged_parts = _REPLY_TAG_RE.findall(text)
        if tagged_parts:
            # Reconstruct with normalized tag names for consistency
            result_parts = []
            for match in re.finditer(
                r"<(concise_summary|detailed_answer|details_answer)>(.*?)</\1>",
                text,
                re.DOTALL,
            ):
                tag = match.group(1)
                # Normalize typo
                if tag == "details_answer":
                    tag = "detailed_answer"
                body = match.group(2).strip()
                if body:
                    result_parts.append(f"<{tag}>{body}</{tag}>")
            if result_parts:
                return "\n".join(result_parts)

    # Strategy 2: last non-explanation text block
    for text in reversed(assistant_texts):
        stripped = _EXPLANATION_RE.sub("", text).strip()
        if stripped:
            return stripped

    return ""


def _extract_tool_calls_paired(steps: list[dict]) -> list[dict]:
    """Extract tool calls paired with their results.

    Each entry merges the tool call params with the corresponding tool result:
    {"tool", "params", "result_preview", "is_error"}
    Unpaired calls get result_preview="" and is_error=False.
    """
    # First pass: collect all tool calls and results in order
    pending: dict[str, dict] = {}  # tool_call_id -> call info
    paired: list[dict] = []

    for step in steps:
        role = step.get("role", "")
        content = step.get("content", [])

        if role == "assistant" and isinstance(content, list):
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "toolCall":
                    continue
                fname = item.get("name", "")
                call_id = item.get("toolCallId", item.get("id", ""))
                args = item.get("arguments", {})

                entry: Dict[str, Any] = {"tool": fname}
                if fname == "xiaoai_web_call" and isinstance(args, dict):
                    tool_name = args.get("name", "")
                    params = args.get("params", {})
                    entry["tool"] = tool_name
                    if isinstance(params, dict):
                        entry["params"] = params
                elif isinstance(args, dict):
                    entry["params"] = args

                if call_id:
                    pending[call_id] = entry
                else:
                    # No call_id — emit immediately without result
                    entry["result_preview"] = ""
                    entry["is_error"] = False
                    paired.append(entry)

        elif role == "toolResult":
            call_id = step.get("toolCallId", step.get("id", ""))
            is_error = step.get("isError", False)
            result_preview = ""
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        result_preview = str(item.get("text", ""))[:500]
                        break
            elif isinstance(content, str):
                result_preview = content[:500]

            if call_id and call_id in pending:
                pending[call_id]["result_preview"] = result_preview
                pending[call_id]["is_error"] = is_error
                paired.append(pending.pop(call_id))
            else:
                # Unmatched result — attach to the last pending call or emit standalone
                if pending:
                    last_id = next(reversed(pending))
                    pending[last_id]["result_preview"] = result_preview
                    pending[last_id]["is_error"] = is_error
                    paired.append(pending.pop(last_id))
                else:
                    paired.append({
                        "tool": step.get("toolName", ""),
                        "result_preview": result_preview,
                        "is_error": is_error,
                    })

    # Flush any remaining unpaired calls
    for entry in pending.values():
        entry["result_preview"] = ""
        entry["is_error"] = False
        paired.append(entry)

    return paired


def _extract_raw_fields(raw_path: Path) -> dict[str, Any]:
    """Extract fields from raw.json adaptively based on its structure.

    Returns a dict with whatever fields are found:
    - annotation: annotation data (if present)
    - expected_result_summary: expected result data (if present)
    - expected_answer: expected answer text (for StatusCheck)
    - device_context: device/environment context (if present)
    - raw_extra_keys: list of top-level keys for debugging
    """
    result: Dict[str, Any] = {
        "annotation": None,
        "expected_result_summary": None,
    }
    if not raw_path.exists():
        return result

    try:
        with open(raw_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError):
        return result

    extra = raw.get("extra_info", {})

    # annotation (scene-based eval)
    if "annotation" in extra:
        result["annotation"] = extra["annotation"]

    # expected_result (scene-based eval with high/low confidence)
    er = extra.get("expected_result", {})
    if isinstance(er, dict):
        result["expected_result_summary"] = {
            "scenes": er.get("scenes", []),
            "high_confidence": er.get("high_confidence", []),
            "low_confidence": er.get("low_confidence", []),
            "reasoning": str(er.get("reasoning", ""))[:500],
        }
    elif er:
        result["expected_result_summary"] = er

    # expected_answer (StatusCheck eval — direct answer text)
    if "expected_answer" in extra:
        result["expected_answer"] = str(extra["expected_answer"])[:1000]

    # device_context / environment info
    for key in ("device_context", "environment", "context_info"):
        if key in extra:
            result[key] = extra[key]

    # Store top-level keys for debugging unknown structures
    result["raw_extra_keys"] = list(extra.keys()) if extra else list(raw.keys())

    return result


def _find_col(headers: list[Any], name: str) -> int | None:
    for idx, header in enumerate(headers):
        if header == name:
            return idx
    return None


def _is_full_score(cells: list[Any], score_col: int | None, full_score_value: float) -> bool:
    if score_col is None:
        return False
    score_val = cells[score_col].value
    if score_val is None:
        return False
    try:
        return float(score_val) == float(full_score_value)
    except (TypeError, ValueError):
        return False


def read_score_distribution(
    eval_dir: str | Path,
    detail_sheet: str | None = None,
) -> dict[str, Any]:
    """Compute per-score-value distribution for one eval dir.

    Canonical source is ``review.xlsx``'s detail sheet ``final_score`` column
    (same workbook Step 0 reads). Falls back to scanning
    ``cases/<case_id>/record.json`` ``result[0]`` when the xlsx or detail sheet
    is unavailable.

    Returns: {eval_dir, source, total_cases, full_score, distribution:
    [{score, count, ratio}], avg_score, full_count, zero_count}.
    """
    eval_dir = Path(eval_dir)
    scores: List[float] = []

    # Source 1: review.xlsx detail sheet (final_score column)
    source = "review.xlsx:detail"
    xlsx_path = eval_dir / "review.xlsx"
    if xlsx_path.exists():
        try:
            wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
            detail_ws = _select_detail_sheet(wb, detail_sheet)
            if detail_ws is not None:
                headers = [cell.value for cell in next(detail_ws.iter_rows(min_row=1, max_row=1))]
                score_col = _find_col(headers, "final_score")
                if score_col is not None:
                    for row in detail_ws.iter_rows(min_row=2, values_only=True):
                        if score_col >= len(row):
                            continue
                        val = row[score_col]
                        if val is None:
                            continue
                        try:
                            scores.append(float(val))
                        except (TypeError, ValueError):
                            continue
            wb.close()
        except Exception:
            scores = []

    # Source 2: fallback — scan cases/*/record.json result[0]
    if not scores:
        source = "cases:record.json"
        cases_dir = eval_dir / "cases"
        if cases_dir.exists():
            for case_id_dir in sorted(cases_dir.iterdir()):
                if not case_id_dir.is_dir():
                    continue
                rec_path = case_id_dir / "record.json"
                if not rec_path.exists():
                    continue
                try:
                    with open(rec_path, "r", encoding="utf-8") as f:
                        rec = json.load(f)
                    result = rec.get("result")
                    if result and isinstance(result, list) and len(result) > 0:
                        scores.append(float(result[0]))
                except (json.JSONDecodeError, OSError, TypeError, ValueError):
                    continue

    total = len(scores)
    counter: Dict[float, int] = {}
    for s in scores:
        key = round(s, 4)
        counter[key] = counter.get(key, 0) + 1

    full_score = max(scores) if scores else 1.0
    distribution = [
        {"score": s, "count": c, "ratio": round(c / total, 4) if total else 0.0}
        for s, c in sorted(counter.items())
    ]
    avg_score = round(sum(scores) / total, 4) if total else 0.0
    full_count = counter.get(round(full_score, 4), 0)
    zero_count = counter.get(0.0, 0)

    return {
        "eval_dir": str(eval_dir),
        "source": source,
        "total_cases": total,
        "full_score": full_score,
        "distribution": distribution,
        "avg_score": avg_score,
        "full_count": full_count,
        "zero_count": zero_count,
    }


def read_eval_info(eval_dir: str | Path) -> dict[str, Any]:
    """Read basic eval info from <eval_dir>/config.yaml.

    Extracts the xiaoaiclaw block (base_model, xc_env, device) plus batch
    output dir / input jsonl / task name and eval metric names, for use as a
    "评测基本信息" header in the report. Missing fields are returned as None.
    """
    import yaml  # local import — yaml is a project dependency

    cfg_path = Path(eval_dir) / "config.yaml"
    info: Dict[str, Any] = {
        "eval_dir": str(eval_dir),
        "task_name": None,
        "output_dir": None,
        "input_jsonl": None,
        "base_model": None,
        "xc_env": None,
        "device": None,
        "eval_metrics": [],
    }
    if not cfg_path.exists():
        info["config_path"] = None
        return info

    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    info["config_path"] = str(cfg_path)
    batch = cfg.get("batch", {}) or {}
    info["task_name"] = batch.get("task_name")
    info["output_dir"] = batch.get("output_dir")
    info["input_jsonl"] = batch.get("input_jsonl")

    xc = cfg.get("xiaoaiclaw", {}) or {}
    info["base_model"] = xc.get("base_model")
    info["xc_env"] = xc.get("xc_env")
    info["device"] = xc.get("device")

    eval_cfg = cfg.get("eval", {}) or {}
    metrics = []
    for m in eval_cfg.get("eval_metrics", []) or []:
        if isinstance(m, dict):
            metrics.append({"name": m.get("name"), "model": m.get("model"), "weight": m.get("weight")})
        elif isinstance(m, str):
            metrics.append({"name": m})
    info["eval_metrics"] = metrics

    return info


def _cmd_summary(args: argparse.Namespace) -> None:
    rows = []
    for eval_dir in args.eval_dirs:
        rows.append({"eval_dir": eval_dir, "summary": read_summary(eval_dir)})
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def _cmd_eval_info(args: argparse.Namespace) -> None:
    rows = [read_eval_info(eval_dir) for eval_dir in args.eval_dirs]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def _cmd_score_dist(args: argparse.Namespace) -> None:
    rows = [
        read_score_distribution(eval_dir, args.detail_sheet)
        for eval_dir in args.eval_dirs
    ]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def _cmd_write_categories(args: argparse.Namespace) -> None:
    with open(args.categories_json, "r", encoding="utf-8") as f:
        case_categories = json.load(f)
    result = write_back_categories(
        args.eval_dir, case_categories, args.full_score_value, args.detail_sheet
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _cmd_write_analysis(args: argparse.Namespace) -> None:
    result = write_analysis(
        args.eval_dir, args.analysis_json, args.full_score_value, args.detail_sheet
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _cmd_pre_extract(args: argparse.Namespace) -> None:
    result_path = pre_extract_cases(args.eval_dir, args.output)
    print(json.dumps({"output": result_path}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    summary = subparsers.add_parser("summary")
    summary.add_argument("eval_dirs", nargs="+")
    summary.set_defaults(func=_cmd_summary)

    write_categories = subparsers.add_parser("write-categories")
    write_categories.add_argument("eval_dir")
    write_categories.add_argument("categories_json")
    write_categories.add_argument("full_score_value", type=float)
    write_categories.add_argument(
        "--detail-sheet", default=None,
        help="目标 detail sheet 名；未指定则选行数最多的 detail_* sheet",
    )
    write_categories.set_defaults(func=_cmd_write_categories)

    write_analysis_cmd = subparsers.add_parser("write-analysis")
    write_analysis_cmd.add_argument("eval_dir")
    write_analysis_cmd.add_argument("analysis_json")
    write_analysis_cmd.add_argument("full_score_value", type=float)
    write_analysis_cmd.add_argument(
        "--detail-sheet", default=None,
        help="目标 detail sheet 名；未指定则选行数最多的 detail_* sheet",
    )
    write_analysis_cmd.set_defaults(func=_cmd_write_analysis)

    pre_extract = subparsers.add_parser("pre-extract")
    pre_extract.add_argument("eval_dir")
    pre_extract.add_argument("--output", default=None)
    pre_extract.set_defaults(func=_cmd_pre_extract)

    score_dist = subparsers.add_parser(
        "score-dist",
        help="统计每个分数值的 case 数与占比（Step 3 分数分布）",
    )
    score_dist.add_argument("eval_dirs", nargs="+")
    score_dist.add_argument(
        "--detail-sheet", default=None,
        help="目标 detail sheet 名；未指定则选行数最多的 detail_* sheet",
    )
    score_dist.set_defaults(func=_cmd_score_dist)

    eval_info = subparsers.add_parser(
        "eval-info",
        help="从 config.yaml 提取评测基本信息（base_model/xc_env/device 等）",
    )
    eval_info.add_argument("eval_dirs", nargs="+")
    eval_info.set_defaults(func=_cmd_eval_info)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
