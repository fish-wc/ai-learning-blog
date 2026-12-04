"""测试共享夹具：最小合法配置、门禁事实、切分清单构造器（精简方案 v0.12）。"""

from __future__ import annotations

import json
from pathlib import Path

from autoresearch.lib.hashing import sha256_canonical_json
from autoresearch.propose import recompute_budget


def base_config(tmp: Path, *, skill_md: str = "# demo skill\n",
                routing_md: str = "# routing\n") -> dict:
    """构造一个最小合法的 v0.12 配置；tmp 下直接放一个演示目标技能目录。

    skill_md / routing_md 可覆盖：阶段 3 compile 的 lint 要求 SKILL.md
    带 frontmatter（name 非空），完整闭环测试用带 frontmatter 的文本。
    """
    skill = tmp / "iot-demo"
    (skill / "references").mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(skill_md, encoding="utf-8")
    (skill / "references" / "routing.md").write_text(routing_md, encoding="utf-8")
    return {
        "project": {
            "name": "demo",
            "target_skill": str(skill),
            "artifact_root": str(tmp / "runs"),
        },
        "evaluation": {
            "recipe": "recipe-demo",
            "evaluator": "eval-demo",
            "publish_env": "iot-preview",
            "eval_env": "iot-eval",
            "publish_delegate": "claw-iot-deploy",
            "evaluation_delegate": "agent-eval-pipeline",
        },
        "splits": {
            "analysis": "ref-a",
            "selection": "ref-s",
            "holdout": "ref-h",
        },
        "metrics": {
            "primary": "availability_rate",
            "usable_rule": "score_gte_3",
        },
        "optimization": {
            "max_edits_per_candidate": 4,
            "max_changed_chars": 12000,
            "allow_full_rewrite": False,
        },
        "analysis": {"reflect_on_success": False},
        "gate": {
            "min_scored_coverage": 0.9,
            "min_availability_delta": 0.0,
            "min_paired_net_wins": 1,
            "block_on_infra_failure": True,
        },
    }


def write_config(tmp: Path, config: dict, name: str = "config.json") -> Path:
    path = tmp / name
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def gate_facts(**overrides) -> dict:
    """v0.12 门禁事实：默认证据完整但未改善（reject）。"""
    facts = {
        "candidate_id": "cand-0001",
        "candidate_skill_hash": "sha256:" + "c" * 64,
        "binding_verified": True,
        "lint_passed": True,
        "infra_failed": False,
        "scored_coverage": 0.95,
        "availability_delta": 0.0,
        "paired_counts": {"wins": 12, "losses": 12, "ties": 3, "unknown": 1},
        "holdout_regressed": False,
        "evidence_refs": ["case-001#evaluator-reasoning"],
    }
    facts.update(overrides)
    return facts


def write_facts(tmp: Path, facts: dict, name: str = "facts.json") -> Path:
    path = tmp / name
    path.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_json(tmp: Path, obj: dict, name: str) -> Path:
    """通用 JSON 落盘（holdout_decision / compare_result 等测试夹具）。"""
    return write_facts(tmp, obj, name)


def holdout_decision(**overrides) -> dict:
    """holdout_decision.json 夹具：默认 confirmed（可 staged）。"""
    decision = {
        "schema_version": "1.0.0",
        "run_id": "run-20261019-0001",
        "created_by": "gate.py@test",
        "decided_at": "2026-10-19T12:00:00+00:00",
        "candidate_id": "cand-0001",
        "candidate_skill_hash": "sha256:" + "c" * 64,
        "action": "confirmed",
        "availability_delta": 0.125,
        "paired_counts": {"wins": 3, "losses": 1, "ties": 4, "unknown": 0},
        "scored_coverage": 1.0,
        "reason": "holdout 非退化，泛化确认通过，候选可进入 staged",
        "compare_ref": "compare_holdout.json",
        "evidence_refs": ["candidates/cand-0001/compile_record.json"],
        "upstream": {},
    }
    decision.update(overrides)
    return decision


def compare_result(**overrides) -> dict:
    """compare_<split>.json 夹具：默认 holdout 非退化、硬 / 软检查全过。"""
    candidate_hash = "sha256:" + "c" * 64
    result = {
        "schema_version": "1.0.0",
        "run_id": "run-20261019-0001",
        "created_by": "compare.py@test",
        "created_at": "2026-10-19T11:30:00+00:00",
        "candidate_id": "cand-0001",
        "split": "holdout",
        "candidate_skill_hash": candidate_hash,
        "baseline_skill_hash": "sha256:" + "b" * 64,
        "baseline_eval": {
            "eval_dir": "/tmp/eval-base",
            "eval_dir_hash": "sha256:" + "1" * 64,
            "normalized_ref": "normalized/holdout_baseline_normalized_eval.json",
        },
        "candidate_eval": {
            "eval_dir": "/tmp/eval-cand",
            "eval_dir_hash": "sha256:" + "2" * 64,
            "normalized_ref": "normalized/holdout_candidate_normalized_eval.json",
        },
        "binding": {"verified": True, "proof_ref": "/tmp/binding.json",
                    "proof_candidate_hash": candidate_hash},
        "lint_passed": True,
        "infra_failed": False,
        "paired_counts": {"wins": 1, "losses": 0, "ties": 0, "unknown": 0},
        "availability_delta": 0.0,
        "scored_coverage": 1.0,
        "primary_metric": "availability_rate",
        "usable_rule": "score_gte_3",
        "prescreen": {
            "hard_checks": {"result": True, "failed_checks": []},
            "accept_checks": {"result": True, "failed_checks": []},
            "eligible_for_holdout": True,
        },
        "holdout_regressed": False,
        "evidence_refs": ["candidates/cand-0001/compile_record.json"],
        "upstream": {},
    }
    result.update(overrides)
    return result


def split_manifest(**overrides) -> dict:
    manifest = {
        "schema_version": "1.0.0",
        "created_by": "eval-platform-splitter@1.2.0",
        "dataset_id": "ds-demo",
        "dataset_version": "2026-10-01",
        "source": "eval-platform-splitter",
        "source_hash": "sha256:" + "d" * 64,
        "splits": {
            "analysis": {"case_ids": ["case-001", "case-002", "case-003"]},
            "selection": {"case_ids": ["case-101", "case-102"]},
            "holdout": {"case_ids": ["case-201"]},
        },
        "exclusion_assertions": [
            "analysis ∩ selection = ∅",
            "analysis ∩ holdout = ∅",
            "selection ∩ holdout = ∅",
        ],
        "seed": "deterministic-v1",
        "frozen_at": "2026-10-15T09:00:00+00:00",
    }
    manifest.update(overrides)
    return manifest


def write_split_manifest(tmp: Path, manifest: dict) -> Path:
    path = tmp / "split_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


CSV_HEADER = ("request_id,query,status,步数（steps）,轮次数（rounds）,"
              "工具调用次数（tool_calls）,工具返回次数（tool_results）,"
              "慢系统总时长（total_duration_ms）,"
              "总token数（after_response_total_tokens）\n")


def eval_case_spec(case_id: str, **overrides) -> dict:
    """单个用例的导出规格；None 值表示对应文件 / 字段缺失。"""
    spec = {
        "case_id": case_id,
        "score": 4,
        "query": f"查询-{case_id}",
        "status": "completed",
        "reasoning": f"评分理由-{case_id}",
        "dimensions": {"D1": 1.0},
        "problem_tags": [],
        "attribution_node": "",
        "category_used": "",
        "parse_failed": False,
        "evaluator": "eval-demo",
        "extra_evaluators": {},
        "trajectory": [{"role": "user", "content": "q"},
                       {"role": "assistant", "content": "a"}],
        "write_eval_result": True,
        "write_trajectory": True,
        "write_csv_row": True,
    }
    spec.update(overrides)
    return spec


def write_eval_export(tmp: Path, specs: list[dict], name: str = "eval_export",
                      write_csv: bool = True) -> Path:
    """构造合成的最终评测导出目录（cases/<id>/{eval_result,trajectory}.json + CSV）。"""
    root = tmp / name
    rows = [CSV_HEADER]
    for spec in specs:
        cid = spec["case_id"]
        case_dir = root / "cases" / cid
        case_dir.mkdir(parents=True, exist_ok=True)
        if spec["write_eval_result"]:
            explanation = json.dumps({"data": {"outputs": {
                "dimension_scores": spec["dimensions"],
                "problem_tags": spec["problem_tags"],
                "reasoning": spec["reasoning"],
                "attribution_node": spec["attribution_node"],
                "category_used": spec["category_used"],
                "system_type_used": "",
                "safety_gate": {},
                "parse_failed": spec["parse_failed"],
            }}}, ensure_ascii=False)
            criteria = {}
            # extra_evaluators 先插入，模拟“错误评测器排在第一个”的真实布局
            criteria.update(spec["extra_evaluators"])
            if spec["evaluator"] is not None:
                criteria[spec["evaluator"]] = {"explanation": explanation}
            result = {"criteria": criteria}
            if spec["score"] is not None:
                result["final_score"] = spec["score"]
            (case_dir / "eval_result.json").write_text(
                json.dumps({"result": result}, ensure_ascii=False), encoding="utf-8")
        if spec["write_trajectory"]:
            (case_dir / "trajectory.json").write_text(
                json.dumps({"trajectory": spec["trajectory"]}, ensure_ascii=False),
                encoding="utf-8")
        if write_csv and spec["write_csv_row"]:
            rows.append(f"{cid},{spec['query']},{spec['status']},5,2,3,3,12000,800\n")
    if write_csv:
        (root / "所有数据.csv").write_text("".join(rows), encoding="utf-8")
    return root


# ------------------------------------------------------- 全链路夹具（阶段 3/4/5）

# lint 要求候选 SKILL.md 带 frontmatter（name 非空且与基线一致）；
# 需要一路走到 compile / compare 的测试用这份带 frontmatter 的夹具技能。
FRONTMATTER_SKILL_MD = """---
name: iot-demo
description: loop fixture skill
---

# demo skill

## 路由规则

按用户意图路由到对应工具。

## 高危动作确认

高危动作需要先确认。
"""
FRONTMATTER_ROUTING_MD = "# routing\n\n按意图路由。\n"


def loop_analysis_specs() -> list[dict]:
    """与冻结 analysis 切分精确一致的基线导出（case-002/003 不可用 → 可反思）。"""
    return [
        eval_case_spec("case-001", score=4),
        eval_case_spec("case-002", score=2, reasoning="高危动作前未向用户确认"),
        eval_case_spec("case-003", score=1, reasoning=""),
    ]


def analysis_draft(pack: dict, *, section_title: str = "高危动作确认") -> dict:
    """基于证据包的合法分析草稿（章节映射动态取冻结章节，避免硬编码行号）。"""
    sec = next(s for s in pack["skill_sections"] if s["title"] == section_title)
    section_ref = {"skill": sec["skill"], "path": sec["path"],
                   "title": sec["title"], "line": sec["line"],
                   "relation": "missing_or_incomplete_rule",
                   "confidence": "medium",
                   "evidence_refs": ["case-002#evaluator-reasoning"]}
    mapping = {"status": "mapped", "refs": [section_ref], "reason": ""}
    return {
        "schema_version": "1.0.0", "run_id": "run-20261019-0001",
        "created_by": "test-agent", "created_at": "2026-10-20T00:00:00+00:00",
        "analysis_input_hash": pack["analysis_input_hash"],
        "patterns": [{
            "pattern_id": "pat-0001", "title": "高危动作未确认",
            "layer": "orchestration", "summary": "高危动作前缺少确认步骤",
            "confidence": "high", "case_ids": ["case-002"],
            "failure_nature": "rule_gap",
            "recommended_actions": ["add_rule"],
            "section_mapping": mapping}],
        "cases": [{
            "case_id": "case-002", "layer": "orchestration",
            "confidence": "high",
            "defects": [{"statement": "高危动作前未向用户确认",
                         "layer": "orchestration", "confidence": "high",
                         "evidence_refs": ["case-002#evaluator-reasoning"]}],
            "pattern_ids": ["pat-0001"], "section_mapping": mapping}],
    }


def default_edits() -> list[dict]:
    """锚点落在 FRONTMATTER_* 夹具技能上的合法编辑集（exact_unique）。"""
    return [
        {"edit_id": "edit-0001", "target_file": "SKILL.md",
         "operation": "insert_after", "patch_strategy": "add_rule",
         "failure_nature": "rule_gap",
         "anchor": "## 高危动作确认\n\n高危动作需要先确认。",
         "content": "\n\n确认前必须向用户复述动作与后果。",
         "evidence_refs": ["case-002"],
         "root_cause": "技能缺少确认前复述规则",
         "hypothesis": "补充复述规则可减少未确认高危动作"},
        {"edit_id": "edit-0002", "target_file": "references/routing.md",
         "operation": "insert_after", "patch_strategy": "add_rule",
         "failure_nature": "rule_gap",
         "anchor": "按意图路由。",
         "content": "\n设备控制意图优先路由到控制工具。",
         "evidence_refs": ["pat-0001"]},
    ]


def proposal_draft(parent_skill_hash: str, analysis_input_hash: str,
                   edits: list[dict] | None = None,
                   evidence_refs: list[str] | None = None,
                   **overrides) -> dict:
    """合法 EditProposal 夹具：预算确定性重算 + proposal_hash 自绑定。

    overrides 在哈希自绑定之前应用（如 candidate_id="cand-0002"）；
    需要破坏自绑定的测试在返回后篡改 draft["proposal_hash"]。
    """
    if edits is None:
        edits = default_edits()
    draft = {
        "schema_version": "1.0.0", "run_id": "run-20261019-0001",
        "created_by": "test-agent", "created_at": "2026-10-20T01:00:00+00:00",
        "candidate_id": "cand-0001",
        "target_skill": "iot-demo",
        "parent_skill_hash": parent_skill_hash,
        "edits": edits,
        "budget": recompute_budget(edits),
        "evidence_refs": evidence_refs or ["pat-0001"],
        "analysis_input_hash": analysis_input_hash,
        "upstream": {},
    }
    draft.update(overrides)
    draft["proposal_hash"] = sha256_canonical_json(
        {k: v for k, v in draft.items() if k != "proposal_hash"})
    return draft


def rebind_proposal(draft: dict) -> dict:
    """就地修改字段后重算 proposal_hash（保持自绑定，定向测试其他校验）。"""
    draft["proposal_hash"] = sha256_canonical_json(
        {k: v for k, v in draft.items() if k != "proposal_hash"})
    return draft


def current_and_evidence(case) -> tuple[str, str]:
    """(current_skill.skill_hash, evidence_set.analysis_input_hash)。"""
    parent = case.load_state()["current_skill"]["skill_hash"]
    evidence = json.loads(
        (case.run_dir / "analysis" / "evidence_set.json").read_text(
            encoding="utf-8"))
    return parent, evidence["analysis_input_hash"]


def drive_to_evidence_ready(case) -> dict:
    """真实 analyze 链路（prepare → collect）到 evidence_ready；返回证据包。

    case 需提供 CLI 脚手架：tmp / run_dir / ar() / state() /
    load_state() / create_and_snapshot()。
    """
    case.create_and_snapshot()
    root = write_eval_export(case.tmp, loop_analysis_specs(),
                             name="eval-analysis")
    case.ar("analyze", "prepare", "--run", str(case.run_dir),
            "--eval-dir", str(root), expect=0)
    pack = json.loads(
        (case.run_dir / "analysis" / "evidence_pack.json").read_text(
            encoding="utf-8"))
    draft_path = write_json(case.tmp, analysis_draft(pack),
                            "analysis_draft.json")
    case.ar("analyze", "collect", "--run", str(case.run_dir),
            "--draft", str(draft_path), expect=0)
    case.assertEqual(case.state(), "evidence_ready")
    return pack


def drive_to_proposal_ready(case, edits: list[dict] | None = None,
                            **draft_overrides) -> dict:
    """evidence_ready → 真实 propose 落盘；返回提案草稿。"""
    drive_to_evidence_ready(case)
    parent, input_hash = current_and_evidence(case)
    draft = proposal_draft(parent, input_hash, edits=edits, **draft_overrides)
    path = write_json(case.tmp, draft, "edit_proposal.json")
    case.ar("propose", "--run", str(case.run_dir),
            "--draft", str(path), expect=0)
    case.assertEqual(case.state(), "proposal_ready")
    return draft


def drive_to_candidate_ready(case, edits: list[dict] | None = None) -> str:
    """proposal_ready → 真实 compile；返回候选聚合哈希。"""
    drive_to_proposal_ready(case, edits=edits)
    case.ar("compile", "--run", str(case.run_dir), "--candidate", "cand-0001",
            expect=0)
    case.assertEqual(case.state(), "candidate_ready")
    record = json.loads(
        (case.run_dir / "candidates" / "cand-0001" / "compile_record.json")
        .read_text(encoding="utf-8"))
    return record["candidate_skill_hash"]
