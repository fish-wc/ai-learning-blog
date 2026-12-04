"""normalize.py 纯解析库测试（精简方案 v0.12）：

- parse_failed 确定性规范化：接受 / 拒绝值逐一固定；
- evaluator 严格取自配置：禁止回退第一个 criterion；
- 文件缺失 / JSON 损坏 / 读取失败三类质量标记；
- 空目录 fail-closed：ContractError，不写产物；
- 样例目录可重复解析（同目录语义哈希幂等）；缺失 / 失败不崩溃；
- usable 由 usable_rule 驱动，未知规则 fail-closed；
- 切分符合性如实记录（拦截是调用方职责：analyze prepare 的严格 analysis 门禁）。

注意：v0.12 起不再有独立 `bin/ar normalize` 命令——归一化由
analyze prepare 内部调用（CLI 层面的切分门禁见 test_analyze.py）。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.lib.artifacts import semantic_hash  # noqa: E402
from autoresearch.lib.schema import SchemaError, validate  # noqa: E402
from autoresearch.normalize import (  # noqa: E402
    FLAG_INVALID_EVAL_RESULT, FLAG_INVALID_PARSE_FAILED,
    FLAG_MISSING_EVALUATOR, normalize_eval_dir, normalize_parse_failed,
    require_evaluator_name, usable_threshold)
from autoresearch.runctl import ContractError, load_schema  # noqa: E402

RUN_ID = "run-20261019-0001"
EVALUATOR = "eval-demo"


def _norm(root, **kw):
    kw.setdefault("usable_rule", "score_gte_3")
    kw.setdefault("run_id", RUN_ID)
    kw.setdefault("evaluator", EVALUATOR)
    return normalize_eval_dir(root, **kw)


class TestUsableThreshold(unittest.TestCase):
    def test_score_gte_rule(self):
        self.assertEqual(usable_threshold("score_gte_3"), 3.0)
        self.assertEqual(usable_threshold("score_gte_4.5"), 4.5)

    def test_unknown_rule_fails_closed(self):
        for bad in ("gte_3", "score_gte", "score_gt_3", "", 3, None):
            with self.assertRaises(ContractError, msg=f"rule={bad!r}"):
                usable_threshold(bad)


class TestParseFailedNormalization(unittest.TestCase):
    """真实样本使用 0/1；schema 保持 ["boolean","null"]，适配层确定性转换。"""

    def test_accepted_false_values(self):
        for value in (False, 0, "0", "false", "FALSE", " False ", "false\n"):
            with self.subTest(value=value):
                self.assertEqual(normalize_parse_failed(value), (False, None))

    def test_accepted_true_values(self):
        for value in (True, 1, "1", "true", "TRUE", " True ", "true\t"):
            with self.subTest(value=value):
                self.assertEqual(normalize_parse_failed(value), (True, None))

    def test_none_and_missing(self):
        self.assertEqual(normalize_parse_failed(None), (None, None))

    def test_bool_not_confused_with_int(self):
        # Python bool 是 int 子类：False 必须先命中 bool 分支，不得走 int==0
        self.assertIs(normalize_parse_failed(False)[0], False)
        self.assertIs(normalize_parse_failed(True)[0], True)

    def test_rejected_values_flagged(self):
        for value in (2, -1, "yes", "no", "2", "", "null", [], {}, 0.5):
            with self.subTest(value=value):
                parsed, flag = normalize_parse_failed(value)
                self.assertIsNone(parsed)
                self.assertEqual(flag, FLAG_INVALID_PARSE_FAILED)

    def test_real_format_fixture_int_zero_passes_schema(self):
        tmp = Path(tempfile.mkdtemp(prefix="ar-pf-"))
        root = H.write_eval_export(tmp, [
            H.eval_case_spec("case-int", parse_failed=0),
            H.eval_case_spec("case-int1", parse_failed=1),
            H.eval_case_spec("case-str", parse_failed="false"),
        ])
        artifact = _norm(root)  # 内部含正式 schema 校验
        cases = {c["case_id"]: c for c in artifact["cases"]}
        self.assertIs(cases["case-int"]["parse_failed"], False)
        self.assertIs(cases["case-int1"]["parse_failed"], True)
        self.assertIs(cases["case-str"]["parse_failed"], False)
        for c in cases.values():
            self.assertNotIn(FLAG_INVALID_PARSE_FAILED, c["quality"]["flags"])

    def test_invalid_value_flagged_with_bounded_digest(self):
        tmp = Path(tempfile.mkdtemp(prefix="ar-pf-bad-"))
        root = H.write_eval_export(tmp, [
            H.eval_case_spec("case-bad", parse_failed="sometimes")])
        artifact = _norm(root)
        case = artifact["cases"][0]
        self.assertIsNone(case["parse_failed"])
        self.assertIn(FLAG_INVALID_PARSE_FAILED, case["quality"]["flags"])
        digest = case["quality"]["error_digests"][FLAG_INVALID_PARSE_FAILED]
        self.assertLessEqual(len(digest), 120)
        self.assertEqual(
            artifact["summary"]["quality_flags"][FLAG_INVALID_PARSE_FAILED], 1)

    def test_schema_rejects_raw_int_parse_failed(self):
        # 契约未放宽：直接把 int 塞进产物必须被 schema 拒绝
        tmp = Path(tempfile.mkdtemp(prefix="ar-pf-schema-"))
        root = H.write_eval_export(tmp, [H.eval_case_spec("case-001")])
        artifact = _norm(root)
        artifact["cases"][0]["parse_failed"] = 0
        with self.assertRaises(SchemaError):
            validate(artifact, load_schema("normalized_eval.schema.json"))


class TestEvaluatorSelection(unittest.TestCase):
    """evaluator 严格按配置，绝不回退第一个 criterion。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-evalsel-"))

    def test_configured_evaluator_wins_over_first_criterion(self):
        # criteria 中“错误评测器”排在第一个：next(iter(criteria)) 会选错
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec(
                "case-001",
                extra_evaluators={"aaa-wrong": {"explanation": json.dumps(
                    {"data": {"outputs": {"reasoning": "错误评测器理由"}}})}}),
        ])
        artifact = _norm(root)
        case = artifact["cases"][0]
        self.assertEqual(case["evaluator"], EVALUATOR)
        self.assertEqual(case["reasoning"], "评分理由-case-001")
        self.assertTrue(case["scored"])
        self.assertNotIn(FLAG_MISSING_EVALUATOR, case["quality"]["flags"])
        self.assertEqual(artifact["evaluator"], EVALUATOR)
        self.assertEqual(artifact["observed_evaluators"], [EVALUATOR])

    def test_missing_configured_evaluator_is_hard_quality_error(self):
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-001", score=5, evaluator=None,
                             extra_evaluators={"other-eval": {"explanation": "{}"}}),
        ])
        artifact = _norm(root)
        case = artifact["cases"][0]
        # 有分数但无法归因到配置评测器：不计分、不可用（fail-closed）
        self.assertIn(FLAG_MISSING_EVALUATOR, case["quality"]["flags"])
        self.assertIsNone(case["evaluator"])
        self.assertFalse(case["scored"])
        self.assertFalse(case["usable"])
        self.assertIn("other-eval",
                      case["quality"]["error_digests"][FLAG_MISSING_EVALUATOR])
        summary = artifact["summary"]
        self.assertEqual(summary["scored_count"], 0)
        self.assertEqual(summary["usable_count"], 0)
        self.assertEqual(summary["quality_flags"][FLAG_MISSING_EVALUATOR], 1)

    def test_evaluator_name_validation(self):
        for bad in ("", "   ", None, 3, ["x"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ContractError):
                    require_evaluator_name(bad)
        self.assertEqual(require_evaluator_name(" eval-x "), "eval-x")

    def test_normalize_eval_dir_rejects_missing_evaluator_param(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        with self.assertRaises(ContractError):
            normalize_eval_dir(root, usable_rule="score_gte_3",
                               run_id=RUN_ID, evaluator="")


class TestTypedJsonRead(unittest.TestCase):
    """缺失 / 损坏 / 读取失败是三类不同的质量标记。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-json-"))

    def test_missing_eval_result(self):
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-001", write_eval_result=False)])
        case = _norm(root)["cases"][0]
        self.assertIn("missing_eval_result", case["quality"]["flags"])
        self.assertIn("missing_score", case["quality"]["flags"])
        # 文件缺失时不存在读取摘要
        self.assertNotIn("missing_eval_result", case["quality"]["error_digests"])

    def test_invalid_eval_result_json_not_reported_as_missing(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        path = root / "cases" / "case-001" / "eval_result.json"
        path.write_text("{not json", encoding="utf-8")
        case = _norm(root)["cases"][0]
        flags = case["quality"]["flags"]
        self.assertIn(FLAG_INVALID_EVAL_RESULT, flags)
        self.assertNotIn("missing_eval_result", flags)
        digest = case["quality"]["error_digests"][FLAG_INVALID_EVAL_RESULT]
        self.assertIn("JSONDecodeError", digest)
        self.assertLessEqual(len(digest), 120)

    def test_encoding_error_eval_result(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        path = root / "cases" / "case-001" / "eval_result.json"
        path.write_bytes(b'\xff\xfe{"result":')
        case = _norm(root)["cases"][0]
        flags = case["quality"]["flags"]
        self.assertIn(FLAG_INVALID_EVAL_RESULT, flags)
        self.assertNotIn("missing_eval_result", flags)
        self.assertIn("UnicodeDecodeError",
                      case["quality"]["error_digests"][FLAG_INVALID_EVAL_RESULT])

    def test_io_error_eval_result(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        real_read_text = Path.read_text

        def fake(self, *args, **kwargs):
            if self.name == "eval_result.json":
                raise OSError("simulated io error")
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", fake):
            case = _norm(root)["cases"][0]
        flags = case["quality"]["flags"]
        self.assertIn("eval_result_read_error", flags)
        self.assertNotIn("missing_eval_result", flags)
        self.assertNotIn(FLAG_INVALID_EVAL_RESULT, flags)
        self.assertIn("OSError",
                      case["quality"]["error_digests"]["eval_result_read_error"])

    def test_missing_trajectory(self):
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-001", write_trajectory=False)])
        case = _norm(root)["cases"][0]
        self.assertIn("missing_trajectory", case["quality"]["flags"])
        self.assertEqual(case["trace"]["event_count"], 0)

    def test_invalid_trajectory_json(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        (root / "cases" / "case-001" / "trajectory.json").write_text(
            "[broken", encoding="utf-8")
        case = _norm(root)["cases"][0]
        self.assertIn("invalid_trajectory_json", case["quality"]["flags"])
        self.assertNotIn("missing_trajectory", case["quality"]["flags"])

    def test_encoding_error_trajectory(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        (root / "cases" / "case-001" / "trajectory.json").write_bytes(b"\xff\xfe[")
        case = _norm(root)["cases"][0]
        self.assertIn("invalid_trajectory_json", case["quality"]["flags"])
        self.assertIn("UnicodeDecodeError",
                      case["quality"]["error_digests"]["invalid_trajectory_json"])

    def test_io_error_trajectory(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        real_read_text = Path.read_text

        def fake(self, *args, **kwargs):
            if self.name == "trajectory.json":
                raise OSError("simulated io error")
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", fake):
            case = _norm(root)["cases"][0]
        self.assertIn("trajectory_read_error", case["quality"]["flags"])
        self.assertNotIn("missing_trajectory", case["quality"]["flags"])

    def test_unparseable_explanation_flagged(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        path = root / "cases" / "case-001" / "eval_result.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["result"]["criteria"][EVALUATOR]["explanation"] = "{oops"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        case = _norm(root)["cases"][0]
        self.assertIn("explanation_parse_error:JSONDecodeError",
                      case["quality"]["flags"])
        # 评分本身仍可用（分数在 result.final_score，不依赖 explanation）
        self.assertTrue(case["scored"])


class TestNormalizeEvalDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-norm-"))

    def test_full_case_parse(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        artifact = _norm(root)
        case = artifact["cases"][0]
        self.assertEqual(case["score"], 4.0)
        self.assertTrue(case["scored"])
        self.assertTrue(case["usable"])
        # 原始评分理由与轨迹引用可还原
        self.assertEqual(case["reasoning"], "评分理由-case-001")
        self.assertEqual(case["dimensions"], {"D1": 1.0})
        self.assertTrue(case["trace"]["path"].endswith("trajectory.json"))
        self.assertEqual(case["trace"]["event_count"], 2)
        self.assertEqual(case["trace"]["roles"], ["assistant", "user"])
        self.assertEqual(case["cost"]["steps"], 5.0)
        self.assertEqual(case["cost"]["tokens"], 800.0)
        self.assertTrue(case["quality"]["ok"])
        summary = artifact["summary"]
        self.assertEqual(summary["case_count"], 1)
        self.assertEqual(summary["availability_rate"], 1.0)
        self.assertEqual(summary["scored_coverage"], 1.0)

    def test_missing_and_failed_do_not_crash(self):
        specs = [
            H.eval_case_spec("case-ok"),
            H.eval_case_spec("case-noev", write_eval_result=False),
            H.eval_case_spec("case-notr", write_trajectory=False),
            H.eval_case_spec("case-noscore", score=None),
            H.eval_case_spec("case-failed", status="failed", score=1),
            H.eval_case_spec("case-nocsv", write_csv_row=False),
        ]
        root = H.write_eval_export(self.tmp, specs)
        artifact = _norm(root)
        cases = {c["case_id"]: c for c in artifact["cases"]}
        # eval_result 缺失 → 无法归因配置评测器，硬质量标记一并记录
        self.assertEqual(cases["case-noev"]["quality"]["flags"],
                         ["missing_configured_evaluator",
                          "missing_eval_result", "missing_score"])
        self.assertEqual(cases["case-notr"]["quality"]["flags"],
                         ["missing_trajectory"])
        self.assertEqual(cases["case-noscore"]["quality"]["flags"],
                         ["missing_score"])
        failed = cases["case-failed"]
        self.assertIn("remote_failed", failed["quality"]["flags"])
        self.assertFalse(failed["scored"])
        self.assertFalse(failed["usable"])
        self.assertEqual(cases["case-nocsv"]["quality"]["flags"],
                         ["missing_csv_row"])
        # 失败 / 缺失仍计入全量分母
        summary = artifact["summary"]
        self.assertEqual(summary["case_count"], 6)
        # scored：case-ok / case-notr / case-nocsv（轨迹与 CSV 缺失不影响 scored）
        self.assertEqual(summary["scored_count"], 3)
        self.assertEqual(summary["usable_count"], 3)
        self.assertAlmostEqual(summary["availability_rate"], 3 / 6)
        flags = summary["quality_flags"]
        self.assertEqual(flags["missing_eval_result"], 1)
        self.assertEqual(flags["remote_failed"], 1)

    def test_usable_rule_changes_verdict(self):
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-3", score=3),
            H.eval_case_spec("case-4", score=4),
        ])
        gte3 = _norm(root)
        self.assertEqual(gte3["summary"]["usable_count"], 2)
        gte4 = _norm(root, usable_rule="score_gte_4")
        cases = {c["case_id"]: c for c in gte4["cases"]}
        self.assertFalse(cases["case-3"]["usable"])
        self.assertTrue(cases["case-4"]["usable"])
        self.assertEqual(gte4["summary"]["usable_count"], 1)

    def test_repeatable_parse_same_semantic_hash(self):
        root = H.write_eval_export(self.tmp, [H.eval_case_spec("case-001")])
        a = _norm(root)
        b = _norm(root)
        self.assertEqual(semantic_hash(a), semantic_hash(b))

    def test_stable_case_ordering(self):
        # 用例按 case_id 排序，不依赖文件系统遍历顺序
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-003"), H.eval_case_spec("case-001"),
            H.eval_case_spec("case-002")])
        artifact = _norm(root)
        self.assertEqual([c["case_id"] for c in artifact["cases"]],
                         ["case-001", "case-002", "case-003"])

    def test_split_conformance_recorded(self):
        root = H.write_eval_export(self.tmp, [
            H.eval_case_spec("case-001"), H.eval_case_spec("case-999")])
        artifact = _norm(root, split_name="analysis",
                         expected_case_ids=["case-001", "case-002"])
        self.assertEqual(artifact["split"]["name"], "analysis")
        self.assertEqual(artifact["split"]["missing_case_ids"], ["case-002"])
        self.assertEqual(artifact["split"]["unexpected_case_ids"], ["case-999"])

    def test_missing_dir_fails_closed(self):
        with self.assertRaises(ContractError):
            _norm(self.tmp / "no-such-dir")

    def test_empty_dir_fails_closed(self):
        # 空目录不得产出 0 用例的“成功”产物
        empty = self.tmp / "empty_export"
        empty.mkdir()
        with self.assertRaisesRegex(ContractError, "没有任何用例"):
            _norm(empty)

    def test_cases_subdir_without_cases_fails_closed(self):
        root = self.tmp / "export"
        (root / "cases").mkdir(parents=True)  # cases/ 存在但无任何用例目录
        with self.assertRaisesRegex(ContractError, "没有任何用例"):
            _norm(root)


if __name__ == "__main__":
    unittest.main()
