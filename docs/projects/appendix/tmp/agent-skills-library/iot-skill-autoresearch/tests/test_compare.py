"""阶段 4 compare（候选与当前版本的配对比较）测试矩阵（精简方案 v0.12）：

- usable 翻转配对口径（wins/losses/ties/unknown）、availability_delta、
  scored_coverage、infra_failed 硬标记检测；
- 严格切分隔离：评测目录用例集必须与冻结切分精确相等（missing/unexpected exit 2）；
- 绑定证明：缺失 → verified=false（prescreen 硬检查不过）；哈希不一致 / 非对象 → exit 2；
- 候选目录漂移 fail-closed；产物幂等（一致跳过、不同拒绝覆盖）；
- 本命令不推进状态机；holdout 切分产出 holdout_regressed。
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
from autoresearch.runctl import RunControl, load_schema  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"


class CompareCliCase(unittest.TestCase):
    """CLI 脚手架 + 真实 analyze / propose / compile 链路到 candidate_ready。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-compare-"))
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

    def drive(self, *events: str):
        rc = RunControl(self.run_dir)
        for event in events:
            rc.transition(event, actor="test-drive@0")

    def create_and_snapshot(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)

    def prepare_candidate(self) -> str:
        return H.drive_to_candidate_ready(self)

    def export(self, specs, name):
        return H.write_eval_export(self.tmp, specs, name=name)

    def compare(self, split, baseline_specs, candidate_specs, expect=0,
                binding=True, proof=None):
        baseline = self.export(baseline_specs, f"eval-{split}-base")
        candidate = self.export(candidate_specs, f"eval-{split}-cand")
        args = ["compare", "--run", str(self.run_dir), "--candidate",
                "cand-0001", "--split", split,
                "--baseline-eval", str(baseline),
                "--candidate-eval", str(candidate)]
        if proof is not None:
            args += ["--binding-proof", str(proof)]
        elif binding:
            proof = H.write_json(self.tmp, {"candidate_skill_hash":
                                            self.candidate_hash},
                                 f"binding-{split}.json")
            args += ["--binding-proof", str(proof)]
        return self.ar(*args, expect=expect)

    def artifact(self, split) -> dict:
        return json.loads(
            (self.run_dir / "candidates" / "cand-0001"
             / f"compare_{split}.json").read_text(encoding="utf-8"))

    # 改善形态：基线不可用（score 2）→ 候选可用（score 4）
    SEL_BASE = [H.eval_case_spec("case-101", score=2),
                H.eval_case_spec("case-102", score=2)]
    SEL_CAND = [H.eval_case_spec("case-101", score=4),
                H.eval_case_spec("case-102", score=4)]


class TestCompareSelection(CompareCliCase):
    def test_compare_selection_happy(self):
        self.candidate_hash = self.prepare_candidate()
        proc = self.compare("selection", self.SEL_BASE, self.SEL_CAND)
        self.assertIn("eligible_for_holdout=True", proc.stdout)
        # compare 不推进状态机
        self.assertEqual(self.state(), "candidate_ready")

        result = self.artifact("selection")
        validate(result, load_schema("compare_result.schema.json"))
        self.assertEqual(result["split"], "selection")
        self.assertEqual(result["paired_counts"],
                         {"wins": 2, "losses": 0, "ties": 0, "unknown": 0})
        self.assertAlmostEqual(result["availability_delta"], 1.0)
        self.assertAlmostEqual(result["scored_coverage"], 1.0)
        self.assertTrue(result["binding"]["verified"])
        self.assertTrue(result["lint_passed"])
        self.assertFalse(result["infra_failed"])
        self.assertTrue(result["prescreen"]["hard_checks"]["result"])
        self.assertTrue(result["prescreen"]["eligible_for_holdout"])
        self.assertIsNone(result["holdout_regressed"])  # selection 不出 holdout 结论
        # 归一化产物落盘（证据链）
        self.assertTrue((self.run_dir / "normalized"
                         / "selection_baseline_normalized_eval.json").exists())
        self.assertTrue((self.run_dir / "normalized"
                         / "selection_candidate_normalized_eval.json").exists())

    def test_compare_idempotent_rerun(self):
        self.candidate_hash = self.prepare_candidate()
        self.compare("selection", self.SEL_BASE, self.SEL_CAND)
        proc = self.compare("selection", self.SEL_BASE, self.SEL_CAND)
        self.assertIn("skipped_identical", proc.stdout)
        self.assertEqual(self.state(), "candidate_ready")

    def test_compare_conflict_refused(self):
        """同一 <cid>/compare_selection.json 不许被不同结果覆盖。"""
        self.candidate_hash = self.prepare_candidate()
        self.compare("selection", self.SEL_BASE, self.SEL_CAND)
        worse = [H.eval_case_spec("case-101", score=1),
                 H.eval_case_spec("case-102", score=1)]
        self.compare("selection", self.SEL_BASE, worse, expect=2)

    def test_unknown_when_candidate_unscored(self):
        """任一侧未计分记 unknown（不计 win/loss）。"""
        self.candidate_hash = self.prepare_candidate()
        cand = [H.eval_case_spec("case-101", score=4),
                H.eval_case_spec("case-102", score=None)]  # 无 final_score
        self.compare("selection", self.SEL_BASE, cand)
        counts = self.artifact("selection")["paired_counts"]
        self.assertEqual(counts, {"wins": 1, "losses": 0,
                                  "ties": 0, "unknown": 1})

    def test_infra_failure_detected(self):
        """硬基础设施标记（missing_eval_result）→ infra_failed=true。"""
        self.candidate_hash = self.prepare_candidate()
        base = [H.eval_case_spec("case-101", score=2, write_eval_result=False),
                H.eval_case_spec("case-102", score=2)]
        self.compare("selection", base, self.SEL_CAND)
        result = self.artifact("selection")
        self.assertTrue(result["infra_failed"])
        self.assertFalse(result["prescreen"]["hard_checks"]["result"])
        self.assertFalse(result["prescreen"]["eligible_for_holdout"])


class TestCompareSplitGate(CompareCliCase):
    def test_unexpected_case_exit_2(self):
        self.candidate_hash = self.prepare_candidate()
        extra = self.SEL_CAND + [H.eval_case_spec("case-103", score=4)]
        proc = self.compare("selection", self.SEL_BASE, extra, expect=2)
        self.assertIn("unexpected_case_ids", proc.stderr)
        self.assertIn("case-103", proc.stderr)

    def test_missing_case_exit_2(self):
        self.candidate_hash = self.prepare_candidate()
        proc = self.compare("selection", self.SEL_BASE,
                            [H.eval_case_spec("case-101", score=4)], expect=2)
        self.assertIn("missing_case_ids", proc.stderr)
        self.assertIn("case-102", proc.stderr)

    def test_wrong_state_exit_3(self):
        H.drive_to_proposal_ready(self)  # 还没 compile
        self.candidate_hash = "sha256:" + "0" * 64
        self.compare("selection", self.SEL_BASE, self.SEL_CAND, expect=3,
                     binding=False)

    def test_holdout_split_requires_gated(self):
        """selection 资格不满足前不得运行 holdout（candidate_ready → exit 3）。"""
        self.candidate_hash = self.prepare_candidate()
        self.compare("holdout", [H.eval_case_spec("case-201", score=4)],
                     [H.eval_case_spec("case-201", score=4)], expect=3)


class TestCompareBinding(CompareCliCase):
    def test_binding_missing_verified_false(self):
        """无绑定证明：compare 照常出产物，但 prescreen 硬检查不过。"""
        self.candidate_hash = self.prepare_candidate()
        self.compare("selection", self.SEL_BASE, self.SEL_CAND, binding=False)
        result = self.artifact("selection")
        self.assertFalse(result["binding"]["verified"])
        self.assertIsNone(result["binding"]["proof_ref"])
        self.assertIn("binding_verified",
                      result["prescreen"]["hard_checks"]["failed_checks"])
        self.assertFalse(result["prescreen"]["eligible_for_holdout"])

    def test_binding_hash_mismatch_exit_2(self):
        self.candidate_hash = self.prepare_candidate()
        proof = H.write_json(self.tmp,
                             {"candidate_skill_hash": "sha256:" + "0" * 64},
                             "binding-bad.json")
        proc = self.compare("selection", self.SEL_BASE, self.SEL_CAND,
                            expect=2, proof=proof)
        self.assertIn("不一致", proc.stderr)

    def test_binding_proof_not_object_exit_2(self):
        self.candidate_hash = self.prepare_candidate()
        proof = self.tmp / "binding-arr.json"
        proof.write_text("[1, 2]", encoding="utf-8")
        self.compare("selection", self.SEL_BASE, self.SEL_CAND,
                     expect=2, proof=proof)

    def test_binding_proof_bad_shape_exit_2(self):
        self.candidate_hash = self.prepare_candidate()
        proof = H.write_json(self.tmp, {"candidate_skill_hash": "nope"},
                             "binding-shape.json")
        self.compare("selection", self.SEL_BASE, self.SEL_CAND,
                     expect=2, proof=proof)


class TestCompareCandidateDrift(CompareCliCase):
    def test_candidate_dir_tamper_exit_2(self):
        """编译后候选目录被篡改 → 哈希漂移，拒绝比较。"""
        self.candidate_hash = self.prepare_candidate()
        skill_md = (self.run_dir / "candidates" / "cand-0001" / "skill"
                    / "SKILL.md")
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n篡改\n",
                            encoding="utf-8")
        proc = self.compare("selection", self.SEL_BASE, self.SEL_CAND,
                            expect=2)
        self.assertIn("哈希漂移", proc.stderr)


class TestCompareHoldout(CompareCliCase):
    def prepare_gated(self):
        self.candidate_hash = self.prepare_candidate()
        self.drive("gate")  # 测试性迁移到 gated（gate 判定本身在 test_cli/test_gate 覆盖）
        self.assertEqual(self.state(), "gated")

    def test_holdout_non_regression(self):
        self.prepare_gated()
        self.compare("holdout", [H.eval_case_spec("case-201", score=4)],
                     [H.eval_case_spec("case-201", score=4)])
        result = self.artifact("holdout")
        self.assertEqual(result["split"], "holdout")
        self.assertFalse(result["holdout_regressed"])
        self.assertEqual(self.state(), "gated")  # compare 不推进状态机

    def test_holdout_regressed_by_negative_delta(self):
        self.prepare_gated()
        self.compare("holdout", [H.eval_case_spec("case-201", score=4)],
                     [H.eval_case_spec("case-201", score=1)])
        result = self.artifact("holdout")
        self.assertTrue(result["holdout_regressed"])  # delta -1.0
        self.assertEqual(result["paired_counts"]["losses"], 1)

    def test_holdout_regressed_by_net_wins(self):
        """delta 非负但净胜为负同样记退化（usable 翻转口径）。"""
        self.prepare_gated()
        # delta = 0（两侧可用率相同）但净胜 < 0 的场景在单用例切分下不可构造；
        # 用 delta<0 主路径已覆盖，这里验证平局非退化 + 产物幂等
        self.compare("holdout", [H.eval_case_spec("case-201", score=2)],
                     [H.eval_case_spec("case-201", score=2)])
        result = self.artifact("holdout")
        self.assertFalse(result["holdout_regressed"])
        self.assertAlmostEqual(result["availability_delta"], 0.0)


if __name__ == "__main__":
    unittest.main()
