"""evidence.py 语义一致性校验（P2-1）定点测试：

schema 通过 ≠ 语义一致。validate_evidence_set_semantics 在写入前与
后续阶段读取时重复执行，覆盖：计数一致性、簇成员双向一致、证据引用
可解析、章节映射命中冻结清单、上游与归一化产物对账。
"""

import copy
import json
import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from autoresearch.evidence import validate_evidence_set_semantics  # noqa: E402
from autoresearch.lib.artifacts import semantic_hash  # noqa: E402
from autoresearch.runctl import ContractError  # noqa: E402

GOLDEN = SKILL_ROOT / "tests" / "golden" / "evidence_set" / "valid.json"


def _valid():
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


class TestEvidenceSetSemantics(unittest.TestCase):
    def test_golden_valid_passes(self):
        validate_evidence_set_semantics(
            _valid(), expected_skill_names={"iot-demo"})

    def test_duplicate_case_id_rejected(self):
        ev = _valid()
        ev["cases"].append(copy.deepcopy(ev["cases"][0]))
        ev["summary"]["case_count"] = 3
        with self.assertRaisesRegex(ContractError, "重复"):
            validate_evidence_set_semantics(ev)

    def test_duplicate_cluster_id_rejected(self):
        ev = _valid()
        ev["clusters"].append(copy.deepcopy(ev["clusters"][0]))
        ev["summary"]["cluster_count"] = 2
        with self.assertRaisesRegex(ContractError, "重复"):
            validate_evidence_set_semantics(ev)

    def test_case_count_mismatch_rejected(self):
        ev = _valid()
        ev["summary"]["case_count"] = 999
        with self.assertRaisesRegex(ContractError, "case_count"):
            validate_evidence_set_semantics(ev)

    def test_cluster_count_mismatch_rejected(self):
        ev = _valid()
        ev["summary"]["cluster_count"] = 7
        with self.assertRaisesRegex(ContractError, "cluster_count"):
            validate_evidence_set_semantics(ev)

    def test_unknown_count_mismatch_rejected(self):
        ev = _valid()
        ev["summary"]["unknown_count"] = 1
        with self.assertRaisesRegex(ContractError, "unknown_count"):
            validate_evidence_set_semantics(ev)

    def test_layer_summary_sum_mismatch_rejected(self):
        ev = _valid()
        ev["layer_summary"]["tool"] = 3
        with self.assertRaisesRegex(ContractError, "layer_summary"):
            validate_evidence_set_semantics(ev)

    def test_per_layer_count_mismatch_rejected(self):
        ev = _valid()
        # case-002 是 tool；改成 none 后 layer_summary 未同步
        ev["cases"][1]["layer"] = "none"
        with self.assertRaisesRegex(ContractError, "layer_summary"):
            validate_evidence_set_semantics(ev)

    def test_eligible_count_mismatch_rejected(self):
        ev = _valid()
        ev["summary"]["eligible_for_reflection_count"] = 2
        with self.assertRaisesRegex(ContractError, "eligible_for_reflection"):
            validate_evidence_set_semantics(ev)

    def test_failing_count_mismatch_rejected(self):
        ev = _valid()
        ev["summary"]["failing_count"] = 2
        with self.assertRaisesRegex(ContractError, "failing_count"):
            validate_evidence_set_semantics(ev)

    def test_cluster_case_count_mismatch_rejected(self):
        ev = _valid()
        ev["clusters"][0]["case_count"] = 5
        with self.assertRaisesRegex(ContractError, "case_count"):
            validate_evidence_set_semantics(ev)

    def test_cluster_scored_count_mismatch_rejected(self):
        ev = _valid()
        ev["clusters"][0]["scored_count"] = 0
        with self.assertRaisesRegex(ContractError, "scored_count"):
            validate_evidence_set_semantics(ev)

    def test_cluster_unknown_case_rejected(self):
        ev = _valid()
        ev["clusters"][0]["case_ids"] = ["does-not-exist"]
        with self.assertRaisesRegex(ContractError, "不存在的用例"):
            validate_evidence_set_semantics(ev)

    def test_cluster_membership_bidirectional_rejected(self):
        ev = _valid()
        # 簇包含 case-002，但 case-002.pattern_ids 不含该簇
        ev["cases"][1]["pattern_ids"] = []
        with self.assertRaisesRegex(ContractError, "双向"):
            validate_evidence_set_semantics(ev)

    def test_ineligible_member_rejected(self):
        ev = _valid()
        # case-001（eligible=false）被塞进簇（计数同步保持一致）
        ev["clusters"][0]["case_ids"] = ["case-001", "case-002"]
        ev["clusters"][0]["case_count"] = 2
        ev["clusters"][0]["scored_count"] = 2
        ev["clusters"][0]["mean_score"] = 3.0
        ev["cases"][0]["pattern_ids"] = ["pat-0001"]
        with self.assertRaisesRegex(ContractError, "eligible"):
            validate_evidence_set_semantics(ev)

    def test_none_layer_member_rejected(self):
        ev = _valid()
        # case-002 层次改成 none 但仍在簇内（layer_summary 同步改掉避免先撞计数）
        ev["cases"][1]["layer"] = "none"
        ev["layer_summary"]["tool"] = 0
        ev["layer_summary"]["none"] = 2
        ev["summary"]["failing_count"] = 0
        with self.assertRaisesRegex(ContractError, "正式失败"):
            validate_evidence_set_semantics(ev)

    def test_formal_failure_missing_cluster_rejected(self):
        ev = _valid()
        # case-002 是正式失败用例但不在任何簇
        ev["clusters"] = []
        ev["cases"][1]["pattern_ids"] = []
        ev["summary"]["cluster_count"] = 0
        with self.assertRaisesRegex(ContractError, "失败用例"):
            validate_evidence_set_semantics(ev)

    def test_dangling_evidence_ref_rejected(self):
        ev = _valid()
        ev["cases"][1]["defects"][0]["evidence_refs"] = ["case-999#x"]
        with self.assertRaisesRegex(ContractError, "引用"):
            validate_evidence_set_semantics(ev)

    def test_section_mapping_must_hit_frozen_inventory(self):
        ev = _valid()
        ev["clusters"][0]["section_mapping"]["refs"][0]["line"] = 999
        with self.assertRaisesRegex(ContractError, "章节"):
            validate_evidence_set_semantics(ev)

    def test_normalized_ref_hash_reconciled(self):
        ev = _valid()
        normalized = {
            "run_id": ev["run_id"],
            "evaluator": ev["evaluator"],
            "created_at": "2026-10-20T00:00:00+00:00",
            "upstream": {"eval_dir_hash": ev["upstream"]["eval_dir_hash"]},
            "cases": [],
        }
        ev["upstream"]["normalized_eval_hash"] = semantic_hash(normalized)
        validate_evidence_set_semantics(ev, normalized=normalized)
        # 哈希对不上 → 拒绝
        ev2 = _valid()
        with self.assertRaisesRegex(ContractError, "normalized"):
            validate_evidence_set_semantics(ev2, normalized=normalized)
        # run_id 不一致 → 拒绝（哈希先对齐，隔离 run_id 检查）
        ev3 = _valid()
        ev3["run_id"] = "run-20261019-9999"
        normalized3 = dict(normalized, run_id="run-20261019-0000")
        ev3["upstream"]["normalized_eval_hash"] = semantic_hash(normalized3)
        with self.assertRaisesRegex(ContractError, "run_id"):
            validate_evidence_set_semantics(ev3, normalized=normalized3)

    def test_upstream_skill_keys_must_match_expected(self):
        ev = _valid()
        with self.assertRaisesRegex(ContractError, "技能"):
            validate_evidence_set_semantics(
                ev, expected_skill_names={"iot-demo", "iot-other"})
        ev2 = _valid()
        ev2["upstream"]["skill_hashes"] = {}
        with self.assertRaisesRegex(ContractError, "技能"):
            validate_evidence_set_semantics(
                ev2, expected_skill_names={"iot-demo"})


if __name__ == "__main__":
    unittest.main()
