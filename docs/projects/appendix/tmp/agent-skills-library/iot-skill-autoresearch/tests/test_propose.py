"""阶段 3 propose（EditProposal 草稿校验与唯一落盘）测试矩阵（精简方案 v0.12）：

- 前置状态、schema、proposal_hash 自绑定、analysis_input_hash / parent 哈希绑定；
- 证据引用闭合（提案级 + 逐编辑）、编辑数 / 预算上限、预算声明 == 确定性重算；
- 整文件重写开关、目标文件必须在技能清单内、edit_id 唯一；
- 幂等恢复与 proposal_ready 一次一候选规则。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.lib.schema import validate  # noqa: E402
from autoresearch.runctl import load_schema  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"


class ProposeCliCase(unittest.TestCase):
    """CLI 脚手架 + 真实 analyze 链路到 evidence_ready。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-propose-"))
        config = H.base_config(self.tmp, skill_md=H.FRONTMATTER_SKILL_MD,
                               routing_md=H.FRONTMATTER_ROUTING_MD)
        self.config_path = H.write_config(self.tmp, config)
        self.split_path = H.write_split_manifest(self.tmp, H.split_manifest())
        self.run_dir = self.tmp / "runs" / RUN_ID

    def ar(self, *args, expect=None):
        proc = subprocess.run([str(AR), *args], capture_output=True, text=True,
                              cwd=self.tmp)
        if expect is not None:
            self.assertEqual(
                proc.returncode, expect,
                msg=f"ar {' '.join(args)}\nexit={proc.returncode}"
                    f"\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
        return proc

    def load_state(self) -> dict:
        return json.loads((self.run_dir / "run_state.json").read_text(
            encoding="utf-8"))

    def state(self) -> str:
        return self.load_state()["state"]

    def create_and_snapshot(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)

    def prepare_evidence(self):
        return H.drive_to_evidence_ready(self)

    def good_draft(self, **kwargs) -> dict:
        parent, input_hash = H.current_and_evidence(self)
        return H.proposal_draft(parent, input_hash, **kwargs)

    def propose(self, draft, expect=0, name="edit_proposal.json"):
        path = H.write_json(self.tmp, draft, name)
        return self.ar("propose", "--run", str(self.run_dir),
                       "--draft", str(path), expect=expect)

    def proposal_path(self, candidate_id="cand-0001") -> Path:
        return self.run_dir / "proposals" / candidate_id / "edit_proposal.json"


class TestProposeHappy(ProposeCliCase):
    def test_propose_writes_proposal_and_transitions(self):
        self.prepare_evidence()
        draft = self.good_draft()
        proc = self.propose(draft)
        self.assertEqual(self.state(), "proposal_ready")
        self.assertIn("compile", proc.stdout)  # 下一步提示
        landed = json.loads(self.proposal_path().read_text(encoding="utf-8"))
        validate(landed, load_schema("edit_proposal.schema.json"))
        self.assertEqual(landed["proposal_hash"], draft["proposal_hash"])
        self.assertEqual(len(landed["edits"]), 2)

    def test_propose_idempotent_rerun(self):
        self.prepare_evidence()
        draft = self.good_draft()
        self.propose(draft)
        proc = self.propose(draft)
        self.assertIn("skipped_identical", proc.stdout)
        self.assertEqual(self.state(), "proposal_ready")  # 不重复迁移

    def test_proposal_ready_refuses_different_candidate(self):
        """MVP 一次只优化一个候选：换候选须先人工归档旧提案。"""
        self.prepare_evidence()
        self.propose(self.good_draft())
        other = self.good_draft(candidate_id="cand-0002")
        self.propose(other, expect=2, name="other_proposal.json")
        self.assertEqual(self.state(), "proposal_ready")


class TestProposePreconditions(ProposeCliCase):
    def test_wrong_state_exit_3(self):
        self.create_and_snapshot()  # baseline_frozen：还没 analyze
        draft_path = H.write_json(self.tmp, {"whatever": True}, "draft.json")
        self.ar("propose", "--run", str(self.run_dir),
                "--draft", str(draft_path), expect=3)

    def test_schema_invalid_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft()
        draft.pop("edits")
        self.propose(draft, expect=2)
        self.assertEqual(self.state(), "evidence_ready")
        self.assertFalse(self.proposal_path().exists())

    def test_missing_evidence_set_exit_2(self):
        """evidence_ready 是状态机前置；若产物被删则契约失败。"""
        self.prepare_evidence()
        draft = self.good_draft()
        (self.run_dir / "analysis" / "evidence_set.json").unlink()
        self.propose(draft, expect=2)
        self.assertEqual(self.state(), "evidence_ready")


class TestProposeBinding(ProposeCliCase):
    def test_proposal_hash_tamper_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft()
        draft["proposal_hash"] = "sha256:" + "0" * 64
        self.propose(draft, expect=2)
        self.assertFalse(self.proposal_path().exists())

    def test_analysis_input_hash_mismatch_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft()
        draft["analysis_input_hash"] = "sha256:" + "0" * 64
        self.propose(H.rebind_proposal(draft), expect=2)

    def test_parent_hash_mismatch_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft()
        draft["parent_skill_hash"] = "sha256:" + "0" * 64
        self.propose(H.rebind_proposal(draft), expect=2)

    def test_target_skill_mismatch_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft(target_skill="other-skill")
        self.propose(draft, expect=2)


class TestProposeEvidenceClosure(ProposeCliCase):
    def test_proposal_level_ref_outside_closure_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft(evidence_refs=["case-999"])
        self.propose(draft, expect=2)

    def test_edit_level_ref_outside_closure_exit_2(self):
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0]["evidence_refs"] = ["case-999#evaluator-reasoning"]
        draft = self.good_draft(edits=edits)
        self.propose(draft, expect=2)

    def test_cluster_ref_accepted(self):
        """失败簇 id（pat-0001）是合法证据引用。"""
        self.prepare_evidence()
        edits = [H.default_edits()[0]]  # evidence_refs=["case-002"]
        draft = self.good_draft(edits=edits, evidence_refs=["pat-0001"])
        self.propose(draft)
        self.assertEqual(self.state(), "proposal_ready")


class TestProposeBudget(ProposeCliCase):
    def test_too_many_edits_exit_2(self):
        self.prepare_evidence()
        anchors = ["# demo skill", "## 路由规则", "按用户意图路由到对应工具。",
                   "## 高危动作确认", "高危动作需要先确认。"]
        edits = [{"edit_id": f"edit-{i:04d}", "target_file": "SKILL.md",
                  "operation": "insert_after", "patch_strategy": "add_rule",
                  "failure_nature": "rule_gap", "anchor": a,
                  "content": f"\n补充 {i}", "evidence_refs": ["case-002"]}
                 for i, a in enumerate(anchors, start=1)]
        draft = self.good_draft(edits=edits)  # 5 > max_edits_per_candidate=4
        proc = self.propose(draft, expect=2)
        self.assertIn("max_edits_per_candidate", proc.stderr)

    def test_duplicate_edit_id_exit_2(self):
        self.prepare_evidence()
        edits = H.default_edits()
        edits[1]["edit_id"] = edits[0]["edit_id"]
        draft = self.good_draft(edits=edits)
        self.propose(draft, expect=2)

    def test_budget_declared_mismatch_exit_2(self):
        self.prepare_evidence()
        draft = self.good_draft(
            budget={"changed_lines": 1, "files": 1, "changed_chars": 1})
        proc = self.propose(draft, expect=2)
        self.assertIn("预算", proc.stderr)

    def test_budget_over_cap_exit_2(self):
        self.prepare_evidence()
        edits = [{"edit_id": "edit-0001", "target_file": "references/routing.md",
                  "operation": "insert_after", "patch_strategy": "add_rule",
                  "failure_nature": "rule_gap", "anchor": "按意图路由。",
                  "content": "x" * 13000, "evidence_refs": ["case-002"]}]
        draft = self.good_draft(edits=edits)  # 声明==重算，但超过 12000 上限
        proc = self.propose(draft, expect=2)
        self.assertIn("max_changed_chars", proc.stderr)


class TestProposeTargetFile(ProposeCliCase):
    def test_target_file_not_in_manifest_exit_2(self):
        self.prepare_evidence()
        edits = [{"edit_id": "edit-0001", "target_file": "references/nope.md",
                  "operation": "insert_after", "patch_strategy": "add_rule",
                  "failure_nature": "rule_gap", "anchor": "x",
                  "content": "y", "evidence_refs": ["case-002"]}]
        draft = self.good_draft(edits=edits)
        proc = self.propose(draft, expect=2)
        self.assertIn("不在技能清单内", proc.stderr)

    def test_full_rewrite_requires_switch_exit_2(self):
        self.prepare_evidence()
        edits = [{"edit_id": "edit-0001", "target_file": "references/routing.md",
                  "operation": "replace", "patch_strategy": "rewrite_rule",
                  "failure_nature": "rule_conflict", "anchor": H.FRONTMATTER_ROUTING_MD,
                  "content": "# routing v2\n",
                  "evidence_refs": ["case-002"]}]
        draft = self.good_draft(edits=edits)
        proc = self.propose(draft, expect=2)
        self.assertIn("allow_full_rewrite", proc.stderr)

    def test_full_rewrite_allowed_when_configured(self):
        config = H.base_config(self.tmp, skill_md=H.FRONTMATTER_SKILL_MD,
                               routing_md=H.FRONTMATTER_ROUTING_MD)
        config["optimization"]["allow_full_rewrite"] = True
        H.write_config(self.tmp, config)  # create 前修改才会进配置快照
        self.prepare_evidence()
        edits = [{"edit_id": "edit-0001", "target_file": "references/routing.md",
                  "operation": "replace", "patch_strategy": "rewrite_rule",
                  "failure_nature": "rule_conflict", "anchor": H.FRONTMATTER_ROUTING_MD,
                  "content": "# routing v2\n",
                  "evidence_refs": ["case-002"]}]
        draft = self.good_draft(edits=edits)
        self.propose(draft)
        self.assertEqual(self.state(), "proposal_ready")


class TestProposeOperationSpace(ProposeCliCase):
    """语义操作空间（patch_strategy × operation × failure_nature）校验。"""

    def test_strategy_operation_incompatible_exit_2(self):
        """delete_rule 是删意图，不得用 insert 类文本操作。"""
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0]["patch_strategy"] = "delete_rule"
        self.propose(self.good_draft(edits=edits), expect=2)
        self.assertFalse(self.proposal_path().exists())

    def test_rewrite_rule_rejects_delete_exit_2(self):
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0]["patch_strategy"] = "rewrite_rule"
        edits[0]["operation"] = "delete"
        self.propose(self.good_draft(edits=edits), expect=2)

    def test_non_rule_nature_refused_exit_2(self):
        """误路由/评测器/环境问题不得打技能补丁。"""
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0]["failure_nature"] = "non_rule"
        proc = self.propose(self.good_draft(edits=edits), expect=2)
        self.assertIn("non_rule", proc.stderr)

    def test_conflict_nature_bans_add_rule_exit_2(self):
        """规则冲突/有害禁止只增不减（add_rule 被硬拦截）。"""
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0].update(patch_strategy="add_rule", failure_nature="rule_conflict")
        proc = self.propose(self.good_draft(edits=edits), expect=2)
        self.assertIn("只增不减", proc.stderr)

    def test_conflict_nature_allows_fix_rule(self):
        self.prepare_evidence()
        edits = H.default_edits()
        edits[0].update(patch_strategy="fix_rule", operation="replace",
                        failure_nature="rule_conflict",
                        anchor="高危动作需要先确认。",
                        content="高危动作需要先确认，且必须二次确认。")
        self.propose(self.good_draft(edits=edits))
        self.assertEqual(self.state(), "proposal_ready")

    def test_cluster_nature_mismatch_exit_2(self):
        """编辑定性须与证据簇（pat-0001=rule_gap）一致。"""
        self.prepare_evidence()
        edits = H.default_edits()
        edits[1]["failure_nature"] = "rule_weak"  # 引用 pat-0001，定性漂移
        proc = self.propose(self.good_draft(edits=edits), expect=2)
        self.assertIn("不一致", proc.stderr)

    def test_all_insert_warns_but_passes(self):
        """全新增是软提醒（有时确实只需加规则），不拦截。"""
        self.prepare_evidence()
        proc = self.propose(self.good_draft())
        self.assertEqual(self.state(), "proposal_ready")
        self.assertIn("新增类操作", proc.stdout)
        self.assertIn("操作分布", proc.stdout)


if __name__ == "__main__":
    unittest.main()
