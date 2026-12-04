"""门禁判定纯函数与拒绝记录测试（精简方案 v0.12 §4 步骤 6/7）。

三类机器 action：accept / reject / blocked。
- hard_checks：证据 / 环境完整性，任何一项不过只能 blocked（不伪造业务结论）；
- accept_checks：候选只有在 selection 上严格改善当前版本才被保留（非劣不够）；
- holdout 不参与候选生成：holdout_regressed=true 时业务结论为 reject；
- rejections.jsonl 追加幂等（同语义内容去重）——拒绝也是反馈。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.gate import (accept_checks, append_rejection,  # noqa: E402
                               build_rejection_record, decide, hard_checks,
                               paired_net_wins)

GATE_CFG = H.base_config(Path("/tmp/unused"))["gate"]


class TestPairedNetWins(unittest.TestCase):
    def test_net_wins(self):
        self.assertEqual(paired_net_wins(
            {"wins": 15, "losses": 9, "ties": 3, "unknown": 1}), 6)
        self.assertEqual(paired_net_wins(
            {"wins": 9, "losses": 15, "ties": 0, "unknown": 0}), -6)


class TestHardChecks(unittest.TestCase):
    def test_all_pass_default(self):
        ok, failed = hard_checks(H.gate_facts(), GATE_CFG)
        self.assertTrue(ok, msg=str(failed))
        self.assertEqual(failed, [])

    def test_binding_not_verified(self):
        ok, failed = hard_checks(H.gate_facts(binding_verified=False), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("binding_verified", failed)

    def test_lint_failed(self):
        ok, failed = hard_checks(H.gate_facts(lint_passed=False), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("lint_passed", failed)

    def test_infra_failed_blocked_by_default(self):
        ok, failed = hard_checks(H.gate_facts(infra_failed=True), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("infra_ok", failed)

    def test_infra_failed_tolerated_when_not_blocking(self):
        cfg = dict(GATE_CFG, block_on_infra_failure=False)
        ok, _ = hard_checks(H.gate_facts(infra_failed=True), cfg)
        self.assertTrue(ok)

    def test_coverage_below_threshold(self):
        ok, failed = hard_checks(H.gate_facts(scored_coverage=0.5), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("scored_coverage", failed)

    def test_coverage_at_threshold_passes(self):
        ok, _ = hard_checks(
            H.gate_facts(scored_coverage=GATE_CFG["min_scored_coverage"]),
            GATE_CFG)
        self.assertTrue(ok)


class TestAcceptChecks(unittest.TestCase):
    def improving(self, **kw):
        base = {"availability_delta": 0.05,
                "paired_counts": {"wins": 15, "losses": 9, "ties": 3, "unknown": 1}}
        base.update(kw)
        return H.gate_facts(**base)

    def test_strict_improvement_passes(self):
        ok, failed = accept_checks(self.improving(), GATE_CFG)
        self.assertTrue(ok, msg=str(failed))

    def test_zero_delta_not_improvement(self):
        """v0.12：非劣（delta=0）不是改善，候选不得被保留。"""
        ok, failed = accept_checks(H.gate_facts(availability_delta=0.0), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("availability_improved", failed)

    def test_delta_below_configured_threshold(self):
        cfg = dict(GATE_CFG, min_availability_delta=0.1)
        ok, failed = accept_checks(self.improving(), cfg)
        self.assertFalse(ok)
        self.assertIn("availability_delta_threshold", failed)

    def test_negative_delta_fails(self):
        ok, failed = accept_checks(
            H.gate_facts(availability_delta=-0.02), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("availability_improved", failed)

    def test_net_wins_below_threshold(self):
        facts = self.improving(
            paired_counts={"wins": 12, "losses": 12, "ties": 3, "unknown": 1})
        ok, failed = accept_checks(facts, GATE_CFG)  # min_paired_net_wins=1
        self.assertFalse(ok)
        self.assertIn("paired_net_wins", failed)

    def test_holdout_regressed_fails(self):
        ok, failed = accept_checks(self.improving(holdout_regressed=True), GATE_CFG)
        self.assertFalse(ok)
        self.assertIn("holdout_non_regression", failed)

    def test_holdout_not_run_is_not_regression(self):
        ok, failed = accept_checks(self.improving(holdout_regressed=None), GATE_CFG)
        self.assertTrue(ok, msg=str(failed))


class TestDecide(unittest.TestCase):
    def improving(self, **kw):
        base = {"availability_delta": 0.05,
                "paired_counts": {"wins": 15, "losses": 9, "ties": 3, "unknown": 1}}
        base.update(kw)
        return H.gate_facts(**base)

    def test_hard_failure_blocked(self):
        action, detail = decide(H.gate_facts(binding_verified=False), GATE_CFG)
        self.assertEqual(action, "blocked")
        self.assertIn("binding_verified",
                      detail["hard_checks"]["failed_checks"])

    def test_blocked_takes_precedence_over_improvement(self):
        """证据不完整 + 指标改善：仍然 blocked，不出业务结论。"""
        action, _ = decide(self.improving(scored_coverage=0.1), GATE_CFG)
        self.assertEqual(action, "blocked")

    def test_strict_improvement_accept(self):
        action, detail = decide(self.improving(), GATE_CFG)
        self.assertEqual(action, "accept")
        self.assertTrue(detail["hard_checks"]["result"])
        self.assertTrue(detail["accept_checks"]["result"])

    def test_equal_case_reject_not_blocked(self):
        """证据完整但未改善（delta=0）：业务结论 reject，不是 blocked。"""
        action, detail = decide(H.gate_facts(availability_delta=0.0), GATE_CFG)
        self.assertEqual(action, "reject")
        self.assertTrue(detail["hard_checks"]["result"])
        self.assertFalse(detail["accept_checks"]["result"])
        self.assertIn("availability_improved",
                      detail["accept_checks"]["failed_checks"])

    def test_holdout_regressed_reject_even_when_improving(self):
        action, detail = decide(self.improving(holdout_regressed=True), GATE_CFG)
        self.assertEqual(action, "reject")
        self.assertIn("holdout", detail["reason"])

    def test_negative_delta_reject(self):
        action, _ = decide(H.gate_facts(availability_delta=-0.02), GATE_CFG)
        self.assertEqual(action, "reject")


class TestRejectionsAppend(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-rejections-"))

    def _record(self, **kw):
        state = {"run_id": "run-20261019-0001"}
        decision = {
            "candidate_id": "cand-0001",
            "candidate_skill_hash": "sha256:" + "c" * 64,
            "action": "reject",
            "reason": "证据完整但未改善当前版本，业务结论为拒绝",
            "availability_delta": 0.0,
            "paired_counts": {"wins": 12, "losses": 12, "ties": 3, "unknown": 1},
            "scored_coverage": 0.95,
            "holdout_regressed": False,
            "evidence_refs": ["case-001#evaluator-reasoning"],
        }
        decision.update(kw)
        return build_rejection_record(state, decision)

    def test_append_and_semantic_dedupe(self):
        record = self._record()
        self.assertEqual(append_rejection(self.tmp, record), "written")
        # decided_at 是易变字段：语义相同的不同时间戳追加必须去重
        dup = dict(record, decided_at="2099-01-01T00:00:00+00:00")
        self.assertEqual(append_rejection(self.tmp, dup), "skipped_identical")
        lines = (self.tmp / "rejections.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)

    def test_different_candidate_appends(self):
        self.assertEqual(append_rejection(self.tmp, self._record()), "written")
        self.assertEqual(
            append_rejection(self.tmp, self._record(candidate_id="cand-0002")),
            "written")
        lines = (self.tmp / "rejections.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        ids = {json.loads(l)["candidate_id"] for l in lines}
        self.assertEqual(ids, {"cand-0001", "cand-0002"})

    def test_record_shape(self):
        record = self._record()
        self.assertEqual(record["gate_action"], "reject")
        self.assertEqual(record["gate_decision_ref"], "gate_decision.json")
        self.assertEqual(record["schema_version"], "1.0.0")
        self.assertIn("run_id", record)


if __name__ == "__main__":
    unittest.main()
