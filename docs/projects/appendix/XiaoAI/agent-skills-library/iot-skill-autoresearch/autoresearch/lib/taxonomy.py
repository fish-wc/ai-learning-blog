"""taxonomy.py：失败性质（failure_nature）与补丁策略（patch_strategy）唯一口径。

语义操作空间（设计正本见 references/propose-design.md）：

- 失败性质（analysis_draft patterns 必填，EditProposal 编辑必填并须与证据簇一致）：
  rule_gap=缺规则；rule_incomplete=规则内容不全（矩阵/召回表/别名表/步骤缺项——
  应改缺陷规则本体，禁止叠例外）；rule_conflict=规则冲突；rule_weak=约束弱；
  rule_harmful=规则有害（含过严/冗余）；non_rule=非规则问题（误路由/评测器/环境，
  不是技能补丁对象）；unknown=证据不足。
- 补丁策略（EditProposal 编辑必填）：add_rule=补缺新增；fix_rule=在缺陷规则
  本体上修正内容；rewrite_rule=改写（消解冲突/纠偏/放宽）；strengthen_rule=收紧；
  delete_rule=删除；revert_patch=撤销历史补丁。
- 文本操作（operation）只是机制；策略 ↔ 操作合法组合见 STRATEGY_OPS。

校验分工：analyze.validate_analysis_draft 校验草稿模式的性质 ↔ 策略建议；
evidence.validate_evidence_set_semantics 校验落盘证据簇的同名不变量；
propose.validate_proposal_draft 校验编辑的策略 ↔ 操作 ↔ 性质三方自洽。
"""

from __future__ import annotations

RULE_NATURES = {"rule_gap", "rule_incomplete", "rule_conflict", "rule_weak",
                "rule_harmful"}
NON_RULE_NATURES = {"non_rule", "unknown"}
# 这两类定性禁止"只增不减"：必须含改 / 删类策略（fix/rewrite/delete）。
NATURES_REQUIRING_FIX_OR_DELETE = {"rule_conflict", "rule_harmful"}
FIX_OR_DELETE_STRATEGIES = {"fix_rule", "rewrite_rule", "delete_rule"}
# propose 硬闸门：rule_conflict / rule_harmful 禁止 patch_strategy='add_rule'。
NATURES_BANNING_ADD = {"rule_conflict", "rule_harmful"}

STRATEGIES = {"add_rule", "fix_rule", "rewrite_rule", "strengthen_rule",
              "delete_rule", "revert_patch"}

# 策略（修复意图）↔ 文本操作（机制）合法组合。
STRATEGY_OPS: dict[str, set[str]] = {
    "add_rule": {"replace", "insert_after", "insert_before"},
    "fix_rule": {"replace", "insert_after", "insert_before"},
    "rewrite_rule": {"replace"},
    "strengthen_rule": {"replace", "insert_after", "insert_before"},
    "delete_rule": {"delete", "replace"},
    "revert_patch": {"replace", "insert_after", "insert_before", "delete"},
}


def check_cluster_nature(cluster: dict) -> None:
    """证据簇失败性质不变量（analyze 落盘前与 evidence 读取时同口径）。

    由 runctl.ContractError 的调用方负责抛错——本函数返回错误消息或 None，
    便于 evidence.py / analyze.py 复用同一口径而不互相 import。
    """
    nature = cluster.get("failure_nature")
    if nature is None:
        return None
    actions = cluster.get("recommended_actions") or []
    pid = cluster.get("cluster_id") or cluster.get("pattern_id") or "?"
    if nature in RULE_NATURES:
        mapping = cluster.get("section_mapping") or {}
        if mapping.get("status") != "mapped":
            return (f"簇/模式 {pid!r} failure_nature={nature!r} 断言规则缺陷，"
                    "必须给出章节映射（status=mapped 指向缺陷规则本体）")
        if not actions:
            return (f"簇/模式 {pid!r} failure_nature={nature!r} 必须给出非空 "
                    "recommended_actions（建议的补丁策略）")
    elif actions:
        return (f"簇/模式 {pid!r} failure_nature={nature!r}（非规则问题）不得给出 "
                f"recommended_actions={actions!r}")
    if (nature in NATURES_REQUIRING_FIX_OR_DELETE
            and not set(actions) & FIX_OR_DELETE_STRATEGIES):
        return (f"簇/模式 {pid!r} failure_nature={nature!r} 的 recommended_actions="
                f"{actions!r} 未含改 / 删类策略（fix_rule/rewrite_rule/delete_rule）"
                "——规则冲突 / 有害时禁止只增不减")
    return None
