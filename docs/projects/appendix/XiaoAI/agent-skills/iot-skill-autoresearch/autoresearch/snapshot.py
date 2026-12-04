"""snapshot.py：技能快照与切分冻结（created → baseline_frozen）。

- 对配置指定的单个目标技能生成 skill_manifest.json（文件哈希、
  git commit / dirty、来源）；文件路径相对技能根目录；
- 校验外部提供的 SplitManifest（schema + analysis / selection / holdout
  三切分互斥 + 来源哈希齐全），原样复制进 run 目录冻结——优化器只消费
  冻结清单，不在运行时重新切行（精简方案 v0.12 §4 步骤 1）；
- 冻结后 current_skill = live_skill = 基线哈希，best_skill 待候选产生；
- 路径缺失、切分重叠、来源哈希缺失一律 ContractError → exit 2。
"""

from __future__ import annotations

from pathlib import Path

from . import __version__
from .lib.artifacts import write_artifact_idempotent
from .lib.hashing import is_sha256_ref, sha256_canonical_json, sha256_file
from .lib.schema import SchemaError, load_json, validate
from .runctl import (ContractError, RunControl, git_state, load_schema,
                     now_iso, resolve_target_skill)

CREATED_BY = f"snapshot.py@{__version__}"

SPLIT_MANIFEST_FILE = "split_manifest.json"
SKILL_MANIFEST_FILE = "skill_manifest.json"

SPLIT_NAMES = ("analysis", "selection", "holdout")


def _collect_skill_files(skill_root: Path) -> list[Path]:
    files: list[Path] = []
    main = skill_root / "SKILL.md"
    if main.is_file():
        files.append(main)
    refs = skill_root / "references"
    if refs.is_dir():
        files.extend(sorted(p for p in refs.rglob("*") if p.is_file()))
    return files


def build_skill_manifest(run_id: str, skill_root: Path, now: str) -> dict:
    """单个目标技能的冻结清单；paths 相对 skill_root，技能名取目录名。"""
    skill_root = skill_root.resolve()
    if not skill_root.is_dir():
        raise ContractError(f"目标技能目录不存在: {skill_root}")

    files = _collect_skill_files(skill_root)
    if not files:
        raise ContractError(f"目标技能目录内没有 SKILL.md / references: {skill_root}")

    entries = []
    for path in files:
        rel = path.relative_to(skill_root)
        entries.append({
            "path": str(rel),
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
        })
    skill_hash = sha256_canonical_json({e["path"]: e["sha256"] for e in entries})
    commit, dirty = git_state(skill_root, ".")

    return {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "created_by": CREATED_BY,
        "created_at": now,
        "skill_name": skill_root.name,
        "skill_root": str(skill_root),
        "paths": entries,
        "skill_hash": skill_hash,
        "git_commit": commit,
        "git_dirty": dirty,
        "parent_hash": None,
        "source": "baseline_snapshot",
        "upstream": {},
    }


def validate_split_manifest(manifest: dict) -> None:
    """schema 之外的语义校验：三切分互斥、来源哈希形式、冻结时间存在。"""
    try:
        validate(manifest, load_schema("split_manifest.schema.json"))
    except SchemaError as exc:
        raise ContractError(f"split_manifest 契约校验失败: {exc}") from exc
    if not is_sha256_ref(manifest["source_hash"]):
        raise ContractError(
            f"split_manifest.source_hash 必须是 sha256:<hex>，实际 {manifest['source_hash']!r}"
        )
    splits = manifest["splits"]
    seen: dict[str, str] = {}
    for split_name in SPLIT_NAMES:
        for case_id in splits[split_name]["case_ids"]:
            if case_id in seen:
                raise ContractError(
                    f"切分集合重叠: case {case_id!r} 同时出现在 "
                    f"{seen[case_id]} 与 {split_name}（SplitManifest 互斥断言失败）"
                )
            seen[case_id] = split_name


def cmd_snapshot(run_dir: str | Path, split_manifest_path: str | Path) -> int:
    rc = RunControl(run_dir)
    state = rc.require_state("created")
    cfg = rc.load_config_snapshot()["config"]
    skill_root = resolve_target_skill(cfg["project"]["target_skill"])
    now = now_iso()

    # 1. 校验并冻结切分清单（外部生产，本地只读校验）
    external = load_json(split_manifest_path)
    validate_split_manifest(external)
    frozen = dict(external, run_id=state["run_id"])
    result = write_artifact_idempotent(rc.run_dir / SPLIT_MANIFEST_FILE, frozen)
    split_hash = sha256_canonical_json(frozen)

    # 2. 单目标技能清单（幂等）
    manifest = build_skill_manifest(state["run_id"], skill_root, now)
    manifest["upstream"] = {"split_manifest_hash": split_hash}
    validate(manifest, load_schema("skill_manifest.schema.json"))
    write_artifact_idempotent(rc.run_dir / SKILL_MANIFEST_FILE, manifest)
    skill_hash = manifest["skill_hash"]
    skill_manifest_hash = sha256_canonical_json(manifest)

    # 3. 经 runctl 更新基线引用（run_state 唯一写入通道），再迁移状态：
    #    current / live = 基线；best 待候选通过门禁后写入
    rc.update_state_fields(CREATED_BY, **{
        "upstream": {
            "split_manifest_hash": split_hash,
            "skill_manifest_hash": skill_manifest_hash,
            "skill_hash": skill_hash,
        },
        "current_skill": {"skill_hash": skill_hash, "source": "baseline",
                          "candidate_id": None},
        "live_skill": {"skill_hash": skill_hash},
    })

    rc.transition("snapshot", actor=CREATED_BY, from_state="created",
                  detail={"skill": manifest["skill_name"],
                          "skill_hash": skill_hash,
                          "split_frozen": result,
                          "split_manifest_hash": split_hash})
    print(f"[snapshot] 快照与切分冻结完成: {rc.run_dir}"
          f"（技能 {manifest['skill_name']}，hash {skill_hash[:20]}…）")
    return 0
