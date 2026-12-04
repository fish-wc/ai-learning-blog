"""gate.py：唯一的 fail-closed 门禁 / holdout 判定写入点（精简方案 v0.12 §4 步骤 6/7）。

最小语义：
- 候选只有在 selection 上改善当前版本才被保留（accept = 具备 holdout 资格）；
- 明确退化或未改善直接拒绝（reject），拒绝记录追加进 rejections.jsonl，
  作为后续轮次反思上下文（"拒绝也是反馈"）；
- 证据或环境不完整（绑定未验证 / lint 未过 / 覆盖率不足 / 基础设施失败）
  阻断（blocked），不出业务结论；
- holdout 不参与候选生成，只有 selection 资格满足（gated + accept）后才
  运行：`holdout` 命令消费 compare_holdout.json 写 holdout_decision.json——
  confirmed → holdout_confirmed（可 staged）；regressed → rejected + 拒绝记录。

三类机器 action：accept / reject / blocked。
事实来源：--facts JSON（人工/测试提供）或 --candidate 派生模式
（读取 candidates/<cid>/compare_selection.json 构建事实）。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import __version__
from .lib.artifacts import (ArtifactConflictError, semantic_hash,
                            write_artifact_idempotent)
from .lib.hashing import is_sha256_ref, sha256_canonical_json
from .lib.schema import load_json, validate
from .runctl import (ContractError, RunControl, load_schema, now_iso,
                     validate_config)

CREATED_BY = f"gate.py@{__version__}"

GATE_ACTIONS = ("accept", "reject", "blocked")

GATE_DECISION_FILE = "gate_decision.json"
REJECTIONS_FILE = "rejections.jsonl"

# 事实文件内部契约（阶段 4 起由 compare 生成；骨架期人工/测试提供）
FACTS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidate_id", "candidate_skill_hash", "binding_verified",
                 "lint_passed", "infra_failed", "scored_coverage",
                 "availability_delta", "paired_counts", "holdout_regressed",
                 "evidence_refs"],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "candidate_skill_hash": {"type": ["string", "null"]},
        "binding_verified": {"type": "boolean"},
        "lint_passed": {"type": "boolean"},
        "infra_failed": {"type": "boolean"},
        "scored_coverage": {"type": "number", "minimum": 0, "maximum": 1},
        "availability_delta": {"type": "number"},
        "paired_counts": {
            "type": "object", "additionalProperties": False,
            "required": ["wins", "losses", "ties", "unknown"],
            "properties": {k: {"type": "integer", "minimum": 0}
                           for k in ("wins", "losses", "ties", "unknown")},
        },
        # null = holdout 未运行（selection 资格不满足时不得运行 holdout）
        "holdout_regressed": {"type": ["boolean", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
    },
}

# 硬约束（事实缺失 / 不可信 → blocked，不伪造业务结论）
_HARD_CHECKS = ("binding_verified", "lint_passed", "infra_ok", "scored_coverage")


def paired_net_wins(paired_counts: dict) -> int:
    return paired_counts["wins"] - paired_counts["losses"]


def hard_checks(facts: dict, gate_cfg: dict) -> tuple[bool, list[str]]:
    """证据 / 环境完整性：任何一项不通过都只能 blocked。"""
    checks = {
        "binding_verified": facts["binding_verified"] is True,
        "lint_passed": facts["lint_passed"] is True,
        "infra_ok": (facts["infra_failed"] is False
                     or not gate_cfg["block_on_infra_failure"]),
        "scored_coverage": facts["scored_coverage"] >= gate_cfg["min_scored_coverage"],
    }
    failed = [name for name, ok in checks.items() if not ok]
    return (not failed), failed


def accept_checks(facts: dict, gate_cfg: dict) -> tuple[bool, list[str]]:
    """保留条件：selection 上严格改善当前版本 + holdout 非退化。"""
    checks = {
        # v0.12：只有改善当前版本的候选才被保留（非劣不够）
        "availability_improved": facts["availability_delta"] > 0,
        "availability_delta_threshold":
            facts["availability_delta"] >= gate_cfg["min_availability_delta"],
        "paired_net_wins":
            paired_net_wins(facts["paired_counts"]) >= gate_cfg["min_paired_net_wins"],
        "holdout_non_regression": facts["holdout_regressed"] is not True,
    }
    failed = [name for name, ok in checks.items() if not ok]
    return (not failed), failed


def decide(facts: dict, gate_cfg: dict) -> tuple[str, dict]:
    """按最小决策表分流，返回 (action, 判定明细)。"""
    hard_ok, hard_failed = hard_checks(facts, gate_cfg)
    accepted, accept_failed = accept_checks(facts, gate_cfg)
    detail = {
        "hard_checks": {"result": hard_ok, "failed_checks": hard_failed},
        "accept_checks": {"result": accepted, "failed_checks": accept_failed},
    }

    if not hard_ok:
        detail["reason"] = f"证据或环境不完整 {hard_failed}，只能 blocked（不出业务结论）"
        return "blocked", detail
    if accepted:
        if facts["holdout_regressed"] is None:
            detail["reason"] = ("候选在 selection 上严格改善当前版本"
                                "（holdout 待确认）")
        else:
            detail["reason"] = "候选在 selection 上严格改善当前版本，holdout 非退化"
        return "accept", detail
    if facts["holdout_regressed"] is True:
        detail["reason"] = "holdout 明确退化，业务结论为拒绝"
        return "reject", detail
    detail["reason"] = (
        f"证据完整但未改善当前版本（accept 未过 {accept_failed}），业务结论为拒绝"
    )
    return "reject", detail


def build_rejection_record(state: dict, decision: dict, *,
                           decision_ref: str = GATE_DECISION_FILE,
                           holdout_regressed=None) -> dict:
    """gate / holdout 拒绝判定 → rejections.jsonl 追加记录（拒绝也是反馈）。"""
    return {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "decided_at": now_iso(),
        "candidate_id": decision["candidate_id"],
        "candidate_skill_hash": decision["candidate_skill_hash"],
        "gate_action": decision["action"],
        "reason": decision["reason"],
        "availability_delta": decision["availability_delta"],
        "paired_counts": decision["paired_counts"],
        "scored_coverage": decision["scored_coverage"],
        "holdout_regressed": (decision.get("holdout_regressed")
                              if holdout_regressed is None else holdout_regressed),
        "evidence_refs": decision["evidence_refs"],
        "gate_decision_ref": decision_ref,
    }


def append_rejection(run_dir: Path, record: dict) -> str:
    """追加拒绝记录（幂等：同候选同语义内容重复追加时跳过）。"""
    path = run_dir / REJECTIONS_FILE
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            existing = json.loads(line)
            if semantic_hash(existing) == semantic_hash(record):
                return "skipped_identical"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return "written"


COMPARE_SELECTION_FILE = "compare_selection.json"
COMPARE_HOLDOUT_FILE = "compare_holdout.json"
HOLDOUT_DECISION_FILE = "holdout_decision.json"
CANDIDATES_DIR = "candidates"


def _facts_from_compare(compare: dict) -> dict:
    """compare_selection.json → 门禁事实（holdout_regressed 恒为 null）。"""
    return {
        "candidate_id": compare["candidate_id"],
        "candidate_skill_hash": compare["candidate_skill_hash"],
        "binding_verified": compare["binding"]["verified"],
        "lint_passed": compare["lint_passed"],
        "infra_failed": compare["infra_failed"],
        "scored_coverage": compare["scored_coverage"],
        "availability_delta": compare["availability_delta"],
        "paired_counts": compare["paired_counts"],
        "holdout_regressed": None,
        "evidence_refs": compare["evidence_refs"],
    }


def _load_compare(rc: RunControl, candidate_id: str, filename: str,
                  split: str) -> dict:
    path = rc.run_dir / CANDIDATES_DIR / candidate_id / filename
    if not path.exists():
        raise ContractError(
            f"缺少比较产物 {path}；请先执行 bin/ar compare --split {split}")
    compare = load_json(path)
    validate(compare, load_schema("compare_result.schema.json"))
    if compare["split"] != split:
        raise ContractError(
            f"{filename} 的 split={compare['split']!r}，要求 {split!r}")
    if compare["candidate_id"] != candidate_id:
        raise ContractError(
            f"{filename} 属于候选 {compare['candidate_id']!r}，"
            f"与请求的 {candidate_id!r} 不符")
    if compare["run_id"] != rc.load_state()["run_id"]:
        raise ContractError(f"{filename}.run_id 与当前 run 不一致")
    return compare


def cmd_gate(run_dir: str | Path, facts_path: str | Path | None = None,
             candidate_id: str | None = None) -> int:
    rc = RunControl(run_dir)
    # 允许 gated：决策已写、状态已迁移后的幂等重跑（一致则跳过，不一致 exit 2）
    rc.require_state("candidate_ready", "gated")
    cfg = rc.load_config_snapshot()["config"]
    validate_config(cfg)  # gate 配置矛盾在此 fail-closed（exit 2）
    gate_cfg = cfg["gate"]

    if (facts_path is None) == (candidate_id is None):
        raise ContractError("gate 需要且只能提供一个事实来源：--facts 或 --candidate")
    if candidate_id is not None:
        compare = _load_compare(rc, candidate_id, COMPARE_SELECTION_FILE,
                                "selection")
        facts = _facts_from_compare(compare)
    else:
        facts = load_json(facts_path)
    validate(facts, FACTS_SCHEMA)
    if (facts["candidate_skill_hash"] is not None
            and not is_sha256_ref(facts["candidate_skill_hash"])):
        raise ContractError(
            f"candidate_skill_hash 必须是 sha256:<hex> 或 null，"
            f"实际 {facts['candidate_skill_hash']!r}")

    action, detail = decide(facts, gate_cfg)
    state = rc.load_state()
    decision = {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "decided_at": now_iso(),
        "candidate_id": facts["candidate_id"],
        "candidate_skill_hash": facts["candidate_skill_hash"],
        "action": action,
        "hard_checks": detail["hard_checks"],
        "accept_checks": detail["accept_checks"],
        "paired_counts": facts["paired_counts"],
        "availability_delta": facts["availability_delta"],
        "scored_coverage": facts["scored_coverage"],
        "holdout_regressed": facts["holdout_regressed"],
        "thresholds_used": {
            "min_scored_coverage": gate_cfg["min_scored_coverage"],
            "min_availability_delta": gate_cfg["min_availability_delta"],
            "min_paired_net_wins": gate_cfg["min_paired_net_wins"],
            "block_on_infra_failure": gate_cfg["block_on_infra_failure"],
        },
        "reason": detail["reason"],
        "evidence_refs": facts["evidence_refs"],
        "upstream": state.get("upstream") or {},
    }
    validate(decision, load_schema("gate_decision.schema.json"))
    result = write_artifact_idempotent(rc.run_dir / GATE_DECISION_FILE, decision)

    if action == "blocked":
        if rc.load_state()["state"] == "gated":
            raise ContractError(
                "当前已存在 gated 状态的正式决策，拒绝再用 blocked 覆盖；"
                "如需重判请先人工归档 gate_decision.json"
            )
        rc.transition("block", actor=CREATED_BY,
                      detail={"reason": detail["reason"], "gate": True})
        print(f"[gate] blocked: {detail['reason']}（决策 {result}）")
        return 2
    if action == "reject":
        record = build_rejection_record(state, decision)
        rejection = append_rejection(rc.run_dir, record)
        rc.transition("gate_reject", actor=CREATED_BY,
                      detail={"candidate_id": facts["candidate_id"],
                              "decision": result, "rejection_record": rejection,
                              "decision_hash": sha256_canonical_json(decision)})
        print(f"[gate] reject: {detail['reason']}（决策 {result}，"
              f"拒绝记录 {rejection} → {REJECTIONS_FILE}）")
        return 1
    if rc.load_state()["state"] != "gated":
        rc.transition("gate", actor=CREATED_BY,
                      detail={"action": action, "candidate_id": facts["candidate_id"],
                              "decision": result,
                              "decision_hash": sha256_canonical_json(decision)})
    print(f"[gate] accept: {detail['reason']}（决策 {result}）")
    return 0


def cmd_holdout(run_dir: str | Path, candidate_id: str) -> int:
    """holdout 判定：gated + gate accept 后消费 compare_holdout.json。

    confirmed → holdout_confirmed（exit 0，可 staged）；
    regressed → rejected + rejections.jsonl（exit 1，业务拒绝）；
    硬检查（绑定 / lint / 基础设施 / 覆盖率）不过 → ContractError（exit 2，
    不写判定产物、不迁移状态）。
    """
    rc = RunControl(run_dir)
    rc.require_state("gated", "holdout_confirmed")
    cfg = rc.load_config_snapshot()["config"]
    validate_config(cfg)
    gate_cfg = cfg["gate"]

    decision_path = rc.run_dir / GATE_DECISION_FILE
    if not decision_path.exists():
        raise ContractError(f"缺少门禁决策 {decision_path}；请先执行 bin/ar gate")
    gate_decision = load_json(decision_path)
    validate(gate_decision, load_schema("gate_decision.schema.json"))
    if gate_decision["candidate_id"] != candidate_id:
        raise ContractError(
            f"gate_decision 属于候选 {gate_decision['candidate_id']!r}，"
            f"与请求的 {candidate_id!r} 不符")
    if gate_decision["action"] != "accept":
        raise ContractError(
            f"gate action={gate_decision['action']!r}，只有 accept 候选可运行 holdout")

    compare = _load_compare(rc, candidate_id, COMPARE_HOLDOUT_FILE, "holdout")
    facts = _facts_from_compare(compare)
    hard_ok, hard_failed = hard_checks(facts, gate_cfg)
    if not hard_ok:
        raise ContractError(
            f"holdout 证据或环境不完整 {hard_failed}（绑定 / lint / 基础设施 / "
            "覆盖率不过），不出业务结论；请修复后重新 compare（必要时先归档旧的 "
            f"{COMPARE_HOLDOUT_FILE}）")

    state = rc.load_state()
    regressed = compare["holdout_regressed"] is True
    decision = {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "decided_at": now_iso(),
        "candidate_id": candidate_id,
        "candidate_skill_hash": compare["candidate_skill_hash"],
        "action": "regressed" if regressed else "confirmed",
        "availability_delta": compare["availability_delta"],
        "paired_counts": compare["paired_counts"],
        "scored_coverage": compare["scored_coverage"],
        "reason": ("holdout 明确退化（delta<0 或配对净胜<0），业务结论为拒绝"
                   if regressed else
                   "holdout 非退化，泛化确认通过，候选可进入 staged"),
        "compare_ref": COMPARE_HOLDOUT_FILE,
        "evidence_refs": compare["evidence_refs"],
        "upstream": state.get("upstream") or {},
    }
    validate(decision, load_schema("holdout_decision.schema.json"))
    result = write_artifact_idempotent(
        rc.run_dir / CANDIDATES_DIR / candidate_id / HOLDOUT_DECISION_FILE,
        decision)

    if regressed:
        record = build_rejection_record(
            state, decision, decision_ref=(
                f"{CANDIDATES_DIR}/{candidate_id}/{HOLDOUT_DECISION_FILE}"),
            holdout_regressed=True)
        rejection = append_rejection(rc.run_dir, record)
        rc.transition("gate_reject", actor=CREATED_BY,
                      detail={"candidate_id": candidate_id,
                              "holdout_decision": result,
                              "rejection_record": rejection,
                              "decision_hash": sha256_canonical_json(decision)})
        print(f"[holdout] regressed: {decision['reason']}（判定 {result}，"
              f"拒绝记录 {rejection} → {REJECTIONS_FILE}）")
        return 1
    if rc.load_state()["state"] != "holdout_confirmed":
        rc.transition("holdout", actor=CREATED_BY,
                      detail={"candidate_id": candidate_id,
                              "holdout_decision": result,
                              "decision_hash": sha256_canonical_json(decision)})
    print(f"[holdout] confirmed: {decision['reason']}（判定 {result}）")
    return 0
