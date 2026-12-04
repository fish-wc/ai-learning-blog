"""compare.py：候选与当前版本的配对比较（精简方案 v0.12 §8 阶段 4）。

最小语义：
- selection / holdout 两个切分共用同一实现：归一化基线与候选评测目录
  （复用 normalize.py 唯一实现），用例集必须与冻结切分精确相等
  （missing / unexpected 都 exit 2，不做静默过滤）；
- 配对口径（主指标 availability_rate）：逐 case_id 比较 usable 翻转——
  任一侧未计分记 unknown；候选可用而基线不可用 = win，反之 = loss，
  其余 tie；availability_delta 分母 = 全部切分用例；scored_coverage 取候选侧；
- infra_failed：任一侧评测含硬基础设施标记（missing_eval_result /
  eval_result_read_error / invalid_eval_result_json / remote_failed）；
- 绑定证明：外部提供的 JSON 证明远程环境实际加载了候选哈希（部署回执
  不等于加载证明）；缺失 → binding.verified=false（门禁只能 blocked）；
  哈希不一致 → ContractError（exit 2，数据失败）；
- prescreen：以 holdout_regressed=null 预跑门禁硬 / 软检查，
  selection 的 eligible_for_holdout=true 才可进入 holdout 阶段；
- holdout 切分额外产出 holdout_regressed = (delta<0 或净胜<0)；
- 本命令不推进状态机：产物 candidates/<cid>/compare_<split>.json
  （幂等：一致跳过、不一致拒绝）；gate / holdout 命令消费产物并判定。
"""

from __future__ import annotations

from pathlib import Path

from . import __version__
from .analyze import HARD_INFRA_FLAGS
from .compile import (CANDIDATES_DIR, CANDIDATE_SKILL_DIR, COMPILE_RECORD_FILE,
                      skill_aggregate_hash)
from .gate import accept_checks, hard_checks, paired_net_wins
from .lib.artifacts import write_artifact_idempotent
from .lib.hashing import is_sha256_ref
from .lib.schema import load_json, validate
from .manifests import (load_and_verify_skill_manifest,
                        load_and_verify_split_manifest)
from .normalize import normalize_eval_dir
from .runctl import (ContractError, RunControl, load_schema, now_iso,
                     validate_config)

CREATED_BY = f"compare.py@{__version__}"

SPLITS = ("selection", "holdout")
NORMALIZED_DIR = "normalized"

_REQUIRED_STATE = {
    "selection": ("candidate_ready", "gated"),
    "holdout": ("gated", "holdout_confirmed"),
}


def _strict_split_gate(normalized: dict, split: str) -> None:
    """评测目录用例集必须与冻结切分精确相等（与 analysis 门禁同规则）。"""
    split_info = normalized.get("split") or {}
    missing = split_info.get("missing_case_ids") or []
    unexpected = split_info.get("unexpected_case_ids") or []
    if missing or unexpected:
        raise ContractError(
            f"评测目录用例集与冻结 {split} 切分不一致（严格隔离，fail-closed）："
            f"missing_case_ids={missing} unexpected_case_ids={unexpected}；"
            "请修正评测导出目录或切分清单后重跑。")


def paired_compare(baseline: dict, candidate: dict) -> dict:
    """usable 翻转配对比较；返回 paired_counts（wins/losses/ties/unknown）。"""
    base_by_id = {c["case_id"]: c for c in baseline["cases"]}
    counts = {"wins": 0, "losses": 0, "ties": 0, "unknown": 0}
    for cand in candidate["cases"]:
        base = base_by_id.get(cand["case_id"])
        if base is None or not (base["scored"] and cand["scored"]):
            counts["unknown"] += 1
            continue
        if cand["usable"] and not base["usable"]:
            counts["wins"] += 1
        elif base["usable"] and not cand["usable"]:
            counts["losses"] += 1
        else:
            counts["ties"] += 1
    return counts


def has_infra_failure(normalized: dict) -> bool:
    return any(set(case["quality"]["flags"]) & HARD_INFRA_FLAGS
               for case in normalized["cases"])


def _load_binding(proof_path: str | Path | None, candidate_hash: str) -> dict:
    """绑定证明（外部 JSON：远程环境实际加载的候选哈希）。"""
    if proof_path is None:
        return {"verified": False, "proof_ref": None,
                "proof_candidate_hash": None}
    proof = load_json(proof_path)
    if not isinstance(proof, dict):
        raise ContractError(f"绑定证明必须是 JSON 对象: {proof_path}")
    loaded = proof.get("candidate_skill_hash")
    if not is_sha256_ref(loaded):
        raise ContractError(
            f"绑定证明缺少合法 candidate_skill_hash（sha256:<hex>）: {proof_path}"
            f"（实际 {loaded!r}）")
    if loaded != candidate_hash:
        raise ContractError(
            f"绑定证明的候选哈希 {loaded} 与编译产物 {candidate_hash} 不一致"
            "（远程环境加载的不是本候选，exit 2 数据失败）")
    return {"verified": True, "proof_ref": str(proof_path),
            "proof_candidate_hash": loaded}


def cmd_compare(run_dir: str | Path, candidate_id: str, split: str,
                baseline_eval: str | Path, candidate_eval: str | Path,
                binding_proof: str | Path | None = None) -> int:
    if split not in SPLITS:
        raise ContractError(f"compare 只支持切分 {list(SPLITS)}，实际 {split!r}")
    rc = RunControl(run_dir)
    state = rc.require_state(*_REQUIRED_STATE[split])
    cfg = rc.load_config_snapshot()["config"]
    validate_config(cfg)

    split_manifest = load_and_verify_split_manifest(rc)
    load_and_verify_skill_manifest(rc)

    cand_dir = rc.run_dir / CANDIDATES_DIR / candidate_id / CANDIDATE_SKILL_DIR
    record_path = rc.run_dir / CANDIDATES_DIR / candidate_id / COMPILE_RECORD_FILE
    if not record_path.exists():
        raise ContractError(
            f"缺少编译记录 {record_path}；请先执行 bin/ar compile")
    record = load_json(record_path)
    validate(record, load_schema("compile_record.schema.json"))
    candidate_hash = record["candidate_skill_hash"]
    # 候选目录漂移 fail-closed（编译后被篡改不得进入比较）
    actual_hash = skill_aggregate_hash(cand_dir)
    if actual_hash != candidate_hash:
        raise ContractError(
            f"候选目录哈希漂移: 编译记录 {candidate_hash}，当前 {actual_hash}"
            "（候选被篡改，拒绝比较）")

    current = state.get("current_skill") or {}
    baseline_hash = current.get("skill_hash")
    if not is_sha256_ref(baseline_hash):
        raise ContractError("run_state.current_skill.skill_hash 缺失或非法")

    rule = cfg["metrics"]["usable_rule"]
    evaluator = cfg["evaluation"]["evaluator"]
    frozen_ids = split_manifest["splits"][split]["case_ids"]
    baseline_norm = normalize_eval_dir(
        baseline_eval, usable_rule=rule, run_id=state["run_id"],
        evaluator=evaluator, split_name=split, expected_case_ids=frozen_ids)
    candidate_norm = normalize_eval_dir(
        candidate_eval, usable_rule=rule, run_id=state["run_id"],
        evaluator=evaluator, split_name=split, expected_case_ids=frozen_ids)
    _strict_split_gate(baseline_norm, split)
    _strict_split_gate(candidate_norm, split)

    base_ref = f"{NORMALIZED_DIR}/{split}_baseline_normalized_eval.json"
    cand_ref = f"{NORMALIZED_DIR}/{split}_candidate_normalized_eval.json"
    write_artifact_idempotent(rc.run_dir / base_ref, baseline_norm)
    write_artifact_idempotent(rc.run_dir / cand_ref, candidate_norm)

    counts = paired_compare(baseline_norm, candidate_norm)
    delta = (candidate_norm["summary"]["availability_rate"]
             - baseline_norm["summary"]["availability_rate"])
    coverage = candidate_norm["summary"]["scored_coverage"]
    infra_failed = (has_infra_failure(baseline_norm)
                    or has_infra_failure(candidate_norm))
    binding = _load_binding(binding_proof, candidate_hash)

    facts = {
        "candidate_id": candidate_id,
        "candidate_skill_hash": candidate_hash,
        "binding_verified": binding["verified"],
        "lint_passed": record["lint_ok"],
        "infra_failed": infra_failed,
        "scored_coverage": coverage,
        "availability_delta": delta,
        "paired_counts": counts,
        "holdout_regressed": None,
        "evidence_refs": [],
    }
    hard_ok, hard_failed = hard_checks(facts, cfg["gate"])
    accepted, accept_failed = accept_checks(facts, cfg["gate"])
    holdout_regressed = None
    if split == "holdout":
        holdout_regressed = (delta < 0 or paired_net_wins(counts) < 0)

    result = {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "candidate_id": candidate_id,
        "split": split,
        "candidate_skill_hash": candidate_hash,
        "baseline_skill_hash": baseline_hash,
        "baseline_eval": {
            "eval_dir": str(Path(baseline_eval).expanduser().resolve()),
            "eval_dir_hash": baseline_norm["upstream"]["eval_dir_hash"],
            "normalized_ref": base_ref,
        },
        "candidate_eval": {
            "eval_dir": str(Path(candidate_eval).expanduser().resolve()),
            "eval_dir_hash": candidate_norm["upstream"]["eval_dir_hash"],
            "normalized_ref": cand_ref,
        },
        "binding": binding,
        "lint_passed": record["lint_ok"],
        "infra_failed": infra_failed,
        "paired_counts": counts,
        "availability_delta": delta,
        "scored_coverage": coverage,
        "primary_metric": cfg["metrics"]["primary"],
        "usable_rule": rule,
        "prescreen": {
            "hard_checks": {"result": hard_ok, "failed_checks": hard_failed},
            "accept_checks": {"result": accepted, "failed_checks": accept_failed},
            "eligible_for_holdout": hard_ok and accepted,
        },
        "holdout_regressed": holdout_regressed,
        "evidence_refs": [
            f"{CANDIDATES_DIR}/{candidate_id}/{COMPILE_RECORD_FILE}",
            base_ref, cand_ref,
        ],
        "upstream": state.get("upstream") or {},
    }
    validate(result, load_schema("compare_result.schema.json"))
    target = rc.run_dir / CANDIDATES_DIR / candidate_id / f"compare_{split}.json"
    write = write_artifact_idempotent(target, result)

    print(f"[compare] {split}: wins={counts['wins']} losses={counts['losses']} "
          f"ties={counts['ties']} unknown={counts['unknown']} "
          f"delta={delta:+.4f} coverage={coverage:.3f} "
          f"infra_failed={infra_failed} binding={binding['verified']} "
          f"→ {target}（{write}）")
    if split == "selection":
        print(f"[compare] eligible_for_holdout={hard_ok and accepted}；下一步: "
              f"bin/ar gate --run {rc.run_dir} --candidate {candidate_id}")
    else:
        print(f"[compare] holdout_regressed={holdout_regressed}；下一步: "
              f"bin/ar holdout --run {rc.run_dir} --candidate {candidate_id}")
    return 0
