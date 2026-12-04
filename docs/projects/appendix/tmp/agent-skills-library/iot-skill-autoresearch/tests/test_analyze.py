"""阶段 2 只读分析（analyze.py）测试矩阵（精简方案 v0.12）：

- 轨迹事实提取：工具调用配对、isError、孤儿结果、重复调用、截断边界
  （max_events-1/0/+1）、截断不产生负向事实；
- 确定性根因路由：硬基础设施优先、评测器标记、正向轨迹信号、完整轨迹
  负向事实、none、双缺失 → infrastructure、unknown 策略 fail-closed；
  核心运行时不消费评测器 attribution；
- 草稿校验与合并：未知/异领域 attribution、冲突（确定性优先）、缺草稿保留
  unknown、章节映射命中/无命中/歧义、reflect_on_success 资格；
- 命令入口：prepare 严格 analysis 切分门禁与上游哈希链、collect 校验落盘、
  幂等恢复、来源漂移拒绝、不同草稿拒绝覆盖；
- 固定安全常量（max_trace_events_per_case / unknown_on_missing_evidence）
  在配置中给出不同取值时 fail-closed（不可调，防"看似可调"歧义）。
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
from autoresearch.analyze import (build_case_evidence, build_evidence_set,
                                  compute_analysis_input_hash,
                                  extract_trace_facts, merge_draft,
                                  route_layer, validate_analysis_draft)  # noqa: E402
from autoresearch.lib.artifacts import write_json_atomic  # noqa: E402
from autoresearch.lib.schema import SchemaError, validate  # noqa: E402
from autoresearch.runctl import ContractError, RunControl, load_schema  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"
EVALUATOR = "eval-demo"
SECTION_REF = {"skill": "iot-demo", "path": "SKILL.md",
               "title": "demo skill", "line": 1,
               "relation": "missing_or_incomplete_rule", "confidence": "medium",
               "evidence_refs": ["case-002#evaluator-reasoning"]}
NO_MAPPING = {"status": "unknown", "refs": [], "reason": "semantic_analysis_pending"}


def _tool_call(cid, name, args):
    return {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "…"},
        {"type": "toolCall", "id": cid, "name": name, "arguments": args}]}


def _tool_result(cid, name, is_error=False):
    return {"role": "toolResult", "toolCallId": cid, "toolName": name,
            "content": "…", "isError": is_error}


def _final_reply(text="已完成"):
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


def _case(case_id="case-001", *, score=2, flags=(), attribution="",
          tags=(), reasoning="评分理由", usable=False, scored=True,
          trace_path="/tmp/t.json"):
    """构造 normalize_case 形态的最小用例 dict。"""
    return {
        "case_id": case_id, "score": score, "scored": scored, "usable": usable,
        "attribution": attribution, "problem_tags": list(tags),
        "reasoning": reasoning,
        "quality": {"ok": not flags, "flags": sorted(flags),
                    "error_digests": {}},
        "trace": {"path": trace_path, "event_count": 0, "roles": []},
    }


def _facts(**overrides):
    facts = {
        "event_count": 4, "truncated": False, "tool_call_count": 0,
        "tool_error_count": 0, "tool_errors": [], "orphan_tool_results": 0,
        "repeated_tool_calls": 0, "final_reply_present": True,
        "read_target_skill": False,
    }
    facts.update(overrides)
    return facts


def _rec(case_id="case-001", *, det="unknown", eligible=True, **case_kw):
    """经真实构造器生成证据包用例记录（合并测试的输入）。

    det 指定期望的确定性层次：通过对应的轨迹信号/用例形态让 route_layer
    真实路由到该层次，而不是事后篡改字段。
    """
    facts_kw = {
        "tool": {"tool_error_count": 1, "tool_errors": ["xiaoai_web_call"]},
        "orchestration": {"repeated_tool_calls": 2},
        "final_reply": {"final_reply_present": False},
        "none": {}, "unknown": {}, "infrastructure": {}, "evaluator": {},
    }[det]
    if det == "none":
        case_kw.setdefault("score", 4)
        case_kw.setdefault("usable", True)
    rec = build_case_evidence(
        _case(case_id, **case_kw), _facts(**facts_kw),
        unknown_on_missing=True, reflect_on_success=True)
    assert rec["deterministic_layer"] == det, \
        f"fixture 路由结果 {rec['deterministic_layer']} != 期望 {det}"
    rec["eligible_for_reflection"] = eligible
    return rec


def _pack(cases, *, sections=None, input_hash="sha256:" + "a" * 64):
    return {
        "run_id": RUN_ID,
        "analysis_input_hash": input_hash,
        "cases": list(cases),
        "skill_sections": sections if sections is not None else [
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "demo skill", "line": 1}],
    }


def _draft_case(cid, layer, *, defects=(), pattern_ids=(), mapping=None,
                confidence="high"):
    return {"case_id": cid, "layer": layer, "confidence": confidence,
            "defects": list(defects), "pattern_ids": list(pattern_ids),
            "section_mapping": mapping or dict(NO_MAPPING)}


def _pattern(pid, layer, case_ids, *, mapping=None, title="模式标题",
             failure_nature="unknown", recommended_actions=()):
    return {"pattern_id": pid, "title": title, "layer": layer,
            "summary": f"{title}的说明", "confidence": "high",
            "case_ids": list(case_ids),
            "failure_nature": failure_nature,
            "recommended_actions": list(recommended_actions),
            "section_mapping": mapping or dict(NO_MAPPING)}


def _draft(cases=(), patterns=(), *, input_hash="sha256:" + "a" * 64):
    return {"schema_version": "1.0.0", "run_id": RUN_ID,
            "created_by": "test-agent", "created_at": "2026-10-20T00:00:00+00:00",
            "analysis_input_hash": input_hash,
            "patterns": list(patterns), "cases": list(cases)}


class TestExtractTraceFacts(unittest.TestCase):
    def test_tool_call_pairing_and_errors(self):
        events = [
            _tool_call("c1", "read", "{'path': '/app/skills/iot-demo/SKILL.md'}"),
            _tool_result("c1", "read"),
            _tool_call("c2", "xiaoai_web_call", "{'method': 'Status'}"),
            _tool_result("c2", "xiaoai_web_call", is_error=True),
            _final_reply(),
        ]
        facts = extract_trace_facts(events, max_events=100,
                                    skill_names=["iot-demo"])
        self.assertEqual(facts["tool_call_count"], 2)
        self.assertEqual(facts["tool_error_count"], 1)
        self.assertEqual(facts["tool_errors"], ["xiaoai_web_call"])
        self.assertTrue(facts["final_reply_present"])
        self.assertTrue(facts["read_target_skill"])
        self.assertEqual(facts["orphan_tool_results"], 0)

    def test_orphan_tool_result_counted(self):
        events = [_tool_result("ghost", "read", is_error=True)]
        facts = extract_trace_facts(events, max_events=100, skill_names=[])
        self.assertEqual(facts["orphan_tool_results"], 1)
        self.assertEqual(facts["tool_error_count"], 0)  # 无调用配对，不计入调用错误

    def test_repeated_identical_calls(self):
        events = [
            _tool_call("c1", "read", "{'path': 'a'}"),
            _tool_call("c2", "read", "{'path': 'a'}"),
            _tool_call("c3", "read", "{'path': 'b'}"),  # 参数不同不算重复
        ]
        facts = extract_trace_facts(events, max_events=100, skill_names=[])
        self.assertEqual(facts["repeated_tool_calls"], 1)

    def test_truncation_bounds_events(self):
        events = [_tool_call(f"c{i}", "t", "{}") for i in range(10)]
        facts = extract_trace_facts(events, max_events=4, skill_names=[])
        self.assertTrue(facts["truncated"])
        self.assertEqual(facts["event_count"], 4)

    def test_truncation_boundary_minus_one(self):
        # max_events-1：不截断，最终回复在界内可见
        events = [_tool_call("c1", "t", "{}"), _final_reply()]
        facts = extract_trace_facts(events, max_events=3, skill_names=[])
        self.assertFalse(facts["truncated"])
        self.assertTrue(facts["final_reply_present"])

    def test_truncation_boundary_exact(self):
        # 恰好 max_events：不截断
        events = [_tool_call("c1", "t", "{}"), _final_reply()]
        facts = extract_trace_facts(events, max_events=2, skill_names=[])
        self.assertFalse(facts["truncated"])
        self.assertTrue(facts["final_reply_present"])

    def test_truncation_boundary_plus_one(self):
        # max_events+1：截断，最终回复落在截断部分 → 只报告未观察到，不裁决
        events = [_tool_call("c1", "t", "{}"), _final_reply()]
        facts = extract_trace_facts(events, max_events=1, skill_names=[])
        self.assertTrue(facts["truncated"])
        self.assertFalse(facts["final_reply_present"])

    def test_truncated_orphan_result_not_tool_error(self):
        # 截断导致调用缺失、结果成孤儿：不得据此形成工具根因
        events = [_tool_call("c1", "t", "{}"),
                  _tool_result("c1", "t", is_error=True), _final_reply()]
        facts = extract_trace_facts(events, max_events=2, skill_names=[])
        self.assertTrue(facts["truncated"])
        self.assertEqual(facts["tool_error_count"], 1)  # 配对完整（正向事实成立）
        facts2 = extract_trace_facts(events, max_events=1, skill_names=[])
        self.assertEqual(facts2["tool_error_count"], 0)
        self.assertEqual(facts2["orphan_tool_results"], 0)  # 结果也在截断部分

    def test_final_reply_absent_when_thinking_only(self):
        events = [{"role": "assistant",
                   "content": [{"type": "thinking", "thinking": "…"}]}]
        facts = extract_trace_facts(events, max_events=100, skill_names=[])
        self.assertFalse(facts["final_reply_present"])

    def test_string_content_supported(self):
        facts = extract_trace_facts(
            [{"role": "assistant", "content": "完成"}], max_events=100,
            skill_names=[])
        self.assertTrue(facts["final_reply_present"])

    def test_empty_trajectory(self):
        facts = extract_trace_facts([], max_events=100, skill_names=[])
        self.assertEqual(facts["event_count"], 0)
        self.assertFalse(facts["final_reply_present"])


class TestRouteLayer(unittest.TestCase):
    def route(self, case, facts):
        return route_layer(case, facts, unknown_on_missing=True)

    def test_hard_infra_flags_win(self):
        for flag in ("missing_eval_result", "remote_failed",
                     "eval_result_read_error", "invalid_eval_result_json"):
            layer, source, signals, _ = self.route(_case(flags=(flag,)), _facts())
            self.assertEqual((layer, source), ("infrastructure", "quality_flags"))
            self.assertIn(f"flag:{flag}", signals)

    def test_infra_beats_derived_evaluator_flag(self):
        """missing_configured_evaluator 是 missing_eval_result 的派生结果时
        不得覆盖更直接的 infrastructure 事实（真实样本 3 个远程失败用例）。"""
        layer, source, signals, _ = self.route(
            _case(flags=("missing_configured_evaluator", "missing_eval_result",
                         "missing_score", "remote_failed"),
                  score=None, scored=False, reasoning=""),
            _facts(event_count=0, final_reply_present=False))
        self.assertEqual((layer, source), ("infrastructure", "quality_flags"))
        self.assertIn("flag:remote_failed", signals)
        self.assertIn("flag:missing_eval_result", signals)

    def test_evaluator_flags_when_no_infra(self):
        for flag in ("missing_configured_evaluator",
                     "explanation_parse_error:JSONDecodeError"):
            layer, source, signals, _ = self.route(_case(flags=(flag,)), _facts())
            self.assertEqual((layer, source), ("evaluator", "quality_flags"))
            self.assertIn(f"flag:{flag}", signals)

    def test_trajectory_missing_but_reasoning_complete_degrades_only(self):
        """轨迹缺失但评分理由完整 → 保留业务分析，证据质量降级。"""
        case = _case(flags=("missing_trajectory",), score=4, usable=True)
        layer, _, _, _ = self.route(case, _facts(event_count=0,
                                                 final_reply_present=False))
        self.assertEqual(layer, "none")  # 业务结论不被轨迹缺失覆盖
        rec = build_case_evidence(case, _facts(event_count=0,
                                               final_reply_present=False),
                                  unknown_on_missing=True,
                                  reflect_on_success=False)
        self.assertEqual(rec["evidence_quality"], "degraded")

    def test_trajectory_and_reasoning_both_missing_is_infra(self):
        layer, source, _, _ = self.route(
            _case(flags=("missing_trajectory",), score=None, scored=False,
                  reasoning=""),
            _facts(event_count=0, final_reply_present=False))
        self.assertEqual((layer, source), ("infrastructure", "quality_flags"))

    def test_attribution_never_routes(self):
        """核心运行时不消费评测器 attribution——任何取值都不影响路由。"""
        for node in ("无问题", "回复总结问题", "编排规划问题", "工具调用问题",
                     "数据库连接问题", "某种全新归因"):
            layer, source, _, reasons = self.route(
                _case(attribution=node, tags=["结果卡缺失"]), _facts())
            self.assertEqual((layer, source),
                             ("unknown", "unknown_on_missing_evidence"))
            self.assertEqual(reasons, ["low_score_without_deterministic_evidence"])

    def test_trace_signal_tool_error(self):
        layer, source, signals, _ = self.route(
            _case(), _facts(tool_error_count=1, tool_errors=["xiaoai_web_call"]))
        self.assertEqual((layer, source), ("tool", "trace_signals"))
        self.assertIn("tool_error:xiaoai_web_call", signals)

    def test_trace_signal_tool_error_valid_when_truncated(self):
        """截断后已观察到的工具错误仍是正向事实。"""
        layer, source, _, _ = self.route(
            _case(), _facts(truncated=True, tool_error_count=1,
                            tool_errors=["read"], final_reply_present=False))
        self.assertEqual((layer, source), ("tool", "trace_signals"))

    def test_trace_signal_repeated_calls(self):
        layer, source, _, _ = self.route(_case(), _facts(repeated_tool_calls=2))
        self.assertEqual((layer, source), ("orchestration", "trace_signals"))

    def test_no_final_reply_requires_complete_trace(self):
        # 完整轨迹 + 已计分 + 无最终回复 → final_reply（负向事实成立）
        layer, _, signals, _ = self.route(
            _case(), _facts(final_reply_present=False))
        self.assertEqual(layer, "final_reply")
        self.assertIn("no_final_reply", signals)

    def test_truncated_trace_never_asserts_no_final_reply(self):
        """复现样例：[user, final] max_events=1 不得断言 no_final_reply。"""
        events = [{"role": "user", "content": "q"},
                  {"role": "assistant", "content": "final answer"}]
        facts = extract_trace_facts(events, max_events=1, skill_names=[])
        layer, _, _, reasons = self.route(_case(), facts)
        self.assertEqual(layer, "unknown")
        self.assertIn("trace_truncated_before_terminal_event", reasons)

    def test_usable_without_signals_is_none(self):
        layer, source, _, _ = self.route(
            _case(score=4, usable=True), _facts())
        self.assertEqual((layer, source), ("none", "no_failure_signals"))

    def test_low_score_without_evidence_is_unknown(self):
        layer, _, _, reasons = self.route(_case(), _facts())
        self.assertEqual(layer, "unknown")
        self.assertIn("low_score_without_deterministic_evidence", reasons)

    def test_no_score_no_trace_reason(self):
        _, _, _, reasons = self.route(
            _case(score=None, scored=False), _facts(event_count=0))
        self.assertIn("no_score_and_no_trace", reasons)

    def test_unknown_policy_false_fails_closed(self):
        with self.assertRaisesRegex(ContractError,
                                    "unknown_on_missing_evidence=false"):
            route_layer(_case(), _facts(), unknown_on_missing=False)

    def test_unknown_policy_false_still_allows_clean_cases(self):
        layer, _, _, _ = route_layer(_case(score=4, usable=True), _facts(),
                                     unknown_on_missing=False)
        self.assertEqual(layer, "none")


class TestCaseEvidence(unittest.TestCase):
    def test_record_shape_and_quality(self):
        rec = build_case_evidence(
            _case(flags=("missing_csv_row",), attribution="某归因"),
            _facts(tool_call_count=3), unknown_on_missing=True,
            reflect_on_success=False)
        self.assertEqual(rec["deterministic_layer"], "unknown")
        self.assertEqual(rec["evidence_quality"], "degraded")
        self.assertEqual(rec["attribution_node"], "某归因")  # 仅辅助证据保留
        self.assertIn("case-001#tool-calls:3", rec["evidence_refs"])
        self.assertTrue(rec["eligible_for_reflection"])

    def test_eligible_reflects_config(self):
        case = _case(score=4, usable=True)
        rec_off = build_case_evidence(case, _facts(), unknown_on_missing=True,
                                      reflect_on_success=False)
        rec_on = build_case_evidence(case, _facts(), unknown_on_missing=True,
                                     reflect_on_success=True)
        self.assertFalse(rec_off["eligible_for_reflection"])
        self.assertTrue(rec_on["eligible_for_reflection"])

    def test_input_hash_covers_reflect_flag(self):
        base = {"max_trace_events_per_case": 200,
                "unknown_on_missing_evidence": True,
                "reflect_on_success": False}
        normalized = {"created_at": "x", "cases": []}
        h1 = compute_analysis_input_hash(
            normalized, analysis_config=base, skill_hashes={"a": "sha256:" + "0" * 64},
            split_manifest_hash="sha256:" + "1" * 64)
        h2 = compute_analysis_input_hash(
            normalized, analysis_config={**base, "reflect_on_success": True},
            skill_hashes={"a": "sha256:" + "0" * 64},
            split_manifest_hash="sha256:" + "1" * 64)
        h3 = compute_analysis_input_hash(
            normalized, analysis_config=base, skill_hashes={"a": "sha256:" + "0" * 64},
            split_manifest_hash="sha256:" + "1" * 64)
        self.assertNotEqual(h1, h2)  # 配置必须进入输入哈希
        self.assertEqual(h1, h3)     # 同输入同哈希（幂等键稳定）


class TestMergeDraft(unittest.TestCase):
    """草稿如何把语义分析带入正式 EvidenceSet。"""

    def merge(self, pack, draft):
        return merge_draft(pack, draft)

    def test_unknown_deterministic_plus_draft_layer(self):
        """未知 attribution + reasoning 明确指出工具问题 → 草稿层次生效。"""
        pack = _pack([_rec("case-001", det="unknown",
                           attribution="某种新归因",
                           reasoning="工具选择错误：应调用 B 工具而不是 A 工具")])
        draft = _draft(cases=[_draft_case("case-001", "tool")])
        cases, _ = self.merge(pack, draft)
        self.assertEqual(cases[0]["layer"], "tool")
        self.assertEqual(cases[0]["layer_source"], "analysis_draft")
        self.assertEqual(cases[0]["layer_confidence"], "high")
        # attribution 只作辅助证据保留，不参与路由
        self.assertEqual(cases[0]["attribution_node"], "某种新归因")

    def test_other_domain_attribution_does_not_route(self):
        """完全不同领域的 attribution 名称：确定性保持 unknown，草稿裁决。"""
        pack = _pack([_rec("case-001", det="unknown",
                           attribution="数据库连接问题")])
        cases, _ = self.merge(pack, _draft())
        self.assertEqual(cases[0]["layer"], "unknown")
        self.assertIn("semantic_analysis_pending", cases[0]["unknown_reasons"])
        draft = _draft(cases=[_draft_case("case-001", "infrastructure")])
        cases, _ = self.merge(pack, draft)
        self.assertEqual(cases[0]["layer"], "infrastructure")

    def test_clear_reasoning_with_empty_attribution(self):
        """reasoning 明确但 attribution 为空：确定性 unknown → 草稿层次生效。"""
        pack = _pack([_rec("case-001", det="unknown", attribution="",
                           reasoning="工具选择错误：应调用 B 工具而不是 A 工具")])
        cases, _ = self.merge(pack, _draft(
            cases=[_draft_case("case-001", "tool")]))
        self.assertEqual(cases[0]["layer"], "tool")
        self.assertEqual(cases[0]["layer_source"], "analysis_draft")
        self.assertIsNone(cases[0]["attribution_node"])

    def test_deterministic_wins_over_conflicting_draft(self):
        """reasoning/草稿与轨迹冲突：确定性事实优先，冲突显式记录。"""
        pack = _pack([_rec("case-001", det="tool")])
        draft = _draft(cases=[_draft_case("case-001", "final_reply")])
        cases, _ = self.merge(pack, draft)
        self.assertEqual(cases[0]["layer"], "tool")
        self.assertEqual(cases[0]["layer_source"], "trace_signals")
        self.assertEqual(cases[0]["conflicts"], [{
            "field": "layer", "deterministic": "tool",
            "draft": "final_reply", "resolution": "deterministic_wins"}])

    def test_trace_tool_error_without_reasoning(self):
        """reasoning 缺失但轨迹有明确工具错误：确定性 tool，无需草稿。"""
        pack = _pack([_rec("case-001", det="tool", reasoning="")])
        cases, clusters = self.merge(pack, _draft())
        self.assertEqual(cases[0]["layer"], "tool")
        self.assertEqual(clusters[0]["source"], "deterministic_fallback")

    def test_both_insufficient_stays_unknown(self):
        """reasoning 和轨迹都不足：无草稿 → unknown + semantic_analysis_pending。"""
        pack = _pack([_rec("case-001", det="unknown", reasoning="")])
        cases, clusters = self.merge(pack, _draft())
        self.assertEqual(cases[0]["layer"], "unknown")
        self.assertEqual(cases[0]["layer_confidence"], "low")
        self.assertIn("semantic_analysis_pending", cases[0]["unknown_reasons"])
        self.assertTrue(clusters[0]["cluster_id"].startswith("unknown:"))

    def test_pattern_becomes_formal_cluster(self):
        recs = [_rec("case-001", det="tool"), _rec("case-002", det="tool")]
        pack = _pack(recs)
        mapping = {"status": "mapped", "refs": [dict(SECTION_REF)], "reason": ""}
        draft = _draft(
            patterns=[_pattern("pat-0001", "tool", ["case-001", "case-002"],
                               mapping=mapping, title="工具选择错误")])
        cases, clusters = self.merge(pack, draft)
        self.assertEqual(len(clusters), 1)
        c = clusters[0]
        self.assertEqual((c["cluster_id"], c["source"]), ("pat-0001", "analysis_draft"))
        self.assertEqual(c["case_ids"], ["case-001", "case-002"])
        self.assertEqual(c["section_mapping"]["status"], "mapped")
        self.assertEqual(cases[0]["pattern_ids"], ["pat-0001"])
        self.assertEqual(cases[1]["pattern_ids"], ["pat-0001"])

    def test_pattern_layer_must_match_member_final_layer(self):
        pack = _pack([_rec("case-001", det="tool")])
        draft = _draft(patterns=[_pattern("pat-1", "orchestration", ["case-001"])])
        with self.assertRaisesRegex(ContractError, "最终层次"):
            self.merge(pack, draft)

    def test_ineligible_success_case_keeps_deterministic_only(self):
        """reflect_on_success=false 的成功用例：不接受草稿，章节映射显式关闭。"""
        rec = _rec("case-001", det="tool", eligible=False, score=4, usable=True)
        pack = _pack([rec])
        cases, clusters = self.merge(pack, _draft())
        self.assertEqual(cases[0]["layer"], "tool")
        self.assertEqual(cases[0]["section_mapping"]["reason"],
                         "reflect_on_success_disabled")
        self.assertEqual(clusters, [])  # 不进入任何失败簇

    def test_uncovered_failures_form_fallback_clusters(self):
        pack = _pack([_rec("case-001", det="tool"), _rec("case-002", det="tool")])
        draft = _draft(patterns=[_pattern("pat-1", "tool", ["case-001"])])
        _, clusters = self.merge(pack, draft)
        ids = {c["cluster_id"] for c in clusters}
        self.assertEqual(len(clusters), 2)
        self.assertIn("pat-1", ids)
        fallback = next(c for c in clusters if c["source"] == "deterministic_fallback")
        self.assertEqual(fallback["case_ids"], ["case-002"])


class TestValidateAnalysisDraft(unittest.TestCase):
    def validate(self, draft, pack):
        return validate_analysis_draft(draft, pack)

    def test_valid_draft_passes(self):
        pack = _pack([_rec("case-002", det="unknown")])
        draft = _draft(cases=[_draft_case("case-002", "tool")])
        self.validate(draft, pack)  # 不抛异常即通过

    def test_input_hash_mismatch_rejected(self):
        pack = _pack([_rec("case-002", det="unknown")])
        draft = _draft(input_hash="sha256:" + "b" * 64)
        with self.assertRaisesRegex(ContractError, "analysis_input_hash"):
            self.validate(draft, pack)

    def test_unknown_case_rejected(self):
        """草稿不得引用证据包之外的用例（含 selection / holdout）。"""
        pack = _pack([_rec("case-002", det="unknown")])
        draft = _draft(cases=[_draft_case("case-101", "tool")])
        with self.assertRaisesRegex(ContractError, "不存在的用例"):
            self.validate(draft, pack)

    def test_ineligible_case_rejected_when_reflect_off(self):
        pack = _pack([_rec("case-001", det="none", eligible=False,
                           score=4, usable=True)])
        draft = _draft(cases=[_draft_case("case-001", "tool")])
        with self.assertRaisesRegex(ContractError, "reflect_on_success=false"):
            self.validate(draft, pack)

    def test_pattern_membership_bidirectional(self):
        pack = _pack([_rec("case-001", det="tool"), _rec("case-002", det="tool")])
        # 用例声明属于模式，但模式未包含该用例 → 拒绝
        draft = _draft(
            cases=[_draft_case("case-002", "tool", pattern_ids=["pat-1"])],
            patterns=[_pattern("pat-1", "tool", ["case-001"])])
        with self.assertRaisesRegex(ContractError, "双向一致"):
            self.validate(draft, pack)
        # 一个用例同时属于两个模式 → 拒绝
        draft = _draft(patterns=[_pattern("pat-1", "tool", ["case-001"]),
                                 _pattern("pat-2", "tool", ["case-001"])])
        with self.assertRaisesRegex(ContractError, "只能归属一个模式"):
            self.validate(draft, pack)

    def test_section_mapping_multi_file(self):
        """单技能多文件：映射必须明确到具体文件并命中其章节。"""
        sections = [
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "路由", "line": 3},
            {"skill": "iot-demo", "path": "references/routing.md",
             "title": "触发", "line": 7},
        ]
        pack = _pack([_rec("case-002", det="unknown")], sections=sections)
        ref_b = {"skill": "iot-demo", "path": "references/routing.md",
                 "title": "触发", "line": 7, "relation": "weak_rule",
                 "confidence": "medium",
                 "evidence_refs": ["case-002#evaluator-reasoning"]}
        draft = _draft(cases=[_draft_case(
            "case-002", "tool",
            mapping={"status": "mapped", "refs": [ref_b], "reason": ""})])
        self.validate(draft, pack)

    def test_section_mapping_multi_section(self):
        sections = [
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "demo skill", "line": 1},
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "输出契约", "line": 40},
        ]
        pack = _pack([_rec("case-002", det="unknown")], sections=sections)
        refs = [dict(SECTION_REF),
                {"skill": "iot-demo", "path": "SKILL.md",
                 "title": "输出契约", "line": 40, "relation": "conflict",
                 "confidence": "low",
                 "evidence_refs": ["case-002#evaluator-reasoning"]}]
        draft = _draft(cases=[_draft_case(
            "case-002", "final_reply",
            mapping={"status": "mapped", "refs": refs, "reason": ""})])
        self.validate(draft, pack)

    def test_section_mapping_no_match_rejected(self):
        """无法映射时必须显式 unknown；指向不存在章节是契约失败。"""
        pack = _pack([_rec("case-002", det="unknown")])
        bad = dict(SECTION_REF, line=999)
        draft = _draft(cases=[_draft_case(
            "case-002", "tool",
            mapping={"status": "mapped", "refs": [bad], "reason": ""})])
        with self.assertRaisesRegex(ContractError, "不存在的冻结章节"):
            self.validate(draft, pack)
        # 显式 unknown 合法
        draft = _draft(cases=[_draft_case(
            "case-002", "tool",
            mapping={"status": "unknown", "refs": [],
                     "reason": "insufficient_evidence"})])
        self.validate(draft, pack)

    def test_section_mapping_ambiguous_title_needs_exact_line(self):
        """同名标题多处出现时，行号必须精确命中其一（歧义不得猜测）。"""
        sections = [
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "注意事项", "line": 10},
            {"skill": "iot-demo", "path": "SKILL.md",
             "title": "注意事项", "line": 55},
        ]
        pack = _pack([_rec("case-002", det="unknown")], sections=sections)
        good = {"skill": "iot-demo", "path": "SKILL.md",
                "title": "注意事项", "line": 55, "relation": "weak_rule",
                "confidence": "low",
                "evidence_refs": ["case-002#evaluator-reasoning"]}
        draft = _draft(cases=[_draft_case(
            "case-002", "tool",
            mapping={"status": "mapped", "refs": [good], "reason": ""})])
        self.validate(draft, pack)
        bad = dict(good, line=54)
        draft = _draft(cases=[_draft_case(
            "case-002", "tool",
            mapping={"status": "mapped", "refs": [bad], "reason": ""})])
        with self.assertRaisesRegex(ContractError, "不存在的冻结章节"):
            self.validate(draft, pack)

    def test_dangling_defect_ref_rejected(self):
        pack = _pack([_rec("case-002", det="unknown")])
        defect = {"statement": "x", "layer": "tool", "confidence": "high",
                  "evidence_refs": ["case-999#evaluator-reasoning"]}
        draft = _draft(cases=[_draft_case("case-002", "tool", defects=[defect])])
        with self.assertRaisesRegex(ContractError, "不存在的用例"):
            self.validate(draft, pack)

    # ---------------------------------------- 失败性质（failure_nature）联动校验

    def _nature_pattern(self, **kw):
        base = dict(mapping={"status": "mapped", "refs": [dict(SECTION_REF)],
                             "reason": ""},
                    failure_nature="rule_conflict",
                    recommended_actions=["rewrite_rule"])
        base.update(kw)
        return _pattern("pat-1", "tool", ["case-002"], **base)

    def test_rule_nature_requires_mapping(self):
        """rule_* 定性断言规则缺陷，必须映射到缺陷规则本体。"""
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(mapping=dict(NO_MAPPING))
        with self.assertRaisesRegex(ContractError, "断言规则缺陷"):
            self.validate(_draft(patterns=[pattern]), pack)

    def test_rule_nature_requires_actions(self):
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(recommended_actions=[])
        with self.assertRaisesRegex(ContractError, "recommended_actions"):
            self.validate(_draft(patterns=[pattern]), pack)

    def test_non_rule_nature_forbids_actions(self):
        """非规则问题（评测器/环境/误路由）不打技能补丁，不得建议补丁策略。"""
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(failure_nature="non_rule",
                                       recommended_actions=["add_rule"])
        with self.assertRaisesRegex(ContractError, "非规则问题"):
            self.validate(_draft(patterns=[pattern]), pack)

    def test_conflict_nature_forbids_add_only(self):
        """规则冲突/有害禁止只增不减：建议策略必须含改/删类。"""
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(failure_nature="rule_harmful",
                                       recommended_actions=["add_rule"])
        with self.assertRaisesRegex(ContractError, "只增不减"):
            self.validate(_draft(patterns=[pattern]), pack)
        # 混入改/删类即通过
        pattern = self._nature_pattern(failure_nature="rule_harmful",
                                       recommended_actions=["add_rule",
                                                            "delete_rule"])
        self.validate(_draft(patterns=[pattern]), pack)

    def test_rule_gap_with_add_rule_passes(self):
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(failure_nature="rule_gap",
                                       recommended_actions=["add_rule"])
        self.validate(_draft(patterns=[pattern]), pack)

    def test_nature_propagates_to_cluster(self):
        """草稿模式的 failure_nature / recommended_actions 随簇传播。"""
        pack = _pack([_rec("case-002", det="tool")])
        pattern = self._nature_pattern(failure_nature="rule_incomplete",
                                       recommended_actions=["fix_rule"])
        _, clusters = TestMergeDraft().merge(pack, _draft(patterns=[pattern]))
        self.assertEqual(clusters[0]["failure_nature"], "rule_incomplete")
        self.assertEqual(clusters[0]["recommended_actions"], ["fix_rule"])


class AnalyzeCliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-analyze-"))
        self.config_path = H.write_config(self.tmp, H.base_config(self.tmp))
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

    def state(self) -> str:
        return json.loads((self.run_dir / "run_state.json").read_text(
            encoding="utf-8"))["state"]

    def force_state(self, state: str):
        rc = RunControl(self.run_dir)
        current = rc.load_state()
        current["state"] = state
        write_json_atomic(self.run_dir / "run_state.json", current)

    def create_and_snapshot(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)

    def export(self, specs):
        return H.write_eval_export(self.tmp, specs)

    def prepare(self, root, expect=0):
        return self.ar("analyze", "prepare", "--run", str(self.run_dir),
                       "--eval-dir", str(root), expect=expect)

    def collect(self, draft_path, expect=0):
        return self.ar("analyze", "collect", "--run", str(self.run_dir),
                       "--draft", str(draft_path), expect=expect)

    def pack(self):
        return json.loads((self.run_dir / "analysis" / "evidence_pack.json")
                          .read_text(encoding="utf-8"))

    def evidence(self):
        return json.loads((self.run_dir / "analysis" / "evidence_set.json")
                          .read_text(encoding="utf-8"))

    def write_draft(self, draft, name="draft.json"):
        path = self.tmp / name
        path.write_text(json.dumps(draft, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return path

    def default_draft(self):
        pack = self.pack()
        draft = _draft(
            cases=[_draft_case(
                "case-002", "tool",
                defects=[{"statement": "工具选择错误导致任务未完成",
                          "layer": "tool", "confidence": "high",
                          "evidence_refs": ["case-002#evaluator-reasoning"]}],
                pattern_ids=["pat-0001"])],
            patterns=[_pattern(
                "pat-0001", "tool", ["case-002"],
                mapping={"status": "mapped", "refs": [dict(SECTION_REF)],
                         "reason": ""},
                title="工具选择错误")],
            input_hash=pack["analysis_input_hash"])
        return self.write_draft(draft)

    def specs(self):
        """与冻结 analysis 切分精确一致的默认导出（门禁通过形态）。"""
        return [
            H.eval_case_spec("case-001", score=4,
                             trajectory=[_tool_call(
                                 "c1", "read",
                                 "{'path': '/app/skills/iot-demo/SKILL.md'}"),
                                 _tool_result("c1", "read"), _final_reply()]),
            H.eval_case_spec(
                "case-002", score=2,
                reasoning="工具选择错误：应调用 B 工具而不是 A 工具",
                trajectory=[_tool_call("c1", "xiaoai_web_call", "{}"),
                            _tool_result("c1", "xiaoai_web_call"),
                            _final_reply()]),
            H.eval_case_spec("case-003", score=1, reasoning="",
                             trajectory=[_final_reply()]),
        ]


class TestAnalyzePrepare(AnalyzeCliCase):
    def test_prepare_writes_pack_and_normalized(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        self.assertEqual(self.state(), "baseline_frozen")  # prepare 不推进状态
        pack = self.pack()
        validate(pack, load_schema("evidence_pack.schema.json"))
        self.assertEqual(pack["split"], "analysis")
        self.assertEqual(pack["summary"]["case_count"], 3)
        det = {c["case_id"]: c["deterministic_layer"] for c in pack["cases"]}
        self.assertEqual(det, {"case-001": "none", "case-002": "unknown",
                               "case-003": "unknown"})
        self.assertEqual(pack["summary"]["eligible_for_reflection_count"], 2)
        self.assertTrue((self.run_dir / "normalized"
                         / "baseline_normalized_eval.json").exists())

    def test_prepare_idempotent_same_input(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        first = self.pack()["analysis_input_hash"]
        proc = self.prepare(root)
        self.assertIn("幂等复用", proc.stdout)
        self.assertEqual(self.pack()["analysis_input_hash"], first)

    # ---- 严格 analysis 切分隔离 ----

    def test_analyze_rejects_unexpected_selection_case(self):
        self.create_and_snapshot()
        root = self.export(self.specs() + [H.eval_case_spec("case-101")])
        proc = self.prepare(root, expect=2)
        self.assertIn("unexpected_case_ids", proc.stderr)
        self.assertIn("case-101", proc.stderr)
        self.assertIn("analysis", proc.stderr)

    def test_analyze_rejects_unexpected_holdout_case(self):
        self.create_and_snapshot()
        root = self.export(self.specs() + [H.eval_case_spec("case-201")])
        proc = self.prepare(root, expect=2)
        self.assertIn("unexpected_case_ids", proc.stderr)
        self.assertIn("case-201", proc.stderr)

    def test_analyze_rejects_missing_analysis_case(self):
        self.create_and_snapshot()
        root = self.export(self.specs()[:2])  # 缺 case-003
        proc = self.prepare(root, expect=2)
        self.assertIn("missing_case_ids", proc.stderr)
        self.assertIn("case-003", proc.stderr)

    def test_analyze_split_mismatch_does_not_write_evidence(self):
        self.create_and_snapshot()
        root = self.export(self.specs() + [H.eval_case_spec("case-101")])
        self.prepare(root, expect=2)
        self.assertFalse((self.run_dir / "analysis").exists())
        self.assertFalse((self.run_dir / "normalized"
                          / "baseline_normalized_eval.json").exists())

    def test_analyze_split_mismatch_does_not_advance_state(self):
        self.create_and_snapshot()
        root = self.export(self.specs()[:2])
        self.prepare(root, expect=2)
        self.assertEqual(self.state(), "baseline_frozen")

    # ---- 上游哈希链 ----

    def test_analyze_rejects_tampered_skill_manifest_skill_hash(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        path = self.run_dir / "skill_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["skill_hash"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        proc = self.prepare(root, expect=2)
        self.assertIn("skill_hash", proc.stderr)

    def test_analyze_rejects_tampered_skill_manifest_path_hash(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        path = self.run_dir / "skill_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["paths"][0]["sha256"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        self.prepare(root, expect=2)

    def test_analyze_rejects_tampered_split_manifest(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        path = self.run_dir / "split_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["dataset_version"] = "2099-01-01"  # 内容篡改 → 冻结哈希不符
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        self.prepare(root, expect=2)

    def test_analyze_rejects_manifest_run_id_mismatch(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        path = self.run_dir / "split_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["run_id"] = "run-20261019-9999"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        proc = self.prepare(root, expect=2)
        self.assertIn("run_id", proc.stderr)

    def test_baseline_skill_drift_fails_closed(self):
        """目标技能文件在快照后被改 → 清单逐文件哈希重验失败（基线漂移）。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        skill_md = self.tmp / "iot-demo" / "SKILL.md"
        skill_md.write_text("# demo skill v2\n", encoding="utf-8")
        proc = self.prepare(root, expect=2)
        self.assertIn("基线漂移", proc.stderr)

    def test_prepare_wrong_state_exit_3(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        root = self.export(self.specs())
        self.prepare(root, expect=3)

    def test_empty_eval_dir_exit_2(self):
        self.create_and_snapshot()
        empty = self.tmp / "empty_export"
        empty.mkdir()
        self.prepare(empty, expect=2)
        self.assertEqual(self.state(), "baseline_frozen")

    def test_source_drift_between_prepares_rejected(self):
        """产物已存在但评测目录内容漂移 → 归一化产物拒绝覆盖 exit 2。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        ev_file = root / "cases" / "case-002" / "eval_result.json"
        payload = json.loads(ev_file.read_text(encoding="utf-8"))
        payload["result"]["final_score"] = 1
        ev_file.write_text(json.dumps(payload, ensure_ascii=False),
                           encoding="utf-8")
        self.prepare(root, expect=2)


class TestAnalyzeCollect(AnalyzeCliCase):
    def test_collect_transitions_and_writes_artifacts(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        self.collect(self.default_draft())
        self.assertEqual(self.state(), "evidence_ready")

        index = self.run_dir / "analysis" / "evidence_index.jsonl"
        report = self.run_dir / "analysis" / "report.md"
        for path in (index, report, self.run_dir / "analysis" / "evidence_set.json"):
            self.assertTrue(path.exists(), f"缺少产物 {path}")

        ev = self.evidence()
        validate(ev, load_schema("evidence_set.schema.json"))
        self.assertEqual(ev["evaluator"], EVALUATOR)
        self.assertEqual(ev["split"], "analysis")
        self.assertFalse(ev["reflect_on_success"])
        s = ev["summary"]
        self.assertEqual((s["case_count"], s["usable_count"],
                          s["eligible_for_reflection_count"],
                          s["failing_count"], s["unknown_count"],
                          s["cluster_count"]), (3, 1, 2, 2, 1, 2))
        layers = {c["case_id"]: c["layer"] for c in ev["cases"]}
        self.assertEqual(layers, {"case-001": "none", "case-002": "tool",
                                  "case-003": "unknown"})
        case2 = next(c for c in ev["cases"] if c["case_id"] == "case-002")
        self.assertEqual(case2["layer_source"], "analysis_draft")
        self.assertEqual(case2["pattern_ids"], ["pat-0001"])
        self.assertEqual(len(case2["defects"]), 1)
        case3 = next(c for c in ev["cases"] if c["case_id"] == "case-003")
        self.assertIn("semantic_analysis_pending", case3["unknown_reasons"])
        # 成功用例在 reflect_on_success=false 下不进入任何簇
        case1 = next(c for c in ev["cases"] if c["case_id"] == "case-001")
        self.assertFalse(case1["eligible_for_reflection"])
        member_ids = {cid for c in ev["clusters"] for cid in c["case_ids"]}
        self.assertNotIn("case-001", member_ids)
        # 草稿模式簇带章节映射；未覆盖用例落入后备簇
        pat = next(c for c in ev["clusters"] if c["cluster_id"] == "pat-0001")
        self.assertEqual(pat["source"], "analysis_draft")
        self.assertEqual(pat["section_mapping"]["status"], "mapped")
        self.assertEqual(pat["section_mapping"]["refs"][0]["line"], 1)
        fallback = next(c for c in ev["clusters"]
                        if c["source"] == "deterministic_fallback")
        self.assertEqual(fallback["case_ids"], ["case-003"])
        # 上游完整绑定
        up = ev["upstream"]
        self.assertEqual(set(up), {"eval_dir_hash", "normalized_eval_hash",
                                   "split_manifest_hash",
                                   "skill_manifest_hashes", "skill_hashes"})
        self.assertEqual(set(up["skill_hashes"]), {"iot-demo"})
        state = json.loads((self.run_dir / "run_state.json")
                           .read_text(encoding="utf-8"))
        self.assertEqual(up["split_manifest_hash"],
                         state["upstream"]["split_manifest_hash"])
        self.assertEqual(up["skill_hashes"]["iot-demo"],
                         state["upstream"]["skill_hash"])
        self.assertEqual(up["skill_manifest_hashes"]["iot-demo"],
                         state["upstream"]["skill_manifest_hash"])
        self.assertEqual(state["baseline_analysis_eval_id"],
                         ev["eval_dir_hash"])
        # JSONL 索引与 cases 一一对应
        lines = index.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual({json.loads(l)["case_id"] for l in lines},
                         {"case-001", "case-002", "case-003"})
        text = report.read_text(encoding="utf-8")
        self.assertIn("根因层次汇总", text)
        self.assertIn("pat-0001", text)
        self.assertIn("章节映射", text)
        self.assertIn("analysis", text)
        events = (self.run_dir / "events.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        last = json.loads(events[-1])
        self.assertEqual(last["event"], "analyze")
        self.assertEqual(last["detail"]["split"], "analysis")
        self.assertTrue(last["detail"]["analysis_draft_hash"].startswith("sha256:"))

    def test_collect_rejects_stale_draft_input_hash(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        draft = json.loads(self.default_draft().read_text(encoding="utf-8"))
        draft["analysis_input_hash"] = "sha256:" + "b" * 64
        proc = self.collect(self.write_draft(draft, "stale.json"), expect=2)
        self.assertIn("analysis_input_hash", proc.stderr)
        self.assertEqual(self.state(), "baseline_frozen")

    def test_collect_rejects_schema_invalid_draft(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        draft = json.loads(self.default_draft().read_text(encoding="utf-8"))
        draft["patterns"][0]["case_ids"] = []
        self.collect(self.write_draft(draft, "bad.json"), expect=2)
        self.assertFalse((self.run_dir / "analysis" / "evidence_set.json").exists())

    def test_collect_without_prepare_exit_2(self):
        self.create_and_snapshot()
        self.collect(self.tmp / "whatever.json", expect=2)

    def test_collect_wrong_state_exit_3(self):
        self.ar("run", "create", "--config", str(self.config_path),
                "--run-id", RUN_ID, expect=0)
        self.collect(self.tmp / "whatever.json", expect=3)

    def test_completed_analyze_replay_exit_3(self):
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        self.collect(self.default_draft())
        self.prepare(root, expect=3)
        self.collect(self.default_draft(), expect=3)

    def test_same_input_same_draft_rerun_skips_identical(self):
        """幂等：同输入同草稿 → 语义一致复用（崩溃恢复形态）。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        draft_path = self.default_draft()
        self.collect(draft_path)
        first = self.evidence()["analysis_draft_hash"]
        self.force_state("baseline_frozen")  # 模拟落盘后、迁移前崩溃
        self.collect(draft_path)
        self.assertEqual(self.state(), "evidence_ready")
        self.assertEqual(self.evidence()["analysis_draft_hash"], first)

    def test_same_input_different_draft_rejected(self):
        """同输入不同草稿：不得静默覆盖正式 EvidenceSet（exit 2）。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        self.collect(self.default_draft())
        self.force_state("baseline_frozen")
        draft = json.loads(self.default_draft().read_text(encoding="utf-8"))
        draft["patterns"][0]["title"] = "完全不同的模式命名"
        self.collect(self.write_draft(draft, "other.json"), expect=2)

    def test_partial_write_recovery(self):
        """正式产物部分写入（report 缺失）后的恢复：重跑补齐并迁移。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        draft_path = self.default_draft()
        self.collect(draft_path)
        (self.run_dir / "analysis" / "report.md").unlink()
        self.force_state("baseline_frozen")
        self.collect(draft_path)
        self.assertTrue((self.run_dir / "analysis" / "report.md").exists())
        self.assertEqual(self.state(), "evidence_ready")

    def test_reflect_on_success_true_changes_hash_and_eligibility(self):
        """reflect_on_success=true → 成功用例可反思，输入哈希变化。"""
        config = H.base_config(self.tmp)
        config["analysis"]["reflect_on_success"] = True
        config_path = H.write_config(self.tmp, config, name="config-reflect.json")
        self.ar("run", "create", "--config", str(config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)
        root = self.export(self.specs())
        self.prepare(root)
        pack = self.pack()
        self.assertTrue(pack["reflect_on_success"])
        self.assertEqual(pack["summary"]["eligible_for_reflection_count"], 3)
        eligible = {c["case_id"]: c["eligible_for_reflection"]
                    for c in pack["cases"]}
        self.assertTrue(all(eligible.values()))
        # 草稿引用成功用例合法；其层次由确定性保持 none，可进入草稿章节映射
        draft = _draft(
            cases=[_draft_case("case-001", "none")],
            input_hash=pack["analysis_input_hash"])
        self.collect(self.write_draft(draft))
        ev = self.evidence()
        self.assertTrue(ev["reflect_on_success"])
        self.assertEqual(ev["summary"]["eligible_for_reflection_count"], 3)

    def test_config_change_does_not_reuse_old_pack(self):
        """配置变化 → 输入哈希变化 → 旧证据包拒绝覆盖（exit 2）。"""
        self.create_and_snapshot()
        root = self.export(self.specs())
        self.prepare(root)
        snapshot = self.run_dir / "config.snapshot.json"
        cfg = json.loads(snapshot.read_text(encoding="utf-8"))
        cfg["config"]["analysis"]["reflect_on_success"] = True
        snapshot.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        self.prepare(root, expect=2)  # 语义哈希不一致，禁止覆盖

    def test_fixed_constant_override_fails_closed(self):
        """v0.12 固定安全常量在配置中给出不同取值 → prepare exit 2。"""
        cfg = H.base_config(self.tmp)
        cfg["analysis"]["unknown_on_missing_evidence"] = False
        config_path = H.write_config(self.tmp, cfg, name="config-strict.json")
        self.ar("run", "create", "--config", str(config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)
        root = self.export([
            H.eval_case_spec("case-001", score=1),
            H.eval_case_spec("case-002", score=4),
            H.eval_case_spec("case-003", score=4),
        ])
        proc = self.prepare(root, expect=2)
        self.assertIn("固定安全常量", proc.stderr)
        self.assertEqual(self.state(), "baseline_frozen")
        self.assertFalse((self.run_dir / "analysis").exists())

    def test_max_trace_events_override_fails_closed(self):
        cfg = H.base_config(self.tmp)
        cfg["analysis"]["max_trace_events_per_case"] = 50
        config_path = H.write_config(self.tmp, cfg, name="config-trace.json")
        self.ar("run", "create", "--config", str(config_path),
                "--run-id", RUN_ID, expect=0)
        self.ar("snapshot", "--run", str(self.run_dir),
                "--split-manifest", str(self.split_path), expect=0)
        root = self.export(self.specs())
        proc = self.prepare(root, expect=2)
        self.assertIn("固定安全常量", proc.stderr)


class TestEvidenceSetSchemaNegative(unittest.TestCase):
    """证据集 schema 拒绝语义错误但结构合法的层次枚举（golden 之外的定点检查）。"""

    def test_schema_rejects_bad_layer_in_case(self):
        golden = json.loads((SKILL_ROOT / "tests" / "golden" / "evidence_set"
                             / "valid.json").read_text(encoding="utf-8"))
        golden["cases"][0]["layer"] = "skill_rule_gap"  # 不属于七类确定性层次
        with self.assertRaises(SchemaError):
            validate(golden, load_schema("evidence_set.schema.json"))

    def test_schema_rejects_weak_upstream(self):
        """upstream 必须是严格五键结构，任意 object 不再通过。"""
        golden = json.loads((SKILL_ROOT / "tests" / "golden" / "evidence_set"
                             / "valid.json").read_text(encoding="utf-8"))
        golden["upstream"] = {"eval_dir_hash": golden["eval_dir_hash"]}
        with self.assertRaises(SchemaError):
            validate(golden, load_schema("evidence_set.schema.json"))


if __name__ == "__main__":
    unittest.main()
