#!/usr/bin/env python3
"""补丁信号初筛：确定性给出翻转方向、环境硬信号自动标注与分析集，只有机制问题才进 LLM。

分析集（默认全量翻转面）= 提案靶点 case ∪ 全部回归 case ∪ 全部修复例
（修复例里的环境硬信号会被 0 成本自动吸收，实际 LLM 成本很小；实测一轮
79 例分析集仅 15 例进 LLM，且机制溢出受益例——不在靶点里但被补丁修好的
case——只有全量模式才能覆盖）；`--tier1-only` 收窄为 靶点∪回归（预算受限时）。
靶点 case 取 EditProposal 全部 evidence_refs 基名中真实存在的用例
（失败簇 id 不会命中用例目录，天然排除）。

环境硬信号（命中即 0 成本自动标注，不进 LLM）：
1. fixed 且基线侧命中环境硬信号（故障话术/评测缺失/未计分/崩溃签名）→ env_fixed；
2. regressed 且候选侧命中环境硬信号 → env_harm；
其余 → pass（进子智能体判定 patch_effect）。

用法：python3 -I prefilter_patch_effect.py <baseline_eval_dir> <candidate_eval_dir>
       --proposal <edit_proposal.json> [--out <file>] [--tier1-only]
输出：逐行 "case_id | flip | env|pass | 信号/自动标注"，并写 <out>
（默认 prefilter_result.json）。

本脚本是补丁信号验证（SKILL.md「补丁信号验证（子智能体并行）」一节）
的确定性辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# 故障话术口径与 scripts/prefilter_env.py 保持一致（两个脚本同一正则）
PHRASE_PAT = re.compile(
    r"小爱出现了?点问题|小爱刚出了?点问题|小爱出现问题|小爱出问题|请稍后再试")


def side_env_signal(case_dir: Path) -> str:
    """单侧环境硬信号检测（与 prefilter_env.py 同口径），命中返回信号名。"""
    tj = case_dir / "trajectory.json"
    agent_output = ""
    if tj.exists():
        try:
            t = json.loads(tj.read_text(encoding="utf-8"))
            agent_output = str(t.get("agent_output") or "")
        except Exception:
            agent_output = ""
    er = case_dir / "eval_result.json"
    if PHRASE_PAT.search(agent_output or ""):
        return "fault_phrase:agent_output"
    er_text = er.read_text(encoding="utf-8") if er.exists() else ""
    if er.exists() and PHRASE_PAT.search(er_text):
        return "fault_phrase:eval_record"
    if not er.exists():
        return "missing_eval_result"
    try:
        score = json.loads(er_text).get("result", {}).get("final_score")
    except Exception:
        score = None
    if score is None:
        return "unscored"
    if tj.exists():
        try:
            t = json.loads(tj.read_text(encoding="utf-8"))
            traj = t.get("trajectory") or []
            if not t.get("session_id") and not traj:
                return "crash_signature"
        except Exception:
            pass
    return ""


def load_scores(eval_dir: Path) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    cases = eval_dir / "cases"
    for d in sorted(cases.iterdir()) if cases.is_dir() else []:
        if not d.is_dir():
            continue
        er = d / "eval_result.json"
        if not er.exists():
            out[d.name] = None
            continue
        try:
            out[d.name] = json.loads(
                er.read_text(encoding="utf-8")).get("result", {}).get("final_score")
        except Exception:
            out[d.name] = None
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("baseline_eval_dir")
    ap.add_argument("candidate_eval_dir")
    ap.add_argument("--proposal", required=True)
    ap.add_argument("--out", default="prefilter_result.json")
    ap.add_argument("--tier1-only", action="store_true",
                    help="收窄分析集为 靶点∪回归（默认含全部修复例）")
    ap.add_argument("--usable-gte", type=float, default=3.0)
    args = ap.parse_args()

    base_dir, cand_dir = Path(args.baseline_eval_dir), Path(args.candidate_eval_dir)
    base, cand = load_scores(base_dir), load_scores(cand_dir)
    proposal = json.loads(Path(args.proposal).read_text(encoding="utf-8"))

    # 靶点 case：提案 evidence_refs 基名中真实存在的用例（失败簇 id 不命中）
    targets: set[str] = set()
    refs: list[str] = list(proposal.get("evidence_refs") or [])
    for edit in proposal.get("edits") or []:
        refs += edit.get("evidence_refs") or []
    for ref in refs:
        cid = ref.split("#", 1)[0]
        if cid in base or cid in cand:
            targets.add(cid)

    def usable(v: float | None) -> bool:
        return v is not None and float(v) >= args.usable_gte

    def flip_of(cid: str) -> str:
        b, c = base.get(cid), cand.get(cid)
        if not usable(b) and usable(c):
            return "fixed"
        if usable(b) and not usable(c):
            return "regressed"
        if not usable(b) and not usable(c):
            return "still_fail"
        return "still_pass"

    analysis: set[str] = set(targets)
    for cid in set(base) | set(cand):
        f = flip_of(cid)
        if f == "regressed":
            analysis.add(cid)
        elif f == "fixed" and not args.tier1_only:
            analysis.add(cid)

    rows = []
    for cid in sorted(analysis):
        f = flip_of(cid)
        b_sig = side_env_signal(base_dir / "cases" / cid)
        c_sig = side_env_signal(cand_dir / "cases" / cid)
        verdict, signal = "pass", "-"
        auto = ""
        if f == "fixed" and b_sig:
            verdict, signal, auto = "env", b_sig, "env_fixed"
        elif f == "regressed" and c_sig:
            verdict, signal, auto = "env", c_sig, "env_harm"
        rows.append({
            "case_id": cid, "flip": f, "verdict": verdict, "signal": signal,
            "auto_label": auto, "baseline_env_signal": b_sig,
            "candidate_env_signal": c_sig, "is_target": cid in targets,
            "baseline_score": base.get(cid), "candidate_score": cand.get(cid),
        })

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(f"{r['case_id'][:12]} | {r['flip']:<10} | "
              f"{r['verdict']}:{r['auto_label'] or '-'} | "
              f"{'target' if r['is_target'] else ''} {r['signal']}")
    n_env = sum(1 for r in rows if r["verdict"] == "env")
    print(f"\n初筛结果：分析集 {len(rows)}（靶点 {sum(1 for r in rows if r['is_target'])}"
          f" / 回归等 {sum(1 for r in rows if not r['is_target'])}）→ "
          f"环境自动标注 {n_env} / 进子智能体 {len(rows) - n_env}")
    print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
