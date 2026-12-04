#!/usr/bin/env python3
"""propose 多视角子智能体简报打包：为每个视角装配"提修改意见"所需的全部材料。

设计依据（references/propose-design.md「子智能体要什么信息」）：只给归因分析
（root_cause / rule_coverage / evidence_quote）**不够**——提修改意见还必须给：
①规则原文切片（exact_unique 锚点来源，且"改本体 vs 叠例外"要看见原文才能判）；
②受保护契约（反例视角知道什么不能动）；③历史材料（台账/上一轮补丁，防止重复
叠例外）；④通过用例清单（回归风险）。本脚本按视角确定性装配这些材料。

用法：
  python3 -I scripts/pack_propose_briefs.py <evidence_set.json|analysis_draft.json> \
      --skill-root <dir> --out <dir> \
      [--attr <badcase_attribution.json>] [--attr-cases <dir>] \
      [--cluster-ids ID ...] [--case-ids ID ...] \
      [--extra-file RELPATH ...] [--window N] \
      [--protected-contracts FILE] [--pass-ids FILE] \
      [--patch-text FILE] [--proposal FILE] [--ledger FILE] [--rejections FILE] \
      [--case-root DIR] [--lens all|rule-text|failure-chain|consistency|adversarial|history]

输出：<out>/brief-<lens>.md（每个视角一份）+ <out>/brief-attribution-only.md
（消融对照：只给归因分析）+ <out>/brief_index.json（清单与材料统计）。

本脚本是 propose 多视角流程（SKILL.md「propose 多视角子智能体」一节）的确定性
辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

LENSES = ["rule-text", "failure-chain", "consistency", "adversarial", "history"]

# 材料策略：视角决定"怎么看"，不决定"看什么"——五个视角拿到同一份全量材料
# （归因 + 规则原文 + 保护契约 + 通过用例 + 历史），只有消融简报
# （brief-attribution-only.md）刻意只留归因分析。


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def norm_id(value: str) -> str:
    return (value or "").strip().lower()


def id_match(a: str, b: str) -> bool:
    """全哈希 id 与短前缀互认（归因记录文件名常为全 id，简报里可能用短前缀）。"""
    a, b = norm_id(a), norm_id(b)
    return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def load_attr_recs(attr_file: Path | None,
                   attr_cases: Path | None) -> list[dict]:
    """归因记录：badcase_attribution.json 的 recs（dict/list）或 cases 目录。

    两来源同 case 重复时保留先到者（--attr 优先），避免简报里同一记录出现两遍。
    """
    recs: list[dict] = []
    seen: set[str] = set()

    def add(rec: dict):
        cid = norm_id(rec.get("case_id", ""))
        if cid in seen:
            return
        seen.add(cid)
        recs.append(rec)

    if attr_file:
        data = load_json(attr_file)
        if isinstance(data, dict) and isinstance(data.get("recs"), dict):
            for rec in data["recs"].values():
                add(rec)
        elif isinstance(data, dict) and isinstance(data.get("recs"), list):
            for rec in data["recs"]:
                add(rec)
        elif isinstance(data, list):
            for rec in data:
                add(rec)
        else:
            raise SystemExit(f"--attr 无法识别的结构: {attr_file}")
    if attr_cases:
        for path in sorted(attr_cases.glob("*.json")):
            add(load_json(path))
    return recs


def pick_clusters(source: dict, cluster_ids: list[str],
                  case_ids: list[str]) -> list[dict]:
    clusters = source.get("clusters") or source.get("patterns") or []
    picked = []
    for cluster in clusters:
        if cluster_ids and not any(id_match(cluster.get("cluster_id")
                                            or cluster.get("pattern_id", ""), c)
                                   for c in cluster_ids):
            continue
        member_ids = cluster.get("case_ids") or []
        if case_ids and not any(id_match(m, c) for m in member_ids
                                for c in case_ids):
            continue
        picked.append(cluster)
    return picked


def collect_section_refs(source: dict, clusters: list[dict],
                         case_ids: list[str]) -> list[dict]:
    """簇级 + 用例级章节映射（path/line 指向 skill_root 内文件）。"""
    refs: list[dict] = []
    seen = set()

    def add(ref: dict):
        key = (ref.get("skill"), ref.get("path"), ref.get("title"),
               ref.get("line"))
        if key not in seen:
            seen.add(key)
            refs.append(ref)

    for cluster in clusters:
        for ref in (cluster.get("section_mapping") or {}).get("refs") or []:
            add(ref)
    for case in source.get("cases") or []:
        if case_ids and not any(id_match(case.get("case_id", ""), c)
                               for c in case_ids):
            continue
        for ref in (case.get("section_mapping") or {}).get("refs") or []:
            add(ref)
    return refs


def slice_rule_text(skill_root: Path, refs: list[dict], window: int,
                    extra_files: list[str]) -> str:
    blocks: list[str] = []
    ranges: dict[str, list[tuple[int, int]]] = {}
    for ref in refs:
        rel = ref.get("path", "")
        line = ref.get("line") or 1
        start = max(1, line - window)
        end = line + window
        ranges.setdefault(rel, []).append((start, end))
    for rel, spans in ranges.items():
        path = skill_root / rel
        if not path.exists():
            blocks.append(f"### {rel}\n\n（文件不存在：{path}）")
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        spans = sorted(merge_spans(spans))
        body = []
        for start, end in spans:
            body.append(f"—— {rel} L{start}-L{end} ——")
            body.extend(lines[start - 1:end])
        blocks.append(f"### {rel}\n\n" + "\n".join(body))
    for rel in extra_files:
        path = skill_root / rel if not Path(rel).is_absolute() else Path(rel)
        if not path.exists():
            blocks.append(f"### {rel}\n\n（文件不存在：{path}）")
            continue
        blocks.append(f"### {rel}（整文件）\n\n"
                      + path.read_text(encoding="utf-8"))
    return "\n\n".join(blocks)


def merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def render_attr(recs: list[dict]) -> str:
    if not recs:
        return "（无归因记录）"
    parts = []
    for rec in recs:
        parts.append(
            f"#### case {rec.get('case_id', '?')}\n\n"
            f"- primary_category: {rec.get('primary_category')}\n"
            f"- skill_scope: {rec.get('skill_scope')}\n"
            f"- confidence: {rec.get('confidence')}  escape: {rec.get('escape')}\n"
            f"- root_cause: {rec.get('root_cause')}\n"
            f"- rule_coverage: {rec.get('rule_coverage')}\n"
            f"- evidence_quote: {rec.get('evidence_quote')}\n"
            f"- evidence_sources: {rec.get('evidence_sources')}")
    return "\n\n".join(parts)


def render_file(path: str | None, label: str) -> str:
    if not path:
        return ""
    p = Path(path)
    if not p.exists():
        return f"## {label}\n\n（文件不存在：{p}）\n"
    return f"## {label}\n\n" + p.read_text(encoding="utf-8") + "\n"


def render_clusters(clusters: list[dict]) -> str:
    parts = []
    for cluster in clusters:
        cid = cluster.get("cluster_id") or cluster.get("pattern_id")
        parts.append(
            f"#### 失败簇 {cid}\n\n"
            f"- title/key: {cluster.get('title') or cluster.get('key')}\n"
            f"- layer: {cluster.get('layer')}  "
            f"failure_nature: {cluster.get('failure_nature', '（未定性）')}  "
            f"recommended_actions: {cluster.get('recommended_actions', '（无）')}\n"
            f"- case_ids: {cluster.get('case_ids')}\n"
            f"- summary: {cluster.get('summary')}")
    return "\n\n".join(parts) or "（无失败簇）"


def build_brief(lens: str, *, clusters_text: str, attr_text: str,
                rule_text: str, extras: dict[str, str],
                case_root: str | None, window: int) -> str:
    header = f"""# propose 多视角简报 · 视角：{lens}

你是补丁策略分析器，视角 **{lens}**。按 `agents/propose-lens.md` 中该视角段落与
输出 JSON 契约执行（操作空间、纪律、≥2 候选策略均以该文件为准）。
任务：为下述失败簇提出补丁策略候选（patch_strategy / failure_nature /
anchor_sketch / content_sketch），供主会话整合成 EditProposal。

规则原文切片来自技能根目录快照（上下 {window} 行，未转述，可逐字引用）；
行号区间仅作定位提示。
"""
    body = [header, "## 失败簇\n\n" + clusters_text,
            "## badcase 归因分析（子智能体逐 case 记录）\n\n" + attr_text]
    if lens in ("rule-text", "failure-chain", "consistency", "adversarial",
                "history") and rule_text:
        body.append("## 规则原文切片\n\n" + rule_text)
    for key, label in (("protected", "受保护契约（不得放宽/删除）"),
                       ("pass_ids", "通过用例清单（回归风险参考）"),
                       ("history", "历史材料（上一轮补丁/台账/拒绝记录）"),
                       ("case_material", "case 材料索引（按需 Read 复核）")):
        if key == "case_material":
            text = (f"（case 材料目录：{case_root}/<case_id>/，含 "
                    "eval_result.json / trajectory.json；"
                    "归因记录已含逐字证据，此处按需复核）") if case_root else ""
        else:
            text = extras.get(key, "")
        if text:
            body.append(f"## {label}\n\n{text}")
    return "\n\n".join(body)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("evidence", help="evidence_set.json 或 analysis_draft.json")
    ap.add_argument("--skill-root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--attr", default=None)
    ap.add_argument("--attr-cases", default=None)
    ap.add_argument("--cluster-ids", nargs="*", default=[])
    ap.add_argument("--case-ids", nargs="*", default=[])
    ap.add_argument("--extra-file", nargs="*", default=[],
                    help="skill_root 相对路径（或绝对路径），整文件并入规则材料")
    ap.add_argument("--window", type=int, default=14,
                    help="章节映射行号的切片半径（上下各 N 行）；实验教训："
                         "窗口过小漏掉关键条款会扭曲判定，大文件建议配 "
                         "--extra-file 整文件并入或加大本值")
    ap.add_argument("--protected-contracts", default=None)
    ap.add_argument("--pass-ids", default=None,
                    help="评测真正通过（usable）的用例清单，用于回归风险估计；"
                         "注意不要传 prefilter 的 pass 集（那是'非环境问题'集，"
                         "含 badcase 本身）")
    ap.add_argument("--patch-text", default=None)
    ap.add_argument("--proposal", default=None)
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--rejections", default=None)
    ap.add_argument("--case-root", default=None)
    ap.add_argument("--lens", default="all",
                    choices=["all", *LENSES])
    args = ap.parse_args()

    source = load_json(Path(args.evidence))
    skill_root = Path(args.skill_root)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    clusters = pick_clusters(source, args.cluster_ids, args.case_ids)
    if not clusters:
        raise SystemExit("没有命中任何失败簇（检查 --cluster-ids / --case-ids）")
    member_ids = [m for c in clusters for m in (c.get("case_ids") or [])]
    selected_cases = args.case_ids or member_ids

    attr_recs = load_attr_recs(Path(args.attr) if args.attr else None,
                               Path(args.attr_cases) if args.attr_cases else None)
    attr_recs = [r for r in attr_recs
                 if any(id_match(r.get("case_id", ""), c)
                        for c in selected_cases)]

    refs = collect_section_refs(source, clusters, selected_cases)
    rule_text = slice_rule_text(skill_root, refs, args.window, args.extra_file)

    history = "\n\n".join(filter(None, [
        render_file(args.patch_text, "上一轮补丁（skill_diff_text.md）"),
        render_file(args.proposal, "上一轮 EditProposal"),
        render_file(args.ledger, "补丁台账（patch_ledger.jsonl）"),
        render_file(args.rejections, "拒绝记录（rejections.jsonl）"),
    ]))
    extras = {
        "protected": render_file(args.protected_contracts, "受保护契约"),
        "pass_ids": render_file(args.pass_ids, "通过用例清单"),
        "history": history,
    }

    clusters_text = render_clusters(clusters)
    attr_text = render_attr(attr_recs)
    lenses = LENSES if args.lens == "all" else [args.lens]

    index = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "evidence": args.evidence,
        "skill_root": args.skill_root,
        "clusters": [c.get("cluster_id") or c.get("pattern_id")
                     for c in clusters],
        "case_ids": sorted({m for m in member_ids}),
        "attr_record_count": len(attr_recs),
        "section_ref_count": len(refs),
        "lenses": lenses,
        "briefs": [],
    }
    for lens in lenses:
        brief = build_brief(
            lens, clusters_text=clusters_text, attr_text=attr_text,
            rule_text=rule_text, extras=extras, case_root=args.case_root,
            window=args.window)
        path = out_dir / f"brief-{lens}.md"
        path.write_text(brief, encoding="utf-8")
        index["briefs"].append(str(path))

    # 消融对照：只给归因分析（回答"只保留归因分析够不够"）
    ablation = build_brief(
        "adversarial", clusters_text=clusters_text, attr_text=attr_text,
        rule_text="", extras={}, case_root=None, window=args.window)
    ablation = ablation.replace(
        "视角 **adversarial**", "视角 **adversarial**（消融：仅归因分析，无规则原文）")
    ablation_path = out_dir / "brief-attribution-only.md"
    ablation_path.write_text(ablation, encoding="utf-8")
    index["briefs"].append(str(ablation_path))

    (out_dir / "brief_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(json.dumps({"briefs": index["briefs"],
                      "clusters": index["clusters"],
                      "attr_record_count": len(attr_recs),
                      "section_ref_count": len(refs)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
