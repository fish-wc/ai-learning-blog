#!/usr/bin/env python3
"""补丁总览报告渲染器（大迭代结束必出；内容契约 references/iteration-cadence.md §4）。

汇总每个 edit 的：修复前/修复后原文引用（逐字，来源 edit_proposal.json 的 anchor/content）、
为修复的靶点（case_id + 症状）、靶点是否解决（patch_effect 判决 + 机制证据 + 分数变化）、
有没有负面影响（patch_harm 计数 + 回归甄别摘要）、裁决与根因/预期/风险。

用法：
  python3 -I render_patch_summary.py --run <run_dir> \
      [--patch-effects <patch_effects.json> ...] [--prefilter <prefilter_result.json> ...] \
      [--out 补丁总览.md]

本脚本是确定性渲染器，不写 run 产物、不推进状态机；缺失判决时如实标注"待补"，
不编造结论。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def load_json(p: str):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def target_rows(effects: dict, edit: dict, score_map: dict) -> list[dict]:
    recs = effects.get("recs") or {}
    rows = [r for r in recs.values() if r.get("is_target")]
    if not rows:
        # 退化：以编辑证据引用中的 case 级引用为靶点
        ids = {ref.split("#", 1)[0] for ref in edit.get("evidence_refs", [])
               if ref in recs}
        rows = [recs[i] for i in sorted(ids)]
    out = []
    for r in rows:
        sc = score_map.get(r["case_id"])
        out.append({**r, "scores": sc})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--patch-effects", nargs="*", default=[])
    ap.add_argument("--prefilter", nargs="*", default=[])
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    run_dir = Path(args.run)
    state = load_json(run_dir / "run_state.json")
    effects_by_cand = {}
    for p in args.patch_effects:
        d = load_json(p)
        effects_by_cand[d.get("candidate_id")] = d
    score_map: dict[str, dict] = {}
    for p in args.prefilter:
        d = load_json(p)
        items = d if isinstance(d, list) else d.get("cases") or d.get("results") or []
        for i in items:
            score_map[i.get("case_id")] = {
                "baseline": i.get("baseline_score"), "candidate": i.get("candidate_score")}

    lines = ["# 补丁总览", "",
             f"> 由 render_patch_summary.py 于 {datetime.now(timezone.utc).isoformat()} 汇总；"
             "原文引用逐字来自 edit_proposal.json（compile 的 skill_diff_text.md 同源）。"
             f"run={state.get('run_id')}，current_skill=`{state.get('current_skill', {}).get('skill_hash')}`。",
             ""]
    cand_dirs = sorted((run_dir / "candidates").glob("*/"))
    if not cand_dirs:
        print("[render] run 下没有候选产物", file=sys.stderr)
        return 2

    summary_rows = []
    first_section_idx = len(lines)
    for cd in cand_dirs:
        cid = cd.name
        prop_path = run_dir / "proposals" / cid / "edit_proposal.json"
        if not prop_path.exists():
            print(f"[render] ⚠️ {cid} 缺 edit_proposal.json，跳过", file=sys.stderr)
            continue
        prop = load_json(prop_path)
        compile_rec = {}
        crp = cd / "compile_record.json"
        if crp.exists():
            compile_rec = load_json(crp)
        effects = effects_by_cand.get(cid) or {}
        decisions = (effects.get("edit_decisions") or {})
        by_patch = (effects.get("summary") or {}).get("by_patch_effect") or {}
        harm_n = by_patch.get("patch_harm", 0)
        regressed = [r for r in (effects.get("recs") or {}).values()
                     if r.get("flip") == "regressed" and r.get("patch_effect") != "env_harm"]
        fixed = [r for r in (effects.get("recs") or {}).values()
                 if r.get("flip") == "fixed" and str(r.get("patch_effect", "")).startswith("patch_")]

        for edit in prop.get("edits", []):
            eid = edit["edit_id"]
            dec = decisions.get(eid) or {}
            tgts = target_rows(effects, edit, score_map)
            lines += [f"## 补丁 {cid} / {eid}：`{edit['target_file']}`"
                      f"（{edit.get('patch_strategy')}，{edit.get('failure_nature')}）", ""]
            if compile_rec:
                lines.append(f"- **候选哈希**：`{compile_rec.get('candidate_skill_hash')}`"
                             f"（父版本 `{compile_rec.get('parent_skill_hash')}`）")
            lines.append(f"- **根因**：{edit.get('root_cause', '（缺）')}")
            lines.append(f"- **预期**：{edit.get('hypothesis', '（缺）')}")
            if edit.get("risk"):
                lines.append(f"- **风险**：{edit['risk']}")
            lines.append("")
            lines.append("### 为修复的靶点")
            if tgts:
                for r in tgts:
                    sc = r.get("scores") or {}
                    sc_txt = (f"（{sc.get('baseline')} → {sc.get('candidate')}）"
                              if sc.get("baseline") is not None or sc.get("candidate") is not None else "")
                    lines.append(f"- **`{r['case_id']}`**{sc_txt}：{r.get('baseline_cause') or '（症状见根因）'}")
            else:
                lines.append("- （未识别到靶点记录——检查 patch_effects 的 is_target 或编辑 evidence_refs）")
            lines += ["", "### 修复前（原文）", "", "```", edit.get("anchor", ""), "```", "",
                      "### 修复后（原文）", "", "```", edit.get("content", ""), "```", ""]
            # 靶点结论
            lines.append("### 靶点是否解决")
            if tgts:
                for r in tgts:
                    mark = "✅" if str(r.get("patch_effect", "")).startswith("patch_fixed") else (
                        "❌" if str(r.get("patch_effect", "")).startswith("patch_") else "➖")
                    lines.append(f"- {mark} **`{r['case_id']}`**：判决 `{r.get('patch_effect')}`"
                                 f"（翻转 {r.get('flip')}）——{r.get('cause', '')}")
                    if r.get("mechanism_evidence"):
                        lines.append(f"  - 机制证据：{r['mechanism_evidence']}")
            else:
                lines.append("- 待补（无判决记录）")
            lines.append("")
            lines.append("### 有没有负面影响")
            if effects:
                lines.append(f"- **patch_harm = {harm_n}**"
                             + ("——❌ 发现补丁之害，见下" if harm_n else "——未发现补丁归因的回归"))
                if regressed:
                    lines.append(f"- 非环境类回归 {len(regressed)} 例（甄别后与补丁无关/噪声）：")
                    for r in regressed[:10]:
                        lines.append(f"  - `{r['case_id']}` {r.get('patch_effect')}：{r.get('cause', '')[:120]}")
                if fixed:
                    lines.append(f"- 机制归因修复 {len(fixed)} 例：" +
                                 "、".join(f"`{r['case_id']}`" for r in fixed[:10]))
            else:
                lines.append("- 待补（未提供 patch_effects）")
            lines.append("")
            lines.append(f"### 裁决：**{dec.get('decision', '（待补）')}**"
                         + (f"——{dec.get('reason')}" if dec.get("reason") else ""))
            lines.append("")
            summary_rows.append((cid, eid, edit.get("target_file"),
                                 [t["case_id"] for t in tgts],
                                 "✅" if any(str(t.get("patch_effect", "")).startswith("patch_fixed") for t in tgts) else "➖",
                                 harm_n, dec.get("decision", "（待补）")))

    # 汇总表
    head = ["## 汇总", "",
            "| 候选 | 编辑 | 文件 | 靶点 | 靶点解决 | patch_harm | 裁决 |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for cid, eid, f, tgts, ok, harm, dec in summary_rows:
        head.append(f"| {cid} | {eid} | `{f}` | {'、'.join('`'+t+'`' for t in tgts) or '—'} "
                    f"| {ok} | {harm} | {dec} |")
    lines = lines[:first_section_idx] + head + [""] + lines[first_section_idx:]
    lines += ["## 未打补丁的否决方向（人工补记）", "",
              "（渲染器不推断否决理由；从迭代日志/视角落选策略回填：叠例外、迎合评测器、"
              "误伤保护契约、非规则问题等。）", ""]

    text = "\n".join(lines)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"[render] → {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
