"""manifests.py：上游正式清单的读取与对账（统一实现，v0.12 单目标技能）。

任何下游阶段（analyze / propose / gate…）消费冻结清单前，必须经本模块
重新校验，而不是直接 `load_json` 后信任字段：

- SplitManifest：JSON Schema → run_id → 三切分（analysis / selection /
  holdout）互斥 / source_hash 形式 → 当前文件规范化哈希与 snapshot 时写入
  `run_state.upstream.split_manifest_hash` 的冻结哈希一致；
- SkillManifest：JSON Schema → run_id → 技能名与配置 target_skill 一致 →
  skill_root 与配置推导一致 → `paths` 每个文件的实际哈希 → 由 `paths`
  重算聚合 `skill_hash` 与清单字段一致 → 与 run_state 冻结引用
  （`upstream.skill_manifest_hash` / `upstream.skill_hash`，以及
  current_skill / live_skill 的基线引用）一致。

任何一项不符都 ContractError（exit 2）：篡改、漂移、错位不得在下游被静默消费。
"""

from __future__ import annotations

from pathlib import Path

from .lib.hashing import sha256_canonical_json, sha256_file
from .lib.schema import SchemaError, load_json, validate
from .runctl import ContractError, RunControl, load_schema, resolve_target_skill
from .snapshot import SKILL_MANIFEST_FILE, SPLIT_MANIFEST_FILE, \
    validate_split_manifest


def load_and_verify_split_manifest(rc: RunControl) -> dict:
    """读取冻结 SplitManifest 并全量对账；返回校验通过的清单。"""
    state = rc.load_state()
    path = rc.run_dir / SPLIT_MANIFEST_FILE
    if not path.exists():
        raise ContractError(f"缺少冻结切分清单 {path}；请先执行 bin/ar snapshot")
    manifest = load_json(path)
    # 1-3. schema + 语义（三切分互斥、source_hash 形式）
    validate_split_manifest(manifest)
    if manifest.get("run_id") != state["run_id"]:
        raise ContractError(
            f"split_manifest.run_id={manifest.get('run_id')!r} 与 run "
            f"{state['run_id']!r} 不一致（冻结清单错位）"
        )
    # 4. 当前文件哈希 == snapshot 时冻结进 run_state.upstream 的哈希
    frozen = (state.get("upstream") or {}).get("split_manifest_hash")
    actual = sha256_canonical_json(manifest)
    if not frozen or actual != frozen:
        raise ContractError(
            f"split_manifest 快照后被篡改或冻结引用缺失："
            f"run_state.upstream.split_manifest_hash={frozen!r} 当前={actual!r}"
        )
    return manifest


def load_and_verify_skill_manifest(rc: RunControl) -> dict:
    """读取目标技能的 SkillManifest 并逐项对账（v0.12 单目标技能）。"""
    state = rc.load_state()
    config = rc.load_config_snapshot()["config"]
    path = rc.run_dir / SKILL_MANIFEST_FILE
    if not path.exists():
        raise ContractError(f"缺少技能冻结清单 {path}；请先执行 bin/ar snapshot")
    manifest = load_json(path)
    try:
        validate(manifest, load_schema("skill_manifest.schema.json"))
    except SchemaError as e:
        raise ContractError(f"skill_manifest schema 校验失败: {e}") from e

    if manifest["run_id"] != state["run_id"]:
        raise ContractError(
            f"skill_manifest.run_id={manifest['run_id']!r} 与 run "
            f"{state['run_id']!r} 不一致（冻结清单错位）"
        )
    # 路径边界：skill_root / 技能名必须与配置 target_skill 推导一致
    expected_root = resolve_target_skill(config["project"]["target_skill"])
    if Path(manifest["skill_root"]).resolve() != expected_root:
        raise ContractError(
            f"skill_manifest.skill_root={manifest['skill_root']!r} 与配置 "
            f"target_skill 推导 {str(expected_root)!r} 不一致"
        )
    if manifest["skill_name"] != expected_root.name:
        raise ContractError(
            f"skill_manifest 技能名 {manifest['skill_name']!r} 与配置目标 "
            f"{expected_root.name!r} 不一致"
        )
    # 逐文件实际哈希（缺文件 / 内容漂移都算篡改）
    skill_root = Path(manifest["skill_root"])
    recomputed: dict[str, str] = {}
    for entry in manifest["paths"]:
        file_path = skill_root / entry["path"]
        if not file_path.is_file():
            raise ContractError(
                f"skill_manifest 声明的文件缺失: {entry['path']}"
            )
        actual = sha256_file(file_path)
        if actual != entry["sha256"]:
            raise ContractError(
                f"技能文件 {entry['path']} 与冻结清单不一致（基线漂移）："
                f"manifest={entry['sha256']} current={actual}"
            )
        recomputed[entry["path"]] = actual
    # 聚合 skill_hash 重算 == 清单字段
    aggregate = sha256_canonical_json(recomputed)
    if aggregate != manifest["skill_hash"]:
        raise ContractError(
            f"skill_manifest.skill_hash={manifest['skill_hash']!r} "
            f"与 paths 重算值 {aggregate!r} 不一致（清单被篡改）"
        )
    # 与 run_state 冻结引用对账
    upstream = state.get("upstream") or {}
    for key, actual_ref in (("skill_manifest_hash", sha256_canonical_json(manifest)),
                            ("skill_hash", manifest["skill_hash"])):
        frozen = upstream.get(key)
        if not frozen or frozen != actual_ref:
            raise ContractError(
                f"skill_manifest 与 run_state.upstream.{key} 冻结引用不一致："
                f"frozen={frozen!r} actual={actual_ref!r}"
            )
    # current_skill 仍处于基线时也必须指向同一哈希；live_skill 在 promoted
    # 之后合法地指向候选哈希（真实发布已更新技能文件），此时只对账 current
    for field in ("current_skill", "live_skill"):
        if field == "live_skill" and state.get("state") == "promoted":
            continue
        ref = state.get(field)
        if ref is not None and ref.get("skill_hash") != manifest["skill_hash"]:
            raise ContractError(
                f"run_state.{field}.skill_hash={ref.get('skill_hash')!r} 与 "
                f"skill_manifest {manifest['skill_hash']!r} 不一致（冻结引用被篡改）"
            )
    return manifest
