"""normalize.py：最终评测目录归一化（精简方案 v0.12 §5 Rollout/Normalize）。

职责：
- 解析最终评测目录（cases/ 用例目录 + 结果 JSON + 交互轨迹 + 汇总 CSV），
  统一为 NormalizedCase 列表与质量报告；区分 scored / usable / 缺失 /
  远程失败 / unknown，不伪造分数。
- evaluator 严格取自配置（evaluation.evaluator）：只提取配置指定评测器的
  评分理由 / 维度 / parse_failed，绝不回退为 criteria 里的第一个键；
  指定评测器缺失时记硬数据质量标记且该用例不计分。
- usable 由配置 metrics.usable_rule 判定（如 score_gte_3），未知规则 fail-closed。
- parse_failed 经确定性规范化（0/1、"true"/"false" 等外部值 → bool/None）；
  非法值归 null 并记可统计质量标记，不悄悄吞掉。
- 文件缺失 / JSON 损坏（含编码错误）/ 读取失败是三类不同的质量标记。
- 空目录（无任何用例）fail-closed：ContractError，不写产物、不推进状态。
- 不调用任何专用结果分析技能（analyze-xiaoaiclaw-eval-results 为禁用委托）。

定位（v0.12 最小闭环）：本模块是纯解析库，不直接读写 run 状态——
基线 analysis 切分的归一化由 `analyze prepare` 内部调用并施加严格切分门禁；
候选 selection / holdout 结果的导入在阶段 4（compare/gate）复用同一实现。
原始目录只读；同目录哈希幂等复用；来源漂移拒绝覆盖（由调用方落盘时保证）。
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from . import __version__
from .lib.hashing import directory_hash
from .lib.jsonio import bounded_digest as _bounded_digest
from .lib.jsonio import load_typed_json as _load_case_file
from .lib.schema import validate
from .runctl import ContractError, load_schema, now_iso

CREATED_BY = f"normalize.py@{__version__}"

NORMALIZED_DIR = "normalized"
CSV_NAME = "所有数据.csv"

_USABLE_RULE_RE = re.compile(r"^score_gte_(\d+(?:\.\d+)?)$")

# 质量标记（稳定、可统计；不得随意改名，报告与测试依赖）
FLAG_MISSING_EVAL_RESULT = "missing_eval_result"
FLAG_INVALID_EVAL_RESULT = "invalid_eval_result_json"
FLAG_EVAL_RESULT_READ_ERROR = "eval_result_read_error"
FLAG_MISSING_TRAJECTORY = "missing_trajectory"
FLAG_INVALID_TRAJECTORY = "invalid_trajectory_json"
FLAG_TRAJECTORY_READ_ERROR = "trajectory_read_error"
FLAG_MISSING_CSV_ROW = "missing_csv_row"
FLAG_MISSING_SCORE = "missing_score"
FLAG_REMOTE_FAILED = "remote_failed"
FLAG_MISSING_EVALUATOR = "missing_configured_evaluator"
FLAG_INVALID_PARSE_FAILED = "invalid_parse_failed_value"

_ERROR_DIGEST_MAX = 120


def usable_threshold(rule: Any) -> float:
    """把 metrics.usable_rule 解析为分数阈值；未知规则 fail-closed。"""
    if not isinstance(rule, str):
        raise ContractError(f"metrics.usable_rule 必须是字符串，实际 {type(rule).__name__}")
    m = _USABLE_RULE_RE.match(rule.strip())
    if not m:
        raise ContractError(
            f"未知的 metrics.usable_rule {rule!r}；当前支持 score_gte_<数值>，"
            "新增规则必须先扩展 normalize.py 并补测试"
        )
    return float(m.group(1))


def require_evaluator_name(evaluator: Any) -> str:
    """配置指定的评测器名：非空白字符串，否则 fail-closed。"""
    if not isinstance(evaluator, str) or not evaluator.strip():
        raise ContractError(
            f"evaluation.evaluator 必须是非空白字符串，实际 {evaluator!r}；"
            "归一化只允许提取配置指定的评测器，禁止回退到第一个 criterion"
        )
    return evaluator.strip()


def normalize_parse_failed(value: Any) -> tuple[bool | None, str | None]:
    """parse_failed 外部值 → (bool|None, 非法值标记|None)。

    接受：False/0/"0"/"false"、True/1/"1"/"true"（字符串容忍大小写与首尾空白）、
    None（字段缺失）。其他一律 None 并返回 FLAG_INVALID_PARSE_FAILED。
    注意 bool 是 int 的子类，必须先判 bool 再判 int。
    """
    if value is None:
        return None, None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int):
        if value == 0:
            return False, None
        if value == 1:
            return True, None
        return None, FLAG_INVALID_PARSE_FAILED
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "0":
            return False, None
        if lowered == "1":
            return True, None
        if lowered == "false":
            return False, None
        if lowered == "true":
            return True, None
        return None, FLAG_INVALID_PARSE_FAILED
    return None, FLAG_INVALID_PARSE_FAILED


def eval_dir_hash(root: Path) -> str:
    """导出目录内容哈希（lib.hashing.directory_hash 的唯一入口，无排除规则）。"""
    return directory_hash(root)


def _load_csv(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {str(r.get("request_id", "")).strip(): r
                for r in csv.DictReader(f) if r.get("request_id")}


def _as_float(value: Any) -> float | None:
    if value in (None, "", "null"):
        return None
    if isinstance(value, bool):  # bool 是 int 子类，不能当成数值
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _parse_explanation(value: Any) -> tuple[dict, list[str]]:
    """还原评测器 explanation 中的结构化 outputs（评分理由来源）。"""
    errors: list[str] = []
    if not value:
        return {}, errors
    try:
        outer = json.loads(value) if isinstance(value, str) else value
        if isinstance(outer, dict) and isinstance(outer.get("data"), dict):
            out = outer["data"].get("outputs", outer["data"])
            if isinstance(out, dict):
                return out, errors
        if isinstance(outer, dict):
            return outer, errors
    except Exception as e:
        errors.append(f"explanation_parse_error:{type(e).__name__}")
    return {}, errors


def normalize_case(case_dir: Path, csv_row: dict[str, str], *,
                   threshold: float, csv_present: bool, evaluator: str) -> dict:
    """单个用例归一化；缺失 / 失败不崩溃，只记稳定质量标记。"""
    cid = case_dir.name
    ev, ev_flag, ev_digest = _load_case_file(case_dir / "eval_result.json",
                                             kind="eval_result")
    tr, tr_flag, tr_digest = _load_case_file(case_dir / "trajectory.json",
                                             kind="trajectory")
    flags: list[str] = []
    digests: dict[str, str] = {}
    for flag, digest in ((ev_flag, ev_digest), (tr_flag, tr_digest)):
        if flag:
            flags.append(flag)
            if digest:
                digests[flag] = digest
    if csv_present and not csv_row:
        flags.append(FLAG_MISSING_CSV_ROW)

    result = (ev or {}).get("result") or {}
    if not isinstance(result, dict):
        result = {}
    score = _as_float(result.get("final_score"))
    criteria = result.get("criteria") or {}
    if isinstance(criteria, list):
        criteria = {str(x.get("name", "criterion")): x
                    for x in criteria if isinstance(x, dict)}
    if not isinstance(criteria, dict):
        criteria = {}

    # 只提取配置指定的评测器；缺失不得回退猜测（P1-1）
    observed = sorted(str(k) for k in criteria)
    entry = criteria.get(evaluator)
    evaluator_found = isinstance(entry, dict)
    outputs: dict = {}
    if evaluator_found:
        outputs, parse_errors = _parse_explanation(entry.get("explanation"))
        flags.extend(parse_errors)
    else:
        flags.append(FLAG_MISSING_EVALUATOR)
        if observed:
            digests[FLAG_MISSING_EVALUATOR] = "observed: " + ",".join(observed)

    parse_failed, pf_flag = normalize_parse_failed(outputs.get("parse_failed"))
    if pf_flag:
        flags.append(pf_flag)
        digests[pf_flag] = f"value={outputs.get('parse_failed')!r}"[:_ERROR_DIGEST_MAX]

    if score is None:
        flags.append(FLAG_MISSING_SCORE)
    remote_failed = str(csv_row.get("status", "")).lower() in {
        "failed", "cancelled", "error"}
    if remote_failed:
        flags.append(FLAG_REMOTE_FAILED)

    trace = (tr or {}).get("trajectory") or []
    if not isinstance(trace, list):
        trace = []
    # 配置评测器缺失时分数不能归因到该评测器：不计分、不可用（fail-closed）
    scored = score is not None and not remote_failed and evaluator_found
    return {
        "case_id": cid,
        "query": csv_row.get("query", ""),
        "status": csv_row.get("status") or ("completed" if ev is not None else "unknown"),
        "evaluator": evaluator if evaluator_found else None,
        "score": score,
        "scored": scored,
        # usable 由配置阈值决定；缺失 / 失败的评分不可用，但仍计入全量分母
        "usable": scored and score >= threshold,
        "dimensions": outputs.get("dimension_scores") or {},
        "problem_tags": outputs.get("problem_tags") or [],
        "reasoning": outputs.get("reasoning") or "",
        "attribution": outputs.get("attribution_node") or "",
        "category": outputs.get("category_used") or "",
        "system_type": outputs.get("system_type_used") or "",
        "safety_gate": outputs.get("safety_gate") or {},
        "parse_failed": parse_failed,
        "trace": {
            # 只保留引用与摘要，不复制大轨迹（方案 §17 P2：读取成本）
            "path": str(case_dir / "trajectory.json"),
            "event_count": len(trace),
            "roles": sorted({str(x.get("role")) for x in trace
                             if isinstance(x, dict) and x.get("role")}),
        },
        "cost": {
            "steps": _as_float(csv_row.get("步数（steps）")),
            "rounds": _as_float(csv_row.get("轮次数（rounds）")),
            "tool_calls": _as_float(csv_row.get("工具调用次数（tool_calls）")),
            "tool_results": _as_float(csv_row.get("工具返回次数（tool_results）")),
            "duration_ms": _as_float(csv_row.get("慢系统总时长（total_duration_ms）")),
            "tokens": _as_float(csv_row.get("总token数（after_response_total_tokens）")),
        },
        "quality": {"ok": not flags, "flags": sorted(set(flags)),
                    "error_digests": digests},
        "source": {
            "eval_result": str(case_dir / "eval_result.json"),
            "trajectory": str(case_dir / "trajectory.json"),
            "csv": bool(csv_row),
        },
    }


def summarize(cases: list[dict], usable_rule: str) -> dict:
    flags: dict[str, int] = {}
    for c in cases:
        for f in c["quality"]["flags"]:
            flags[f] = flags.get(f, 0) + 1
    scores = [c["score"] for c in cases if c["scored"]]
    usable_count = sum(1 for c in cases if c["usable"])
    return {
        "case_count": len(cases),
        "scored_count": len(scores),
        "usable_count": usable_count,
        # 主指标分母 = 全部导入用例；评分子集指标单独报告
        "availability_rate": (usable_count / len(cases)) if cases else None,
        "scored_availability_rate": (usable_count / len(scores)) if scores else None,
        "scored_coverage": (len(scores) / len(cases)) if cases else None,
        "mean_score": (sum(scores) / len(scores)) if scores else None,
        "quality_flags": flags,
        "metric_policy": {
            "primary_metric": "availability_rate",
            "usable_rule": usable_rule,
            "denominator": "all_cases",
            "efficiency_metrics": "diagnostic_only",
        },
    }


def normalize_eval_dir(root: str | Path, *, usable_rule: str, run_id: str,
                       evaluator: str,
                       split_name: str | None = None,
                       expected_case_ids: list[str] | None = None) -> dict:
    """纯解析：导出目录 → NormalizedEval 产物（不落盘、不读 run 状态）。

    evaluator 必须显式给出（配置指定）；空目录 fail-closed。
    """
    evaluator = require_evaluator_name(evaluator)
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ContractError(f"最终评测目录不存在或不是目录: {root}")
    threshold = usable_threshold(usable_rule)
    csv_path = root / CSV_NAME
    rows = _load_csv(csv_path)
    cases_root = root / "cases" if (root / "cases").is_dir() else root
    case_dirs = sorted(p for p in cases_root.iterdir()
                       if p.is_dir()) if cases_root.exists() else []
    if not case_dirs:
        raise ContractError(
            f"最终评测目录没有任何用例目录（case_count=0）: {root}；"
            "空导入不得进入后续分析 / 门禁（fail-closed，方案 §16 阶段 1）"
        )
    cases = [normalize_case(d, rows.get(d.name, {}), threshold=threshold,
                            csv_present=csv_path.exists(), evaluator=evaluator)
             for d in case_dirs]
    observed = sorted({e for c in cases
                       for e in ([c["evaluator"]] if c["evaluator"] else [])})
    artifact: dict[str, Any] = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "eval_dir": str(root),
        "evaluator": evaluator,
        "observed_evaluators": observed,
        "usable_rule": usable_rule,
        "cases": cases,
        "summary": summarize(cases, usable_rule),
        "upstream": {"eval_dir_hash": eval_dir_hash(root)},
    }
    if split_name is not None and expected_case_ids is not None:
        actual = {c["case_id"] for c in cases}
        expected = set(expected_case_ids)
        # 切分符合性只记录不拦截：拦截是调用方职责
        # （analyze prepare 对 analysis 切分施加严格相等门禁）
        artifact["split"] = {
            "name": split_name,
            "expected_case_ids": sorted(expected),
            "missing_case_ids": sorted(expected - actual),
            "unexpected_case_ids": sorted(actual - expected),
        }
    validate(artifact, load_schema("normalized_eval.schema.json"))
    return artifact
