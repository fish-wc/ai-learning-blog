"""evidence.py：EvidenceSet 跨字段语义一致性校验（P2-1 统一实现）。

JSON Schema 只能校验结构；本模块校验结构无法表达的语义不变量，
在正式写入前（analyze collect）与后续阶段读取时都必须执行：

1.  case_id 唯一；
2.  cluster_id 唯一；
3.  summary.case_count == len(cases)；
4.  summary.cluster_count == len(clusters)；
5.  summary.unknown_count 与 cases 实际 unknown 数一致；
6.  sum(layer_summary.values()) == len(cases)；
7.  layer_summary 每层数量与 cases 实际一致；
8.  cluster.case_count == len(cluster.case_ids)；
9.  cluster.scored_count / mean_score 与成员实际值一致；
10. cluster 的 case_ids 全部存在于 EvidenceSet；
11. 正式失败用例（eligible_for_reflection 且 layer != none）恰好归属一个簇，
    且簇内不得含不符合该定义的用例；
12. evidence_refs / example_refs / 章节映射引用可解析
    （`case-id[#...]` 前缀是存在的用例；section_refs 精确命中技能章节清单）；
13. normalized_ref 指向的归一化产物语义哈希 == upstream.normalized_eval_hash
    （传入 normalized 时）；
14. run_id / split / evaluator 与归一化产物一致（传入 normalized 时）；
15. upstream 的技能清单引用完整：skill_manifest_hashes 与 skill_hashes
    键集一致，且与期望的目标技能集合一致（传入 expected_skill_names 时）。

任何不符都 ContractError（exit 2）：形式合法但语义自相矛盾的 EvidenceSet
不得进入阶段 3。
"""

from __future__ import annotations

from .lib.artifacts import semantic_hash
from .lib import taxonomy
from .runctl import ContractError


def _ref_case_id(ref: str) -> str:
    return ref.split("#", 1)[0]


def _check_refs(refs, *, case_ids: set[str], where: str) -> None:
    for ref in refs:
        base = _ref_case_id(ref)
        if base not in case_ids:
            raise ContractError(
                f"{where} 引用了不存在的用例: {ref!r}（evidence refs 必须可解析）"
            )


def validate_evidence_set_semantics(evidence: dict, *, normalized: dict | None = None,
                                    expected_skill_names: set[str] | None = None
                                    ) -> None:
    cases = evidence["cases"]
    clusters = evidence["clusters"]
    summary = evidence["summary"]

    # 1-2. 唯一性
    case_ids = [c["case_id"] for c in cases]
    if len(set(case_ids)) != len(case_ids):
        dup = sorted({c for c in case_ids if case_ids.count(c) > 1})
        raise ContractError(f"EvidenceSet case_id 重复: {dup}")
    cluster_ids = [c["cluster_id"] for c in clusters]
    if len(set(cluster_ids)) != len(cluster_ids):
        dup = sorted({c for c in cluster_ids if cluster_ids.count(c) > 1})
        raise ContractError(f"EvidenceSet cluster_id 重复: {dup}")
    case_id_set = set(case_ids)
    by_id = {c["case_id"]: c for c in cases}

    # 3-5. summary 计数
    if summary["case_count"] != len(cases):
        raise ContractError(
            f"summary.case_count={summary['case_count']} 与实际 {len(cases)} 不一致")
    if summary["cluster_count"] != len(clusters):
        raise ContractError(
            f"summary.cluster_count={summary['cluster_count']} 与实际 "
            f"{len(clusters)} 不一致")
    unknown_actual = sum(1 for c in cases if c["layer"] == "unknown")
    if summary["unknown_count"] != unknown_actual:
        raise ContractError(
            f"summary.unknown_count={summary['unknown_count']} 与实际 "
            f"{unknown_actual} 不一致")
    eligible_actual = sum(1 for c in cases if c["eligible_for_reflection"])
    if summary["eligible_for_reflection_count"] != eligible_actual:
        raise ContractError(
            f"summary.eligible_for_reflection_count="
            f"{summary['eligible_for_reflection_count']} 与实际 {eligible_actual} 不一致")

    # 6-7. layer_summary
    layer_summary = evidence["layer_summary"]
    if sum(layer_summary.values()) != len(cases):
        raise ContractError(
            f"layer_summary 合计 {sum(layer_summary.values())} != 用例数 {len(cases)}")
    for layer, count in layer_summary.items():
        actual = sum(1 for c in cases if c["layer"] == layer)
        if count != actual:
            raise ContractError(
                f"layer_summary.{layer}={count} 与实际 {actual} 不一致")

    # 8-11. 簇内部与成员归属
    membership: dict[str, str] = {}
    for cluster in clusters:
        ids = cluster["case_ids"]
        if cluster["case_count"] != len(ids):
            raise ContractError(
                f"cluster {cluster['cluster_id']} case_count="
                f"{cluster['case_count']} 与 case_ids 长度 {len(ids)} 不一致")
        members = []
        for cid in ids:
            if cid not in case_id_set:
                raise ContractError(
                    f"cluster {cluster['cluster_id']} 引用不存在的用例 {cid!r}")
            if cid in membership:
                raise ContractError(
                    f"用例 {cid!r} 同时出现在 cluster {membership[cid]} 与 "
                    f"{cluster['cluster_id']}（一个失败用例只能归属一个簇）")
            membership[cid] = cluster["cluster_id"]
            members.append(by_id[cid])
        scored = [m["score"] for m in members if m["score"] is not None]
        if cluster["scored_count"] != len(scored):
            raise ContractError(
                f"cluster {cluster['cluster_id']} scored_count="
                f"{cluster['scored_count']} 与成员实际 {len(scored)} 不一致")
        expected_mean = (sum(scored) / len(scored)) if scored else None
        if cluster["mean_score"] != expected_mean:
            raise ContractError(
                f"cluster {cluster['cluster_id']} mean_score="
                f"{cluster['mean_score']} 与成员实际 {expected_mean} 不一致")
        for m in members:
            if not m["eligible_for_reflection"] or m["layer"] == "none":
                raise ContractError(
                    f"cluster {cluster['cluster_id']} 含不符合正式失败定义的用例 "
                    f"{m['case_id']}（eligible_for_reflection="
                    f"{m['eligible_for_reflection']} layer={m['layer']}）")
            if cluster["cluster_id"] not in m["pattern_ids"]:
                raise ContractError(
                    f"cluster {cluster['cluster_id']} 成员 {m['case_id']} 的 "
                    f"pattern_ids 未回指该簇（成员归属必须双向一致）")
    for case in cases:
        formal_failure = case["eligible_for_reflection"] and case["layer"] != "none"
        in_cluster = case["case_id"] in membership
        if formal_failure and not in_cluster:
            raise ContractError(
                f"正式失败用例 {case['case_id']}（layer={case['layer']}）"
                "未归属任何簇（聚类归属不完整）")
        if not formal_failure and in_cluster:
            raise ContractError(
                f"用例 {case['case_id']} 不属于正式失败集合却出现在簇 "
                f"{membership[case['case_id']]}")
    failing_actual = sum(
        1 for c in cases if c["eligible_for_reflection"] and c["layer"] != "none")
    if summary["failing_count"] != failing_actual:
        raise ContractError(
            f"summary.failing_count={summary['failing_count']} 与实际 "
            f"{failing_actual} 不一致")

    # 12. 引用可解析
    inventory = {(s["skill"], s["path"], s["title"], s["line"])
                 for s in evidence["skill_sections"]}
    for case in cases:
        _check_refs(case["evidence_refs"], case_ids=case_id_set,
                    where=f"用例 {case['case_id']}")
        for defect in case.get("defects") or []:
            _check_refs(defect["evidence_refs"], case_ids=case_id_set,
                        where=f"用例 {case['case_id']} 缺陷事实")
        for ref in (case.get("section_mapping") or {}).get("refs") or []:
            key = (ref["skill"], ref["path"], ref["title"], ref["line"])
            if key not in inventory:
                raise ContractError(
                    f"用例 {case['case_id']} 的章节映射指向不存在的冻结章节: "
                    f"{ref['skill']} {ref['path']}:{ref['line']} {ref['title']!r}")
            _check_refs(ref.get("evidence_refs") or [], case_ids=case_id_set,
                        where=f"用例 {case['case_id']} 章节映射")
    for cluster in clusters:
        nature_error = taxonomy.check_cluster_nature(cluster)
        if nature_error:
            raise ContractError(f"EvidenceSet {nature_error}")
        _check_refs(cluster["example_refs"], case_ids=case_id_set,
                    where=f"cluster {cluster['cluster_id']}")
        for ref in (cluster.get("section_mapping") or {}).get("refs") or []:
            key = (ref["skill"], ref["path"], ref["title"], ref["line"])
            if key not in inventory:
                raise ContractError(
                    f"cluster {cluster['cluster_id']} 的章节映射指向不存在的冻结章节: "
                    f"{ref['skill']} {ref['path']}:{ref['line']} {ref['title']!r}")
            _check_refs(ref.get("evidence_refs") or [], case_ids=case_id_set,
                        where=f"cluster {cluster['cluster_id']} 章节映射")

    # 13-14. 与归一化产物对账
    if normalized is not None:
        actual_hash = semantic_hash(normalized)
        expected_hash = evidence["upstream"]["normalized_eval_hash"]
        if actual_hash != expected_hash:
            raise ContractError(
                f"normalized_ref 产物语义哈希 {actual_hash} 与 "
                f"upstream.normalized_eval_hash {expected_hash} 不一致"
                "（归一化产物被篡改或错位）")
        if normalized["run_id"] != evidence["run_id"]:
            raise ContractError(
                f"normalized.run_id={normalized['run_id']!r} 与 EvidenceSet "
                f"{evidence['run_id']!r} 不一致")
        if normalized["evaluator"] != evidence["evaluator"]:
            raise ContractError(
                f"normalized.evaluator={normalized['evaluator']!r} 与 EvidenceSet "
                f"{evidence['evaluator']!r} 不一致")
        if normalized["upstream"]["eval_dir_hash"] != evidence["upstream"]["eval_dir_hash"]:
            raise ContractError(
                "normalized.upstream.eval_dir_hash 与 EvidenceSet "
                "upstream.eval_dir_hash 不一致")

    if evidence["split"] != "analysis":
        raise ContractError(
            f"EvidenceSet.split 只允许 analysis（v0.12 反思切分），"
            f"实际 {evidence['split']!r}")

    # 15. 技能清单引用完整
    manifest_skills = set(evidence["upstream"]["skill_manifest_hashes"])
    hash_skills = set(evidence["upstream"]["skill_hashes"])
    if manifest_skills != hash_skills:
        raise ContractError(
            f"upstream.skill_manifest_hashes 键集 {sorted(manifest_skills)} 与 "
            f"skill_hashes 键集 {sorted(hash_skills)} 不一致（技能绑定不完整）")
    if expected_skill_names is not None and manifest_skills != set(expected_skill_names):
        raise ContractError(
            f"upstream 技能集合 {sorted(manifest_skills)} 与配置目标技能 "
            f"{sorted(expected_skill_names)} 不一致")
