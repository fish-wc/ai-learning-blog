"""CLI 端到端测试（bin/ar，精简方案 v0.12 最小闭环）：

幂等恢复、非法迁移、门禁/holdout/暂存/发布 fail-closed 的对外表面。
阶段 3/4/5 已是正式命令：TestFullLoop 走真实链路
create → snapshot → analyze → propose → compile → compare → gate →
compare → holdout → stage → promote --apply（/tmp 夹具技能，不触碰真实技能）；
TestStagePromote / TestHoldoutCommand 用手写产物夹具做守卫级测试。
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.lib.hashing import sha256_canonical_json  # noqa: E402
from autoresearch.lib.lock import FileLock  # noqa: E402
from autoresearch.propose import recompute_budget  # noqa: E402
from autoresearch.runctl import RunControl  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"

# 模拟未来阶段命令走完的合法链路（状态机表驱动的测试性迁移）
CHAIN_TO_CANDIDATE_READY = ["analyze", "propose", "compile"]

# 严格改善当前版本的门禁事实（accept 形态）
IMPROVING = {
    "availability_delta": 0.05,
    "paired_counts": {"wins": 15, "losses": 9, "ties": 3, "unknown": 1},
}

# TestFullLoop 的夹具技能：lint 要求 SKILL.md frontmatter 带 name
LOOP_SKILL_MD = """---
name: iot-demo
description: full-loop demo skill
---

# demo skill

## 路由规则

按用户意图路由到对应工具。

## 高危动作确认

高危动作需要先确认。
"""
LOOP_ROUTING_MD = "# routing\n\n按意图路由。\n"


def _tool_call(cid, name, args):
    return {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "…"},
        {"type": "toolCall", "id": cid, "name": name, "arguments": args}]}


def _tool_result(cid, name, is_error=False):
    return {"role": "toolResult", "toolCallId": cid, "toolName": name,
            "content": "…", "isError": is_error}


def _final_reply(text="已完成"):
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


class CliTestCase(unittest.TestCase):
    SKILL_MD = "# demo skill\n"
    ROUTING_MD = "# routing\n"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-cli-"))
        self.config_path = H.write_config(
            self.tmp, H.base_config(self.tmp, skill_md=self.SKILL_MD,
                                    routing_md=self.ROUTING_MD))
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

    def prepare_candidate_ready(self):
        self.create_and_snapshot()
        self.drive(*CHAIN_TO_CANDIDATE_READY)
        self.assertEqual(self.state(), "candidate_ready")

    def gate(self, facts, expect=0):
        facts_path = H.write_facts(self.tmp, facts)
        return self.ar("gate", "--run", str(self.run_dir),
                       "--facts", str(facts_path), expect=expect)

    def gate_accept(self):
        self.gate(H.gate_facts(**IMPROVING))
        self.assertEqual(self.state(), "gated")

    def decision(self) -> dict:
        return json.loads((self.run_dir / "gate_decision.json").read_text(
            encoding="utf-8"))

    def candidate_dir(self, candidate_id="cand-0001") -> Path:
        return self.run_dir / "candidates" / candidate_id

    def write_holdout_decision(self, candidate_hash, action="confirmed",
                               candidate_id="cand-0001"):
        cand_dir = self.candidate_dir(candidate_id)
        cand_dir.mkdir(parents=True, exist_ok=True)
        decision = H.holdout_decision(candidate_skill_hash=candidate_hash,
                                      action=action)
        (cand_dir / "holdout_decision.json").write_text(
            json.dumps(decision, ensure_ascii=False, indent=2),
            encoding="utf-8")

    def write_compare(self, candidate_id="cand-0001", **overrides):
        cand_dir = self.candidate_dir(candidate_id)
        cand_dir.mkdir(parents=True, exist_ok=True)
        compare = H.compare_result(candidate_id=candidate_id, **overrides)
        name = f"compare_{compare['split']}.json"
        (cand_dir / name).write_text(
            json.dumps(compare, ensure_ascii=False, indent=2),
            encoding="utf-8")
        return compare

    def prepare_holdout_confirmed(self, candidate_hash="sha256:" + "c" * 64):
        """facts 门禁 accept + 手写 holdout_decision → drive holdout。"""
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(candidate_skill_hash=candidate_hash,
                               **IMPROVING))
        self.assertEqual(self.state(), "gated")
        self.write_holdout_decision(candidate_hash)
        self.drive("holdout")
        self.assertEqual(self.state(), "holdout_confirmed")

    def plant_candidate_copy(self, candidate_id="cand-0001"):
        """把当前生效技能复制为候选目录（聚合哈希 == live_skill）。"""
        skill_root = self.tmp / "iot-demo"
        cand_dir = self.candidate_dir(candidate_id) / "skill"
        cand_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill_root / "SKILL.md", cand_dir / "SKILL.md")
        (cand_dir / "references").mkdir(exist_ok=True)
        shutil.copy2(skill_root / "references" / "routing.md",
                     cand_dir / "references" / "routing.md")
        return cand_dir

    def prepare_staged(self):
        """候选目录 == live 内容（哈希对齐 best/live），一路推进到 staged。"""
        self.create_and_snapshot()
        self.drive(*CHAIN_TO_CANDIDATE_READY)
        live_hash = self.load_state()["live_skill"]["skill_hash"]
        self.plant_candidate_copy()
        self.gate(H.gate_facts(candidate_skill_hash=live_hash, **IMPROVING))
        self.write_holdout_decision(live_hash)
        self.drive("holdout")
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "staged")
        return live_hash


class TestRunCreate(CliTestCase):
    def test_create_idempotent_and_conflict(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.assertEqual(self.state(), "created")
        # 同配置同 run_id → 幂等跳过
        proc = self.ar("run", "create", "--config", str(self.config_path),
                       "--run-id", RUN_ID, expect=0)
        self.assertIn("幂等跳过", proc.stdout)
        # 同 run_id 不同配置 → exit 2
        config = H.base_config(self.tmp)
        config["gate"]["min_scored_coverage"] = 0.8
        H.write_config(self.tmp, config)
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=2)

    def test_invalid_config_exit_2(self):
        config = H.base_config(self.tmp)
        config["gate"]["min_scored_coverage"] = 1.5
        bad = H.write_config(self.tmp, config, "bad.json")
        self.ar("run", "create", "--config", str(bad), expect=2)

    def test_run_show_and_events_read_only(self):
        self.create_and_snapshot()
        proc = self.ar("run", "show", "--run", str(self.run_dir), expect=0)
        shown = json.loads(proc.stdout)
        self.assertEqual(shown["state"], "baseline_frozen")
        self.assertEqual(shown["target_skill"]["name"], "iot-demo")
        # current / live 已冻结为基线，best 仍为空（尚无候选通过门禁）
        self.assertIsNotNone(shown["current_skill"]["skill_hash"])
        self.assertIsNotNone(shown["live_skill"]["skill_hash"])
        self.assertIsNone(shown["best_skill"])
        self.assertEqual(self.state(), "baseline_frozen")  # 只读不改状态
        proc = self.ar("run", "events", "--run", str(self.run_dir), expect=0)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2)  # create + snapshot
        self.assertEqual([json.loads(l)["event"] for l in lines],
                         ["run_create", "snapshot"])


class TestSnapshot(CliTestCase):
    def test_snapshot_and_wrong_state_replay(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)
        self.assertEqual(self.state(), "baseline_frozen")
        state = self.load_state()
        self.assertEqual(state["current_skill"]["source"], "baseline")
        self.assertIsNotNone(state["live_skill"]["skill_hash"])
        self.assertIsNone(state["best_skill"])
        # 已在 baseline_frozen，重复 snapshot 是非法迁移 → exit 3
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=3)

    def test_split_overlap_exit_2(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        manifest = H.split_manifest()
        manifest["splits"]["holdout"]["case_ids"].append("case-001")
        bad = H.write_split_manifest(self.tmp, manifest)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(bad), expect=2)


class TestCommandArgs(CliTestCase):
    """阶段 3/4/5 正式命令的参数契约：缺参数 / 互斥参数由 argparse fail-closed。"""

    def test_propose_requires_draft(self):
        self.create_and_snapshot()
        self.drive("analyze")
        self.ar("propose", "--run", str(self.run_dir), expect=2)

    def test_compile_requires_candidate(self):
        self.create_and_snapshot()
        self.drive("analyze", "propose")
        self.ar("compile", "--run", str(self.run_dir), expect=2)

    def test_gate_requires_exactly_one_facts_source(self):
        self.prepare_candidate_ready()
        self.ar("gate", "--run", str(self.run_dir), expect=2)
        facts = H.write_facts(self.tmp, H.gate_facts())
        self.ar("gate", "--run", str(self.run_dir), "--facts", str(facts),
                "--candidate", "cand-0001", expect=2)

    def test_compare_rejects_unknown_split(self):
        self.prepare_candidate_ready()
        self.ar("compare", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--split", "analysis", "--baseline-eval", "/tmp/x",
                "--candidate-eval", "/tmp/y", expect=2)

    def test_holdout_requires_candidate(self):
        self.ar("holdout", "--run", str(self.run_dir), expect=2)


class TestGate(CliTestCase):
    def test_gate_wrong_state_exit_3(self):
        self.create_and_snapshot()
        facts = H.write_facts(self.tmp, H.gate_facts())
        self.ar("gate", "--run", str(self.run_dir), "--facts", str(facts),
                expect=3)

    def test_facts_schema_invalid_exit_2(self):
        self.prepare_candidate_ready()
        facts = H.gate_facts()
        facts.pop("paired_counts")
        self.gate(facts, expect=2)
        self.assertEqual(self.state(), "candidate_ready")

    def test_candidate_hash_not_sha256_ref_exit_2(self):
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(candidate_skill_hash="not-a-hash"), expect=2)

    def test_derived_mode_missing_compare_exit_2(self):
        """派生模式需要 compare_selection.json 产物（先 compare 后 gate）。"""
        self.prepare_candidate_ready()
        proc = self.ar("gate", "--run", str(self.run_dir),
                       "--candidate", "cand-0001", expect=2)
        self.assertIn("compare", proc.stderr)
        self.assertEqual(self.state(), "candidate_ready")

    def test_accept_idempotent_rerun_and_tamper_detection(self):
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(**IMPROVING))
        decision = self.decision()
        self.assertEqual(decision["action"], "accept")
        self.assertTrue(decision["hard_checks"]["result"])
        self.assertTrue(decision["accept_checks"]["result"])
        self.assertEqual(decision["candidate_id"], "cand-0001")
        self.assertEqual(decision["thresholds_used"]["min_scored_coverage"], 0.9)
        # 夹具默认 holdout_regressed=False → accept 理由带 holdout 非退化
        self.assertFalse(decision["holdout_regressed"])
        self.assertIn("holdout 非退化", decision["reason"])

        # 幂等重跑：同事实同决策 → skipped_identical，不重复迁移
        proc = self.gate(H.gate_facts(**IMPROVING))
        self.assertIn("skipped_identical", proc.stdout)
        self.assertEqual(self.state(), "gated")

        # 篡改正式决策 → 语义哈希不一致 → exit 2（禁止覆盖）
        decision["availability_delta"] = 99
        (self.run_dir / "gate_decision.json").write_text(
            json.dumps(decision, ensure_ascii=False), encoding="utf-8")
        self.gate(H.gate_facts(**IMPROVING), expect=2)

    def test_gated_refuses_different_decision(self):
        """已 gated 后换一份事实重判 → 决策冲突 exit 2，不改写不重判。"""
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(**IMPROVING))
        other = H.gate_facts(availability_delta=0.2,
                             paired_counts={"wins": 20, "losses": 5,
                                            "ties": 3, "unknown": 0})
        self.gate(other, expect=2)
        self.assertEqual(self.state(), "gated")

    def test_reject_flow_writes_rejections_jsonl(self):
        self.prepare_candidate_ready()
        proc = self.gate(H.gate_facts(availability_delta=0.0), expect=1)
        self.assertIn("reject", proc.stdout)
        self.assertEqual(self.state(), "rejected")
        decision = self.decision()
        self.assertEqual(decision["action"], "reject")
        path = self.run_dir / "rejections.jsonl"
        self.assertTrue(path.exists())
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["candidate_id"], "cand-0001")
        self.assertEqual(record["gate_action"], "reject")
        self.assertEqual(record["gate_decision_ref"], "gate_decision.json")
        # rejected 是终态：gate 不可重跑
        self.gate(H.gate_facts(availability_delta=0.0), expect=3)

    def test_holdout_regressed_reject(self):
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(holdout_regressed=True, **IMPROVING), expect=1)
        self.assertEqual(self.state(), "rejected")
        self.assertIn("holdout", self.decision()["reason"])

    def test_accept_with_holdout_pending_reason(self):
        """holdout 未运行（null）时 accept = 具备 holdout 资格（待确认）。"""
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(holdout_regressed=None, **IMPROVING))
        decision = self.decision()
        self.assertEqual(decision["action"], "accept")
        self.assertIsNone(decision["holdout_regressed"])
        self.assertIn("holdout 待确认", decision["reason"])

    def test_blocked_flow_and_resume(self):
        self.prepare_candidate_ready()
        proc = self.gate(H.gate_facts(binding_verified=False), expect=2)
        self.assertIn("blocked", proc.stdout)
        self.assertEqual(self.state(), "blocked")
        decision = self.decision()
        self.assertEqual(decision["action"], "blocked")
        self.assertFalse(decision["hard_checks"]["result"])
        # 不写拒绝记录（blocked 不是业务结论）
        self.assertFalse((self.run_dir / "rejections.jsonl").exists())
        # blocked 状态下 gate → exit 3；resume 回 candidate_ready
        self.gate(H.gate_facts(**IMPROVING), expect=3)
        self.drive("resume")
        self.assertEqual(self.state(), "candidate_ready")
        # 正式决策禁止覆盖：重判前必须先人工归档旧决策
        self.gate(H.gate_facts(**IMPROVING), expect=2)
        archived = self.run_dir / "gate_decision.blocked.archived.json"
        (self.run_dir / "gate_decision.json").rename(archived)
        self.gate(H.gate_facts(**IMPROVING))
        self.assertEqual(self.state(), "gated")
        self.assertEqual(self.decision()["action"], "accept")

    def test_infra_failed_blocked_when_config_blocks(self):
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(infra_failed=True, **IMPROVING), expect=2)
        self.assertEqual(self.state(), "blocked")


class TestHoldoutCommand(CliTestCase):
    """holdout 判定：gated + accept 后消费 compare_holdout.json。"""

    def prepare_gated(self, candidate_hash="sha256:" + "c" * 64):
        self.prepare_candidate_ready()
        self.gate(H.gate_facts(candidate_skill_hash=candidate_hash,
                               **IMPROVING))
        self.assertEqual(self.state(), "gated")

    def test_holdout_wrong_state_exit_3(self):
        self.prepare_candidate_ready()
        self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                "cand-0001", expect=3)

    def test_holdout_missing_compare_exit_2(self):
        self.prepare_gated()
        proc = self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                       "cand-0001", expect=2)
        self.assertIn("compare_holdout.json", proc.stderr)
        self.assertEqual(self.state(), "gated")

    def test_holdout_gate_candidate_mismatch_exit_2(self):
        self.prepare_gated()
        self.write_compare()
        self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                "cand-9999", expect=2)
        self.assertEqual(self.state(), "gated")

    def test_holdout_confirmed(self):
        self.prepare_gated()
        self.write_compare()  # 默认 holdout_regressed=False
        self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                "cand-0001", expect=0)
        self.assertEqual(self.state(), "holdout_confirmed")
        decision = json.loads(
            (self.candidate_dir() / "holdout_decision.json").read_text(
                encoding="utf-8"))
        self.assertEqual(decision["action"], "confirmed")
        self.assertEqual(decision["compare_ref"], "compare_holdout.json")
        self.assertEqual(decision["candidate_skill_hash"], "sha256:" + "c" * 64)
        # 确认不是业务拒绝：不写拒绝记录
        self.assertFalse((self.run_dir / "rejections.jsonl").exists())

        # 幂等重跑：同一 compare 产物 → skipped_identical，不重复迁移
        proc = self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                       "cand-0001", expect=0)
        self.assertIn("skipped_identical", proc.stdout)
        self.assertEqual(self.state(), "holdout_confirmed")

    def test_holdout_regressed_rejected(self):
        self.prepare_gated()
        self.write_compare(holdout_regressed=True,
                           availability_delta=-0.5,
                           paired_counts={"wins": 0, "losses": 1,
                                          "ties": 0, "unknown": 0})
        proc = self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                       "cand-0001", expect=1)
        self.assertIn("regressed", proc.stdout)
        self.assertEqual(self.state(), "rejected")
        decision = json.loads(
            (self.candidate_dir() / "holdout_decision.json").read_text(
                encoding="utf-8"))
        self.assertEqual(decision["action"], "regressed")
        # 拒绝也是反馈：rejections.jsonl 指向 holdout 判定而非门禁决策
        lines = (self.run_dir / "rejections.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["gate_action"], "regressed")
        self.assertEqual(record["gate_decision_ref"],
                         "candidates/cand-0001/holdout_decision.json")
        self.assertTrue(record["holdout_regressed"])
        # rejected 是终态：holdout 不可重跑
        self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                "cand-0001", expect=3)

    def test_holdout_hard_check_fails_exit_2(self):
        """绑定未验证 / 证据不完整：不出业务结论、不写判定、不迁移。"""
        self.prepare_gated()
        self.write_compare(binding={"verified": False, "proof_ref": None,
                                    "proof_candidate_hash": None})
        self.ar("holdout", "--run", str(self.run_dir), "--candidate",
                "cand-0001", expect=2)
        self.assertEqual(self.state(), "gated")
        self.assertFalse((self.candidate_dir() / "holdout_decision.json")
                         .exists())
        self.assertFalse((self.run_dir / "rejections.jsonl").exists())


class TestStagePromote(CliTestCase):
    def test_stage_wrong_state_exit_3(self):
        self.prepare_candidate_ready()
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=3)

    def test_gated_not_staged_or_promoted(self):
        """v0.12：gated 只是 holdout 资格，stage/promote 必须先 holdout 确认。"""
        self.prepare_candidate_ready()
        self.gate_accept()
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=3)
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--approval", "apr-0001", expect=3)

    def test_promote_requires_staged(self):
        self.prepare_holdout_confirmed()
        # holdout_confirmed 但尚未 staged
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--approval", "apr-0001",
                "--expected-current-hash",
                self.load_state()["live_skill"]["skill_hash"], expect=3)

    def test_stage_candidate_mismatch_exit_2(self):
        self.prepare_holdout_confirmed()
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-9999",
                expect=2)
        self.assertEqual(self.state(), "holdout_confirmed")  # 契约失败不迁移

    def test_stage_updates_best_not_live(self):
        candidate_hash = "sha256:" + "c" * 64
        self.prepare_holdout_confirmed(candidate_hash)
        before = self.load_state()
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "staged")
        state = self.load_state()
        self.assertEqual(state["best_skill"],
                         {"candidate_id": "cand-0001",
                          "skill_hash": candidate_hash})
        # current / best / live 三者分离：best 更新不代表生效
        self.assertEqual(state["current_skill"], before["current_skill"])
        self.assertEqual(state["live_skill"], before["live_skill"])
        record = json.loads(
            (self.run_dir / "staging" / "cand-0001" / "stage_record.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["gate_action"], "accept")
        self.assertEqual(record["holdout_action"], "confirmed")
        self.assertEqual(record["candidate_skill_hash"], candidate_hash)

    def test_promote_guards_block_and_resume(self):
        live_hash = self.prepare_staged()

        # 缺 --apply → blocked
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=2)
        self.assertEqual(self.state(), "blocked")
        # blocked 状态下 promote → exit 3；resume 回 staged
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=3)
        self.drive("resume")
        self.assertEqual(self.state(), "staged")

        # 缺 approval → blocked
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--expected-current-hash", live_hash, expect=2)
        self.assertEqual(self.state(), "blocked")
        self.drive("resume")

        # 当前生效哈希漂移 → blocked
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", "sha256:" + "0" * 64, expect=2)
        self.assertEqual(self.state(), "blocked")
        self.drive("resume")

        # 磁盘漂移（技能目录被改，与 live_skill 不一致）→ blocked
        skill_md = self.tmp / "iot-demo" / "SKILL.md"
        original = skill_md.read_text(encoding="utf-8")
        skill_md.write_text(original + "\n漂移\n", encoding="utf-8")
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=2)
        self.assertEqual(self.state(), "blocked")
        skill_md.write_text(original, encoding="utf-8")
        self.drive("resume")

        # 共享环境锁被占用 → blocked（锁不可用 fail-closed）
        lock_path = self.tmp / "runs" / "locks" / "iot-preview.lock"
        with FileLock(lock_path, holder="another-run"):
            self.ar("promote", "--run", str(self.run_dir),
                    "--candidate", "cand-0001", "--apply",
                    "--approval", "apr-0001",
                    "--expected-current-hash", live_hash, expect=2)
        self.assertEqual(self.state(), "blocked")
        self.drive("resume")

        # 非 best 候选 → blocked
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-9999",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=2)
        self.assertEqual(self.state(), "blocked")
        self.drive("resume")
        self.assertEqual(self.state(), "staged")

    def test_promote_apply_happy_with_planted_candidate(self):
        """候选目录 == live 内容时真实写入是内容不变的全流程演练。"""
        live_hash = self.prepare_staged()
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=0)
        self.assertEqual(self.state(), "promoted")
        receipt = json.loads(
            (self.run_dir / "staging" / "cand-0001" / "promotion_receipt.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(receipt["mode"], "applied")
        self.assertTrue(receipt["applied"])
        self.assertEqual(receipt["approval_id"], "apr-0001")
        self.assertEqual(receipt["expected_current_hash"], live_hash)
        self.assertEqual(receipt["actual_current_hash"], live_hash)
        self.assertEqual(receipt["candidate_skill_hash"], live_hash)
        self.assertEqual(receipt["backup_ref"], "staging/cand-0001/backup")
        self.assertEqual(receipt["rollback_pointer"]["previous_live_hash"],
                         live_hash)
        # 备份落盘且内容 == 发布前 live
        backup = self.run_dir / "staging" / "cand-0001" / "backup"
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"),
                         self.SKILL_MD)
        # live 哈希值不变（候选 == live 内容），但已走完整 applied 流程
        final = self.load_state()
        self.assertEqual(final["live_skill"]["skill_hash"], live_hash)
        self.assertEqual(final["best_skill"]["candidate_id"], "cand-0001")
        # 终态关闭：promote / stage 均拒绝
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=3)


class TestFullLoop(CliTestCase):
    """真实链路端到端：propose → compile → compare → gate → holdout →
    stage → promote --apply（/tmp 夹具技能；评测导出与绑定证明均为合成夹具，
    不做真实发布 / 远程评测）。"""

    SKILL_MD = LOOP_SKILL_MD
    ROUTING_MD = LOOP_ROUTING_MD

    def export(self, specs, name):
        return H.write_eval_export(self.tmp, specs, name=name)

    def analysis_specs(self):
        return [
            H.eval_case_spec("case-001", score=4, trajectory=[_final_reply()]),
            H.eval_case_spec(
                "case-002", score=2,
                reasoning="高危动作前未向用户确认",
                trajectory=[_tool_call("c1", "xiaoai_web_call", "{}"),
                            _tool_result("c1", "xiaoai_web_call"),
                            _final_reply()]),
            H.eval_case_spec("case-003", score=1, reasoning="",
                             trajectory=[_final_reply()]),
        ]

    def analysis_draft(self, pack):
        sec = next(s for s in pack["skill_sections"]
                   if s["title"] == "高危动作确认")
        section_ref = {"skill": sec["skill"], "path": sec["path"],
                       "title": sec["title"], "line": sec["line"],
                       "relation": "missing_or_incomplete_rule",
                       "confidence": "medium",
                       "evidence_refs": ["case-002#evaluator-reasoning"]}
        mapping = {"status": "mapped", "refs": [section_ref], "reason": ""}
        return {
            "schema_version": "1.0.0", "run_id": RUN_ID,
            "created_by": "test-agent",
            "created_at": "2026-10-20T00:00:00+00:00",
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

    def proposal_draft(self):
        evidence = json.loads(
            (self.run_dir / "analysis" / "evidence_set.json").read_text(
                encoding="utf-8"))
        parent = self.load_state()["current_skill"]["skill_hash"]
        edits = [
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
        draft = {
            "schema_version": "1.0.0", "run_id": RUN_ID,
            "created_by": "test-agent",
            "created_at": "2026-10-20T01:00:00+00:00",
            "candidate_id": "cand-0001",
            "target_skill": "iot-demo",
            "parent_skill_hash": parent,
            "edits": edits,
            "budget": recompute_budget(edits),
            "evidence_refs": ["pat-0001"],
            "analysis_input_hash": evidence["analysis_input_hash"],
            "upstream": {},
        }
        draft["proposal_hash"] = sha256_canonical_json(draft)
        return draft

    def reach_candidate_ready(self):
        """create → snapshot → analyze prepare/collect → propose → compile。"""
        self.create_and_snapshot()
        root = self.export(self.analysis_specs(), "eval-analysis")
        self.ar("analyze", "prepare", "--run", str(self.run_dir),
                "--eval-dir", str(root), expect=0)
        pack = json.loads(
            (self.run_dir / "analysis" / "evidence_pack.json").read_text(
                encoding="utf-8"))
        draft_path = H.write_json(self.tmp, self.analysis_draft(pack),
                                  "analysis_draft.json")
        self.ar("analyze", "collect", "--run", str(self.run_dir),
                "--draft", str(draft_path), expect=0)
        self.assertEqual(self.state(), "evidence_ready")

        proposal_path = H.write_json(self.tmp, self.proposal_draft(),
                                     "edit_proposal.json")
        self.ar("propose", "--run", str(self.run_dir),
                "--draft", str(proposal_path), expect=0)
        self.assertEqual(self.state(), "proposal_ready")

        self.ar("compile", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "candidate_ready")
        record = json.loads(
            (self.candidate_dir() / "compile_record.json").read_text(
                encoding="utf-8"))
        return record["candidate_skill_hash"]

    def compare(self, split, baseline_specs, candidate_specs, candidate_hash,
                expect=0):
        baseline = self.export(baseline_specs, f"eval-{split}-base")
        candidate = self.export(candidate_specs, f"eval-{split}-cand")
        proof = H.write_json(self.tmp,
                             {"candidate_skill_hash": candidate_hash},
                             f"binding-{split}.json")
        return self.ar("compare", "--run", str(self.run_dir),
                       "--candidate", "cand-0001", "--split", split,
                       "--baseline-eval", str(baseline),
                       "--candidate-eval", str(candidate),
                       "--binding-proof", str(proof), expect=expect)

    def reach_gated(self):
        candidate_hash = self.reach_candidate_ready()
        # selection：基线不可用 → 候选可用，2 个 win
        self.compare("selection",
                     [H.eval_case_spec("case-101", score=2),
                      H.eval_case_spec("case-102", score=2)],
                     [H.eval_case_spec("case-101", score=4),
                      H.eval_case_spec("case-102", score=4)],
                     candidate_hash)
        compare = json.loads(
            (self.candidate_dir() / "compare_selection.json").read_text(
                encoding="utf-8"))
        self.assertEqual(compare["paired_counts"]["wins"], 2)
        self.assertAlmostEqual(compare["availability_delta"], 1.0)
        self.assertTrue(compare["prescreen"]["eligible_for_holdout"])

        self.ar("gate", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "gated")
        return candidate_hash

    def test_full_loop_to_promoted(self):
        candidate_hash = self.reach_gated()

        # compare --split holdout：平局（非退化）
        self.compare("holdout",
                     [H.eval_case_spec("case-201", score=4)],
                     [H.eval_case_spec("case-201", score=4)],
                     candidate_hash)
        compare = json.loads(
            (self.candidate_dir() / "compare_holdout.json").read_text(
                encoding="utf-8"))
        self.assertFalse(compare["holdout_regressed"])

        self.ar("holdout", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "holdout_confirmed")

        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=0)
        self.assertEqual(self.state(), "staged")
        self.assertEqual(self.load_state()["best_skill"]["skill_hash"],
                         candidate_hash)

        live_hash = self.load_state()["live_skill"]["skill_hash"]
        self.assertNotEqual(candidate_hash, live_hash)  # 候选确实有修改
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash", live_hash, expect=0)
        self.assertEqual(self.state(), "promoted")

        # 真实写入：当前生效技能文件已被候选内容更新
        skill_md = (self.tmp / "iot-demo" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertIn("确认前必须向用户复述动作与后果。", skill_md)
        routing = (self.tmp / "iot-demo" / "references" / "routing.md").read_text(
            encoding="utf-8")
        self.assertIn("设备控制意图优先路由到控制工具。", routing)

        # 可回滚：备份 == 发布前内容；receipt 是 applied 形态
        backup = self.run_dir / "staging" / "cand-0001" / "backup"
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"),
                         self.SKILL_MD)
        self.assertEqual(
            (backup / "references" / "routing.md").read_text(encoding="utf-8"),
            self.ROUTING_MD)
        receipt = json.loads(
            (self.run_dir / "staging" / "cand-0001" / "promotion_receipt.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(receipt["mode"], "applied")
        self.assertTrue(receipt["applied"])
        self.assertEqual(receipt["candidate_skill_hash"], candidate_hash)
        self.assertEqual(receipt["rollback_pointer"]["previous_live_hash"],
                         live_hash)

        # live_skill 切换到候选；current（比较基线）不变
        final = self.load_state()
        self.assertEqual(final["live_skill"]["skill_hash"], candidate_hash)
        self.assertNotEqual(final["current_skill"]["skill_hash"], candidate_hash)

        # 事件链完整（v0.12 最小闭环 9 步）
        proc = self.ar("run", "events", "--run", str(self.run_dir), expect=0)
        events = [json.loads(l)["event"]
                  for l in proc.stdout.strip().splitlines()]
        self.assertEqual(events, ["run_create", "snapshot", "analyze", "propose",
                                  "compile", "gate", "holdout", "stage",
                                  "promote"])

    def test_full_loop_holdout_regression_rejected(self):
        """holdout 明确退化 → 业务拒绝（exit 1）→ rejected 终态 + 拒绝记录。"""
        candidate_hash = self.reach_gated()

        # holdout：基线可用 → 候选不可用（loss + 负 delta）
        self.compare("holdout",
                     [H.eval_case_spec("case-201", score=4)],
                     [H.eval_case_spec("case-201", score=1)],
                     candidate_hash)
        compare = json.loads(
            (self.candidate_dir() / "compare_holdout.json").read_text(
                encoding="utf-8"))
        self.assertTrue(compare["holdout_regressed"])

        self.ar("holdout", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=1)
        self.assertEqual(self.state(), "rejected")
        lines = (self.run_dir / "rejections.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        record = json.loads(lines[0])
        self.assertEqual(record["gate_action"], "regressed")
        self.assertTrue(record["holdout_regressed"])
        # rejected 终态：stage / promote 全部拒绝
        self.ar("stage", "--run", str(self.run_dir), "--candidate", "cand-0001",
                expect=3)
        self.ar("promote", "--run", str(self.run_dir), "--candidate", "cand-0001",
                "--apply", "--approval", "apr-0001",
                "--expected-current-hash",
                self.load_state()["live_skill"]["skill_hash"], expect=3)
        # 当前生效技能未被触碰
        skill_md = (self.tmp / "iot-demo" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertEqual(skill_md, self.SKILL_MD)


if __name__ == "__main__":
    unittest.main()
