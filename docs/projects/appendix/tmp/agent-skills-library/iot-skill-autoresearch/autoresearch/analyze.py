"""analyze.py：只读分析（精简方案 v0.12 §5 Reflect/Aggregate）。

工作流（"Agent 起草、脚本校验落盘"，两个阶段、两条命令）：

1. `analyze prepare --run --eval-dir`（纯确定性，baseline_frozen 前置）：
   - 经 manifests.py 重验冻结 SplitManifest / SkillManifest（上游哈希链）；
   - 复用 normalize.py 解析基线评测目录，并施加严格 analysis 门禁：
     评测目录用例集必须与冻结 analysis 切分精确相等，任何 missing/unexpected
     都 exit 2，不写任何正式产物、不推进状态、不做静默过滤；
   - 逐用例提取轨迹事实并做确定性根因路由（只使用正向事实与数据质量标记），
     写出 `normalized/baseline_normalized_eval.json` 与
     `analysis/evidence_pack.json`（Agent 语义分析的输入证据包）。
2. Agent 阅读证据包（评分理由、轨迹事实、技能章节清单），起草
   `analysis_draft.json`（schema 约束的草稿：缺陷事实、用例层次、失败模式、
   章节映射）。Agent 不得直接写 EvidenceSet。
3. `analyze collect --run --draft <file>`（脚本校验落盘）：
   - 重验上游哈希链与评测目录哈希（prepare/collect 之间漂移 fail-closed）；
   - 校验草稿 schema、run_id、analysis_input_hash、引用闭合、章节命中、
     资格约束（reflect_on_success=false 时成功用例不得进入草稿）；
   - 合并：确定性非 unknown 层次优先（草稿异议记入 conflicts），
     unknown 用例采用草稿层次（无草稿保留 unknown）；
   - 失败簇 = 校验通过的草稿模式 + 未覆盖用例的确定性后备簇；
   - EvidenceSet 经 schema + evidence.validate_evidence_set_semantics
     双重校验后落盘，迁移 baseline_frozen → evidence_ready。

确定性边界：
- 根因层次只允许七类（evaluator / tool / orchestration / final_reply /
  infrastructure / none / unknown），这是架构层，不是任何评测器的业务
  taxonomy；核心运行时不内置任何评测器归因映射表；
- evaluator 原始 attribution_node / problem_tags 只作为可选辅助证据原样保留，
  不参与确定性路由；
- remote_failed / missing_eval_result / 结果文件读取失败等归 infrastructure；
  explanation_parse_error / missing_configured_evaluator（非派生）归 evaluator；
  轨迹缺失但评分理由完整时保留业务分析、证据质量降级；
- 截断轨迹不得产生负向事实（no_final_reply 只在轨迹完整且非空时成立）；
- 无法归因的非 none 用例保留 unknown 并记 unknown_reasons（MVP 验收：
  缺失证据表示为 unknown，不伪造结论）；
- 不调用任何专用结果分析技能（analyze-xiaoaiclaw-eval-results 为禁用委托）；
- 只读取 analysis 切分：不读取 selection / holdout 结果（holdout 不参与
  候选生成）；不生成候选、不修改目标技能。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import __version__
from .evidence import validate_evidence_set_semantics
from .lib.taxonomy import check_cluster_nature
from .lib.artifacts import (semantic_hash, write_artifact_idempotent,
                            write_text_idempotent)
from .lib.hashing import sha256_canonical_json
from .lib.jsonio import load_typed_json
from .lib.schema import load_json, validate
from .manifests import (load_and_verify_skill_manifest,
                        load_and_verify_split_manifest)
from .normalize import (FLAG_EVAL_RESULT_READ_ERROR, FLAG_INVALID_EVAL_RESULT,
                        FLAG_INVALID_PARSE_FAILED, FLAG_INVALID_TRAJECTORY,
                        FLAG_MISSING_CSV_ROW, FLAG_MISSING_EVAL_RESULT,
                        FLAG_MISSING_EVALUATOR, FLAG_MISSING_SCORE,
                        FLAG_MISSING_TRAJECTORY, FLAG_REMOTE_FAILED,
                        FLAG_TRAJECTORY_READ_ERROR, eval_dir_hash,
                        normalize_eval_dir, require_evaluator_name)
from .runctl import ContractError, RunControl, load_schema, now_iso

CREATED_BY = f"analyze.py@{__version__}"

ANALYSIS_DIR = "analysis"
NORMALIZED_BASELINE = "baseline_normalized_eval.json"
EVIDENCE_PACK_FILE = "evidence_pack.json"
EVIDENCE_SET_FILE = "evidence_set.json"
EVIDENCE_INDEX_FILE = "evidence_index.jsonl"
REPORT_FILE = "report.md"

# 反思对象切分（v0.12：analysis 用于反思；selection 用于候选门禁；
# holdout 用于泛化确认，二者在阶段 2 一律不读取）
ANALYSIS_SPLIT = "analysis"

# 确定性参数的固定取值（v0.12 §7：只有 reflect_on_success 是可调口径；
# 这两条安全性质固定开启，不开放配置）
MAX_TRACE_EVENTS_PER_CASE = 200
UNKNOWN_ON_MISSING_EVIDENCE = True

# 根因层次（架构层，固定七类；与具体评测器 taxonomy 无关）
LAYERS = ("evaluator", "tool", "orchestration", "final_reply",
          "infrastructure", "none", "unknown")

# 硬基础设施标记（P1-4）：远程失败 / 结果文件缺失或不可读 —— 评分根本不可信
HARD_INFRA_FLAGS = frozenset({
    FLAG_MISSING_EVAL_RESULT, FLAG_EVAL_RESULT_READ_ERROR,
    FLAG_INVALID_EVAL_RESULT, FLAG_REMOTE_FAILED,
})
# 评测器标记：配置评测器缺失（非 missing_eval_result 派生——硬基础设施先判）、
# 评分理由解析失败（前缀匹配 explanation_parse_error:<Type>）
EVALUATOR_FLAGS = frozenset({FLAG_MISSING_EVALUATOR})
# 轨迹质量标记：不直接决定层次——评分理由完整时只降级证据质量；
# 轨迹与评分理由都缺失时才归 infrastructure
TRACE_QUALITY_FLAGS = frozenset({
    FLAG_MISSING_TRAJECTORY, FLAG_INVALID_TRAJECTORY, FLAG_TRAJECTORY_READ_ERROR,
})
# 只降级证据质量、不影响层次路由的标记
DEGRADED_QUALITY_FLAGS = frozenset({
    FLAG_MISSING_CSV_ROW, FLAG_INVALID_PARSE_FAILED, FLAG_MISSING_SCORE,
})

_HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*?)\s*$")
_EXPLANATION_PARSE_PREFIX = "explanation_parse_error"

_CONFIDENCES = ("high", "medium", "low")


# ---------------------------------------------------------------- 轨迹事实提取

def extract_trace_facts(trajectory: Any, *, max_events: int,
                        skill_names: list[str]) -> dict:
    """从交互轨迹事件列表提取确定性事实（不评估正确性，只统计可观察信号）。

    事件形态（真实样例校准）：assistant 事件的 content 是块列表，
    `{"type": "toolCall", "id", "name", "arguments"}` 描述工具调用，
    `{"type": "text", "text"}` 是回复文本；toolResult 事件带
    `toolCallId` / `toolName` / `isError`。

    截断安全（P1-3）：`truncated=true` 时已观察到的正向事实（工具错误、
    重复调用）仍然成立；依赖完整轨迹的负向事实由路由层按 truncated 屏蔽。
    """
    events = [e for e in (trajectory or []) if isinstance(e, dict)]
    truncated = len(events) > max_events
    if truncated:
        events = events[:max_events]

    calls: list[dict] = []
    results: dict[str, dict] = {}
    for e in events:
        role = e.get("role")
        if role == "assistant":
            content = e.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "toolCall":
                    calls.append({
                        "id": str(block.get("id") or ""),
                        "name": str(block.get("name") or ""),
                        "arguments": str(block.get("arguments") or ""),
                    })
        elif role == "toolResult":
            cid = str(e.get("toolCallId") or "")
            results[cid] = {
                "name": str(e.get("toolName") or ""),
                "is_error": bool(e.get("isError")),
            }

    tool_errors: list[str] = []
    for call in calls:
        res = results.get(call["id"])
        if res is not None and res["is_error"]:
            tool_errors.append(call["name"] or res["name"])
    # 结果存在但找不到对应调用（id 断裂或调用被截断）只计数、不参与根因路由
    orphan_results = sum(1 for cid in results
                         if cid and cid not in {c["id"] for c in calls})

    signature_counts: dict[tuple[str, str], int] = {}
    for call in calls:
        key = (call["name"], call["arguments"])
        signature_counts[key] = signature_counts.get(key, 0) + 1
    repeated = sum(1 for n in signature_counts.values() if n >= 2)

    final_reply_present = False
    for e in reversed(events):
        if e.get("role") != "assistant":
            continue
        content = e.get("content")
        if isinstance(content, list):
            final_reply_present = any(
                isinstance(b, dict) and b.get("type") == "text"
                and str(b.get("text") or "").strip() for b in content)
        elif isinstance(content, str):
            final_reply_present = bool(content.strip())
        break

    read_target_skill = any(
        marker in call["arguments"]
        for call in calls
        for skill in skill_names
        for marker in (f"skills/{skill}", f"/{skill}/SKILL.md", f"/{skill}/references")
    )

    return {
        "event_count": len(events),
        "truncated": truncated,
        "tool_call_count": len(calls),
        "tool_error_count": len(tool_errors),
        "tool_errors": sorted(set(tool_errors)),
        "orphan_tool_results": orphan_results,
        "repeated_tool_calls": repeated,
        "final_reply_present": final_reply_present,
        "read_target_skill": read_target_skill,
    }


# ---------------------------------------------------------------- 确定性根因路由

def route_layer(case: dict, facts: dict, *,
                unknown_on_missing: bool) -> tuple[str, str, list[str], list[str]]:
    """(layer, layer_source, signals, unknown_reasons)；判定顺序固定、可测试。

    顺序（P1-4 修正后）：硬基础设施标记 → 评测器标记 → 正向轨迹信号 →
    完整轨迹的负向事实 → none → （轨迹与评分理由双缺失 → infrastructure）→
    unknown。评测器 attribution_node / problem_tags 不参与路由（P1-1）。
    """
    flags = set(case["quality"]["flags"])
    signals: list[str] = []
    unknown_reasons: list[str] = []

    # 1. 硬基础设施：远程失败 / 结果文件缺失或不可读（评分不可信，先判）
    hard_infra = sorted(f for f in flags if f in HARD_INFRA_FLAGS)
    if hard_infra:
        return "infrastructure", "quality_flags", [f"flag:{f}" for f in hard_infra], []
    # 2. 评测器：配置评测器缺失（非派生）/ 评分理由解析失败
    ev_flags = sorted(f for f in flags
                      if f in EVALUATOR_FLAGS
                      or f.startswith(_EXPLANATION_PARSE_PREFIX))
    if ev_flags:
        return "evaluator", "quality_flags", [f"flag:{f}" for f in ev_flags], []

    # 3. 正向轨迹信号（截断后仍成立的已观察事实）
    if facts["tool_error_count"] > 0:
        signals.append("tool_error:" + ",".join(facts["tool_errors"]))
        return "tool", "trace_signals", signals, unknown_reasons
    if facts["repeated_tool_calls"] > 0:
        signals.append(f"repeated_tool_call:{facts['repeated_tool_calls']}")
        return "orchestration", "trace_signals", signals, unknown_reasons
    # 4. 负向事实只在“已观察到完整轨迹”时成立（P1-3：截断不得断言
    # no_final_reply；P1-4：轨迹缺失/为空时无从观察终态，同样不得断言）
    if (not facts["truncated"] and case["scored"]
            and facts["event_count"] > 0 and not facts["final_reply_present"]):
        signals.append("no_final_reply")
        return "final_reply", "trace_signals", signals, unknown_reasons

    # 5. 无失败信号
    if case["usable"]:
        return "none", "no_failure_signals", signals, unknown_reasons

    # 6. 轨迹与评分理由都缺失 → 数据 / 基础设施问题，不形成业务缺陷
    trace_flags = sorted(f for f in flags if f in TRACE_QUALITY_FLAGS)
    if trace_flags and not case["scored"] and not (case.get("reasoning") or ""):
        return "infrastructure", "quality_flags", [f"flag:{f}" for f in trace_flags], []

    # 7. unknown（证据不足；截断是显式原因之一）
    if facts["truncated"]:
        unknown_reasons.append("trace_truncated_before_terminal_event")
    if facts["event_count"] == 0 and case["score"] is None:
        unknown_reasons.append("no_score_and_no_trace")
    if not unknown_reasons:
        unknown_reasons.append("low_score_without_deterministic_evidence")
    if not unknown_on_missing:
        raise ContractError(
            f"用例 {case['case_id']} 无法确定根因层次，且配置 "
            f"analysis.unknown_on_missing_evidence=false（fail-closed）；"
            f"原因: {sorted(set(unknown_reasons))}"
        )
    return "unknown", "unknown_on_missing_evidence", signals, unknown_reasons


def evidence_quality_of(case: dict, facts: dict) -> str:
    """证据质量（与根因层次正交，P1-4）：insufficient / degraded / complete。"""
    flags = set(case["quality"]["flags"])
    if (flags & HARD_INFRA_FLAGS or flags & EVALUATOR_FLAGS
            or any(f.startswith(_EXPLANATION_PARSE_PREFIX) for f in flags)):
        return "insufficient"
    if flags & TRACE_QUALITY_FLAGS or flags & DEGRADED_QUALITY_FLAGS \
            or facts["truncated"]:
        return "degraded"
    return "complete"


def build_case_evidence(case: dict, facts: dict, *, unknown_on_missing: bool,
                        reflect_on_success: bool) -> dict:
    """单用例确定性证据记录（证据包形态；语义合并前的全部确定性事实）。"""
    layer, source, signals, unknown_reasons = route_layer(
        case, facts, unknown_on_missing=unknown_on_missing)
    refs = [case["case_id"]]
    if case.get("reasoning"):
        refs.append(f"{case['case_id']}#evaluator-reasoning")
    if facts["tool_call_count"] > 0:
        refs.append(f"{case['case_id']}#tool-calls:{facts['tool_call_count']}")
    return {
        "case_id": case["case_id"],
        "score": case["score"],
        "scored": case["scored"],
        "usable": case["usable"],
        "deterministic_layer": layer,
        "layer_source": source,
        "signals": sorted(set(signals)),
        "unknown_reasons": sorted(set(unknown_reasons)),
        "quality_flags": case["quality"]["flags"],
        "evidence_quality": evidence_quality_of(case, facts),
        # reflect_on_success=false 时成功用例不进入失败簇与阶段 3 提案输入
        "eligible_for_reflection": (not case["usable"]) or reflect_on_success,
        # 评测器原始归因只作辅助证据保留，不参与路由（P1-1）
        "attribution_node": case.get("attribution") or None,
        "problem_tags": case.get("problem_tags") or [],
        "reasoning": case.get("reasoning") or "",
        "trace": {
            "path": case["trace"]["path"],
            "event_count": facts["event_count"],
            "truncated": facts["truncated"],
            "tool_call_count": facts["tool_call_count"],
            "tool_error_count": facts["tool_error_count"],
            "tool_errors": facts["tool_errors"],
            "orphan_tool_results": facts["orphan_tool_results"],
            "repeated_tool_calls": facts["repeated_tool_calls"],
            "final_reply_present": facts["final_reply_present"],
            "read_target_skill": facts["read_target_skill"],
        },
        "evidence_refs": refs,
    }


# ---------------------------------------------------------------- 技能章节清单

def parse_skill_sections(skill_root: Path, manifest: dict) -> list[dict]:
    """目标技能章节清单（SKILL.md 标题；章节映射的确定性输入）。

    文件哈希一致性由 manifests.load_and_verify_skill_manifest 逐项重验，
    此处只解析标题，不重复校验；paths 相对 skill_root（v0.12 单技能清单）。
    """
    entries = {e["path"]: e["sha256"] for e in manifest["paths"]}
    skill_name = manifest["skill_name"]
    skill_md = skill_root / "SKILL.md"
    rel = "SKILL.md"
    if rel not in entries:
        raise ContractError(
            f"技能清单 {skill_name} 不含 {rel}，无法做章节映射（fail-closed）")
    sections = []
    for lineno, line in enumerate(
            skill_md.read_text(encoding="utf-8").splitlines(), start=1):
        m = _HEADING_RE.match(line)
        if m:
            sections.append({"skill": skill_name, "path": rel,
                             "title": m.group(2), "line": lineno})
    return sections


# ---------------------------------------------------------------- 证据包

def compute_analysis_input_hash(normalized: dict, *, analysis_config: dict,
                                skill_hashes: dict[str, str],
                                split_manifest_hash: str) -> str:
    """幂等键：归一化产物 + 全部 analysis 配置 + 技能哈希 + 切分哈希。

    reflect_on_success 必须参与（P1-5）：配置变化 → 输入哈希变化 →
    旧 EvidenceSet 不得被错误复用。
    """
    return sha256_canonical_json({
        "normalized_semantic_hash": semantic_hash(normalized),
        "analysis_config": {
            "max_trace_events_per_case":
                analysis_config["max_trace_events_per_case"],
            "unknown_on_missing_evidence":
                analysis_config["unknown_on_missing_evidence"],
            "reflect_on_success": analysis_config["reflect_on_success"],
        },
        "skill_hashes": skill_hashes,
        "split_manifest_hash": split_manifest_hash,
    })


def build_evidence_pack(normalized: dict, *, run_id: str,
                        analysis_config: dict, skill_sections: list[dict],
                        split_manifest_hash: str,
                        skill_manifest_hashes: dict[str, str],
                        skill_hashes: dict[str, str],
                        normalized_ref: str) -> dict:
    """NormalizedEval（baseline）→ 证据包（不落盘、不读 run 状态）。"""
    unknown_on_missing = analysis_config["unknown_on_missing_evidence"]
    reflect = analysis_config["reflect_on_success"]
    max_events = analysis_config["max_trace_events_per_case"]
    skill_names = sorted(skill_hashes)

    records: list[dict] = []
    for case in normalized["cases"]:
        traj, flag, _digest = load_typed_json(case["trace"]["path"],
                                              kind="trajectory")
        if flag:
            # 归一化已在用例质量标记中记录同类型问题；此处按空轨迹继续，
            # 层次路由经质量标记 / 双缺失规则降级，不重复造标记。
            trajectory: list = []
        else:
            trajectory = (traj or {}).get("trajectory") or []
            if not isinstance(trajectory, list):
                trajectory = []
        facts = extract_trace_facts(trajectory, max_events=max_events,
                                    skill_names=skill_names)
        records.append(build_case_evidence(
            case, facts, unknown_on_missing=unknown_on_missing,
            reflect_on_success=reflect))

    layer_summary = {layer: 0 for layer in LAYERS}
    for rec in records:
        layer_summary[rec["deterministic_layer"]] += 1

    input_hash = compute_analysis_input_hash(
        normalized, analysis_config=analysis_config, skill_hashes=skill_hashes,
        split_manifest_hash=split_manifest_hash)
    return {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "split": ANALYSIS_SPLIT,
        "eval_dir": normalized["eval_dir"],
        "eval_dir_hash": normalized["upstream"]["eval_dir_hash"],
        "normalized_ref": normalized_ref,
        "normalized_eval_hash": semantic_hash(normalized),
        "evaluator": normalized["evaluator"],
        "reflect_on_success": reflect,
        "unknown_on_missing_evidence": unknown_on_missing,
        "max_trace_events_per_case": max_events,
        "analysis_input_hash": input_hash,
        "upstream": {
            "eval_dir_hash": normalized["upstream"]["eval_dir_hash"],
            "normalized_eval_hash": semantic_hash(normalized),
            "split_manifest_hash": split_manifest_hash,
            "skill_manifest_hashes": skill_manifest_hashes,
            "skill_hashes": skill_hashes,
        },
        "skill_sections": skill_sections,
        "cases": records,
        "summary": {
            "case_count": len(records),
            "scored_count": sum(1 for r in records if r["scored"]),
            "usable_count": sum(1 for r in records if r["usable"]),
            "eligible_for_reflection_count":
                sum(1 for r in records if r["eligible_for_reflection"]),
            "deterministic_layer_summary": layer_summary,
        },
    }


# ---------------------------------------------------------------- 草稿校验与合并

def _pending_mapping(reason: str = "semantic_analysis_pending") -> dict:
    return {"status": "unknown", "refs": [], "reason": reason}


def _check_draft_refs(refs, *, case_ids: set[str], where: str) -> None:
    for ref in refs:
        base = ref.split("#", 1)[0]
        if base not in case_ids:
            raise ContractError(
                f"分析草稿{where}引用了不存在的用例: {ref!r}（引用必须闭合）")


def _check_draft_section_refs(refs, *, inventory: set[tuple], case_ids: set[str],
                              where: str) -> None:
    for ref in refs:
        key = (ref["skill"], ref["path"], ref["title"], ref["line"])
        if key not in inventory:
            raise ContractError(
                f"分析草稿{where}的章节映射指向不存在的冻结章节: "
                f"{ref['skill']} {ref['path']}:{ref['line']} {ref['title']!r}"
                "（无法映射时须显式 status=unknown，不得猜测）")
        _check_draft_refs(ref.get("evidence_refs") or [], case_ids=case_ids,
                          where=where + "章节映射")


def validate_analysis_draft(draft: dict, pack: dict) -> None:
    """草稿 → 正式 EvidenceSet 前的语义校验（schema 之外，fail-closed）。"""
    if draft["run_id"] != pack["run_id"]:
        raise ContractError(
            f"分析草稿 run_id={draft['run_id']!r} 与证据包 {pack['run_id']!r} 不一致")
    if draft["analysis_input_hash"] != pack["analysis_input_hash"]:
        raise ContractError(
            "分析草稿 analysis_input_hash 与证据包不一致"
            "（过期或异源草稿，拒绝落盘；请基于最新 evidence_pack.json 重新起草）")

    by_id = {c["case_id"]: c for c in pack["cases"]}
    case_ids = set(by_id)
    inventory = {(s["skill"], s["path"], s["title"], s["line"])
                 for s in pack["skill_sections"]}

    seen_cases: set[str] = set()
    for entry in draft["cases"]:
        cid = entry["case_id"]
        if cid in seen_cases:
            raise ContractError(f"分析草稿用例条目重复: {cid!r}")
        seen_cases.add(cid)
        rec = by_id.get(cid)
        if rec is None:
            raise ContractError(f"分析草稿引用了不存在的用例: {cid!r}")
        if not rec["eligible_for_reflection"]:
            raise ContractError(
                f"分析草稿包含成功用例 {cid!r}，但配置 reflect_on_success=false"
                "（成功用例不进入语义分析与失败簇；如需分析成功轨迹请改配置重跑）")
        for defect in entry["defects"]:
            _check_draft_refs(defect["evidence_refs"], case_ids=case_ids,
                              where=f"用例 {cid} 缺陷事实")
        _check_draft_section_refs(entry["section_mapping"]["refs"],
                                  inventory=inventory, case_ids=case_ids,
                                  where=f"用例 {cid} ")

    seen_patterns: set[str] = set()
    pattern_member: dict[str, str] = {}
    for pattern in draft["patterns"]:
        pid = pattern["pattern_id"]
        if pid in seen_patterns:
            raise ContractError(f"分析草稿 pattern_id 重复: {pid!r}")
        seen_patterns.add(pid)
        for cid in pattern["case_ids"]:
            rec = by_id.get(cid)
            if rec is None:
                raise ContractError(
                    f"分析草稿模式 {pid!r} 引用了不存在的用例: {cid!r}")
            if not rec["eligible_for_reflection"]:
                raise ContractError(
                    f"分析草稿模式 {pid!r} 包含成功用例 {cid!r}，但配置 "
                    "reflect_on_success=false（成功用例不进入失败簇）")
            if cid in pattern_member:
                raise ContractError(
                    f"用例 {cid!r} 同时出现在模式 {pattern_member[cid]!r} 与 "
                    f"{pid!r}（一个失败用例只能归属一个模式）")
            pattern_member[cid] = pid
        _check_draft_section_refs(pattern["section_mapping"]["refs"],
                                  inventory=inventory, case_ids=case_ids,
                                  where=f"模式 {pid} ")
        # 失败性质 ↔ 补丁策略联动（禁止只增不减的第一道闸门；口径见 lib/taxonomy）
        nature_error = check_cluster_nature(pattern)
        if nature_error:
            raise ContractError(f"分析草稿{nature_error}")

    # 用例条目的 pattern_ids 必须与模式的 case_ids 双向一致
    for entry in draft["cases"]:
        for pid in entry["pattern_ids"]:
            if pid not in seen_patterns:
                raise ContractError(
                    f"用例 {entry['case_id']} 的 pattern_ids 引用不存在的模式 {pid!r}")
            if pattern_member.get(entry["case_id"]) != pid:
                raise ContractError(
                    f"用例 {entry['case_id']} 声明属于模式 {pid!r}，但该模式的 "
                    "case_ids 未包含此用例（成员归属必须双向一致）")


def merge_draft(pack: dict, draft: dict) -> tuple[list[dict], list[dict]]:
    """证据包 × 校验通过的草稿 → (merged cases, clusters)。

    合并优先级：确定性非 unknown 层次优先（草稿异议记入 conflicts）；
    unknown 用例采用草稿层次（无草稿保留 unknown 并标记
    semantic_analysis_pending）。
    """
    draft_cases = {e["case_id"]: e for e in draft["cases"]}
    patterns = {p["pattern_id"]: p for p in draft["patterns"]}

    cases: list[dict] = []
    for rec in pack["cases"]:
        entry = draft_cases.get(rec["case_id"])
        det = rec["deterministic_layer"]
        conflicts: list[dict] = []
        if not rec["eligible_for_reflection"]:
            final, source, confidence = det, rec["layer_source"], "high"
            defects: list[dict] = []
            section_mapping = _pending_mapping("reflect_on_success_disabled")
        elif det != "unknown":
            final, source, confidence = det, rec["layer_source"], "high"
            defects = entry["defects"] if entry else []
            if entry and entry["layer"] != det:
                conflicts.append({
                    "field": "layer",
                    "deterministic": det,
                    "draft": entry["layer"],
                    "resolution": "deterministic_wins",
                })
            section_mapping = (entry["section_mapping"] if entry
                               else _pending_mapping())
        elif entry is not None:
            final, source = entry["layer"], "analysis_draft"
            confidence = entry["confidence"]
            defects = entry["defects"]
            section_mapping = entry["section_mapping"]
        else:
            final, source, confidence = (
                "unknown", "unknown_on_missing_evidence", "low")
            defects = []
            section_mapping = _pending_mapping()

        unknown_reasons = list(rec["unknown_reasons"])
        if final == "unknown" and "semantic_analysis_pending" not in unknown_reasons:
            unknown_reasons.append("semantic_analysis_pending")
        pattern_ids = sorted(pid for pid, p in patterns.items()
                             if rec["case_id"] in p["case_ids"])
        cases.append({
            "case_id": rec["case_id"],
            "score": rec["score"],
            "scored": rec["scored"],
            "usable": rec["usable"],
            "layer": final,
            "layer_source": source,
            "layer_confidence": confidence,
            "evidence_quality": rec["evidence_quality"],
            "eligible_for_reflection": rec["eligible_for_reflection"],
            "signals": rec["signals"],
            "quality_flags": rec["quality_flags"],
            "unknown_reasons": sorted(set(unknown_reasons)),
            "attribution_node": rec["attribution_node"],
            "problem_tags": rec["problem_tags"],
            "defects": defects,
            "conflicts": conflicts,
            "pattern_ids": pattern_ids,
            "section_mapping": section_mapping,
            "evidence_refs": rec["evidence_refs"],
            "trace": rec["trace"],
            "reasoning": rec["reasoning"],
        })

    # 草稿模式 → 正式失败簇（统计字段由成员重算，不信任草稿自报数字）
    by_id = {c["case_id"]: c for c in cases}
    clusters: list[dict] = []
    covered: set[str] = set()
    for pattern in draft["patterns"]:
        member_ids = sorted(pattern["case_ids"])
        covered.update(member_ids)
        members = [by_id[cid] for cid in member_ids]
        for m in members:
            if m["layer"] != pattern["layer"]:
                raise ContractError(
                    f"模式 {pattern['pattern_id']!r} 层次 {pattern['layer']!r} 与成员 "
                    f"{m['case_id']} 最终层次 {m['layer']!r} 不一致（拒绝落盘）")
        scored = [m["score"] for m in members if m["score"] is not None]
        clusters.append({
            "cluster_id": pattern["pattern_id"],
            "source": "analysis_draft",
            "layer": pattern["layer"],
            "key": pattern["title"],
            "case_count": len(members),
            "case_ids": member_ids,
            "scored_count": len(scored),
            "mean_score": (sum(scored) / len(scored)) if scored else None,
            "example_refs": [f"{m['case_id']}#evaluator-reasoning"
                             for m in members[:3] if m["reasoning"]],
            "representative_reasoning": next(
                (m["reasoning"] for m in members if m["reasoning"]), ""),
            "summary": pattern["summary"],
            "confidence": pattern["confidence"],
            "section_mapping": pattern["section_mapping"],
            # 失败性质与建议策略随簇传播，供 propose 核对编辑定性
            "failure_nature": pattern["failure_nature"],
            "recommended_actions": list(pattern.get("recommended_actions") or []),
        })

    # 未被草稿覆盖的正式失败用例 → 确定性后备簇（不丢证据）
    groups: dict[tuple[str, str], list[dict]] = {}
    for case in cases:
        if not case["eligible_for_reflection"] or case["layer"] == "none":
            continue
        if case["case_id"] in covered:
            continue
        if case["layer"] == "unknown":
            key = ";".join(case["unknown_reasons"]) or "unknown"
        else:
            key = ";".join(case["signals"]) or case["layer"]
        groups.setdefault((case["layer"], key), []).append(case)
    for (layer, key) in sorted(groups):
        members = sorted(groups[(layer, key)], key=lambda c: c["case_id"])
        scored = [m["score"] for m in members if m["score"] is not None]
        cluster_id = f"{layer}:{key}"
        clusters.append({
            "cluster_id": cluster_id,
            "source": "deterministic_fallback",
            "layer": layer,
            "key": key,
            "case_count": len(members),
            "case_ids": [m["case_id"] for m in members],
            "scored_count": len(scored),
            "mean_score": (sum(scored) / len(scored)) if scored else None,
            "example_refs": [f"{m['case_id']}#evaluator-reasoning"
                             for m in members[:3] if m["reasoning"]],
            "representative_reasoning": next(
                (m["reasoning"] for m in members if m["reasoning"]), ""),
            "summary": "",
            "confidence": None,
            "section_mapping": _pending_mapping("no_draft_pattern_coverage"),
        })
        # 簇成员归属必须双向一致：后备簇同样回指成员的 pattern_ids
        for m in members:
            if cluster_id not in m["pattern_ids"]:
                m["pattern_ids"] = sorted(m["pattern_ids"] + [cluster_id])

    clusters.sort(key=lambda c: c["cluster_id"])
    return cases, clusters


def build_evidence_set(pack: dict, draft: dict) -> dict:
    """证据包 + 草稿 → EvidenceSet（不落盘；调用方负责 schema + 语义校验）。"""
    cases, clusters = merge_draft(pack, draft)
    layer_summary = {layer: 0 for layer in LAYERS}
    for case in cases:
        layer_summary[case["layer"]] += 1
    return {
        "schema_version": "1.0.0",
        "run_id": pack["run_id"],
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "split": ANALYSIS_SPLIT,
        "eval_dir": pack["eval_dir"],
        "eval_dir_hash": pack["eval_dir_hash"],
        "normalized_ref": pack["normalized_ref"],
        "analysis_input_hash": pack["analysis_input_hash"],
        "analysis_draft_hash": semantic_hash(draft),
        "evaluator": pack["evaluator"],
        "reflect_on_success": pack["reflect_on_success"],
        "unknown_on_missing_evidence": pack["unknown_on_missing_evidence"],
        "max_trace_events_per_case": pack["max_trace_events_per_case"],
        "layer_summary": layer_summary,
        "clusters": clusters,
        "cases": cases,
        "skill_sections": pack["skill_sections"],
        "summary": {
            "case_count": len(cases),
            "scored_count": sum(1 for c in cases if c["scored"]),
            "usable_count": sum(1 for c in cases if c["usable"]),
            "eligible_for_reflection_count":
                sum(1 for c in cases if c["eligible_for_reflection"]),
            "failing_count": sum(
                1 for c in cases
                if c["eligible_for_reflection"] and c["layer"] != "none"),
            "unknown_count": layer_summary["unknown"],
            "cluster_count": len(clusters),
        },
        "upstream": dict(pack["upstream"]),
    }


# ---------------------------------------------------------------- 报告渲染

_LAYER_TITLES = {
    "evaluator": "评测器", "tool": "工具", "orchestration": "流程编排",
    "final_reply": "最终回复", "infrastructure": "基础设施",
    "none": "无问题", "unknown": "未知（保留 unknown）",
}
_QUALITY_TITLES = {"complete": "完整", "degraded": "降级", "insufficient": "不足"}


def render_report_md(evidence: dict) -> str:
    """EvidenceSet → 中文 Markdown 报告（确定性渲染，供人工 / Agent 阅读）。"""
    s = evidence["summary"]
    quality_counts = {"complete": 0, "degraded": 0, "insufficient": 0}
    for case in evidence["cases"]:
        quality_counts[case["evidence_quality"]] += 1
    lines = [
        f"# 只读分析报告（{evidence['run_id']} / split={evidence['split']}）",
        "",
        "> 本报告是 EvidenceSet 的正式人读形态（Markdown）；`evidence_set.json` 是"
        "同一证据集的机读形态，二者解读同一份数据、不得各自为政。HTML 报告仅为"
        "可选增强，不是正式产物。",
        "",
        f"- 评测目录：`{evidence['eval_dir']}`（hash `{evidence['eval_dir_hash'][:20]}…`）",
        f"- 评测器：`{evidence['evaluator']}`；归一化产物：`{evidence['normalized_ref']}`",
        f"- 用例 {s['case_count']}；计分 {s['scored_count']}；可用 {s['usable_count']}；"
        f"进入反思 {s['eligible_for_reflection_count']}；"
        f"正式失败 {s['failing_count']}（其中 unknown {s['unknown_count']}）",
        f"- reflect_on_success={str(evidence['reflect_on_success']).lower()}；"
        f"证据质量 完整 {quality_counts['complete']} / 降级 {quality_counts['degraded']} / "
        f"不足 {quality_counts['insufficient']}",
        "",
        "## 根因层次汇总",
        "",
        "| 层次 | 用例数 |", "|---|---:|",
    ]
    for layer in LAYERS:
        lines.append(f"| {_LAYER_TITLES[layer]} | {evidence['layer_summary'][layer]} |")
    lines += ["", "## 失败簇", ""]
    if not evidence["clusters"]:
        lines.append("（无失败簇：没有符合条件的正式失败用例。）")
    for c in evidence["clusters"]:
        origin = "草稿模式" if c["source"] == "analysis_draft" else "确定性后备"
        lines.append(f"### `{c['cluster_id']}`（{c['case_count']} 例，{origin}）")
        mean = "—" if c["mean_score"] is None else f"{c['mean_score']:.3f}"
        lines.append(f"- 层次：{_LAYER_TITLES[c['layer']]}；均分：{mean}"
                     + (f"；置信度：{c['confidence']}" if c["confidence"] else ""))
        lines.append(f"- 用例：{', '.join(c['case_ids'][:10])}"
                     + (" …" if c["case_count"] > 10 else ""))
        if c["summary"]:
            lines.append(f"- 模式说明：{c['summary']}")
        mapping = c["section_mapping"]
        if mapping["status"] == "mapped":
            for ref in mapping["refs"]:
                lines.append(
                    f"- 章节映射：`{ref['skill']}` {ref['path']}:{ref['line']} "
                    f"{ref['title']}（{ref['relation']}，{ref['confidence']}）")
        if c["representative_reasoning"]:
            snippet = c["representative_reasoning"][:300]
            lines.append(f"- 代表性评分理由：{snippet}")
        lines.append("")
    conflicted = [c for c in evidence["cases"] if c["conflicts"]]
    if conflicted:
        lines += ["## 草稿与确定性路由的冲突（确定性优先）", ""]
        for case in conflicted:
            for conflict in case["conflicts"]:
                lines.append(
                    f"- {case['case_id']}：{conflict['field']} 确定性="
                    f"{conflict['deterministic']} 草稿={conflict['draft']} "
                    f"→ {conflict['resolution']}")
        lines.append("")
    lines += ["## 目标技能章节（章节映射的确定性输入）", ""]
    for sec in evidence["skill_sections"]:
        lines.append(f"- `{sec['skill']}` {sec['path']}:{sec['line']} {sec['title']}")
    lines += [
        "",
        "> 缺失或冲突证据降级为 unknown / 低置信，不做猜测；截断轨迹不产生",
        "> 负向事实；远程失败与评测器问题分层报告。本报告只读取 analysis",
        "> 切分，不读取 selection / holdout 结果。",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- 命令入口

def _analysis_inputs(config: dict) -> tuple[str, str, dict]:
    """从配置快照取 usable_rule / evaluator / analysis 配置（缺键 fail-closed）。

    v0.12 最小口径：只有 reflect_on_success 来自配置；截断上限与
    unknown 保留策略是固定安全性质（模块常量），同样计入 analysis_input_hash。
    """
    metrics = config.get("metrics") or {}
    rule = metrics.get("usable_rule")
    if rule is None:
        raise ContractError("配置快照缺少 metrics.usable_rule；无法判定 usable，fail-closed")
    evaluation = config.get("evaluation") or {}
    evaluator = require_evaluator_name(evaluation.get("evaluator"))
    analysis = config.get("analysis") or {}
    if "reflect_on_success" not in analysis:
        raise ContractError(
            "配置快照缺少 analysis.reflect_on_success；无法只读分析，fail-closed")
    if not isinstance(analysis["reflect_on_success"], bool):
        raise ContractError(
            f"analysis.reflect_on_success 必须是布尔值，"
            f"实际 {analysis['reflect_on_success']!r}")
    # 固定安全常量：配置若显式给出不同取值，属于"看似可调实则被忽略"的
    # 危险歧义，fail-closed 拒绝而不是静默吞掉
    for key, fixed in (("max_trace_events_per_case", MAX_TRACE_EVENTS_PER_CASE),
                       ("unknown_on_missing_evidence", UNKNOWN_ON_MISSING_EVIDENCE)):
        if key in analysis and analysis[key] != fixed:
            raise ContractError(
                f"analysis.{key} 在 v0.12 是固定安全常量 {fixed!r}（不可调），"
                f"配置给出 {analysis[key]!r}，fail-closed")
    analysis_config = {
        "reflect_on_success": analysis["reflect_on_success"],
        "max_trace_events_per_case": MAX_TRACE_EVENTS_PER_CASE,
        "unknown_on_missing_evidence": UNKNOWN_ON_MISSING_EVIDENCE,
    }
    return rule, evaluator, analysis_config


def _strict_analysis_gate(normalized: dict) -> None:
    """评测目录用例集必须与冻结 analysis 切分精确相等。

    任何 missing / unexpected 都 exit 2——不写任何正式产物、不推进状态、
    不做静默过滤（静默过滤会掩盖导出目录错误）。
    """
    split_info = normalized.get("split") or {}
    missing = split_info.get("missing_case_ids") or []
    unexpected = split_info.get("unexpected_case_ids") or []
    if missing or unexpected:
        raise ContractError(
            "评测目录用例集与冻结 analysis 切分不一致（严格隔离，fail-closed）："
            f"missing_case_ids={missing} unexpected_case_ids={unexpected}；"
            "阶段 2 只允许分析 analysis 切分用例，selection / holdout 不得进入，"
            "缺失 analysis 用例也不得继续。请修正评测导出目录或切分清单后重跑。")


def cmd_analyze_prepare(run_dir: str | Path, eval_dir: str | Path) -> int:
    """阶段 1/2：确定性证据包（baseline_frozen 前置；不推进状态）。"""
    rc = RunControl(run_dir)
    state = rc.require_state("baseline_frozen")
    config = rc.load_config_snapshot()["config"]
    rule, evaluator, analysis_config = _analysis_inputs(config)

    # 先重验冻结清单链（schema / run_id / 互斥 / 逐文件哈希 / 冻结引用）
    split_manifest = load_and_verify_split_manifest(rc)
    skill_manifest = load_and_verify_skill_manifest(rc)
    split_hash = sha256_canonical_json(split_manifest)
    skill_name = skill_manifest["skill_name"]
    skill_hashes = {skill_name: skill_manifest["skill_hash"]}
    skill_manifest_hashes = {skill_name: sha256_canonical_json(skill_manifest)}

    # 归一化（复用唯一实现）+ 严格 analysis 门禁（先于任何写入）
    analysis_ids = split_manifest["splits"][ANALYSIS_SPLIT]["case_ids"]
    normalized = normalize_eval_dir(
        eval_dir, usable_rule=rule, run_id=state["run_id"], evaluator=evaluator,
        split_name=ANALYSIS_SPLIT, expected_case_ids=analysis_ids)
    _strict_analysis_gate(normalized)

    # 技能章节清单（哈希已由清单校验重验）
    skill_sections = parse_skill_sections(
        Path(skill_manifest["skill_root"]), skill_manifest)

    norm_path = rc.run_dir / "normalized" / NORMALIZED_BASELINE
    pack = build_evidence_pack(
        normalized, run_id=state["run_id"], analysis_config=analysis_config,
        skill_sections=skill_sections, split_manifest_hash=split_hash,
        skill_manifest_hashes=skill_manifest_hashes, skill_hashes=skill_hashes,
        normalized_ref=str(norm_path))
    validate(pack, load_schema("evidence_pack.schema.json"))

    write_artifact_idempotent(norm_path, normalized)
    pack_path = rc.run_dir / ANALYSIS_DIR / EVIDENCE_PACK_FILE
    result = write_artifact_idempotent(pack_path, pack)

    s = pack["summary"]
    reused = "（幂等复用）" if result == "skipped_identical" else ""
    print(f"[analyze prepare] cases={s['case_count']} "
          f"deterministic={json.dumps(s['deterministic_layer_summary'])} "
          f"eligible={s['eligible_for_reflection_count']} → {pack_path}{reused}")
    print("[analyze prepare] 请基于证据包起草 analysis_draft.json，然后执行 "
          "bin/ar analyze collect --run <run_dir> --draft <file>")
    return 0


def cmd_analyze_collect(run_dir: str | Path, draft_path: str | Path) -> int:
    """阶段 2/2：校验草稿并落盘 EvidenceSet（→ evidence_ready）。"""
    rc = RunControl(run_dir)
    state = rc.require_state("baseline_frozen")
    config = rc.load_config_snapshot()["config"]

    pack_path = rc.run_dir / ANALYSIS_DIR / EVIDENCE_PACK_FILE
    if not pack_path.exists():
        raise ContractError(f"缺少证据包 {pack_path}；请先执行 bin/ar analyze prepare")
    pack = load_json(pack_path)
    validate(pack, load_schema("evidence_pack.schema.json"))
    if pack["run_id"] != state["run_id"]:
        raise ContractError(
            f"证据包 run_id={pack['run_id']!r} 与 run {state['run_id']!r} 不一致")

    # prepare/collect 之间的上游漂移 fail-closed：重验整条哈希链
    split_manifest = load_and_verify_split_manifest(rc)
    skill_manifest = load_and_verify_skill_manifest(rc)
    if sha256_canonical_json(split_manifest) != \
            pack["upstream"]["split_manifest_hash"]:
        raise ContractError("切分清单在 prepare 后被篡改（与证据包不一致）")
    skill_name = skill_manifest["skill_name"]
    skill_hashes = {skill_name: skill_manifest["skill_hash"]}
    if skill_hashes != pack["upstream"]["skill_hashes"]:
        raise ContractError("技能哈希在 prepare 后发生变化（与证据包不一致）")
    skill_manifest_hashes = {skill_name: sha256_canonical_json(skill_manifest)}
    if skill_manifest_hashes != pack["upstream"]["skill_manifest_hashes"]:
        raise ContractError("技能清单在 prepare 后被篡改（与证据包不一致）")
    normalized = load_json(pack["normalized_ref"])
    if semantic_hash(normalized) != pack["normalized_eval_hash"]:
        raise ContractError("归一化产物在 prepare 后被篡改（与证据包不一致）")
    if eval_dir_hash(Path(pack["eval_dir"])) != pack["eval_dir_hash"]:
        raise ContractError(
            f"评测目录在 prepare 后发生漂移: {pack['eval_dir']}（拒绝继续）")

    # 草稿：schema + 语义（run_id / 输入哈希 / 引用闭合 / 章节命中 / 资格）
    draft = load_json(draft_path)
    validate(draft, load_schema("analysis_draft.schema.json"))
    validate_analysis_draft(draft, pack)

    evidence = build_evidence_set(pack, draft)
    validate(evidence, load_schema("evidence_set.schema.json"))
    validate_evidence_set_semantics(
        evidence, normalized=normalized,
        expected_skill_names=set(skill_hashes))

    analysis_dir = rc.run_dir / ANALYSIS_DIR
    write_artifact_idempotent(analysis_dir / EVIDENCE_SET_FILE, evidence)
    index_content = "".join(
        json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n"
        for rec in evidence["cases"])
    write_text_idempotent(analysis_dir / EVIDENCE_INDEX_FILE, index_content)
    write_text_idempotent(analysis_dir / REPORT_FILE, render_report_md(evidence))

    rc.update_state_fields(
        CREATED_BY, baseline_analysis_eval_id=pack["eval_dir_hash"])
    rc.transition("analyze", actor=CREATED_BY, detail={
        "split": ANALYSIS_SPLIT,
        "eval_dir_hash": pack["eval_dir_hash"],
        "analysis_input_hash": evidence["analysis_input_hash"],
        "analysis_draft_hash": evidence["analysis_draft_hash"],
        "case_count": evidence["summary"]["case_count"],
        "failing_count": evidence["summary"]["failing_count"],
        "unknown_count": evidence["summary"]["unknown_count"],
        "cluster_count": evidence["summary"]["cluster_count"],
        "layer_summary": evidence["layer_summary"],
    })
    s = evidence["summary"]
    print(f"[analyze collect] cases={s['case_count']} failing={s['failing_count']} "
          f"unknown={s['unknown_count']} clusters={s['cluster_count']} "
          f"→ {analysis_dir / EVIDENCE_SET_FILE}")
    return 0
