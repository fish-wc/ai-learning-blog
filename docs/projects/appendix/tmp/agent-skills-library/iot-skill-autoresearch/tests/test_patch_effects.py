"""补丁信号辅助脚本单测：prefilter_patch_effect / aggregate_patch_effect（确定性部分）。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"


def run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPTS / script), *args],
        capture_output=True, text=True)


def write_case(root: Path, cid: str, score, *, fault_phrase: bool = False,
               agent_output: str = "") -> None:
    d = root / "cases" / cid
    d.mkdir(parents=True, exist_ok=True)
    if score is not None or fault_phrase:
        why = "小爱出现了点问题，请稍后再试。" if fault_phrase else "正常评分理由"
        (d / "eval_result.json").write_text(json.dumps({
            "case_id": cid,
            "result": {"final_score": score,
                       "criteria": {"X": {"score": score, "explanation": why}}},
        }, ensure_ascii=False), encoding="utf-8")
    (d / "trajectory.json").write_text(json.dumps(
        {"session_id": "s", "agent_output": agent_output, "trajectory": [{}]},
        ensure_ascii=False), encoding="utf-8")


class TestPrefilterPatchEffect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base, self.cand = self.root / "base", self.root / "cand"
        # A：靶点 fixed（无环境信号）→ 进 LLM
        write_case(self.base, "caseA", 0.0, agent_output="正常失败收尾")
        write_case(self.cand, "caseA", 3.0, agent_output="修复收尾")
        # B：靶点 fixed 但基线侧故障话术 → 自动 env_fixed
        write_case(self.base, "caseB", 0.0, fault_phrase=True)
        write_case(self.cand, "caseB", 3.0)
        # C：非靶点 regressed 且候选侧故障话术 → 自动 env_harm
        write_case(self.base, "caseC", 3.0)
        write_case(self.cand, "caseC", 1.0, fault_phrase=True)
        # D：非靶点 regressed 无环境信号 → 进 LLM
        write_case(self.base, "caseD", 3.0)
        write_case(self.cand, "caseD", 1.0)
        # E：非靶点 fixed（默认不进分析集，--include-fixed-all 才进）
        write_case(self.base, "caseE", 0.0)
        write_case(self.cand, "caseE", 3.0)
        # F：靶点 still_fail → 进 LLM（判 miss/ineffective）
        write_case(self.base, "caseF", 0.0)
        write_case(self.cand, "caseF", 1.0)
        self.proposal = {
            "run_id": "run-20261130-0001", "candidate_id": "cand-0001",
            "evidence_refs": ["P1-cluster", "caseA#evaluator-reasoning"],
            "edits": [
                {"edit_id": "edit-0001", "target_file": "SKILL.md",
                 "evidence_refs": ["caseB", "caseF"]},
            ],
        }
        self.prop_path = self.root / "edit_proposal.json"
        self.prop_path.write_text(
            json.dumps(self.proposal, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_tier1_set_flips_and_env_autolabel(self):
        out = self.root / "prefilter.json"
        proc = run("prefilter_patch_effect.py", str(self.base), str(self.cand),
                   "--proposal", str(self.prop_path), "--out", str(out),
                   "--tier1-only")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = {r["case_id"]: r for r in json.loads(out.read_text())}
        # Tier1 收窄：分析集 = 靶点(A/B/F) ∪ 回归(C/D)；E 为非靶点修复例不进
        self.assertEqual(set(rows), {"caseA", "caseB", "caseC", "caseD", "caseF"})
        self.assertEqual(rows["caseA"]["flip"], "fixed")
        self.assertEqual(rows["caseA"]["verdict"], "pass")  # 无环境信号 → LLM
        self.assertEqual(rows["caseB"]["auto_label"], "env_fixed")
        self.assertEqual(rows["caseC"]["auto_label"], "env_harm")
        self.assertEqual(rows["caseD"]["verdict"], "pass")
        self.assertEqual(rows["caseF"]["flip"], "still_fail")
        self.assertTrue(rows["caseF"]["is_target"])
        self.assertFalse(rows["caseC"]["is_target"])

    def test_default_includes_fixed_all(self):
        out = self.root / "prefilter.json"
        proc = run("prefilter_patch_effect.py", str(self.base), str(self.cand),
                   "--proposal", str(self.prop_path), "--out", str(out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = {r["case_id"]: r for r in json.loads(out.read_text())}
        # 默认含全部修复例（机制溢出受益例只有全量模式能覆盖）
        self.assertIn("caseE", rows)
        self.assertEqual(rows["caseE"]["flip"], "fixed")


class TestAggregatePatchEffect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cases = self.root / "cases"
        self.cases.mkdir()
        self.out = self.root / "out"
        self.proposal = {
            "run_id": "run-20261130-0001", "candidate_id": "cand-0001",
            "evidence_refs": [],
            "edits": [
                {"edit_id": "edit-0001", "target_file": "SKILL.md",
                 "hypothesis": "H1", "evidence_refs": ["t1"]},
                {"edit_id": "edit-0002", "target_file": "SKILL.md",
                 "hypothesis": "H2", "evidence_refs": ["t2"]},
                {"edit_id": "edit-0003", "target_file": "SKILL.md",
                 "hypothesis": "H3", "evidence_refs": ["t3"]},
                {"edit_id": "edit-0004", "target_file": "SKILL.md",
                 "hypothesis": "H4", "evidence_refs": ["t4"]},
                {"edit_id": "edit-0005", "target_file": "SKILL.md",
                 "hypothesis": "H5", "evidence_refs": ["t5"]},
                {"edit_id": "edit-0006", "target_file": "SKILL.md",
                 "hypothesis": "H6", "evidence_refs": ["t6"]},
            ],
        }
        self.prop_path = self.root / "edit_proposal.json"
        self.prop_path.write_text(
            json.dumps(self.proposal, ensure_ascii=False), encoding="utf-8")
        # 初筛：t5 被 env 自动标注（env_fixed），其余 pass；t1..t4 有 LLM 判决
        prefilter = [
            {"case_id": f"t{i}", "flip": "fixed", "verdict": "pass",
             "signal": "-", "auto_label": "", "is_target": True}
            for i in (1, 2, 3, 4, 6)
        ] + [{"case_id": "t5", "flip": "fixed", "verdict": "env",
              "signal": "fault_phrase:eval_record", "auto_label": "env_fixed",
              "is_target": True}]
        self.pre_path = self.root / "prefilter.json"
        self.pre_path.write_text(
            json.dumps(prefilter, ensure_ascii=False), encoding="utf-8")

        def llm(cid, effect, edit_ids, flip="fixed"):
            (self.cases / f"{cid}.json").write_text(json.dumps({
                "case_id": cid, "flip": flip, "patch_effect": effect,
                "edit_ids": edit_ids, "mechanism_fired": True,
                "mechanism_evidence": "…", "cause": "…", "baseline_cause": "…",
                "evidence_quote": "…", "confidence": "high", "escape": None,
            }, ensure_ascii=False), encoding="utf-8")

        llm("t1", "patch_fixed", ["edit-0001"])            # keep
        llm("t2", "patch_fixed", ["edit-0002"])            # keep_with_rework（下一行补 miss）
        llm("t2b", "patch_miss", ["edit-0002"], flip="still_fail")
        llm("t3", "patch_miss", ["edit-0003"], flip="still_fail")  # revert（未生效）
        llm("t4", "patch_harm", ["edit-0004"], flip="regressed")   # revert（致害）
        # t5：初筛 env_fixed → edit-0005 reconsider（经提案映射）
        # t6：edit-0006 无判决 → 但它是 pass 初筛，缺 LLM 产物应告警
        # （t6 不写产物，验证 warnings）

    def tearDown(self):
        self.tmp.cleanup()

    def test_decision_table_and_ledger(self):
        ledger = self.root / "patch_ledger.jsonl"
        proc = run("aggregate_patch_effect.py", str(self.cases),
                   str(self.pre_path), str(self.prop_path), str(self.out),
                   "--ledger", str(ledger))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads((self.out / "patch_effects.json").read_text())
        dec = out["edit_decisions"]
        self.assertEqual(dec["edit-0001"]["decision"], "keep")
        self.assertEqual(dec["edit-0002"]["decision"], "keep_with_rework")
        self.assertEqual(dec["edit-0003"]["decision"], "revert")
        self.assertEqual(dec["edit-0004"]["decision"], "revert")
        self.assertEqual(dec["edit-0005"]["decision"], "reconsider")
        self.assertEqual(dec["edit-0006"]["decision"], "unverified")
        # 初筛 env 记录经提案映射挂上 edit-0005
        self.assertEqual(dec["edit-0005"]["implicated_cases"], ["t5"])
        # 缺 LLM 产物进告警
        self.assertTrue(any("t6" in w for w in out["summary"]["warnings"]))
        # 台账逐 edit 追加
        lines = [json.loads(x) for x in
                 ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(len(lines), 6)
        self.assertEqual({l["edit_id"] for l in lines},
                         {f"edit-000{i}" for i in range(1, 7)})
        revert_lines = [l for l in lines if l["decision"] == "revert"]
        self.assertTrue(all("revert" in l["next_action"] for l in revert_lines))

    def test_bad_enum_reported_not_fatal(self):
        (self.cases / "t1.json").write_text(json.dumps({
            "case_id": "t1", "flip": "fixed", "patch_effect": "随便编的",
            "edit_ids": [], "confidence": "high",
        }, ensure_ascii=False), encoding="utf-8")
        proc = run("aggregate_patch_effect.py", str(self.cases),
                   str(self.pre_path), str(self.prop_path), str(self.out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads((self.out / "patch_effects.json").read_text())
        self.assertTrue(any("patch_effect 非法" in w
                            for w in out["summary"]["warnings"]))


if __name__ == "__main__":
    unittest.main()
