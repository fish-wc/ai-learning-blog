"""propose 多视角确定性辅助脚本测试（roll_lens_models / pack_propose_briefs）：

- 模型指派：同 seed 同结果、恰好一个强模型、覆盖全部视角；
- 简报装配：命中簇/归因记录过滤、规则原文切片、消融简报不含规则原文。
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

ROLL = SKILL_ROOT / "scripts" / "roll_lens_models.py"
PACK = SKILL_ROOT / "scripts" / "pack_propose_briefs.py"


def run(script: Path, *args: str) -> dict:
    proc = subprocess.run([sys.executable, "-I", str(script), *args],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"{script.name} exit={proc.returncode}\n"
                             f"stdout: {proc.stdout}\nstderr: {proc.stderr}")
    return json.loads(proc.stdout)


class TestRollLensModels(unittest.TestCase):
    def test_same_seed_same_assignment(self):
        a = run(ROLL, "--seed", "7")
        b = run(ROLL, "--seed", "7")
        self.assertEqual(a["assignments"], b["assignments"])
        self.assertEqual(a["strong_lens"], b["strong_lens"])
        self.assertEqual(a["seed_source"], "provided")

    def test_exactly_one_strong(self):
        out = run(ROLL, "--seed", "42")
        strong = [k for k, v in out["assignments"].items()
                  if v["model"] == "strong"]
        self.assertEqual(strong, [out["strong_lens"]])
        self.assertEqual(len(out["assignments"]), 5)

    def test_rolled_seed_recorded(self):
        out = run(ROLL)
        self.assertEqual(out["seed_source"], "rolled")
        self.assertGreater(out["seed"], 0)


class TestPackProposeBriefs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-lens-"))
        self.skill = self.tmp / "skill"
        (self.skill / "references").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text(
            "# demo\n\n## 3.0 边界\n\n规则 A 行。\n规则 B 行。\n规则 C 行。\n",
            encoding="utf-8")
        (self.skill / "references" / "matrix.md").write_text(
            "# matrix\n\n| 温度调节 | 空调 | 无 |\n", encoding="utf-8")
        self.evidence = {
            "clusters": [{
                "cluster_id": "P1", "layer": "tool", "key": "边界缺陷",
                "case_ids": ["case-001"], "summary": "边界处理失当",
                "failure_nature": "rule_incomplete",
                "recommended_actions": ["fix_rule"],
                "section_mapping": {"status": "mapped", "refs": [{
                    "skill": "demo", "path": "SKILL.md", "title": "3.0 边界",
                    "line": 3, "relation": "incomplete", "confidence": "high",
                    "evidence_refs": ["case-001#trajectory"]}], "reason": ""},
            }, {
                "cluster_id": "P2", "layer": "evaluator", "key": "评测误伤",
                "case_ids": ["case-002"], "summary": "合规被判 0",
                "section_mapping": {"status": "unknown", "refs": [],
                                    "reason": ""},
            }],
            "cases": [],
        }
        self.evidence_path = self.tmp / "evidence_set.json"
        self.evidence_path.write_text(
            json.dumps(self.evidence, ensure_ascii=False), encoding="utf-8")
        self.attr = {
            "recs": {
                "case-001": {"case_id": "case-001",
                             "primary_category": "业务问题",
                             "root_cause": "矩阵行缺项", "rule_coverage": "缺",
                             "evidence_quote": "q1", "confidence": "high",
                             "skill_scope": "demo", "escape": None,
                             "evidence_sources": ["trajectory"]},
                "case-002": {"case_id": "case-002",
                             "primary_category": "评测器问题",
                             "root_cause": "合规误伤", "rule_coverage": "已覆盖",
                             "evidence_quote": "q2", "confidence": "high",
                             "skill_scope": "demo", "escape": None,
                             "evidence_sources": ["trajectory"]},
                "case-999": {"case_id": "case-999",
                             "primary_category": "环境问题",
                             "root_cause": "无关", "rule_coverage": "",
                             "evidence_quote": "q3", "confidence": "low",
                             "skill_scope": "demo", "escape": None,
                             "evidence_sources": ["trajectory"]},
            }
        }
        self.attr_path = self.tmp / "attr.json"
        self.attr_path.write_text(json.dumps(self.attr, ensure_ascii=False),
                                  encoding="utf-8")
        self.out = self.tmp / "briefs"

    def pack(self, *args: str) -> dict:
        return run(PACK, str(self.evidence_path), "--skill-root", str(self.skill),
                   "--out", str(self.out), "--attr", str(self.attr_path),
                   *args)

    def test_pack_selects_clusters_and_recs(self):
        index = self.pack("--cluster-ids", "P1",
                          "--extra-file", "references/matrix.md")
        self.assertEqual(index["clusters"], ["P1"])
        self.assertEqual(index["attr_record_count"], 1)  # case-999/002 被过滤
        brief = (self.out / "brief-rule-text.md").read_text(encoding="utf-8")
        self.assertIn("case-001", brief)
        self.assertNotIn("case-999", brief)
        self.assertIn("温度调节", brief)  # extra-file 整文件并入
        self.assertIn("规则 B 行。", brief)  # 切片含锚点周边原文

    def test_ablation_brief_has_no_rule_text(self):
        self.pack()
        ablation = (self.out / "brief-attribution-only.md").read_text(
            encoding="utf-8")
        self.assertIn("矩阵行缺项", ablation)  # 归因在
        self.assertNotIn("规则 B 行。", ablation)  # 规则原文不在
        self.assertIn("消融", ablation)

    def test_all_lenses_written(self):
        self.pack()
        names = sorted(p.name for p in self.out.glob("brief-*.md"))
        self.assertEqual(names, ["brief-adversarial.md",
                                 "brief-attribution-only.md",
                                 "brief-consistency.md",
                                 "brief-failure-chain.md",
                                 "brief-history.md",
                                 "brief-rule-text.md"])


if __name__ == "__main__":
    unittest.main()
