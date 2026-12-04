"""runctl 状态机测试（精简方案 v0.12 12 态最小闭环）：

非法迁移、通配事件、resume、事件序号连续性（验收：fail-closed）。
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
from autoresearch.lib.events import EventLogError, load_events  # noqa: E402
from autoresearch.runctl import (ContractError, RunControl, TransitionError,  # noqa: E402
                                 create_run)

ACTOR = "test@0"


class RunCtlTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-runctl-"))
        self.config_path = H.write_config(self.tmp, H.base_config(self.tmp))
        self.run_dir, result = create_run(self.config_path, run_id="run-20261019-0001")
        assert result == "created"
        self.rc = RunControl(self.run_dir)

    def state(self) -> str:
        return self.rc.load_state()["state"]


class TestCreateRun(RunCtlTestCase):
    def test_create_lands_at_created(self):
        self.assertEqual(self.state(), "created")
        self.assertEqual(len(self.rc.load_events()), 1)
        state = self.rc.load_state()
        self.assertEqual(state["target_skill"]["name"], "iot-demo")
        self.assertIsNone(state["current_skill"])
        self.assertIsNone(state["best_skill"])
        self.assertIsNone(state["live_skill"])
        self.assertEqual(state["upstream"], {})

    def test_idempotent_create_same_config(self):
        _, result = create_run(self.config_path, run_id="run-20261019-0001")
        self.assertEqual(result, "skipped_identical")

    def test_create_same_id_different_config_refused(self):
        config = H.base_config(self.tmp)
        config["gate"]["min_scored_coverage"] = 0.8
        H.write_config(self.tmp, config)
        with self.assertRaises(ContractError):
            create_run(self.config_path, run_id="run-20261019-0001")

    def test_invalid_config_refused_before_side_effects(self):
        config = H.base_config(self.tmp)
        config["gate"]["min_scored_coverage"] = 1.5
        path = H.write_config(self.tmp, config, "bad.json")
        with self.assertRaises(ContractError):
            create_run(path)

    def test_unknown_usable_rule_refused(self):
        config = H.base_config(self.tmp)
        config["metrics"]["usable_rule"] = "score_gt_3"
        path = H.write_config(self.tmp, config, "bad2.json")
        with self.assertRaises(ContractError):
            create_run(path)


class TestTransitions(RunCtlTestCase):
    def test_illegal_transition_refused(self):
        with self.assertRaises(TransitionError):
            self.rc.transition("propose", actor=ACTOR)  # created 不接受 propose
        self.assertEqual(self.state(), "created")

    def test_from_state_guard(self):
        with self.assertRaises(TransitionError):
            self.rc.transition("snapshot", actor=ACTOR,
                               from_state="baseline_frozen")

    def test_block_and_resume_roundtrip(self):
        self.rc.transition("block", actor=ACTOR, detail={"reason": "证据缺失"})
        self.assertEqual(self.state(), "blocked")
        # blocked 不能接受其他业务事件，只能 resume
        with self.assertRaises(TransitionError):
            self.rc.transition("gate_reject", actor=ACTOR)
        with self.assertRaises(TransitionError):
            self.rc.transition("gate", actor=ACTOR)
        self.rc.transition("resume", actor=ACTOR)
        self.assertEqual(self.state(), "created")
        self.assertIsNone(self.rc.load_state()["blocking"])

    def test_terminal_state_is_closed(self):
        self.rc.transition("cancel", actor=ACTOR)
        self.assertEqual(self.state(), "cancelled")
        with self.assertRaises(TransitionError):
            self.rc.transition("block", actor=ACTOR)
        with self.assertRaises(TransitionError):
            self.rc.transition("resume", actor=ACTOR)

    def test_full_chain_to_promoted(self):
        chain = [
            ("snapshot", "baseline_frozen"),
            ("analyze", "evidence_ready"),
            ("propose", "proposal_ready"),
            ("compile", "candidate_ready"),
            ("gate", "gated"),
            ("holdout", "holdout_confirmed"),
            ("stage", "staged"),
            ("promote", "promoted"),
        ]
        for event, expected in chain:
            self.rc.transition(event, actor=ACTOR)
            self.assertEqual(self.state(), expected, msg=f"事件 {event} 后状态不符")
        # 终态关闭
        with self.assertRaises(TransitionError):
            self.rc.transition("stage", actor=ACTOR)

    def test_gate_reject_path(self):
        for event in ("snapshot", "analyze", "propose", "compile"):
            self.rc.transition(event, actor=ACTOR)
        self.rc.transition("gate_reject", actor=ACTOR)
        self.assertEqual(self.state(), "rejected")
        with self.assertRaises(TransitionError):
            self.rc.transition("resume", actor=ACTOR)

    def test_holdout_reject_path_from_gated(self):
        """holdout 明确退化：gated --gate_reject→ rejected（terminal）。"""
        for event in ("snapshot", "analyze", "propose", "compile", "gate"):
            self.rc.transition(event, actor=ACTOR)
        self.assertEqual(self.state(), "gated")
        # gated 不接受 stage（必须先 holdout 确认）
        with self.assertRaises(TransitionError):
            self.rc.transition("stage", actor=ACTOR)
        self.rc.transition("gate_reject", actor=ACTOR)
        self.assertEqual(self.state(), "rejected")
        with self.assertRaises(TransitionError):
            self.rc.transition("holdout", actor=ACTOR)

    def test_resume_only_from_blocked(self):
        with self.assertRaises(TransitionError):
            self.rc.transition("resume", actor=ACTOR)


class TestEventLogIntegrity(RunCtlTestCase):
    def test_event_seq_gap_is_contract_error(self):
        # create(1) + block(2) + resume(3)，删掉中间一条制造序号断号 1,3
        self.rc.transition("block", actor=ACTOR, detail={"reason": "test"})
        self.rc.transition("resume", actor=ACTOR)
        events_path = self.run_dir / "events.jsonl"
        lines = events_path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        events_path.write_text("\n".join(lines[:1]) + "\n" + "\n".join(lines[2:]) + "\n",
                               encoding="utf-8")
        with self.assertRaises(EventLogError):
            load_events(events_path)

    def test_event_seq_mismatch_refuses_transition(self):
        state = json.loads((self.run_dir / "run_state.json").read_text(encoding="utf-8"))
        state["event_seq"] = 99
        (self.run_dir / "run_state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ContractError):
            self.rc.transition("block", actor=ACTOR)


if __name__ == "__main__":
    unittest.main()
