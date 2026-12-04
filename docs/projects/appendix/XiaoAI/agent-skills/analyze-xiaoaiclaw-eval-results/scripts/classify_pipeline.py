#!/usr/bin/env python3
"""分类流水线编排器（L0→L3）：无 violations 场景下替代 classify_cases.py 的主入口。

层级（分类优化方案 v1.0）：
- L0 硬前置：skill_loaded=False → SkillRoutingError（框架问题，不叠标签）；
             flow_interruption=True → FlowInterruption（不进常规问题分类）。
- L1 信号检测：signal_detectors.run_detectors 无条件运行；
             确定性命中直接定主分类（severity 排序，并列按 detector 注册顺序）；
             评测器 tag 观点（classify_case）仅作一致/冲突佐证，不参与表决。
- L2 LLM 分类：无确定性命中时，--llm 且客户端可用 → classify_cases_llm.classify_batch
             （ThreadPoolExecutor 并发，--workers 生效，默认 4）；
             否则回退 tag 分类（classify_case），classification_source 标记 tag_fallback。
- L3 置信度与分歧队列：信号↔评测器冲突（如状态比对无矛盾但评测器判幻觉）
             → primary=EvaluatorTooStrict、置信度低、强制人工复核；
             LLM 逃生门（reasoning_insufficient/new_pattern）→ 人工复核 + 漂移指标。

用法：
    classify_pipeline.py <normalized_eval.json> <output.json> \
        [--parallel-metrics parallel_metrics.json] [--llm|--no-llm] \
        [--model mimo-v2.5-pro] [--workers 4] [--full-score v]

输出保持 classify_cases.py 的 {"cases": [...]} 契约（export_analysis_categories.py
可直接消费），另加 metadata（prompt/taxonomy 版本、分类来源分布、漂移指标、复核队列）。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# 不要 resolve()：skill 目录是 symlink（.claude/skills → agent-skills-library），resolve 后
# classify_cases_llm 会从库真实路径导入，_find_taxonomy_path 的"未解析路径"候选也随之变成
# 已解析路径，向上搜索到不了仓库根，taxonomy 静默回退 33-id 内置清单（2026-10-10 实跑踩坑）。
sys.path.insert(0, str(Path(__file__).parent))

from classify_cases import (  # noqa: E402
    ATTRIB_MAP,
    HALLUCINATION_STATUS_TAGS,
    PRIORITY_ORDER,
    aggregate_criteria,
    classify_case,
    is_control_query,
    is_non_query_dataset,
    resolve_full_score,
)
import signal_detectors  # noqa: E402
from signal_detectors import run_detectors  # noqa: E402

import classify_cases_llm as llm_mod  # noqa: E402

# 冲突检测：状态比对无矛盾时，评测器这些 tag/分类指控被信号驳斥。
# 并入 classify_cases 的评测器中文 tag 词表（"幻觉"/"事实错误" 等）。
_HALLUCINATION_TAGS = set(HALLUCINATION_STATUS_TAGS) | {
    "Hallucination-Status", "状态幻觉", "状态不一致",
}


def _base_record(case: dict, agg: dict) -> dict:
    """兼容 classify_cases.py 输出契约的公共字段。"""
    return {
        "case_id": case.get("case_id", ""),
        "score": case.get("score"),
        "query": case.get("query", ""),
        "problem_tags": agg["problem_tags"],
        "attribution_node": agg["attribution_node"],
        "reasoning": agg["reasoning"],
        "raw_violation_categories": agg["problem_tags"],
    }


def _hard_front_record(case: dict, agg: dict, category: str, evidence: str) -> dict:
    rec = _base_record(case, agg)
    rec.update(
        {
            "primary_category": category,
            "secondary_categories": [],
            "primary_attribution": "框架问题",
            "evidence_summary": evidence,
            "confidence": "高",
            "needs_human_review": False,
            "classification_source": "hard_front",
            "detector_hits": [],
            "conflict": None,
        }
    )
    return rec


def _severity_key(hit: dict, reg_order: dict[str, int]) -> tuple:
    """severity 优先（PRIORITY_ORDER 小者胜），并列按 detector 注册顺序。"""
    return (PRIORITY_ORDER.get(hit["category"], 8), reg_order.get(hit["category"], 99))


def _classify_pre(
    case: dict,
    is_non_query: bool,
    parallel_cases: list[dict] | None,
) -> dict:
    """L0 硬前置 + L1 信号检测 + 冲突路径 + 确定性命中（不含 L2，无 LLM 调用）。

    返回 {"record": rec}（已定类）或 {"pending": ctx}（进入 L2）；
    ctx 携带 classify_with_llm 所需 {case, signals, agg} 与 tag 回退/semi 提升所需状态。
    """
    agg = aggregate_criteria(case)
    # dataset 级判定可能因命名（如“工具合并集”）缺失关键词而失效；
    # 逐 case 控制意图兜底，避免控制类 case 的 NoEffectiveExec 被整体关闭。
    case_non_query = is_non_query or is_control_query(case.get("query", ""))

    # ---- L0 硬前置 ----
    ts = case.get("trajectory_summary") or {}
    skill_loaded = bool(ts.get("skill_loaded", case.get("skill_loaded", True)))
    if not skill_loaded:
        return {"record": _hard_front_record(
            case, agg, "SkillRoutingError",
            f"[已验证] trajectory_summary.skill_loaded=False（未加载 iot-control 技能）；"
            f"评测器原始 tags={agg['problem_tags']}；归因：技能路由/加载链路问题",
        )}
    if case.get("flow_interruption", False):
        return {"record": _hard_front_record(
            case, agg, "FlowInterruption",
            "[已验证] 流程中断：模型调用工具后无后续动作（不进入常规问题分类）",
        )}

    # ---- L1 信号检测（无条件运行）----
    det = run_detectors(case, is_non_query=case_non_query, parallel_cases=parallel_cases)
    signals, hits, refuted = det["signals"], det["hits"], det["refuted"]
    reg_order = {name: i for i, (name, _) in enumerate(signal_detectors.DETECTOR_REGISTRY)}
    deterministic_hits = [h for h in hits if h.get("determinism") == "deterministic"]
    semi_hits = [h for h in hits if h.get("determinism") == "semi"]

    # ---- 冲突路径：信号驳斥评测器幻觉指控 → EvaluatorTooStrict 候选 ----
    conflict = None
    tag_set = set(agg["problem_tags"])
    for ref in refuted:
        if ref["claim_category"] == "Hallucination-Status" and (tag_set & _HALLUCINATION_TAGS):
            conflict = {
                "type": "signal_vs_evaluator",
                "detail": ref["note"],
                "evaluator_tags": sorted(tag_set & _HALLUCINATION_TAGS),
            }
            break
    if conflict:
        rec = _base_record(case, agg)
        rec.update(
            {
                "primary_category": "EvaluatorTooStrict",
                "secondary_categories": [],
                "primary_attribution": "评测器问题",
                "evidence_summary": (
                    f"[评测器疑似误判] {conflict['detail']}；评测器 tags={sorted(tag_set & _HALLUCINATION_TAGS)}"
                ),
                "confidence": "低",
                "needs_human_review": True,
                "classification_source": "conflict_review",
                "detector_hits": hits,
                "conflict": conflict,
            }
        )
        return {"record": rec}

    # ---- 评测器 tag 观点（仅佐证，不表决）----
    tag_opinion = classify_case(case, is_non_query=case_non_query)

    # ---- L1 确定性命中直接定主分类 ----
    if deterministic_hits:
        deterministic_hits.sort(key=lambda h: _severity_key(h, reg_order))
        primary_hit = deterministic_hits[0]
        primary = primary_hit["category"]
        secondary = []
        seen = {primary}
        for h in deterministic_hits[1:] + semi_hits:
            if h["category"] not in seen:
                secondary.append(h["category"])
                seen.add(h["category"])
        agree = tag_opinion["primary_category"] == primary or primary in tag_opinion["secondary_categories"]
        confidence = "高" if agree else "中"
        if not agree and tag_opinion["primary_category"] not in ("Unclassified",):
            conflict = {
                "type": "detector_vs_tag",
                "detail": (
                    f"信号检测判 {primary}，评测器 tag 观点判 {tag_opinion['primary_category']}；以信号为准"
                ),
                "evaluator_tags": agg["problem_tags"][:5],
            }
        rec = _base_record(case, agg)
        rec.update(
            {
                "primary_category": primary,
                "secondary_categories": secondary,
                "primary_attribution": ATTRIB_MAP.get(primary, "待人工复核"),
                "evidence_summary": (
                    f"[信号检测-{primary_hit['determinism']}] {primary_hit['summary']}；"
                    f"评测器 tags={agg['problem_tags'][:5]}；评测器推理: {agg['reasoning'][:150]}"
                ),
                "confidence": confidence,
                "needs_human_review": not agree and tag_opinion["primary_category"] != "Unclassified",
                "classification_source": "detector",
                "detector_hits": hits,
                "conflict": conflict,
            }
        )
        return {"record": rec}

    # ---- L2 候选：收集 pending 上下文，LLM/tag 回退由 _classify_finish 完成 ----
    # 半确定性命中作为提示注入 LLM 信号区
    if semi_hits:
        signals["semi_detector_hints"] = [h["summary"] for h in semi_hits]
    return {
        "pending": {
            "case": case,
            "signals": signals,
            "agg": agg,
            "tag_opinion": tag_opinion,
            "hits": hits,
            "semi_hits": semi_hits,
            "reg_order": reg_order,
        }
    }


def _classify_finish(pending: dict, llm_res: dict) -> dict:
    """L2 收尾：LLM 成功 → llm 记录；失败/禁用 → tag 回退 + detector_semi 提升。"""
    case = pending["case"]
    agg = pending["agg"]
    hits = pending["hits"]
    semi_hits = pending["semi_hits"]
    reg_order = pending["reg_order"]
    tag_opinion = pending["tag_opinion"]

    if llm_res.get("classification_source") == "llm":
        escape = llm_res.get("llm_escape")
        needs_review = escape is not None
        rec = _base_record(case, agg)
        rec.update(
            {
                "primary_category": llm_res["primary_category"],
                "secondary_categories": llm_res.get("secondary_categories", []),
                "primary_attribution": llm_res["primary_attribution"],
                "evidence_summary": (
                    f"[LLM分类] {llm_res.get('llm_rationale', '')}；"
                    f"证据摘录: {llm_res.get('llm_evidence_quote', '')}；"
                    f"评测器 tags={agg['problem_tags'][:5]}"
                ),
                "confidence": "低" if escape else "中",
                "needs_human_review": needs_review,
                "classification_source": "llm",
                "detector_hits": hits,
                "llm_evidence_quote": llm_res.get("llm_evidence_quote", ""),
                "llm_new_pattern": llm_res.get("llm_new_pattern"),
                "llm_escape": escape,
                "prompt_version": llm_res.get("prompt_version"),
                "taxonomy_version": llm_res.get("taxonomy_version"),
                "model": llm_res.get("model"),
                "conflict": None,
            }
        )
        return rec

    # ---- tag 回退 ----
    rec = dict(tag_opinion)
    rec["classification_source"] = "tag_fallback"
    rec["detector_hits"] = hits
    rec["llm_fallback_reason"] = llm_res.get("classification_source")
    if llm_res.get("llm_error"):
        rec["llm_error"] = llm_res["llm_error"]
    rec["conflict"] = None
    # 半确定性命中写入 secondary（若 tag 观点未覆盖），提示人工关注
    for h in semi_hits:
        if h["category"] not in rec["secondary_categories"] and h["category"] != rec["primary_category"]:
            rec["secondary_categories"].append(h["category"])
    if semi_hits and rec["primary_category"] == "Unclassified":
        # tag 观点无法归类但有半确定信号：提升半确定命中为主分类，强制人工复核
        semi_hits.sort(key=lambda h: _severity_key(h, reg_order))
        top = semi_hits[0]
        rec["primary_category"] = top["category"]
        rec["primary_attribution"] = ATTRIB_MAP.get(top["category"], "待人工复核")
        rec["secondary_categories"] = [
            c for c in rec["secondary_categories"] if c != top["category"]
        ]
        rec["evidence_summary"] = (
            f"[信号检测-semi] {top['summary']}；评测器 tags={agg['problem_tags'][:5]}；"
            f"半确定信号需人工复核"
        )
        rec["classification_source"] = "detector_semi"
        rec["confidence"] = "低"
        rec["needs_human_review"] = True
    return rec


def main() -> None:
    argv = sys.argv[1:]
    positional: list[str] = []
    use_llm = True
    model = llm_mod.DEFAULT_MODEL
    workers = 4
    full_score_override = None
    parallel_metrics_path = None

    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--no-llm":
            use_llm = False
        elif a == "--llm":
            use_llm = True
        elif a.startswith("--model="):
            model = a.split("=", 1)[1]
        elif a == "--model":
            i += 1
            model = argv[i]
        elif a.startswith("--workers="):
            workers = int(a.split("=", 1)[1])
        elif a == "--workers":
            i += 1
            workers = int(argv[i])
        elif a.startswith("--full-score="):
            full_score_override = float(a.split("=", 1)[1])
        elif a == "--full-score":
            i += 1
            full_score_override = float(argv[i])
        elif a.startswith("--parallel-metrics="):
            parallel_metrics_path = a.split("=", 1)[1]
        elif a == "--parallel-metrics":
            i += 1
            parallel_metrics_path = argv[i]
        else:
            positional.append(a)
        i += 1

    if len(positional) < 2:
        print(__doc__)
        sys.exit(1)
    normalized_path, output_path = positional[0], positional[1]

    with open(normalized_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    parallel_cases = None
    if parallel_metrics_path:
        with open(parallel_metrics_path, "r", encoding="utf-8") as f:
            pm = json.load(f)
        parallel_cases = pm.get("cases") or pm.get("case_details") or []

    full_score, full_score_source = resolve_full_score(data, full_score_override)
    print(f"full_score={full_score} (source: {full_score_source})")
    is_non_query = is_non_query_dataset(data)
    taxonomy = llm_mod.load_taxonomy()
    print(f"taxonomy={taxonomy['source']} v{taxonomy['version']} ({len(taxonomy['ids'])} ids)"
          + (f" from {taxonomy['path']}" if taxonomy.get("path") else ""))

    if use_llm and not llm_mod.llm_available():
        print("WARNING: mify_llm_client 不可用，全部回退 tag 分类", file=sys.stderr)
        use_llm = False

    problem_cases = []
    for case in data["cases"]:
        score = case.get("score")
        if not isinstance(score, (int, float)) or score >= full_score:
            continue
        problem_cases.append(case)

    # 两阶段：先串行完成 L0/L1/冲突/确定性命中并收集 L2 候选，
    # 再对候选批量并发 LLM（--workers 接入 classify_batch；--no-llm 行为不变）
    results: list[dict | None] = [None] * len(problem_cases)
    pending_idx: list[int] = []
    pending_ctx: list[dict] = []
    for i, case in enumerate(problem_cases):
        pre = _classify_pre(case, is_non_query, parallel_cases)
        if "record" in pre:
            results[i] = pre["record"]
        else:
            pending_idx.append(i)
            pending_ctx.append(pre["pending"])

    if use_llm and pending_ctx:
        print(
            f"L2 LLM 批量分类：{len(pending_ctx)} case，workers={workers}，model={model}",
            file=sys.stderr,
        )
        llm_results = llm_mod.classify_batch(
            pending_ctx, model=model, workers=workers, taxonomy=taxonomy
        )
    else:
        llm_results = [{"classification_source": "llm_disabled"}] * len(pending_ctx)

    for i, ctx, llm_res in zip(pending_idx, pending_ctx, llm_results):
        results[i] = _classify_finish(ctx, llm_res)

    # ---- 汇总指标：分类来源分布、漂移、复核队列 ----
    source_counts: dict[str, int] = {}
    cat_counts: dict[str, int] = {}
    attr_counts: dict[str, int] = {}
    review_queue: list[str] = []
    new_patterns: list[dict] = []
    for r in results:
        src = r.get("classification_source", "unknown")
        source_counts[src] = source_counts.get(src, 0) + 1
        cat_counts[r["primary_category"]] = cat_counts.get(r["primary_category"], 0) + 1
        attr_counts[r["primary_attribution"]] = attr_counts.get(r["primary_attribution"], 0) + 1
        if r.get("needs_human_review"):
            review_queue.append(r["case_id"])
        if r.get("llm_new_pattern"):
            new_patterns.append({"case_id": r["case_id"], "pattern": r["llm_new_pattern"]})

    llm_total = source_counts.get("llm", 0)
    drift = {
        "llm_classified": llm_total,
        "new_pattern_count": len(new_patterns),
        "new_pattern_rate": round(len(new_patterns) / llm_total, 4) if llm_total else 0.0,
        "new_patterns": new_patterns[:50],
    }

    output = {
        "metadata": {
            "pipeline": "classify_pipeline v1.0 (L0 hard_front → L1 detectors → L2 llm/tag → L3 confidence)",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "prompt_version": llm_mod.PROMPT_VERSION,
            "taxonomy_version": taxonomy["version"],
            "taxonomy_source": taxonomy["source"],
            "taxonomy_path": taxonomy.get("path"),
            "model": model if use_llm else None,
            "llm_enabled": use_llm,
            "full_score": full_score,
            "full_score_source": full_score_source,
            "is_non_query_dataset": is_non_query,
            "problem_case_count": len(results),
            "classification_source_counts": source_counts,
            "review_queue": review_queue,
            "review_queue_size": len(review_queue),
            "drift": drift,
        },
        "cases": results,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\nTotal classified: {len(results)}")
    print("\nClassification source distribution:")
    for src, cnt in sorted(source_counts.items(), key=lambda x: -x[1]):
        print(f"  {src}: {cnt}")
    print("\nPrimary category distribution:")
    for cat, cnt in sorted(cat_counts.items(), key=lambda x: -x[1]):
        print(f"  {cat}: {cnt}")
    print("\nAttribution distribution:")
    for attr, cnt in sorted(attr_counts.items(), key=lambda x: -x[1]):
        print(f"  {attr}: {cnt}")
    print(f"\nReview queue: {len(review_queue)} cases")
    if new_patterns:
        print(f"New patterns (drift): {len(new_patterns)}")


if __name__ == "__main__":
    main()
