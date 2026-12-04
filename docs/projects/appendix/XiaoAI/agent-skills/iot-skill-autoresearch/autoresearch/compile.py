"""compile.py：锚点应用与候选编译（精简方案 v0.12 §8 阶段 3）。

最小语义：
- 按 EditProposal 的唯一锚点（exact_unique：目标文件当前文本中恰好命中一次，
  0 次或多次都 ContractError）把编辑顺序应用到父版本，构建隔离候选目录
  candidates/<cid>/skill/——只修改候选，不触碰当前生效技能；
- 基线文件经 SkillManifest 逐文件哈希重验后复制；编辑在内存中构建，
  全部成功才落盘（任何一步失败都不写半成品）；
- 幂等重跑（candidate_ready 或中断恢复）：候选目录已存在时逐字节比对
  重建结果——一致则跳过写入，不一致 ContractError（漂移 / 篡改 fail-closed）；
- 空操作候选拒绝：编译后聚合哈希与父版本相同说明没有任何实际修改；
- 候选哈希与 snapshot 同算法（SKILL.md + references/** 的
  相对路径:sha256 规范化映射）；diff 为 unified diff（候选可查看 diff）；
- lint 不过：lint_report.json 落盘后 ContractError（exit 2），不迁移状态，
  候选目录保留供人工检查，归档后才可重新 propose；
- 候选哈希供 compare / gate / stage / promote 逐环绑定。
"""

from __future__ import annotations

import difflib
import os
import tempfile
from pathlib import Path

from . import __version__
from .lib.artifacts import (write_artifact_idempotent, write_text_idempotent)
from .lib.hashing import sha256_bytes, sha256_canonical_json, sha256_file
from .lib.schema import load_json, validate
from .lint import lint_candidate
from .manifests import (load_and_verify_skill_manifest,
                        load_and_verify_split_manifest)
from .propose import (PROPOSALS_DIR, PROPOSAL_FILE, recompute_budget,
                      validate_proposal_draft)
from .runctl import (ContractError, RunControl, load_schema, now_iso,
                     validate_config)
from .snapshot import _collect_skill_files

CREATED_BY = f"compile.py@{__version__}"

CANDIDATES_DIR = "candidates"
CANDIDATE_SKILL_DIR = "skill"
COMPILE_RECORD_FILE = "compile_record.json"
LINT_REPORT_FILE = "lint_report.json"
DIFF_FILE = "skill.diff"
DIFF_TEXT_FILE = "skill_diff_text.md"
ANALYSIS_DIR = "analysis"
EVIDENCE_SET_FILE = "evidence_set.json"

BINARY_MARK = b"\x00"


def skill_aggregate_hash(root: str | Path) -> str:
    """技能目录聚合哈希（snapshot.build_skill_manifest 同算法的唯一实现）。"""
    root = Path(root)
    files = _collect_skill_files(root)
    if not files:
        raise ContractError(f"技能目录内没有 SKILL.md / references: {root}")
    return sha256_canonical_json(
        {str(p.relative_to(root)): sha256_file(p) for p in files})


def _apply_edit(text: str, edit: dict) -> str:
    """exact_unique 锚点应用：0 次或多次匹配都 ContractError。"""
    anchor, op, content = edit["anchor"], edit["operation"], edit["content"]
    hits = text.count(anchor)
    if hits != 1:
        raise ContractError(
            f"编辑 {edit['edit_id']} 的锚点在 {edit['target_file']} 当前文本中"
            f"命中 {hits} 次（exact_unique 要求恰好 1 次；锚点缺失或不唯一，"
            "拒绝生成候选）")
    if op == "replace":
        return text.replace(anchor, content, 1)
    if op == "insert_after":
        return text.replace(anchor, anchor + content, 1)
    if op == "insert_before":
        return text.replace(anchor, content + anchor, 1)
    if op == "delete":
        return text.replace(anchor, "", 1)
    raise ContractError(f"未知编辑操作: {op!r}")


def build_candidate_bytes(manifest: dict, skill_root: Path,
                          edits: list[dict]) -> dict[str, bytes]:
    """内存中构建候选文件集：rel_path → bytes（不落盘）。"""
    baseline: dict[str, bytes] = {}
    for entry in manifest["paths"]:
        rel = entry["path"]
        data = (skill_root / rel).read_bytes()
        # 清单逐文件哈希已在 manifests.load_and_verify_skill_manifest 重验；
        # 此处再核验一次，杜绝校验与复制之间的漂移窗口
        if sha256_bytes(data) != entry["sha256"]:
            raise ContractError(
                f"技能文件 {rel} 在校验后被修改（复制前重验不一致，fail-closed）")
        baseline[rel] = data

    texts: dict[str, str] = {}
    for edit in edits:
        rel = edit["target_file"]
        if rel not in texts:
            try:
                texts[rel] = baseline[rel].decode("utf-8")
            except UnicodeDecodeError as e:
                raise ContractError(
                    f"编辑目标 {rel} 不是合法 UTF-8 文本，无法应用锚点编辑") from e
        texts[rel] = _apply_edit(texts[rel], edit)

    candidate = dict(baseline)
    for rel, text in texts.items():
        candidate[rel] = text.encode("utf-8")
    return candidate


def _write_bytes_atomic(path: Path, data: bytes) -> str:
    """逐文件幂等写入：一致跳过、不一致拒绝（断点恢复安全）。"""
    if path.exists():
        if path.read_bytes() == data:
            return "skipped_identical"
        raise ContractError(
            f"候选文件已存在且内容不一致，禁止覆盖: {path}"
            "（候选目录可能被篡改；请人工归档后重跑）")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return "written"


def _render_diff(baseline: dict[str, bytes], candidate: dict[str, bytes]) -> str:
    chunks: list[str] = []
    for rel in sorted(candidate):
        before, after = baseline[rel], candidate[rel]
        if before == after:
            continue
        try:
            old = before.decode("utf-8").splitlines(keepends=True)
            new = after.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            chunks.append(f"Binary files baseline/{rel} and candidate/{rel} differ\n")
            continue
        chunks.extend(difflib.unified_diff(
            old, new, fromfile=f"baseline/{rel}", tofile=f"candidate/{rel}"))
        if chunks and not chunks[-1].endswith("\n"):
            chunks.append("\n")
    return "".join(chunks)


def _before_after(op: str, anchor: str, content: str) -> tuple[str, str]:
    """逐编辑的（修复前，修复后）原文块，按操作类型确定性渲染。"""
    if op == "replace":
        return anchor, content
    if op == "insert_after":
        return anchor, f"{anchor}\n{content}"
    if op == "insert_before":
        return anchor, f"{content}\n{anchor}"
    if op == "delete":
        return anchor, "（删除该段）"
    raise ContractError(f"未知编辑操作: {op!r}")


def _render_diff_text(proposal: dict, baseline_bytes: dict[str, bytes], *,
                      candidate_id: str, candidate_skill_hash: str,
                      budget: dict, optimization: dict) -> str:
    """人读审查材料：逐修改点「修复前 / 修复后」原文对比（compile 确定性生成）。

    每个候选必产（与 skill.diff 并列）：skill.diff 是机器向 unified diff，
    本文档面向人工审阅——原文引用、根因、预期、风险与证据引用，去掉猜读成本。
    """
    lines = [
        f"# {proposal['target_skill']} 修复前后原文对比（{candidate_id}）",
        "",
        "> 本文件由 `bin/ar compile` 确定性生成（每候选必产，逐字节幂等）：逐编辑呈现",
        "> 修复前/修复后原文、根因、预期与风险，供人工审阅。机器可读差异见 `skill.diff`；",
        "> 证据引用闭合到 EvidenceSet 的用例 / 失败簇。",
        "",
    ]
    for i, edit in enumerate(proposal["edits"], 1):
        anchor, content = edit["anchor"], edit["content"]
        base_text = baseline_bytes[edit["target_file"]].decode("utf-8")
        pos = base_text.find(anchor)
        line_no = base_text[:pos].count("\n") + 1 if pos >= 0 else 0
        lines.append(f"## 修改点 {i} · {edit['target_file']} ~L{line_no}"
                     f"（{edit['edit_id']}，操作：{edit['operation']}）")
        lines.append("")
        for key, label in (("root_cause", "根因"), ("hypothesis", "预期"),
                           ("risk", "风险")):
            if edit.get(key):
                lines.append(f"- **{label}**：{edit[key]}")
        if edit.get("evidence_refs"):
            lines.append(f"- **证据**：{'、'.join(edit['evidence_refs'])}")
        if edit.get("root_cause") or edit.get("hypothesis") or \
                edit.get("risk") or edit.get("evidence_refs"):
            lines.append("")
        before, after = _before_after(edit["operation"], anchor, content)
        lines += ["**修复前（原文）：**", "", "```", before, "```", "",
                  "**修复后：**", "", "```", after, "```", ""]
    lines.append(
        f"——补丁全貌：{budget['files']} 文件、{len(proposal['edits'])} 处受限编辑、"
        f"changed_chars={budget['changed_chars']}"
        f"（上限 {optimization['max_changed_chars']}）；"
        f"候选 hash `{candidate_skill_hash}`；"
        f"父版本 `{proposal['parent_skill_hash']}`；"
        f"提案 `{proposal['proposal_hash']}`。")
    return "\n".join(lines) + "\n"


def cmd_compile(run_dir: str | Path, candidate_id: str) -> int:
    rc = RunControl(run_dir)
    state = rc.require_state("proposal_ready", "candidate_ready")
    cfg = rc.load_config_snapshot()["config"]
    validate_config(cfg)
    optimization = cfg["optimization"]

    load_and_verify_split_manifest(rc)
    skill_manifest = load_and_verify_skill_manifest(rc)
    skill_root = Path(skill_manifest["skill_root"])

    proposal_path = rc.run_dir / PROPOSALS_DIR / candidate_id / PROPOSAL_FILE
    if not proposal_path.exists():
        raise ContractError(
            f"缺少提案 {proposal_path}；请先执行 bin/ar propose --candidate {candidate_id}")
    proposal = load_json(proposal_path)
    validate(proposal, load_schema("edit_proposal.schema.json"))

    evidence = load_json(rc.run_dir / ANALYSIS_DIR / EVIDENCE_SET_FILE)
    validate(evidence, load_schema("evidence_set.schema.json"))
    # 重新校验提案绑定：证据集 / 父版本漂移 → 提案过期（fail-closed）
    validate_proposal_draft(
        proposal, state=state, evidence=evidence,
        skill_manifest=skill_manifest, optimization=optimization,
        skill_root=skill_root)

    record_path = (rc.run_dir / CANDIDATES_DIR / candidate_id
                   / COMPILE_RECORD_FILE)
    if state["state"] == "candidate_ready" and record_path.exists():
        existing = load_json(record_path)
        if existing.get("candidate_id") != candidate_id:
            raise ContractError(
                f"run 已处于 candidate_ready（候选 {existing.get('candidate_id')!r}），"
                f"拒绝再编译 {candidate_id!r}；请先人工归档旧候选（MVP 一次一个候选）")

    baseline_bytes = {e["path"]: (skill_root / e["path"]).read_bytes()
                      for e in skill_manifest["paths"]}
    candidate_bytes = build_candidate_bytes(skill_manifest, skill_root,
                                            proposal["edits"])

    # 空操作候选拒绝：全部文件与父版本一致（聚合哈希相同）
    if candidate_bytes == baseline_bytes:
        raise ContractError(
            f"候选 {candidate_id} 应用全部编辑后与父版本完全一致"
            "（空操作候选不允许进入门禁；请修改提案）")

    edits = proposal["edits"]
    budget = recompute_budget(edits)
    if budget != proposal["budget"]:
        raise ContractError(
            f"提案预算 {proposal['budget']} 与编译重算 {budget} 不一致（fail-closed）")
    if budget["changed_chars"] > optimization["max_changed_chars"]:
        raise ContractError(
            f"编辑预算 changed_chars={budget['changed_chars']} 超过配置上限 "
            f"{optimization['max_changed_chars']}")

    candidate_skill_hash = sha256_canonical_json(
        {rel: sha256_bytes(data) for rel, data in sorted(candidate_bytes.items())})

    cand_dir = rc.run_dir / CANDIDATES_DIR / candidate_id / CANDIDATE_SKILL_DIR
    # 幂等重跑 / 中断恢复：已存在文件逐字节比对（一致跳过、不一致拒绝）
    outcomes = {}
    for rel in sorted(candidate_bytes):
        outcomes[rel] = _write_bytes_atomic(cand_dir / rel, candidate_bytes[rel])
    # 目录内不得有清单外文件（漂移 / 篡改 fail-closed）
    on_disk = {str(p.relative_to(cand_dir)) for p in _collect_skill_files(cand_dir)}
    extra = sorted(on_disk - set(candidate_bytes))
    if extra:
        raise ContractError(
            f"候选目录存在清单外文件 {extra}（可能被篡改；请人工归档后重跑）")
    # 落盘聚合哈希复核（防御写入过程中的损坏）
    if skill_aggregate_hash(cand_dir) != candidate_skill_hash:
        raise ContractError(
            f"候选目录落盘哈希与内存构建不一致（写入损坏，fail-closed）")

    diff = _render_diff(baseline_bytes, candidate_bytes)
    diff_result = write_text_idempotent(
        rc.run_dir / CANDIDATES_DIR / candidate_id / DIFF_FILE, diff)
    diff_text = _render_diff_text(
        proposal, baseline_bytes, candidate_id=candidate_id,
        candidate_skill_hash=candidate_skill_hash, budget=budget,
        optimization=optimization)
    diff_text_result = write_text_idempotent(
        rc.run_dir / CANDIDATES_DIR / candidate_id / DIFF_TEXT_FILE, diff_text)

    report = lint_candidate(skill_root, cand_dir, run_id=state["run_id"])
    lint_result = write_artifact_idempotent(
        rc.run_dir / CANDIDATES_DIR / candidate_id / LINT_REPORT_FILE, report)
    if not report["ok"]:
        raise ContractError(
            f"候选 lint 未通过: {report['errors']}（报告 {lint_result} → "
            f"{rc.run_dir / CANDIDATES_DIR / candidate_id / LINT_REPORT_FILE}；"
            "候选目录保留供检查，归档后才可重新 propose，不进入 candidate_ready）")

    record = {
        "schema_version": "1.0.0",
        "run_id": state["run_id"],
        "created_by": CREATED_BY,
        "created_at": now_iso(),
        "candidate_id": candidate_id,
        "proposal_ref": f"{PROPOSALS_DIR}/{candidate_id}/{PROPOSAL_FILE}",
        "proposal_hash": proposal["proposal_hash"],
        "parent_skill_hash": proposal["parent_skill_hash"],
        "candidate_skill_hash": candidate_skill_hash,
        "edits_applied": len(edits),
        "budget": budget,
        "diff_ref": DIFF_FILE,
        "diff_text_ref": DIFF_TEXT_FILE,
        "lint_report_ref": LINT_REPORT_FILE,
        "lint_ok": True,
        "upstream": state.get("upstream") or {},
    }
    validate(record, load_schema("compile_record.schema.json"))
    record_result = write_artifact_idempotent(record_path, record)

    if state["state"] != "candidate_ready":
        rc.transition("compile", actor=CREATED_BY, detail={
            "candidate_id": candidate_id,
            "candidate_skill_hash": candidate_skill_hash,
            "edits_applied": len(edits),
            "budget": budget,
            "compile_record": record_result,
        })
    written = sum(1 for r in outcomes.values() if r == "written")
    print(f"[compile] 候选 {candidate_id} 编译完成："
          f"hash {candidate_skill_hash[:20]}… files={len(candidate_bytes)}"
          f"（新写 {written} / 复用 {len(outcomes) - written}）"
          f" diff={diff_result} diff_text={diff_text_result}"
          f" lint={lint_result} record={record_result}")
    print(f"[compile] 下一步: 外部发布 + 评测该候选后执行 "
          f"bin/ar compare --run {rc.run_dir} --candidate {candidate_id} "
          "--split selection --baseline-eval <dir> --candidate-eval <dir> "
          "[--binding-proof <file>]")
    return 0
