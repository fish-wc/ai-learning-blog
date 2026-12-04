"""propose.py：EditProposal 草稿校验与唯一落盘入口（精简方案 v0.12 §8 阶段 3）。

最小语义：
- Agent / 优化模型只能提供提案草稿（--draft）；本模块是 proposals/<cid>/
  edit_proposal.json 的唯一写入者——schema、证据引用闭合、父版本与证据集
  哈希绑定、编辑预算（声明 == 确定性重算，且不超过配置上限）、整文件重写
  开关、proposal_hash 自绑定全部通过后才落盘；
- 预算公式（changed_chars；changed_lines 同法按 splitlines 计数）：
  replace = |anchor| + |content|，insert_after / insert_before = |content|，
  delete = |anchor|；files = 不同 target_file 数量；
- 整文件重写 = anchor 恰好为目标文件全文的编辑，仅当
  optimization.allow_full_rewrite=true 才允许（统一预算公式，不新增操作类型）；
- evidence_refs（提案级与逐编辑）必须闭合到 EvidenceSet 的 case_id / cluster_id；
- 语义操作空间 fail-closed：patch_strategy（add_rule / fix_rule / rewrite_rule /
  strengthen_rule / delete_rule / revert_patch）与 operation 的组合必须合法；
  failure_nature='non_rule' 禁止打技能补丁；rule_conflict / rule_harmful 禁止
  patch_strategy='add_rule'（禁止只增不减）；编辑定性与证据簇定性必须一致；
  提案全为新增类操作时打印软提醒（操作分布见落盘后的报告行）；
- 幂等：同语义草稿重复 propose 跳过；不同内容冲突 exit 2；
  proposal_ready 状态下只接受同一候选的幂等重跑（换候选须先人工归档旧提案）；
- 拒绝也是反馈：落盘后提示既有 rejections.jsonl（后续轮次反思上下文）。
"""

from __future__ import annotations

from pathlib import Path

from . import __version__
from .evidence import validate_evidence_set_semantics
from .lib import taxonomy
from .lib.artifacts import write_artifact_idempotent
from .lib.hashing import is_sha256_ref, sha256_canonical_json
from .lib.schema import load_json, validate
from .manifests import (load_and_verify_skill_manifest,
                        load_and_verify_split_manifest)
from .runctl import (ContractError, RunControl, load_schema,
                     validate_config)

CREATED_BY = f"propose.py@{__version__}"

# 语义操作空间（patch_strategy ↔ operation ↔ failure_nature）口径见 lib/taxonomy。
NATURES_BANNING_ADD = taxonomy.NATURES_BANNING_ADD
STRATEGY_OPS = taxonomy.STRATEGY_OPS

PROPOSALS_DIR = "proposals"
PROPOSAL_FILE = "edit_proposal.json"
ANALYSIS_DIR = "analysis"
EVIDENCE_SET_FILE = "evidence_set.json"


def recompute_budget(edits: list[dict]) -> dict:
    """确定性预算重算（唯一实现；propose 校验声明、compile 校验实际）。"""
    changed_chars = 0
    changed_lines = 0
    files: set[str] = set()
    for edit in edits:
        op = edit["operation"]
        anchor, content = edit["anchor"], edit["content"]
        if op == "replace":
            changed_chars += len(anchor) + len(content)
            changed_lines += len(anchor.splitlines()) + len(content.splitlines())
        elif op in ("insert_after", "insert_before"):
            changed_chars += len(content)
            changed_lines += len(content.splitlines())
        elif op == "delete":
            changed_chars += len(anchor)
            changed_lines += len(anchor.splitlines())
        else:  # schema 已拦截；防御性 fail-closed
            raise ContractError(f"未知编辑操作: {op!r}")
        files.add(edit["target_file"])
    return {"changed_lines": changed_lines, "files": len(files),
            "changed_chars": changed_chars}


def _ref_base(ref: str) -> str:
    return ref.split("#", 1)[0]


def _check_evidence_closure(refs, *, case_ids: set[str], cluster_ids: set[str],
                            where: str) -> None:
    for ref in refs:
        base = _ref_base(ref)
        if base not in case_ids and base not in cluster_ids:
            raise ContractError(
                f"提案{where}引用了 EvidenceSet 之外的证据: {ref!r}"
                "（evidence_refs 必须闭合到用例 / 失败簇）")


def validate_proposal_draft(draft: dict, *, state: dict, evidence: dict,
                            skill_manifest: dict, optimization: dict,
                            skill_root: Path) -> dict:
    """schema 之外的语义校验（fail-closed）；返回重算预算。"""
    if draft["run_id"] != state["run_id"]:
        raise ContractError(
            f"提案 run_id={draft['run_id']!r} 与 run {state['run_id']!r} 不一致")
    if draft["analysis_input_hash"] != evidence["analysis_input_hash"]:
        raise ContractError(
            "提案 analysis_input_hash 与当前 EvidenceSet 不一致"
            "（证据集已变化，提案过期；请基于最新 evidence_set.json 重新起草）")
    current = state.get("current_skill") or {}
    if draft["parent_skill_hash"] != current.get("skill_hash"):
        raise ContractError(
            f"提案 parent_skill_hash={draft['parent_skill_hash']!r} 与当前比较版本 "
            f"{current.get('skill_hash')!r} 不一致（父版本漂移，提案过期）")
    if not is_sha256_ref(draft["parent_skill_hash"]):
        raise ContractError(
            f"parent_skill_hash 必须是 sha256:<hex>，实际 {draft['parent_skill_hash']!r}")
    if draft["target_skill"] != skill_manifest["skill_name"]:
        raise ContractError(
            f"提案 target_skill={draft['target_skill']!r} 与目标技能 "
            f"{skill_manifest['skill_name']!r} 不一致")

    # proposal_hash 自绑定：对去除本字段后的提案做规范化哈希
    body = {k: v for k, v in draft.items() if k != "proposal_hash"}
    if sha256_canonical_json(body) != draft["proposal_hash"]:
        raise ContractError(
            "proposal_hash 自绑定校验失败（提案内容与其声明哈希不一致）")

    edits = draft["edits"]
    if len(edits) > optimization["max_edits_per_candidate"]:
        raise ContractError(
            f"提案编辑数 {len(edits)} 超过 optimization.max_edits_per_candidate="
            f"{optimization['max_edits_per_candidate']}（编辑预算即 textual learning rate）")
    edit_ids = [e["edit_id"] for e in edits]
    if len(set(edit_ids)) != len(edit_ids):
        raise ContractError(f"提案 edit_id 重复: {sorted(edit_ids)}")

    manifest_paths = {e["path"] for e in skill_manifest["paths"]}
    case_ids = {c["case_id"] for c in evidence["cases"]}
    cluster_ids = {c["cluster_id"] for c in evidence["clusters"]}
    cluster_natures = {c["cluster_id"]: c.get("failure_nature")
                       for c in evidence["clusters"]}
    allow_full = optimization["allow_full_rewrite"]
    for edit in edits:
        target = edit["target_file"]
        if target not in manifest_paths:
            raise ContractError(
                f"编辑 {edit['edit_id']} 的 target_file={target!r} 不在技能清单内"
                f"（MVP 只允许修改清单已声明的文件，不新增 / 删除文件）")
        _check_evidence_closure(edit["evidence_refs"], case_ids=case_ids,
                                cluster_ids=cluster_ids,
                                where=f"编辑 {edit['edit_id']} 的")
        # 语义操作空间：策略 ↔ 文本操作 ↔ 失败性质 自洽（fail-closed）
        strategy = edit["patch_strategy"]
        nature = edit["failure_nature"]
        if edit["operation"] not in STRATEGY_OPS[strategy]:
            raise ContractError(
                f"编辑 {edit['edit_id']} 的 patch_strategy={strategy!r} 与 "
                f"operation={edit['operation']!r} 不兼容（合法组合见 "
                "edit_proposal.schema.json；策略是修复意图，operation 是文本机制）")
        if nature == "non_rule":
            raise ContractError(
                f"编辑 {edit['edit_id']} 的 failure_nature='non_rule'"
                "（误路由 / 评测器 / 环境问题）不应生成技能补丁——非规则问题改技能是错误补丁；"
                "评测器误伤应反馈评测器侧，环境问题应修复运行环境")
        if nature in NATURES_BANNING_ADD and strategy == "add_rule":
            raise ContractError(
                f"编辑 {edit['edit_id']} 的 failure_nature={nature!r}（规则冲突 / 有害）"
                "却使用 patch_strategy='add_rule'——禁止只增不减：应改写 / 删除缺陷规则本体"
                "（fix_rule / rewrite_rule / delete_rule），不得叠例外绕过")
        for ref in edit["evidence_refs"]:
            base = _ref_base(ref)
            cluster_nature = cluster_natures.get(base)
            if (cluster_nature not in (None, "unknown")
                    and cluster_nature != nature):
                raise ContractError(
                    f"编辑 {edit['edit_id']} 的 failure_nature={nature!r} 与证据簇 "
                    f"{base!r} 的定性 {cluster_nature!r} 不一致（定性须与证据链一致）")
        current_text = (skill_root / target).read_text(encoding="utf-8")
        if edit["anchor"] == current_text and not allow_full:
            raise ContractError(
                f"编辑 {edit['edit_id']} 的 anchor 是 {target} 全文（整文件重写），"
                "但 optimization.allow_full_rewrite=false（fail-closed）")
    _check_evidence_closure(draft["evidence_refs"], case_ids=case_ids,
                            cluster_ids=cluster_ids, where="级")

    budget = recompute_budget(edits)
    declared = draft["budget"]
    if declared != budget:
        raise ContractError(
            f"提案声明预算 {declared} 与确定性重算 {budget} 不一致（fail-closed）")
    if budget["changed_chars"] > optimization["max_changed_chars"]:
        raise ContractError(
            f"编辑预算 changed_chars={budget['changed_chars']} 超过 "
            f"optimization.max_changed_chars={optimization['max_changed_chars']}")
    return budget


def cmd_propose(run_dir: str | Path, draft_path: str | Path) -> int:
    rc = RunControl(run_dir)
    state = rc.require_state("evidence_ready", "proposal_ready")
    cfg = rc.load_config_snapshot()["config"]
    validate_config(cfg)
    optimization = cfg["optimization"]

    # 上游哈希链 + EvidenceSet 语义（schema 之外的跨字段不变量）
    load_and_verify_split_manifest(rc)
    skill_manifest = load_and_verify_skill_manifest(rc)
    skill_root = Path(skill_manifest["skill_root"])
    evidence_path = rc.run_dir / ANALYSIS_DIR / EVIDENCE_SET_FILE
    if not evidence_path.exists():
        raise ContractError(f"缺少证据集 {evidence_path}；请先执行 bin/ar analyze collect")
    evidence = load_json(evidence_path)
    validate(evidence, load_schema("evidence_set.schema.json"))
    if evidence["run_id"] != state["run_id"]:
        raise ContractError(
            f"证据集 run_id={evidence['run_id']!r} 与 run {state['run_id']!r} 不一致")
    normalized = load_json(evidence["normalized_ref"])
    validate_evidence_set_semantics(
        evidence, normalized=normalized,
        expected_skill_names={skill_manifest["skill_name"]})

    draft = load_json(draft_path)
    validate(draft, load_schema("edit_proposal.schema.json"))
    candidate_id = draft["candidate_id"]

    # proposal_ready 下只接受同一候选的幂等重跑（不同候选须先归档旧提案）
    if state["state"] == "proposal_ready":
        existing = sorted((rc.run_dir / PROPOSALS_DIR).glob(f"*/{PROPOSAL_FILE}"))
        for path in existing:
            other = load_json(path)
            if other.get("candidate_id") != candidate_id:
                raise ContractError(
                    f"run 已处于 proposal_ready（候选 {other.get('candidate_id')!r}），"
                    f"拒绝再落盘候选 {candidate_id!r} 的提案；"
                    "请先人工归档旧提案并恢复状态（MVP 一次只优化一个候选）")

    budget = validate_proposal_draft(
        draft, state=state, evidence=evidence, skill_manifest=skill_manifest,
        optimization=optimization, skill_root=skill_root)

    target = rc.run_dir / PROPOSALS_DIR / candidate_id / PROPOSAL_FILE
    result = write_artifact_idempotent(target, draft)
    if state["state"] != "proposal_ready":
        rc.transition("propose", actor=CREATED_BY, detail={
            "candidate_id": candidate_id,
            "proposal": result,
            "edits": len(draft["edits"]),
            "budget": budget,
        })
    print(f"[propose] 提案 {candidate_id} 校验通过（{result}）："
          f"edits={len(draft['edits'])} budget={budget} → {target}")
    # 操作分布报告 + "只增不减"提醒（软提醒，不拦截——有时确实只需要加规则）
    strategies = [e["patch_strategy"] for e in draft["edits"]]
    operations = [e["operation"] for e in draft["edits"]]
    print(f"[propose] 操作分布: strategy={sorted(set(strategies))} "
          f"operation={sorted(set(operations))}")
    if set(strategies) == {"add_rule"} or set(operations) <= {
            "insert_after", "insert_before"}:
        print("[propose] ⚠ 所有编辑都是新增类操作——请再确认是否存在规则冲突 / "
              "内容不全需要 fix_rule / rewrite_rule / delete_rule"
              "（见 prompts/propose-patch.md 操作空间）")
    rejections = sorted(Path(state["artifact_root"]).glob("*/rejections.jsonl"))
    if rejections:
        print("[propose] 拒绝也是反馈：以下拒绝记录可作为下一轮反思上下文：")
        for path in rejections:
            print(f"  - {path}")
    print(f"[propose] 下一步: bin/ar compile --run {rc.run_dir} "
          f"--candidate {candidate_id}")
    return 0
