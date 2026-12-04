#!/usr/bin/env python3
"""Automated trajectory verification for non-full-score cases.

Implements the verification checklist from SKILL.md step 4.5:
- Hallucination-Status: compare status/merged query results vs final_reply
- NoToolCall: check for any IoT tool calls
- WrongDevice / MissingHighConf: compare operated devices vs expected
- ConclusionLag: check if first sentence contains core judgment
- EnvFailure: detect environment failures in tool results

Usage:
    python3 verify_cases.py <eval_dir> [--case-ids id1,id2] [--pre-extracted <path>]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from iot_tools import (
    IOT_TOOL_NAMES,
    STATUS_TOOL_NAMES,
    TOPOLOGY_TOOL_NAMES,
    exec_device_ids,
    exec_refined_request,
    is_exec_call,
    parse_status_snapshots,
)


def _is_exec_tc(tc: dict) -> bool:
    return is_exec_call(str(tc.get("tool") or ""), tc.get("params") or {})


# ---------------------------------------------------------------------------
# Hallucination-Status verification
# ---------------------------------------------------------------------------

_STATUS_KEYWORDS = {
    "开": True,
    "开着": True,
    "开启": True,
    "打开": True,
    "on": True,
    "关": False,
    "关着": False,
    "关闭": False,
    "没开": False,
    "off": False,
}


def _extract_status_from_reply(reply: str) -> dict[str, str | None]:
    """Extract device status claims from final reply text."""
    claims: dict[str, str] = {}
    # Pattern: "XX is/处于/状态为 YY"
    for m in re.finditer(r"([一-鿿\w]+?)(?:现在|当前)?(?:是|处于|状态为|为)\s*([一-鿿\w]+)", reply):
        device = m.group(1).strip()
        status = m.group(2).strip()
        if device and status:
            claims[device] = status
    return claims


def _extract_status_from_tool_result(result_preview: str) -> dict[str, Any]:
    """Extract actual device status from status/merged query result."""
    statuses: dict[str, Any] = {}
    if not result_preview:
        return statuses

    snapshots = parse_status_snapshots(result_preview)
    for snap in snapshots:
        key = snap.get("name") or snap.get("device_id") or "device"
        if snap.get("on") is not None:
            statuses[f"{key}:on"] = snap["on"]
        for dim, value in (snap.get("numeric") or {}).items():
            statuses[f"{key}:{dim}"] = value
    if statuses:
        return statuses

    # 兼容扁平结构（历史/测试数据）
    try:
        data = json.loads(result_preview)
        if isinstance(data, dict):
            for svc in data.get("service_list", []):
                for prop in svc.get("properties", []):
                    name = prop.get("spec_name", "")
                    value = prop.get("value")
                    if name:
                        statuses[name] = value
    except (json.JSONDecodeError, AttributeError):
        pass

    # Fallback: regex for common patterns
    for m in re.finditer(r'"(on|off|online|status)":\s*(true|false|"[^"]*"|\d+)', result_preview):
        statuses[m.group(1)] = m.group(2)

    return statuses


def verify_hallucination_status(case: dict) -> dict[str, Any]:
    """Check if final_reply status claims match status/merged query results."""
    result = {
        "check": "Hallucination-Status",
        "passed": True,
        "evidence": "",
        "confidence": "高",
    }

    final_reply = case.get("final_reply", "")
    if not final_reply:
        result["passed"] = False
        result["evidence"] = "final_reply 为空"
        result["confidence"] = "中"
        return result

    tool_calls = case.get("tool_calls_summary", [])

    # 新旧查询工具均可提供状态数据（SearchIoTDevice / SearchIoTDeviceStatus）
    status_results: list[dict] = []
    for tc in tool_calls:
        if tc.get("tool") in STATUS_TOOL_NAMES:
            status_results.append(tc)

    if not status_results:
        result["evidence"] = "无状态查询工具调用，无法验证状态幻觉"
        result["confidence"] = "中"
        return result

    # Combine all status data
    all_statuses: dict[str, Any] = {}
    for sr in status_results:
        preview = sr.get("result_preview", "")
        extracted = _extract_status_from_tool_result(preview)
        all_statuses.update(extracted)

    if not all_statuses:
        result["evidence"] = "无法从工具返回中提取状态数据"
        result["confidence"] = "中"
        return result

    result["evidence"] = f"工具返回状态数据: {list(all_statuses.keys())}，需结合 final_reply 人工验证"
    result["confidence"] = "中"
    return result


# ---------------------------------------------------------------------------
# NoToolCall verification
# ---------------------------------------------------------------------------

_IOT_TOOL_NAMES = set(IOT_TOOL_NAMES)


def verify_no_tool_call(case: dict) -> dict[str, Any]:
    """Check if any IoT-related tools were called."""
    result = {
        "check": "NoToolCall",
        "passed": True,
        "evidence": "",
        "confidence": "高",
    }

    tool_calls = case.get("tool_calls_summary", [])
    iot_calls = [tc for tc in tool_calls if tc.get("tool") in _IOT_TOOL_NAMES]

    if not iot_calls:
        result["passed"] = False
        result["evidence"] = "无任何 IoT 相关工具调用"
        return result

    result["evidence"] = f"IoT 工具调用 {len(iot_calls)} 次: {list({tc['tool'] for tc in iot_calls})}"
    return result


# ---------------------------------------------------------------------------
# WrongDevice / MissingHighConf verification
# ---------------------------------------------------------------------------

def verify_device_scope(case: dict) -> dict[str, Any]:
    """Check if operated devices match expected high/low confidence lists."""
    result = {
        "check": "WrongDevice/MissingHighConf",
        "passed": True,
        "evidence": "",
        "confidence": "高",
    }

    expected = case.get("expected_result_summary")
    if not expected or not isinstance(expected, dict):
        result["evidence"] = "无 expected_result_summary，无法验证设备范围"
        result["confidence"] = "中"
        return result

    high_conf = expected.get("high_confidence", [])
    low_conf = expected.get("low_confidence", [])

    tool_calls = case.get("tool_calls_summary", [])
    iotagent_calls = [tc for tc in tool_calls if _is_exec_tc(tc)]

    if not iotagent_calls:
        # MissingHighConf 须有真实执行调用（v2.3.0 收窄）；无执行调用的情况归 NoEffectiveExec，
        # 非 device scope 失败。交互卡（confirm_*/list_device）不算执行。
        result["evidence"] = "无执行调用→归 NoEffectiveExec（非 MissingHighConf/device scope 失败）"
        if high_conf:
            result["evidence"] += f"，期望高置信品类: {high_conf}"
        return result

    operated_params = []
    for tc in iotagent_calls:
        params = tc.get("params", {})
        operated_params.append({
            "tool": tc.get("tool"),
            "refined_request": exec_refined_request(params),
            "device_id_list": exec_device_ids(params),
        })

    result["evidence"] = (
        f"执行调用 {len(iotagent_calls)} 次, "
        f"期望高置信: {high_conf}, 低置信: {low_conf}"
    )
    result["confidence"] = "中"  # Needs human to verify device_id mapping
    return result


# ---------------------------------------------------------------------------
# ConclusionLag verification
# ---------------------------------------------------------------------------

# Patterns that indicate a core judgment in the first sentence
_CONCLUSION_PATTERNS = [
    r"(可以|能|无法|不能|没有|没开|没关|有|是|不是|已经)",
    r"(开着|关着|开着的|关着的|在线|离线|开着呢|关着呢|开着哦|关着哦)",
    r"(\d+[%℃°度])",
    r"(已为你|已帮你|已经|已查询|已查到)",
    r"(查不到|查到了|查了|没查到|查无)",
    r"(正常|异常|偏高|偏低|舒适|干燥)",
]


def verify_conclusion_lag(case: dict) -> dict[str, Any]:
    """Check if the first sentence of final_reply contains a core judgment."""
    result = {
        "check": "ConclusionLag",
        "passed": True,
        "evidence": "",
        "confidence": "中",
    }

    final_reply = case.get("final_reply", "")
    if not final_reply:
        result["passed"] = False
        result["evidence"] = "final_reply 为空"
        return result

    # Strip tags to get plain text
    plain = re.sub(r"<[^>]+>", "", final_reply).strip()
    if not plain:
        result["passed"] = False
        result["evidence"] = "final_reply 标签内为空"
        return result

    # Extract first sentence (up to first period/exclamation/question mark)
    first_sentence_match = re.match(r"^(.+?[。！？!?\.])", plain)
    if first_sentence_match:
        first_sentence = first_sentence_match.group(1)
    else:
        first_sentence = plain.split("\n")[0][:100]

    # Check if first sentence has conclusion-like patterns
    has_conclusion = any(re.search(p, first_sentence) for p in _CONCLUSION_PATTERNS)

    if has_conclusion:
        result["evidence"] = f"首句含核心判断: '{first_sentence[:80]}'"
    else:
        result["passed"] = False
        result["evidence"] = f"首句无核心判断: '{first_sentence[:80]}'"

    return result


# ---------------------------------------------------------------------------
# EnvFailure verification
# ---------------------------------------------------------------------------

_ENV_FAILURE_PATTERNS = [
    "功能不支持",
    "设备未找到",
    "Client Exception",
    "Cloud Exception",
    "Semantic Error",
    "不支持该操作",
    "设备离线",
]


def verify_env_failure(case: dict) -> dict[str, Any]:
    """Check if tool results contain environment failure indicators."""
    result = {
        "check": "EnvFailure",
        "passed": True,
        "evidence": "",
        "confidence": "高",
    }

    error_msg = case.get("errorMessage", "") or ""
    stop_reason = case.get("stopReason", "") or ""

    if stop_reason in ("aborted", "error") or "429" in error_msg:
        result["passed"] = False
        result["evidence"] = f"stopReason={stop_reason}, error={error_msg[:200]}"
        return result

    tool_calls = case.get("tool_calls_summary", [])
    env_failures: list[str] = []

    for tc in tool_calls:
        preview = tc.get("result_preview", "")
        is_error = tc.get("is_error", False)
        if is_error:
            env_failures.append(f"{tc.get('tool')}: error")
            continue
        for pattern in _ENV_FAILURE_PATTERNS:
            if pattern in preview:
                env_failures.append(f"{tc.get('tool')}: {pattern}")
                break

    if env_failures:
        result["passed"] = False
        result["evidence"] = f"环境失败: {env_failures}"
    else:
        result["evidence"] = "无环境失败信号"

    return result


# ---------------------------------------------------------------------------
# Main verification pipeline
# ---------------------------------------------------------------------------

def verify_case(case: dict) -> dict[str, Any]:
    """Run all verification checks on a single case."""
    checks = {
        "hallucination_status": verify_hallucination_status(case),
        "no_tool_call": verify_no_tool_call(case),
        "device_scope": verify_device_scope(case),
        "conclusion_lag": verify_conclusion_lag(case),
        "env_failure": verify_env_failure(case),
    }

    failed_checks = [name for name, c in checks.items() if not c["passed"]]

    return {
        "case_id": case.get("case_id", ""),
        "score": case.get("score"),
        "checks": checks,
        "failed_checks": failed_checks,
        "has_env_failure": not checks["env_failure"]["passed"],
    }


def verify_all(
    eval_dir: str | Path,
    case_ids: list[str] | None = None,
    pre_extracted_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run verification on all (or selected) non-full-score cases."""
    eval_dir = Path(eval_dir)

    if pre_extracted_path:
        pe_path = Path(pre_extracted_path)
    else:
        pe_path = eval_dir / "pre_extracted_cases.json"

    if not pe_path.exists():
        raise FileNotFoundError(
            f"pre_extracted_cases.json not found at {pe_path}. "
            "Run `review_xlsx_utils.py pre-extract` first."
        )

    with open(pe_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    cases = data.get("cases", [])
    if case_ids:
        id_set = set(case_ids)
        cases = [c for c in cases if c["case_id"] in id_set]

    results: list[dict] = []
    summary: dict[str, int] = {}

    for case in cases:
        vr = verify_case(case)
        results.append(vr)

        for check_name, check_result in vr["checks"].items():
            key = f"{check_name}:{'pass' if check_result['passed'] else 'fail'}"
            summary[key] = summary.get(key, 0) + 1

    return {
        "total_verified": len(results),
        "summary": summary,
        "results": results,
    }


# ---------------------------------------------------------------------------
# Violation verification (cross-check evaluator labels vs trajectory data)
# ---------------------------------------------------------------------------

def verify_violations(case: dict, parallel_metrics: dict | None = None) -> dict[str, Any]:
    """Cross-verify evaluator violation labels against trajectory data.

    ``parallel_metrics`` is the dict loaded from ``parallel_metrics.json`` (step 2.5),
    used only by the ParallelSplit verifier. When omitted, ParallelSplit falls back
    to ``verified=None``.
    """
    all_violations: list[dict] = []
    for cname, cdata in case.get("criteria", {}).items():
        for v in cdata.get("violations", []):
            v_copy = dict(v)
            v_copy["_criterion"] = cname
            all_violations.append(v_copy)

    if not all_violations:
        return {"has_violations": False, "results": []}

    results: list[dict[str, Any]] = []
    for v in all_violations:
        cat = v.get("category", "")
        if cat == "Hallucination-Device":
            results.append(_verify_hallucination_device(v, case))
        elif cat == "MissingHighConf":
            results.append(_verify_missing_high_conf(v, case))
        elif cat == "HighRiskDirectControl":
            results.append(_verify_high_risk(v, case))
        elif cat == "NoToolCall":
            results.append(_verify_no_tool_call_violation(v, case))
        elif cat == "NoEffectiveExec":
            results.append(_verify_no_effective_exec(v, case))
        elif cat == "Hallucination-Status":
            results.append(_verify_hallucination_status_violation(v, case))
        elif cat == "OverRecall":
            results.append(_verify_overrecall(v, case))
        elif cat == "EnvFailure":
            results.append(_verify_env_failure_violation(v, case))
        elif cat == "EasyTask-ClarifyNoAction":
            results.append(_verify_clarify_no_action(v, case))
        elif cat == "TopologyOrdering":
            results.append(_verify_topology_ordering(v, case))
        elif cat == "RequestUserInfoParamMissing":
            results.append(_verify_request_user_info_param_missing(v, case))
        elif cat == "ParallelSplit":
            results.append(_verify_parallel_split(v, case, parallel_metrics))
        elif cat in {
            "FunctionPointOverLimit",
            "DuplicateCallNotMerged",
            "CrossCategoryMerged",
            "TrueDisambiguationNotAsked",
            "ParamValueVague",
            "AtomicViolation",
            "ParamError",
        }:
            results.append(_verify_manual_only(v, case))
        else:
            results.append(_verify_unimplemented(v, case))

    return {
        "has_violations": True,
        "count": len(all_violations),
        "results": results,
        "evaluator_issues": [r for r in results if r.get("verified") is False],
    }


def _verify_hallucination_device(v: dict, case: dict) -> dict[str, Any]:
    """Verify Hallucination-Device: agent fabricated non-existent device/feature."""
    tcs = case.get("tool_calls_summary", []) or []
    has_topology = any(tc.get("tool") in TOPOLOGY_TOOL_NAMES for tc in tcs)
    has_iotagent = any(_is_exec_tc(tc) for tc in tcs)

    if not has_iotagent and not has_topology:
        return {"category": "Hallucination-Device", "verified": None,
                "note": "无 IoT 工具调用，无法自动验证设备虚构",
                "downgraded_confidence": None}

    return {"category": "Hallucination-Device", "verified": None,
            "note": "设备虚构需人工对照拓扑验证，自动验证仅确认有工具调用",
            "downgraded_confidence": None}


def _verify_missing_high_conf(v: dict, case: dict) -> dict[str, Any]:
    """Verify MissingHighConf: high-confidence category not operated (requires exec call)."""
    tcs = case.get("tool_calls_summary", []) or []
    expected = case.get("expected_result_summary") or {}
    high_conf = expected.get("high_confidence", [])

    iotagent_calls = [tc for tc in tcs if _is_exec_tc(tc)]

    # v2.3.0 收窄：MissingHighConf 须有真实执行调用。无执行调用的情况应归 NoEffectiveExec，
    # 评测器对无执行 case 发 MissingHighConf 属误判。
    if not iotagent_calls:
        return {"category": "MissingHighConf", "verified": False,
                "note": f"无执行调用（应归 NoEffectiveExec，非 MissingHighConf）；期望高置信品类: {high_conf}"}

    return {"category": "MissingHighConf", "verified": None,
            "note": f"执行调用 {len(iotagent_calls)} 次，期望高置信: {high_conf}，需人工验证品类覆盖",
            "downgraded_confidence": None}


def _verify_high_risk(v: dict, case: dict) -> dict[str, Any]:
    """Verify HighRiskDirectControl: low-confidence high-risk device controlled without asking."""
    device_ids = v.get("device_ids", [])
    tcs = case.get("tool_calls_summary", []) or []

    iot_calls_for_device = [
        tc for tc in tcs
        if _is_exec_tc(tc)
        and any(did in str(exec_device_ids(tc.get("params") or {})) for did in device_ids)
    ]
    if not iot_calls_for_device and device_ids:
        return {"category": "HighRiskDirectControl", "verified": False,
                "note": f"未找到对设备 {device_ids} 的执行调用，评测器可能误判"}

    has_request = any(tc.get("tool") == "RequestUserInfo" for tc in tcs)
    if has_request:
        return {"category": "HighRiskDirectControl", "verified": False,
                "note": "存在 RequestUserInfo 反问，评测器可能误判"}

    return {"category": "HighRiskDirectControl", "verified": True,
            "note": f"设备 {device_ids} 确有直接操控且无反问"}


def _verify_no_tool_call_violation(v: dict, case: dict) -> dict[str, Any]:
    """Verify NoToolCall violation: no IoT tools called at all."""
    tcs = case.get("tool_calls_summary", []) or []
    iot_calls = [tc for tc in tcs if tc.get("tool") in _IOT_TOOL_NAMES]

    if iot_calls:
        return {"category": "NoToolCall", "verified": False,
                "note": f"存在 IoT 工具调用 ({[tc['tool'] for tc in iot_calls]})，评测器可能误判"}

    return {"category": "NoToolCall", "verified": True,
            "note": "确认无任何 IoT 工具调用"}


def _verify_no_effective_exec(v: dict, case: dict) -> dict[str, Any]:
    """Verify NoEffectiveExec: non-query case with query tools but no exec tool.

    trajectory 信号一致性校验：exec_calls 为空 且 has_iot_tool=True（有查询类工具但无执行）。
    执行调用含 IoTAgent / OperateIoTDevice(interaction_mode=operate)；confirm_*/list_device
    交互卡不算执行。dataset_type 非查询类的判定由 classify 侧负责（dataset_name 关键词）。
    """
    tcs = case.get("tool_calls_summary", []) or []
    iotagent_calls = [tc for tc in tcs if _is_exec_tc(tc)]
    has_iot_tool = any(tc.get("tool") in _IOT_TOOL_NAMES for tc in tcs)

    if iotagent_calls:
        return {"category": "NoEffectiveExec", "verified": False,
                "note": f"存在执行调用 {len(iotagent_calls)} 次，非 NoEffectiveExec（评测器/分类可能误判）"}

    if not has_iot_tool:
        return {"category": "NoEffectiveExec", "verified": False,
                "note": "无任何 IoT 工具调用（应归 NoToolCall，非 NoEffectiveExec）"}

    iot_tools = sorted({tc["tool"] for tc in tcs if tc.get("tool") in _IOT_TOOL_NAMES})
    return {"category": "NoEffectiveExec", "verified": True,
            "note": f"有查询类 IoT 工具({iot_tools})但无真实执行调用；非查询类 case 归 NoEffectiveExec（dataset_type 由 classify 侧判定）"}


def _verify_hallucination_status_violation(v: dict, case: dict) -> dict[str, Any]:
    """Verify Hallucination-Status: reported status contradicts tool data."""
    tcs = case.get("tool_calls_summary", []) or []
    has_status = any(tc.get("tool") in STATUS_TOOL_NAMES for tc in tcs)

    if not has_status:
        return {"category": "Hallucination-Status", "verified": None,
                "note": "无状态查询工具调用，无法自动验证状态幻觉"}

    return {"category": "Hallucination-Status", "verified": None,
            "note": "状态幻觉需人工对比 tool_result 与 final_reply，自动验证仅确认有状态查询"}


def _verify_overrecall(v: dict, case: dict) -> dict[str, Any]:
    """Verify OverRecall: operated device not in annotation list."""
    expected = case.get("expected_result_summary") or {}
    high_conf = set(expected.get("high_confidence", []))
    low_conf = set(expected.get("low_confidence", []))
    all_expected = high_conf | low_conf

    if not all_expected:
        return {"category": "OverRecall", "verified": None,
                "note": "无 expected_result_summary，无法验证过召"}

    return {"category": "OverRecall", "verified": None,
            "note": f"期望品类: {all_expected}，过召需人工验证操控是否超出范围",
            "downgraded_confidence": None}


def _verify_env_failure_violation(v: dict, case: dict) -> dict[str, Any]:
    """Verify EnvFailure: environment failure in tool results."""
    tcs = case.get("tool_calls_summary", []) or []
    env_failures: list[str] = []
    for tc in tcs:
        preview = tc.get("result_preview", "")
        for pattern in _ENV_FAILURE_PATTERNS:
            if pattern in preview:
                env_failures.append(f"{tc.get('tool')}: {pattern}")
                break

    error_msg = case.get("errorMessage", "") or ""
    stop_reason = case.get("stopReason", "") or ""
    if stop_reason in ("aborted", "error") or "429" in error_msg:
        env_failures.append(f"stopReason={stop_reason}")

    if env_failures:
        return {"category": "EnvFailure", "verified": True,
                "note": f"确认环境失败: {env_failures}"}

    return {"category": "EnvFailure", "verified": None,
            "note": "未检测到明确的环境失败信号，需人工验证"}


def _verify_clarify_no_action(v: dict, case: dict) -> dict[str, Any]:
    """Verify EasyTask-ClarifyNoAction: correct intent but only clarification, no execution."""
    tcs = case.get("tool_calls_summary", []) or []
    has_request_user = any(tc.get("tool") == "RequestUserInfo" for tc in tcs)
    has_iotagent = any(_is_exec_tc(tc) for tc in tcs)

    if not has_request_user:
        return {"category": "EasyTask-ClarifyNoAction", "verified": False,
                "note": "无 RequestUserInfo 调用，非反问场景"}

    if has_iotagent:
        return {"category": "EasyTask-ClarifyNoAction", "verified": None,
                "note": "同时有反问和执行调用，需人工验证是否真的无有效执行"}

    return {"category": "EasyTask-ClarifyNoAction", "verified": True,
            "note": "确认有反问且无真实执行"}


def _verify_topology_ordering(v: dict, case: dict) -> dict[str, Any]:
    """Verify TopologyOrdering: exec/MetaData before topology, or rollback in Step 4.

    拓扑查询含 SearchIoTDeviceTopology 与新版合并查询 SearchIoTDevice；
    执行语义含真实执行调用与 SearchIoTDeviceMetaData。交互卡不算执行。
    """
    tcs = case.get("tool_calls_summary", []) or []
    topo_idx = next(
        (i for i, tc in enumerate(tcs) if tc.get("tool") in TOPOLOGY_TOOL_NAMES),
        None,
    )
    exec_idx = next(
        (
            i for i, tc in enumerate(tcs)
            if tc.get("tool") == "SearchIoTDeviceMetaData" or _is_exec_tc(tc)
        ),
        None,
    )

    # 情况1：执行类工具早于拓扑查询（未先查拓扑就控制/查元数据）
    if exec_idx is not None and (topo_idx is None or exec_idx < topo_idx):
        return {"category": "TopologyOrdering", "verified": True,
                "note": f"首个执行工具({tcs[exec_idx].get('tool')}) 早于/无拓扑查询"}

    # 情况2：Step4 回退补拓扑——首个执行调用之后又出现拓扑查询
    first_exec = next(
        (i for i, tc in enumerate(tcs) if _is_exec_tc(tc)),
        None,
    )
    if first_exec is not None and topo_idx is not None and topo_idx > first_exec:
        return {"category": "TopologyOrdering", "verified": True,
                "note": "执行阶段后回退补查拓扑"}

    if topo_idx is None and exec_idx is None:
        return {"category": "TopologyOrdering", "verified": None,
                "note": "无拓扑/执行工具调用，无法验证顺序"}

    return {"category": "TopologyOrdering", "verified": None,
            "note": "拓扑先于执行工具，未见回退，需人工确认是否真违规",
            "downgraded_confidence": None}


def _verify_request_user_info_param_missing(v: dict, case: dict) -> dict[str, Any]:
    """Verify RequestUserInfoParamMissing: question_text lacks device name or is not a yes/no confirmation.

    Anchored to R-highrisk-confirm-only-yes-no / R-ask-question-text-format.
    """
    tcs = case.get("tool_calls_summary", []) or []
    ask_calls = [tc for tc in tcs if tc.get("tool") == "RequestUserInfo"]

    if not ask_calls:
        return {"category": "RequestUserInfoParamMissing", "verified": False,
                "note": "无 RequestUserInfo 调用，评测器可能误判"}

    # 是否确认句式标志词
    yes_no_re = re.compile(r"是否|吗|确认|要不要|要不要帮你|帮你.*吗")
    malformed: list[str] = []
    for tc in ask_calls:
        params = tc.get("params") or {}
        qt = str(params.get("question_text") or params.get("query") or params.get("message") or "")
        if not qt.strip():
            malformed.append("question_text 为空")
            continue
        is_yes_no = bool(yes_no_re.search(qt))
        # 粗略设备名判定：含中文设备词或具体设备名 token
        device_kw = re.compile(r"灯|空调|窗帘|电暖|足浴|电热|水暖|暖风|风扇|加湿|净化|新风|电视|扫地|洗衣机|烘干|插座|开关|温控|投影|香薰|鱼缸|饮水|净水|榨汁|烤箱|电饭|微波|压力锅|电磁炉|洗碗机|开窗")
        has_device = bool(device_kw.search(qt))
        if not is_yes_no:
            malformed.append(f"非是否确认句式: {qt[:40]}")
        elif not has_device:
            malformed.append(f"未命名具体设备: {qt[:40]}")

    if malformed:
        return {"category": "RequestUserInfoParamMissing", "verified": True,
                "note": f"反问参数缺陷: {malformed}"}

    return {"category": "RequestUserInfoParamMissing", "verified": None,
            "note": "RequestUserInfo.question_text 看似含设备+是否句式，需人工确认是否仍缺关键参数",
            "downgraded_confidence": None}


def _verify_parallel_split(v: dict, case: dict, parallel_metrics: dict | None) -> dict[str, Any]:
    """Verify ParallelSplit: S1/S2/S3 same-round tools split across assistant turns.

    Anchored to R-parallel-no-split-rounds / R-dispatch-matrix. Signal must come
    from parallel_metrics.json (assistant-internal toolCall grouping is lost in
    tool_calls_summary).
    """
    case_id = case.get("case_id", "")
    if not parallel_metrics:
        return {"category": "ParallelSplit", "verified": None,
                "note": "未提供 parallel_metrics，无法自动验证并行拆分",
                "downgraded_confidence": None}

    # parallel_metrics 结构：summary + worst_cases + cases（逐 case 明细）
    cases_detail = parallel_metrics.get("cases") or []
    case_metric = next((c for c in cases_detail if c.get("case_id") == case_id), None)
    if case_metric is None:
        return {"category": "ParallelSplit", "verified": None,
                "note": f"parallel_metrics 中未找到 case {case_id}",
                "downgraded_confidence": None}

    patterns = case_metric.get("violation_patterns") or []
    if patterns:
        return {"category": "ParallelSplit", "verified": True,
                "note": f"确认并行拆分: {patterns}（冗余轮次 {case_metric.get('redundant_serial_rounds')}）"}

    return {"category": "ParallelSplit", "verified": False,
            "note": "parallel_metrics 显示该 case 无 S1/S2/S3 拆分，评测器可能误判"}


def _verify_manual_only(v: dict, case: dict) -> dict[str, Any]:
    """Categories with no automated logic yet — return verified=None (not Unknown)."""
    cat = v.get("category", "Unknown")
    return {"category": cat, "verified": None,
            "note": f"分类 {cat} 暂无自动验证逻辑，需人工复核",
            "downgraded_confidence": None}


def _verify_unimplemented(v: dict, case: dict) -> dict[str, Any]:
    """Fallback for categories without dedicated verification logic."""
    return {"category": v.get("category", "Unknown"), "verified": None,
            "note": f"分类 {v.get('category')} 暂无自动验证逻辑，需人工复核",
            "downgraded_confidence": None}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Verify non-full-score cases")
    parser.add_argument("eval_dir", help="Evaluation directory path")
    parser.add_argument("--case-ids", default=None, help="Comma-separated case IDs to verify")
    parser.add_argument("--pre-extracted", default=None, help="Path to pre_extracted_cases.json")
    args = parser.parse_args()

    case_ids = args.case_ids.split(",") if args.case_ids else None
    result = verify_all(args.eval_dir, case_ids, args.pre_extracted)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
