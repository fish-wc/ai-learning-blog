"""stage.py：暂存记录与受控发布的唯一写入点（精简方案 v0.12 §4 步骤 7/8）。

最小语义：
- ar stage：holdout_confirmed + gate accept + holdout confirmed → staged；
  写 staging/<candidate_id>/stage_record.json，并把 best_skill 更新为
  该候选（current / best / live 分离：best 更新不代表生效）。
- ar promote --apply：staged + --approval + --expected-current-hash +
  内部环境锁 + 三重哈希对账（--expected == 技能目录重算 == live_skill）
  + 候选目录哈希 == best_skill → 真实更新当前生效技能文件：
  先完整备份（staging/<cid>/backup/ 并核验），逐文件临时文件 + os.replace
  写入，写后重算必须等于候选哈希，否则从备份恢复并阻断（blocked, exit 2）；
  成功写 staging/<candidate_id>/promotion_receipt.json（mode=applied、
  applied=true、backup_ref、rollback_pointer），live_skill 更新为候选哈希。
- 任何守卫失败都迁移到 blocked 并 exit 2（不自动重试、不覆盖已有 receipt）；
  没有 --apply / --approval / --expected-current-hash 一律阻断——无自动生产发布。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from . import __version__
from .compile import (CANDIDATES_DIR, CANDIDATE_SKILL_DIR,
                      skill_aggregate_hash)
from .lib.artifacts import write_artifact_idempotent
from .lib.lock import FileLock, LockUnavailable
from .lib.schema import load_json, validate
from .runctl import ContractError, RunControl, load_schema, now_iso
from .snapshot import _collect_skill_files

CREATED_BY = f"stage.py@{__version__}"

GATE_DECISION_FILE = "gate_decision.json"
HOLDOUT_DECISION_FILE = "holdout_decision.json"
STAGING_DIR = "staging"
BACKUP_DIR = "backup"
PROMOTION_RECEIPT_FILE = "promotion_receipt.json"
STAGE_RECORD_FILE = "stage_record.json"


def _load_gate_decision(rc: RunControl, candidate_id: str) -> dict:
    decision = load_json(rc.run_dir / GATE_DECISION_FILE)
    validate(decision, load_schema("gate_decision.schema.json"))
    state = rc.load_state()
    if decision["run_id"] != state["run_id"]:
        raise ContractError("gate_decision.run_id 与当前 run 不一致")
    if decision["candidate_id"] != candidate_id:
        raise ContractError(
            f"gate_decision 属于候选 {decision['candidate_id']!r}，"
            f"与请求的 {candidate_id!r} 不符"
        )
    return decision


def _load_holdout_decision(rc: RunControl, candidate_id: str) -> dict:
    path = rc.run_dir / CANDIDATES_DIR / candidate_id / HOLDOUT_DECISION_FILE
    if not path.exists():
        raise ContractError(
            f"缺少 holdout 判定 {path}；请先执行 bin/ar holdout")
    decision = load_json(path)
    validate(decision, load_schema("holdout_decision.schema.json"))
    if decision["run_id"] != rc.load_state()["run_id"]:
        raise ContractError("holdout_decision.run_id 与当前 run 不一致")
    if decision["candidate_id"] != candidate_id:
        raise ContractError(
            f"holdout_decision 属于候选 {decision['candidate_id']!r}，"
            f"与请求的 {candidate_id!r} 不符")
    return decision


def _base_record(rc: RunControl, candidate_id: str) -> dict:
    state = rc.load_state()
    return {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "candidate_id": candidate_id,
        "upstream": state.get("upstream") or {},
    }


def cmd_stage(run_dir: str | Path, candidate_id: str) -> int:
    rc = RunControl(run_dir)
    rc.require_state("holdout_confirmed")
    decision = _load_gate_decision(rc, candidate_id)
    holdout = _load_holdout_decision(rc, candidate_id)

    if decision["action"] != "accept":
        raise ContractError(
            f"gate action={decision['action']!r} 不应走到暂存"
            "（reject/blocked 应在 gate 阶段迁移；只有 accept 可暂存）"
        )
    if holdout["action"] != "confirmed":
        raise ContractError(
            f"holdout action={holdout['action']!r}，只有 confirmed 可暂存")
    record = dict(_base_record(rc, candidate_id),
                  gate_action=decision["action"],
                  gate_reason=decision["reason"],
                  holdout_action=holdout["action"],
                  candidate_skill_hash=decision["candidate_skill_hash"],
                  note="候选成为 best_skill；current / live 不变"
                       "（受控发布后 live 才变化）",
                  evidence_refs=decision["evidence_refs"])
    validate(record, load_schema("stage_record.schema.json"))
    result = write_artifact_idempotent(
        rc.run_dir / STAGING_DIR / candidate_id / STAGE_RECORD_FILE, record)
    rc.update_state_fields(
        CREATED_BY,
        best_skill={"candidate_id": candidate_id,
                    "skill_hash": decision["candidate_skill_hash"]})
    rc.transition("stage", actor=CREATED_BY,
                  detail={"candidate_id": candidate_id, "stage_record": result})
    print(f"[stage] 已暂存 accept + holdout confirmed 候选 {candidate_id}，"
          "best_skill 已更新")
    return 0


def _replace_file_atomic(target: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _restore_from_backup(skill_root: Path, backup: Path,
                         expected_hash: str) -> None:
    """发布写后核验失败时的恢复：备份内容覆盖回技能根目录并复核哈希。"""
    for path in _collect_skill_files(backup):
        rel = path.relative_to(backup)
        target = skill_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        _replace_file_atomic(target, path.read_bytes())
    actual = skill_aggregate_hash(skill_root)
    if actual != expected_hash:
        raise ContractError(
            f"回滚后技能目录哈希 {actual} 仍 != 发布前 {expected_hash}，"
            f"请立即用备份目录 {backup} 人工恢复 {skill_root}")


def cmd_promote(run_dir: str | Path, candidate_id: str, approval: str | None,
                expected_current_hash: str | None,
                apply: bool = False) -> int:
    rc = RunControl(run_dir)
    state = rc.require_state("staged")
    cfg = rc.load_config_snapshot()["config"]

    def block(reason: str) -> int:
        rc.transition("block", actor=CREATED_BY,
                      detail={"reason": reason, "promote": True,
                              "candidate_id": candidate_id})
        print(f"[promote] blocked: {reason}")
        return 2

    best = state.get("best_skill")
    if not best or best.get("candidate_id") != candidate_id:
        return block(
            f"候选 {candidate_id!r} 不是当前 best_skill"
            f"（best={best!r}），拒绝发布非暂存候选")

    # v0.12 最小配置：显式写入、审批与当前哈希校验恒为强制，不再提供配置开关
    if not apply:
        return block("缺少 --apply（MVP 强制显式确认真实写入；无自动生产发布）")
    if not approval:
        return block("缺少 --approval <approval_id>（MVP 强制人工批准）")
    if not expected_current_hash:
        return block("缺少 --expected-current-hash（MVP 强制当前生效哈希校验）")
    live = state.get("live_skill")
    if live is None or live.get("skill_hash") is None:
        return block("run_state.live_skill.skill_hash 为空，无法校验当前生效哈希")
    if expected_current_hash != live["skill_hash"]:
        return block(
            f"当前生效哈希漂移: 期望 {expected_current_hash}，"
            f"实际 {live['skill_hash']}，默认阻断"
        )

    # 技能目录实际内容重算 == live_skill == expected（漂移 fail-closed）
    skill_root = Path(state["target_skill"]["path"])
    actual_on_disk = skill_aggregate_hash(skill_root)
    if actual_on_disk != live["skill_hash"]:
        return block(
            f"当前生效技能目录与 run_state.live_skill 不一致（磁盘漂移）："
            f"live={live['skill_hash']} 磁盘={actual_on_disk}，默认阻断"
        )

    # 候选目录哈希必须等于 best_skill（编译后被篡改不得发布）
    cand_dir = rc.run_dir / CANDIDATES_DIR / candidate_id / CANDIDATE_SKILL_DIR
    candidate_hash = skill_aggregate_hash(cand_dir)
    if candidate_hash != best.get("skill_hash"):
        return block(
            f"候选目录哈希 {candidate_hash} 与 best_skill "
            f"{best.get('skill_hash')} 不一致（候选被篡改），默认阻断"
        )

    # 内部环境锁：按 evaluation.publish_env 串行化共享环境写入（无配置段）
    publish_env = cfg["evaluation"]["publish_env"]
    lock_path = (Path(cfg["project"]["artifact_root"]).expanduser()
                 / "locks" / f"{publish_env}.lock")
    try:
        lock = FileLock(
            lock_path,
            holder=f"promote:{state['run_id']}:{candidate_id}").acquire()
    except LockUnavailable as e:
        return block(f"共享环境锁不可用（{e}），promote 不自动重试")

    backup_rel = f"{STAGING_DIR}/{candidate_id}/{BACKUP_DIR}"
    backup_dir = rc.run_dir / STAGING_DIR / candidate_id / BACKUP_DIR
    try:
        # 1. 完整备份当前生效技能并核验（可回滚的硬前提）
        backup_files = _collect_skill_files(skill_root)
        if backup_dir.exists() and any(backup_dir.iterdir()):
            # 幂等恢复：备份已存在时必须与当前磁盘内容一致，否则备份不可信
            if skill_aggregate_hash(backup_dir) != live["skill_hash"]:
                return block(
                    f"既有备份 {backup_dir} 与 live_skill 不一致"
                    "（备份不可信，拒绝继续；请人工归档后重试）")
        else:
            backup_dir.mkdir(parents=True, exist_ok=True)
            for path in backup_files:
                rel = path.relative_to(skill_root)
                dest = backup_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
            if skill_aggregate_hash(backup_dir) != live["skill_hash"]:
                return block(f"备份核验失败（{backup_dir}），拒绝写入")

        # 2. 逐文件临时文件 + os.replace 写入候选内容
        for path in _collect_skill_files(cand_dir):
            rel = path.relative_to(cand_dir)
            target = skill_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            _replace_file_atomic(target, path.read_bytes())
        # 候选 / 基线文件集一致（MVP 不增删文件）；清单外文件一律不动

        # 3. 写后核验：磁盘重算必须等于候选哈希，否则恢复并阻断
        post_hash = skill_aggregate_hash(skill_root)
        if post_hash != candidate_hash:
            _restore_from_backup(skill_root, backup_dir, live["skill_hash"])
            return block(
                f"写后核验失败: 磁盘 {post_hash} != 候选 {candidate_hash}，"
                f"已从备份 {backup_rel} 恢复当前生效技能"
            )

        receipt = dict(_base_record(rc, candidate_id),
                       approval_id=approval,
                       expected_current_hash=expected_current_hash,
                       actual_current_hash=live["skill_hash"],
                       candidate_skill_hash=candidate_hash,
                       lock_ref=str(lock_path),
                       mode="applied",
                       applied=True,
                       backup_ref=backup_rel,
                       rollback_pointer={
                           "backup_ref": backup_rel,
                           "previous_live_hash": live["skill_hash"],
                           "restore": (f"用备份目录 {backup_rel} 的内容覆盖"
                                       f"当前生效技能根目录 {skill_root}"),
                       },
                       note="已按备份 + 写后核验流程真实更新当前生效技能文件；"
                            "rollback_pointer 是回滚所需的全部材料")
        validate(receipt, load_schema("promotion_receipt.schema.json"))
        result = write_artifact_idempotent(
            rc.run_dir / STAGING_DIR / candidate_id / PROMOTION_RECEIPT_FILE,
            receipt)
        rc.update_state_fields(
            CREATED_BY, live_skill={"skill_hash": candidate_hash})
        rc.transition("promote", actor=CREATED_BY,
                      detail={"candidate_id": candidate_id,
                              "approval_id": approval, "receipt": result,
                              "applied": True,
                              "candidate_skill_hash": candidate_hash})
        print(f"[promote] promoted（receipt {result}，applied=true；"
              f"live_skill → {candidate_hash[:20]}…，备份 {backup_rel}）")
        return 0
    finally:
        lock.release()
