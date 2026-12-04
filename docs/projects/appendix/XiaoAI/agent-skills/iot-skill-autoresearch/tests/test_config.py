"""runctl.validate_config 的最小配置契约测试（精简方案 v0.12 §7）：

- 根节点七段（project / evaluation / splits / metrics / optimization /
  analysis / gate）缺失或字段缺失一律 fail-closed；
- 字符串字段空 / 全空白 / 类型错误拒绝；
- metrics.primary 只支持 availability_rate；usable_rule 只支持 score_gte_<数值>；
- optimization 编辑预算：正整数（bool 拒绝）+ allow_full_rewrite 布尔；
- analysis.reflect_on_success 布尔；
- gate 阈值：coverage ∈ [0,1] 数值、delta 数值、net_wins >= 0 整数、
  block_on_infra_failure 布尔；
- 所有错误在任何副作用之前（run create 前置校验）。
"""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.runctl import ContractError, validate_config  # noqa: E402


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-cfg-"))
        self.config = H.base_config(self.tmp)

    def assert_rejected(self, cfg: dict, *msg_parts: str):
        with self.assertRaises(ContractError) as ctx:
            validate_config(cfg)
        for part in msg_parts:
            self.assertIn(part, str(ctx.exception),
                          msg=f"错误信息缺少 {part!r}: {ctx.exception}")


class TestRequiredStructure(ConfigCase):
    def test_valid_config_passes(self):
        validate_config(self.config)  # 不抛异常即通过

    def test_root_sections_missing(self):
        for key in ("project", "evaluation", "splits", "metrics",
                    "optimization", "analysis", "gate"):
            with self.subTest(missing=key):
                cfg = copy.deepcopy(self.config)
                del cfg[key]
                self.assert_rejected(cfg, "根节点")

    def test_project_fields(self):
        for key in ("name", "target_skill", "artifact_root"):
            with self.subTest(missing=key):
                cfg = copy.deepcopy(self.config)
                del cfg["project"][key]
                self.assert_rejected(cfg, "project")
            for bad in ("", "   ", None, 3, ["x"]):
                with self.subTest(key=key, bad=bad):
                    cfg = copy.deepcopy(self.config)
                    cfg["project"][key] = bad
                    self.assert_rejected(cfg, f"project.{key}")

    def test_evaluation_fields(self):
        for key in ("recipe", "evaluator", "publish_env", "eval_env",
                    "publish_delegate", "evaluation_delegate"):
            with self.subTest(missing=key):
                cfg = copy.deepcopy(self.config)
                del cfg["evaluation"][key]
                self.assert_rejected(cfg, "evaluation")
            for bad in ("", "  ", None, 0, {"x": 1}):
                with self.subTest(key=key, bad=bad):
                    cfg = copy.deepcopy(self.config)
                    cfg["evaluation"][key] = bad
                    self.assert_rejected(cfg, f"evaluation.{key}")

    def test_splits_fields(self):
        for key in ("analysis", "selection", "holdout"):
            with self.subTest(missing=key):
                cfg = copy.deepcopy(self.config)
                del cfg["splits"][key]
                self.assert_rejected(cfg, "splits")
            for bad in ("", " ", None, 3, ["case-1"]):
                with self.subTest(key=key, bad=bad):
                    cfg = copy.deepcopy(self.config)
                    cfg["splits"][key] = bad
                    self.assert_rejected(cfg, f"splits.{key}")


class TestMetrics(ConfigCase):
    def test_primary_unsupported_rejected(self):
        for bad in ("task_success", "mean_score", ""):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["metrics"]["primary"] = bad
                self.assert_rejected(cfg, "metrics.primary")

    def test_usable_rule_forms(self):
        for good in ("score_gte_3", "score_gte_2.5", "score_gte_0"):
            with self.subTest(good=good):
                cfg = copy.deepcopy(self.config)
                cfg["metrics"]["usable_rule"] = good
                validate_config(cfg)
        for bad in ("score_gt_3", "gte3", "3", "", "score_gte_",
                    "score_gte_x", None, 3):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["metrics"]["usable_rule"] = bad
                self.assert_rejected(cfg, "metrics.usable_rule")


class TestOptimization(ConfigCase):
    def test_valid_passes(self):
        validate_config(self.config)

    def test_missing_fields(self):
        for key in ("max_edits_per_candidate", "max_changed_chars",
                    "allow_full_rewrite"):
            with self.subTest(missing=key):
                cfg = copy.deepcopy(self.config)
                del cfg["optimization"][key]
                self.assert_rejected(cfg, "optimization")

    def test_int_fields_reject_non_positive_and_non_int(self):
        for key in ("max_edits_per_candidate", "max_changed_chars"):
            for bad in (0, -1, True, 1.5, "4", None):
                with self.subTest(key=key, bad=bad):
                    cfg = copy.deepcopy(self.config)
                    cfg["optimization"][key] = bad
                    self.assert_rejected(cfg, f"optimization.{key}")

    def test_allow_full_rewrite_must_be_bool(self):
        for bad in (0, 1, "true", None, ["yes"]):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["optimization"]["allow_full_rewrite"] = bad
                self.assert_rejected(cfg, "optimization.allow_full_rewrite")


class TestAnalysis(ConfigCase):
    def test_reflect_on_success_must_be_bool(self):
        for bad in (0, 1, "false", None, []):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["analysis"]["reflect_on_success"] = bad
                self.assert_rejected(cfg, "analysis.reflect_on_success")

    def test_bool_accepted(self):
        for good in (True, False):
            cfg = copy.deepcopy(self.config)
            cfg["analysis"]["reflect_on_success"] = good
            validate_config(cfg)


class TestGate(ConfigCase):
    def test_coverage_range(self):
        for good in (0, 0.5, 1):
            cfg = copy.deepcopy(self.config)
            cfg["gate"]["min_scored_coverage"] = good
            validate_config(cfg)
        for bad in (-0.1, 1.1, True, "0.9", None):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["gate"]["min_scored_coverage"] = bad
                self.assert_rejected(cfg, "gate.min_scored_coverage")

    def test_delta_is_number(self):
        for good in (0, 0.0, 0.05, -0.02):
            cfg = copy.deepcopy(self.config)
            cfg["gate"]["min_availability_delta"] = good
            validate_config(cfg)
        for bad in (True, "0.0", None):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["gate"]["min_availability_delta"] = bad
                self.assert_rejected(cfg, "gate.min_availability_delta")

    def test_net_wins_non_negative_int(self):
        for good in (0, 1, 5):
            cfg = copy.deepcopy(self.config)
            cfg["gate"]["min_paired_net_wins"] = good
            validate_config(cfg)
        for bad in (-1, True, 1.5, "1", None):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["gate"]["min_paired_net_wins"] = bad
                self.assert_rejected(cfg, "gate.min_paired_net_wins")

    def test_block_on_infra_failure_must_be_bool(self):
        for bad in (0, 1, "true", None):
            with self.subTest(bad=bad):
                cfg = copy.deepcopy(self.config)
                cfg["gate"]["block_on_infra_failure"] = bad
                self.assert_rejected(cfg, "gate.block_on_infra_failure")


if __name__ == "__main__":
    unittest.main()
