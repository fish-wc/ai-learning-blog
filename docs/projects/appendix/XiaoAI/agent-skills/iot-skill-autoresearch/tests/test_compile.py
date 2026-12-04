"""阶段 3 compile（唯一锚点应用 + 候选编译 + lint）测试矩阵（精简方案 v0.12）：

- exact_unique 锚点：0 次 / 多次命中都 fail-closed；空操作候选拒绝；
- 候选目录隔离（只写 candidates/<cid>/skill/，不触碰当前生效技能）、
  逐字节幂等重跑、篡改 / 漂移 fail-closed；
- diff 可查看、compile_record 绑定提案与父版本、聚合哈希与 snapshot 同算法；
- lint 不过：报告落盘后 exit 2，不迁移状态、不写 compile_record。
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
from autoresearch.compile import skill_aggregate_hash  # noqa: E402
from autoresearch.lib.schema import validate  # noqa: E402
from autoresearch.runctl import load_schema  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"


class CompileCliCase(unittest.TestCase):
    """CLI 脚手架 + 真实 analyze / propose 链路到 proposal_ready。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-compile-"))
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

    def prepare_proposal(self, edits=None):
        return H.drive_to_proposal_ready(self, edits=edits)

    def compile(self, candidate="cand-0001", expect=0):
        return self.ar("compile", "--run", str(self.run_dir),
                       "--candidate", candidate, expect=expect)

    def candidate_dir(self) -> Path:
        return self.run_dir / "candidates" / "cand-0001"

    def live_skill_md(self) -> str:
        return (self.tmp / "iot-demo" / "SKILL.md").read_text(encoding="utf-8")


class TestCompileHappy(CompileCliCase):
    def test_compile_builds_candidate_and_record(self):
        proposal = self.prepare_proposal()
        self.compile()
        self.assertEqual(self.state(), "candidate_ready")

        cand = self.candidate_dir() / "skill"
        skill_md = (cand / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("确认前必须向用户复述动作与后果。", skill_md)
        routing = (cand / "references" / "routing.md").read_text(
            encoding="utf-8")
        self.assertIn("设备控制意图优先路由到控制工具。", routing)
        # 候选目录只有技能文件（lint 的 unexpected_candidate_file 约束）；
        # 审计产物是 skill/ 的同级文件
        self.assertEqual(sorted(p.name for p in self.candidate_dir().iterdir()),
                         ["compile_record.json", "lint_report.json",
                          "skill", "skill.diff", "skill_diff_text.md"])

        # 不触碰当前生效技能
        self.assertEqual(self.live_skill_md(), H.FRONTMATTER_SKILL_MD)

        # 候选可查看 diff（unified diff，标注 baseline / candidate）
        diff = (self.candidate_dir() / "skill.diff").read_text(encoding="utf-8")
        self.assertIn("--- baseline/SKILL.md", diff)
        self.assertIn("+++ candidate/SKILL.md", diff)
        self.assertIn("+确认前必须向用户复述动作与后果。", diff)

        # 人读审查材料（每候选必产）：逐修改点修复前/后原文对比
        diff_text = (self.candidate_dir() / "skill_diff_text.md").read_text(
            encoding="utf-8")
        self.assertIn("修复前后原文对比（cand-0001）", diff_text)
        self.assertIn("**修复前（原文）：**", diff_text)
        self.assertIn("**修复后：**", diff_text)
        self.assertIn("补丁全貌", diff_text)

        # lint 报告与编译记录
        lint = json.loads((self.candidate_dir() / "lint_report.json").read_text(
            encoding="utf-8"))
        self.assertTrue(lint["ok"])
        record = json.loads(
            (self.candidate_dir() / "compile_record.json").read_text(
                encoding="utf-8"))
        validate(record, load_schema("compile_record.schema.json"))
        self.assertEqual(record["proposal_hash"], proposal["proposal_hash"])
        self.assertEqual(record["parent_skill_hash"],
                         proposal["parent_skill_hash"])
        self.assertEqual(record["edits_applied"], 2)
        self.assertTrue(record["lint_ok"])
        self.assertEqual(record["diff_text_ref"], "skill_diff_text.md")
        # 候选聚合哈希与 snapshot 同算法；候选确实有修改
        self.assertEqual(record["candidate_skill_hash"],
                         skill_aggregate_hash(cand))
        self.assertNotEqual(record["candidate_skill_hash"],
                            record["parent_skill_hash"])

    def test_compile_idempotent_rerun(self):
        self.prepare_proposal()
        self.compile()
        first = json.loads(
            (self.candidate_dir() / "compile_record.json").read_text(
                encoding="utf-8"))
        proc = self.compile()
        self.assertIn("复用", proc.stdout)
        self.assertEqual(self.state(), "candidate_ready")  # 不重复迁移
        second = json.loads(
            (self.candidate_dir() / "compile_record.json").read_text(
                encoding="utf-8"))
        self.assertEqual(first["candidate_skill_hash"],
                         second["candidate_skill_hash"])


class TestCompilePreconditions(CompileCliCase):
    def test_wrong_state_exit_3(self):
        H.drive_to_evidence_ready(self)  # 还没 propose
        self.compile(expect=3)

    def test_missing_proposal_exit_2(self):
        self.prepare_proposal()
        self.compile(candidate="cand-9999", expect=2)
        self.assertEqual(self.state(), "proposal_ready")


class TestCompileAnchors(CompileCliCase):
    def test_anchor_not_found_exit_2(self):
        edits = [{"edit_id": "edit-0001", "target_file": "SKILL.md",
                  "operation": "insert_after", "patch_strategy": "add_rule",
                  "failure_nature": "rule_gap", "anchor": "不存在的锚点文本",
                  "content": "\n补充", "evidence_refs": ["case-002"]}]
        self.prepare_proposal(edits=edits)  # propose 不检查锚点存在性
        proc = self.compile(expect=2)
        self.assertIn("命中 0 次", proc.stderr)
        self.assertEqual(self.state(), "proposal_ready")  # 不迁移
        self.assertFalse((self.candidate_dir() / "compile_record.json").exists())

    def test_anchor_not_unique_exit_2(self):
        edits = [{"edit_id": "edit-0001", "target_file": "SKILL.md",
                  "operation": "insert_after", "patch_strategy": "add_rule",
                  "failure_nature": "rule_gap", "anchor": "确认",
                  "content": "\n补充", "evidence_refs": ["case-002"]}]
        self.prepare_proposal(edits=edits)
        proc = self.compile(expect=2)
        self.assertIn("命中 2 次", proc.stderr)
        self.assertEqual(self.state(), "proposal_ready")

    def test_noop_candidate_refused_exit_2(self):
        """全部编辑后与父版本一致（replace 同内容）→ 空操作候选拒绝。"""
        edits = [{"edit_id": "edit-0001", "target_file": "references/routing.md",
                  "operation": "replace", "patch_strategy": "fix_rule",
                  "failure_nature": "rule_incomplete", "anchor": "按意图路由。",
                  "content": "按意图路由。", "evidence_refs": ["case-002"]}]
        self.prepare_proposal(edits=edits)
        proc = self.compile(expect=2)
        self.assertIn("空操作", proc.stderr)
        self.assertEqual(self.state(), "proposal_ready")


class TestCompileLint(CompileCliCase):
    def test_lint_failure_exit_2_no_transition(self):
        """候选 lint 不过：报告落盘后 exit 2，不写 compile_record、不迁移。"""
        edits = [{"edit_id": "edit-0001", "target_file": "SKILL.md",
                  "operation": "replace", "patch_strategy": "fix_rule",
                  "failure_nature": "rule_incomplete", "anchor": "name: iot-demo",
                  "content": "name:", "evidence_refs": ["case-002"]}]
        self.prepare_proposal(edits=edits)
        proc = self.compile(expect=2)
        self.assertIn("lint", proc.stderr)
        self.assertEqual(self.state(), "proposal_ready")
        report = json.loads(
            (self.candidate_dir() / "lint_report.json").read_text(
                encoding="utf-8"))
        self.assertFalse(report["ok"])
        self.assertTrue(report["errors"])
        self.assertFalse((self.candidate_dir() / "compile_record.json").exists())
        # 当前生效技能未被触碰
        self.assertEqual(self.live_skill_md(), H.FRONTMATTER_SKILL_MD)


class TestCompileTamper(CompileCliCase):
    def test_candidate_dir_tamper_refused(self):
        """候选文件被篡改后重跑：逐字节比对不一致，禁止覆盖。"""
        self.prepare_proposal()
        self.compile()
        skill_md = self.candidate_dir() / "skill" / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n篡改\n",
                            encoding="utf-8")
        proc = self.compile(expect=2)
        self.assertIn("禁止覆盖", proc.stderr)
        self.assertEqual(self.state(), "candidate_ready")

    def test_extra_file_in_candidate_dir_refused(self):
        """候选目录混入清单外文件 → 漂移 fail-closed。"""
        self.prepare_proposal()
        self.compile()
        (self.candidate_dir() / "skill" / "references" / "evil.md").write_text(
            "x", encoding="utf-8")
        proc = self.compile(expect=2)
        self.assertIn("清单外文件", proc.stderr)
        self.assertEqual(self.state(), "candidate_ready")


if __name__ == "__main__":
    unittest.main()
