#!/usr/bin/env python3
"""补丁信号聚合：逐 case 子智能体判决 JSON + 初筛结果 → 逐 edit 裁决表与台账。

输入：
- <cases_dir>：逐 case patch-effect JSON 目录（契约见 agents/patch-effect-analyst.md
  的输出 JSON；LLM 分析产物）；
- <prefilter_result.json>：scripts/prefilter_patch_effect.py 的初筛结果；
- <edit_proposal.json>：被验证的提案（取 edit 列表与逐 edit 靶点）。

输出 <out_dir>/patch_effects.json：
- recs：case_id → 判决记录（LLM 原样 + source=llm；初筛 env 自动标注合成
  source=prefilter，patch_effect=env_fixed/env_harm）；
- edit_decisions：edit_id → {counts, decision, reason}（裁决表见
  references/patch-signal-design.md §3）；
- summary：分析集来源 / patch_effect 分布 / 裁决分布 / 校验告警。

可选 --ledger <patch_ledger.jsonl>：逐 edit 追加一行台账
（run_id/candidate_id/edit_id/hypothesis/decision/counts/next_action），
供下一轮 propose 前必读。

用法：python3 -I aggregate_patch_effect.py <cases_dir> <prefilter_result.json>
       <edit_proposal.json> <out_dir> [--ledger <file>]

本脚本是补丁信号验证（SKILL.md「补丁信号验证（子智能体并行）」一节）
的确定性辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PATCH_EFFECTS = ["patch_fixed", "patch_harm", "patch_ineffective", "patch_miss",
                 "env_fixed", "env_harm", "noise_flip", "undetermined"]
REQUIRED_FIELDS = ["case_id", "flip", "patch_effect", "edit_ids", "confidence"]
FLIPS = {"fixed", "regressed", "still_fail", "still_pass"}
ESCAPE_VALUES = {"reasoning_insufficient", "new_pattern"}


def decide(counts: dict[str, int]) -> tuple[str, str]:
    """逐 edit 裁决表（patch-signal-design.md §3；默认阈值，此处可调）。"""
    harm = counts.get("patch_harm", 0)
    fixed = counts.get("patch_fixed", 0)
    debt = counts.get("patch_miss", 0) + counts.get("patch_ineffective", 0)
    soft = counts.get("env_fixed", 0) + counts.get("noise_flip", 0)
    if harm > 0:
        return "revert", f"补丁致害 {harm} 例（patch_harm），默认撤销该 edit"
    if fixed > 0 and debt == 0:
        return "keep", f"机制生效修复 {fixed} 例且无欠账，保留"
    if fixed > 0:
        return "keep_with_rework", f"机制生效 {fixed} 例但有欠账 {debt} 例（miss/ineffective），保留并改写"
    if debt > 0:
        return "revert", f"机制生效 0 例且未生效 {debt} 例（miss/ineffective），撤销或重设计"
    if soft > 0:
        return "reconsider", ("修复非补丁之功（env_fixed/noise），下一轮复测；"
                              "仍无机制证据则撤销")
    return "unverified", "本 edit 无分析信号（靶点无翻转/未覆盖），保留下轮观察"


def main() -> int:
    args = sys.argv[1:]
    ledger_path = None
    if "--ledger" in args:
        i = args.index("--ledger")
        ledger_path = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) != 4:
        print(__doc__)
        return 2
    cases_dir, prefilter_path, proposal_path, out_dir = map(Path, args)

    prefilter = json.loads(prefilter_path.read_text(encoding="utf-8"))
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    pre_by_id = {p["case_id"]: p for p in prefilter}

    # case → edit 映射：提案逐 edit 的 evidence_refs 基名（失败簇 id 不会命中用例）
    case_to_edits: dict[str, list[str]] = {}
    for edit in proposal.get("edits") or []:
        for ref in edit.get("evidence_refs") or []:
            cid = ref.split("#", 1)[0]
            if cid in pre_by_id:
                case_to_edits.setdefault(cid, []).append(edit["edit_id"])

    recs: dict[str, dict] = {}
    errors: list[str] = []

    # 初筛 env 记录（确定性合成）
    for cid, p in pre_by_id.items():
        if p["verdict"] == "env":
            recs[cid] = {
                "case_id": cid, "flip": p["flip"],
                "patch_effect": p["auto_label"] or "undetermined",
                "edit_ids": sorted(set(case_to_edits.get(cid, []))),
                "mechanism_fired": False,
                "mechanism_evidence": "", "cause": f"初筛环境硬信号（{p['signal']}）",
                "baseline_cause": "", "evidence_quote": "",
                "confidence": "high", "escape": None,
                "source": "prefilter", "is_target": p.get("is_target", False),
            }

    # LLM 逐 case 判决
    for f in sorted(cases_dir.glob("*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"{f.name}: JSON 解析失败 {e}")
            continue
        missing = [k for k in REQUIRED_FIELDS if k not in j]
        if missing:
            errors.append(f"{f.name}: 缺字段 {missing}")
            continue
        if j["patch_effect"] not in PATCH_EFFECTS:
            errors.append(f"{f.name}: patch_effect 非法 {j['patch_effect']!r}")
            continue
        if j["flip"] not in FLIPS:
            errors.append(f"{f.name}: flip 非法 {j['flip']!r}")
            continue
        if j.get("escape") is not None and j["escape"] not in ESCAPE_VALUES:
            errors.append(f"{f.name}: escape 非法 {j['escape']!r}")
            continue
        cid = j["case_id"]
        if cid in recs and recs[cid].get("source") == "prefilter":
            errors.append(f"{f.name}: case {cid} 已被初筛 env 标注，LLM 不应覆盖")
            continue
        j["source"] = "llm"
        j["is_target"] = pre_by_id.get(cid, {}).get("is_target", False)
        recs[cid] = j

    missing_llm = [cid for cid, p in pre_by_id.items()
                   if p["verdict"] == "pass" and cid not in recs]
    for cid in missing_llm:
        errors.append(f"case {cid}: 初筛 pass 但缺 LLM 判决产物")

    # 逐 edit 裁决（implicated = 判决自报 edit_ids ∪ 提案映射，取并集）
    edit_decisions: dict[str, dict] = {}
    for edit in proposal.get("edits") or []:
        eid = edit["edit_id"]
        implicated = [r for r in recs.values()
                      if eid in (r.get("edit_ids") or [])
                      or eid in case_to_edits.get(r["case_id"], [])]
        counts = dict(Counter(r["patch_effect"] for r in implicated))
        decision, reason = decide(counts)
        edit_decisions[eid] = {
            "target_file": edit.get("target_file"),
            "hypothesis": edit.get("hypothesis") or "",
            "implicated_cases": sorted(r["case_id"] for r in implicated),
            "counts": counts,
            "decision": decision,
            "reason": reason,
        }

    out = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": "aggregate_patch_effect.py",
        "run_id": proposal.get("run_id"),
        "candidate_id": proposal.get("candidate_id"),
        "summary": {
            "total": len(recs),
            "source": dict(Counter(r["source"] for r in recs.values())),
            "by_patch_effect": dict(Counter(r["patch_effect"] for r in recs.values())),
            "by_flip": dict(Counter(r["flip"] for r in recs.values())),
            "by_decision": dict(Counter(
                d["decision"] for d in edit_decisions.values())),
            "escape_flagged": sorted(
                r["case_id"] for r in recs.values() if r.get("escape")),
            "warnings": errors,
        },
        "edit_decisions": edit_decisions,
        "recs": recs,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "patch_effects.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    for eid, d in edit_decisions.items():
        print(f"{eid} | {d['decision']:<16} | {d['reason']} | counts={d['counts']}")
    print(f"\n聚合完成：{len(recs)} 例 → {out_dir / 'patch_effects.json'}")
    print("patch_effect 分布：", out["summary"]["by_patch_effect"])
    if errors:
        print(f"校验告警 {len(errors)} 条：")
        for e in errors:
            print(" -", e)

    if ledger_path is not None:
        next_action = {"keep": "无", "keep_with_rework": "下轮改写欠账",
                       "revert": "下轮提案含 revert 编辑（或部署层回滚）",
                       "reconsider": "下轮复测后决定撤销", "unverified": "下轮继续观察"}
        with ledger_path.open("a", encoding="utf-8") as fh:
            for eid, d in edit_decisions.items():
                fh.write(json.dumps({
                    "created_at": out["created_at"],
                    "run_id": out["run_id"], "candidate_id": out["candidate_id"],
                    "edit_id": eid, "hypothesis": d["hypothesis"],
                    "decision": d["decision"], "counts": d["counts"],
                    "reason": d["reason"],
                    "next_action": next_action.get(d["decision"], ""),
                }, ensure_ascii=False) + "\n")
        print(f"台账已追加 {ledger_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
