#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IoT 评测效率指标统计：工具调用有效率 / 并行率 / 规划步数效率 / 每次规划平均工具数。

数据源：<eval_dir>/cases/<case_id>/trajectory.json 的 trajectory 字段。
业务规则锚定：iot-control SKILL.md 调度矩阵（7 路径 × S1/S2/S3/S4）。

复用 analyze_parallel_metrics.py 的解析函数（_load_cases / _extract_tool_groups /
_calc_s1 / _calc_s2 / _calc_s3 / _is_iot_case）。

用法：
    python3 iot_efficiency_metrics.py <eval_dir> [--json <path>] [--csv <path>]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

# 同目录 import 复用解析逻辑
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from analyze_parallel_metrics import (  # noqa: E402
    _load_cases,
    _extract_tool_groups,
    _calc_s1,
    _calc_s2,
    _calc_s3,
    _is_iot_case,
)
from iot_tools import EXEC_TOOL_NAMES, is_exec_call  # noqa: E402

# ----------------------------------------------------------------------------
# 调度矩阵最优值表（path -> (optimal_steps, optimal_base_calls)）
# optimal_base_calls 不含 S3 的 N（场景推理 N 由实际非续接 IoTAgent 数补足）
# ----------------------------------------------------------------------------
OPTIMAL_TABLE: dict[str, tuple[int, int]] = {
    "纯开关": (2, 3),        # S1(2) + S3(1)
    "绝对值/模式": (3, 4),   # S1(2) + S2(1) + S3(1)
    "相对调节": (3, 5),      # S1(2) + S2(2) + S3(1)
    "状态查询": (2, 3),      # S1(2) + S2(1)
    "条件控制": (3, 4),      # S1(2) + S2(1) + S3(1)
    "场景推理": (3, 5),      # S1-B(3) + S2(2) + N  -> base 5, +N
    "场景推理(含高危)": (4, 7),  # S1-B(3) + S2(2) + S3(1) + S4(1)
    "unknown": (3, 4),      # 兜底
}

# 高危发热类设备关键词（场景推理(含高危) 判定用）
HIGH_RISK_KEYWORDS = [
    "电暖器", "电暖气", "暖风机", "小太阳", "电热毯", "水暖毯",
    "足浴盆", "足浴", "泡脚桶", "浴霸", "热风机",
]

# 场景/感受词
SCENE_KEYWORDS = [
    "睡觉", "入睡", "睡一觉", "起床", "出门", "回家", "看剧", "观影", "看电影",
    "做饭", "洗漱", "洗澡", "泡脚", "清洁", "打扫", "加班", "工作", "办公",
    "运动", "瑜伽", "派对", "聚会", "来客", "招待", "宝宝", "哄",
    "舒服", "舒适", "惬意", "放松", "氛围", "环境", "温馨", "暖和",
    "有点冷", "有点热", "有点闷", "闷热", "潮湿", "干燥", "空气清新", "清新", "去味",
    "看电视", "追剧", "休息", "睡眠", "做客", "顾客",
]

# 视为「必要开销」不计入实际调用数的 label（技能文档加载）
OVERHEAD_LABELS = {"read:SKILL"}

# 实际 IoT 工具执行 label（用于判定 case 是否真正进入 IoT 流程；仅 read:SKILL 不算）
IOT_EXECUTION_LABELS = {
    "SearchIoTDevice", "SearchIoTDeviceTopology", "SearchIoTDeviceMetaData",
    "SearchIoTDeviceStatus", "SearchLocalDeviceStatus",
    "IoTAgent", "OperateIoTDevice", "RequestUserInfo",
}


def classify_path(query: str, groups: list[dict]) -> str:
    """按规则关键词将 case 分到 7 路径之一。groups 用于检测高危设备/续接。"""
    q = query or ""

    # 检测 trajectory 是否涉及高危设备（IoTAgent refined_request 或 query 含高危词）
    text_for_risk = q
    for g in groups:
        for c in g["calls"]:
            if c.get("refined_request"):
                text_for_risk += " " + c["refined_request"]
    has_high_risk = any(kw in text_for_risk for kw in HIGH_RISK_KEYWORDS)

    is_scene = any(kw in q for kw in SCENE_KEYWORDS)

    # 1. 场景推理(含高危)
    if is_scene and has_high_risk:
        return "场景推理(含高危)"
    # 2. 条件控制
    if any(k in q for k in ["如果", "没开的话", "没关的话", "的话就", "的话帮"]):
        return "条件控制"
    # 3. 状态查询
    if any(k in q for k in ["查询", "查一下", "看看", "看下", "多少", "开了吗", "关了吗",
                             "有没有", "状态", "是不是", "在线吗", "电量", "滤芯", "耗材"]):
        return "状态查询"
    # 4. 绝对值/模式
    if any(k in q for k in ["调到", "设置为", "切换到", "调成", "设为", "调至", "开到"]):
        return "绝对值/模式"
    # 5. 相对调节
    if any(k in q for k in ["调高", "调低", "更亮", "更暗", "亮一点", "暗一点",
                             "高一点", "低一点", "一点", "一些", "稍微"]):
        return "相对调节"
    # 6. 场景推理
    if is_scene:
        return "场景推理"
    # 7. 纯开关（兜底）
    if any(k in q for k in ["打开", "关闭", "开一下", "关一下", "开启", "关掉", "拉开", "合上"]):
        return "纯开关"
    return "unknown"


def _count_calls(groups: list[dict]) -> tuple[int, int, int]:
    """返回 (actual_calls 去 overhead, 真实执行调用数, total_toolcall)。

    - 真实执行 = IoTAgent / OperateIoTDevice(interaction_mode=operate)；
      confirm_*/list_device 交互卡不计入 S3 并行机会。
    - 续接（prev_execution_id）不计入首次执行数。
    """
    actual = 0
    exec_n = 0
    total = 0
    for g in groups:
        for c in g["calls"]:
            total += 1
            label = c["label"]
            if label in OVERHEAD_LABELS:
                continue
            actual += 1
            if (
                label in EXEC_TOOL_NAMES
                and is_exec_call(label, c.get("params"))
                and not c.get("has_prev_execution_id")
            ):
                exec_n += 1
    return actual, exec_n, total


def _has_continuation(groups: list[dict]) -> bool:
    return any(c.get("has_prev_execution_id") for g in groups for c in g["calls"])


def _opportunity_stages(path: str, groups: list[dict]) -> dict[str, bool]:
    """该 path 下哪些阶段是『并行机会阶段』。"""
    opp = {"S1": False, "S2": False, "S3": False}
    opp["S1"] = True  # 所有 IoT case 的 S1 都是机会（≥2 工具应并行）
    if path in ("相对调节", "场景推理", "场景推理(含高危)"):
        opp["S2"] = True  # Meta+Status 应并行
    if path in ("场景推理", "场景推理(含高危)"):
        # S3 跨品类 IoTAgent 并行（N>=2 才算机会）
        _, n, _ = _count_calls(groups)
        opp["S3"] = n >= 2
    return opp


def _compute_case(case: dict) -> dict:
    trajectory = case.get("trajectory", [])
    groups = _extract_tool_groups(trajectory)
    path = classify_path(case.get("query", ""), groups)
    actual_calls, iotagent_n, total_toolcall = _count_calls(groups)
    actual_steps = len(groups)
    continuation = _has_continuation(groups)

    # 最优调用数：场景推理补 N
    opt_steps_base, opt_calls_base = OPTIMAL_TABLE.get(path, OPTIMAL_TABLE["unknown"])
    optimal_calls = opt_calls_base
    if path == "场景推理":
        optimal_calls = opt_calls_base + iotagent_n  # base 5 + N
    if continuation:
        opt_steps_base += 1
        optimal_calls += 1  # 续接 IoTAgent
    optimal_steps = opt_steps_base

    # 指标1：有效率
    eff = round(optimal_calls / actual_calls, 4) if actual_calls > 0 else 0.0
    if eff > 1.0:
        eff = 1.0  # 漏调用不记超额
    missed_calls = max(0, optimal_calls - actual_calls)  # 漏调用

    # 指标3：步数效率
    step_eff = round(optimal_steps / actual_steps, 4) if actual_steps > 0 else 0.0
    if step_eff > 1.0:
        step_eff = 1.0

    # 指标2：并行率
    opp = _opportunity_stages(path, groups)
    s1 = _calc_s1(groups)
    s2 = _calc_s2(groups)
    s3 = _calc_s3(groups)
    compliant = 0
    opp_count = 0
    stage_detail = {}
    for name, calc, applicable_default in [("S1", s1, True), ("S2", s2, False), ("S3", s3, False)]:
        if opp.get(name):
            opp_count += 1
            ok = bool(calc.get("pass", True)) and calc.get("extra_rounds", 0) == 0
            if ok:
                compliant += 1
            stage_detail[name] = {"opportunity": True, "compliant": ok, "extra_rounds": calc.get("extra_rounds", 0)}
        else:
            stage_detail[name] = {"opportunity": False, "compliant": None}
    parallel_rate = round(compliant / opp_count, 4) if opp_count > 0 else None

    # 指标4：每次规划平均工具数（该 case 内）
    tools_per_step = round(total_toolcall / actual_steps, 2) if actual_steps > 0 else 0.0

    return {
        "case_id": case.get("case_id"),
        "query": (case.get("query") or "")[:60],
        "score": case.get("score"),
        "path": path,
        "is_iot_case": _is_iot_case(groups),
        "has_iot_execution": any(c["label"] in IOT_EXECUTION_LABELS for g in groups for c in g["calls"]),
        "optimal_steps": optimal_steps,
        "actual_steps": actual_steps,
        "optimal_calls": optimal_calls,
        "actual_calls": actual_calls,
        "missed_calls": missed_calls,
        "tool_call_efficiency": eff,
        "step_efficiency": step_eff,
        "parallel_rate": parallel_rate,
        "opportunity_stages": opp_count,
        "compliant_stages": compliant,
        "stage_detail": stage_detail,
        "tools_per_step": tools_per_step,
        "total_toolcall": total_toolcall,
        "has_continuation": continuation,
    }


def _pct(values: list[float]) -> dict:
    if not values:
        return {"mean": 0, "p50": 0, "p90": 0}
    s = sorted(values)
    n = len(s)
    return {
        "mean": round(statistics.mean(s), 4),
        "p50": round(s[n // 2], 4),
        "p90": round(s[min(int(n * 0.9), n - 1)], 4),
    }


def _has_valid_assistant_response(
    record: dict,
    trajectory: list[dict] | None = None,
) -> bool:
    """检查 trajectory 最后一条 assistant 消息是否有有效文本回复。

    复刻 utils.evaluation_persistence._has_valid_assistant_response，使聚合口径与
    batch_summary.json -> summary.iot_efficiency_metrics 完全一致（仅聚合 valid case）。

    The compatibility adapter intentionally keeps the large trajectory payload
    in trajectory.json instead of duplicating it into record.json.  Callers
    may pass the already-loaded trajectory through ``trajectory``.
    """
    if trajectory is None:
        trajectory = record.get("trajectory", [])
    if not isinstance(trajectory, list):
        return False
    last_assistant = None
    for msg in trajectory:
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            last_assistant = msg
    if last_assistant is None:
        return False
    content = last_assistant.get("content")
    if not isinstance(content, list) or len(content) == 0:
        return False
    for item in content:
        if (isinstance(item, dict) and item.get("type") == "text"
                and isinstance(item.get("text"), str) and item["text"].strip()):
            return True
    return False


def _load_evaluator_iot_efficiency(eval_dir: str) -> list[dict]:
    """扫描 cases/<case_id>/record.json，提取评测器原算的 metrics.iot_efficiency。

    评测器 ClawIoTAnnotationCheck 把效率指标写入
    result[1].criteria.<name>.metrics.iot_efficiency（每 case 一条，含 path 分类、
    4 个效率指标、optimal/actual calls&steps、stage_detail 等）。

    返回 [{'case_id', **iot_efficiency}, ...]；若任一 case 含该字段即视为评测器已输出，
    由调用方决定是否使用评测器口径。无任何 case 含该字段时返回空列表（触发回退计算）。
    一个 case 多 criterion 时只取第一个含 iot_efficiency 的，避免重复计数。

    仅保留 valid case（最后一条 assistant 消息含有效文本），与 batch_summary.json 聚合口径一致；
    被过滤的 invalid case 数记入返回结果的 invalid_cases 字段（由调用方汇总）。
    """
    items: list[dict] = []
    cases_dir = Path(eval_dir) / "cases"
    if not cases_dir.is_dir():
        return items
    for case_dir in sorted(cases_dir.iterdir()):
        if not case_dir.is_dir():
            continue
        record_path = case_dir / "record.json"
        if not record_path.is_file():
            continue
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        trajectory = record.get("trajectory")
        if not isinstance(trajectory, list):
            trajectory_path = case_dir / "trajectory.json"
            try:
                trajectory_data = json.loads(
                    trajectory_path.read_text(encoding="utf-8")
                )
            except Exception:
                trajectory_data = {}
            if isinstance(trajectory_data, dict):
                trajectory = trajectory_data.get("trajectory", [])
            else:
                trajectory = trajectory_data
        if not _has_valid_assistant_response(record, trajectory):
            continue  # 跳过 invalid case，与 batch_summary.json 口径对齐
        res = record.get("result")
        details = res[1] if isinstance(res, list) and len(res) >= 2 and isinstance(res[1], dict) else (res if isinstance(res, dict) else {})
        criteria = (details or {}).get("criteria") or {}
        if not isinstance(criteria, dict):
            continue
        for _cname, cdetail in criteria.items():
            if not isinstance(cdetail, dict) or cdetail.get("error"):
                continue
            metrics = cdetail.get("metrics") or {}
            eff = metrics.get("iot_efficiency") if isinstance(metrics, dict) else None
            if isinstance(eff, dict):
                item = {"case_id": case_dir.name}
                item.update(eff)
                items.append(item)
                break  # 仅取第一个含 iot_efficiency 的 criterion
    return items


def _aggregate_evaluator_metrics(eval_dir: str, items: list[dict]) -> dict:
    """聚合评测器原算的 iot_efficiency，映射到与 skill 复算一致的输出结构。

    聚合口径与 utils.evaluation_persistence._aggregate_iot_efficiency_items 一致：
      - 工具调用有效率 = Σoptimal_calls / Σactual_calls（仅 aggregate_included 且 actual>0）
      - 工具调用并行率 = Σcompliant_stages / Σopportunity_stages（全部 iot case）
      - 规划步数效率 = Σoptimal_steps / Σactual_steps（仅 aggregate_included 且 actual>0）
      - 每次规划平均工具数 = Σtotal_tool_calls / Σtool_groups
    注意：评测器口径不含「整案并行合规率 / 冗余串行轮次」，那两项由 parallel_metrics 脚本单独计算。
    """
    total_cases = len(items)
    iot = [m for m in items if m.get("has_iot_execution")]
    excluded = [m for m in items if not m.get("has_iot_execution")]

    def _num(m, key):
        v = m.get(key)
        return float(v) if isinstance(v, (int, float)) else 0.0

    eff_items = [
        m for m in iot
        if m.get("tool_call_efficiency_aggregate_included") and _num(m, "actual_calls") > 0
    ]
    step_items = [
        m for m in iot
        if m.get("planning_step_efficiency_aggregate_included") and _num(m, "actual_steps") > 0
    ]
    missed_call_cases = len(iot) - len(eff_items)
    missed_step_cases = len(iot) - len(step_items)

    sum_opt = sum(_num(m, "optimal_calls") for m in eff_items)
    sum_act = sum(_num(m, "actual_calls") for m in eff_items)
    eff_overall = round(sum_opt / sum_act, 4) if sum_act else None

    sum_opp = sum(_num(m, "opportunity_stages") for m in iot)
    sum_comp = sum(_num(m, "compliant_stages") for m in iot)
    par_overall = round(sum_comp / sum_opp, 4) if sum_opp else None
    par_by_stage: dict[str, dict] = {}
    for stage in ["S1", "S2", "S3"]:
        opp = comp = extra = 0
        for m in iot:
            d = ((m.get("stage_detail") or {}).get(stage) or {})
            if d.get("opportunity"):
                opp += 1
                if d.get("compliant"):
                    comp += 1
                extra += int(d.get("extra_rounds") or 0)
        par_by_stage[stage] = {"rate": round(comp / opp, 4) if opp else None,
                               "compliant": comp, "opportunity": opp, "extra_rounds": extra}

    so_s = sum(_num(m, "optimal_steps") for m in step_items)
    sa_s = sum(_num(m, "actual_steps") for m in step_items)
    step_overall = round(so_s / sa_s, 4) if sa_s else None

    sum_calls = sum(_num(m, "total_tool_calls") for m in iot)
    sum_groups = sum(_num(m, "tool_groups") for m in iot)
    tps_overall = round(sum_calls / sum_groups, 2) if sum_groups else None
    tps_dist = _pct([m.get("tools_per_step") for m in iot if isinstance(m.get("tools_per_step"), (int, float))])

    path_dist: dict[str, int] = {}
    for m in iot:
        p = str(m.get("path") or "unknown")
        path_dist[p] = path_dist.get(p, 0) + 1

    # 逐 case 记录（供 CSV；字段对齐 skill 复算的 case 结构）
    case_results = []
    for m in iot:
        case_results.append({
            "case_id": m.get("case_id"),
            "path": m.get("path"),
            "score": None,
            "optimal_steps": m.get("optimal_steps"),
            "actual_steps": m.get("actual_steps"),
            "optimal_calls": m.get("optimal_calls"),
            "actual_calls": m.get("actual_calls"),
            "tool_call_efficiency": m.get("tool_call_efficiency"),
            "step_efficiency": m.get("planning_step_efficiency"),
            "parallel_rate": m.get("tool_call_parallel_rate"),
            "opportunity_stages": m.get("opportunity_stages"),
            "compliant_stages": m.get("compliant_stages"),
            "tools_per_step": m.get("tools_per_step"),
        })

    return {
        "source": "evaluator",
        "eval_dir": eval_dir,
        "total_cases": total_cases,
        "iot_cases": len(iot),
        "excluded_no_iot_exec": len(excluded),
        "missed_call_cases": missed_call_cases,
        "missed_step_cases": missed_step_cases,
        "eff_case_count": len(eff_items),
        "step_case_count": len(step_items),
        "path_distribution": path_dist,
        "tool_call_efficiency": {"overall": eff_overall, "by_path": None},
        "parallel_rate": {"overall": par_overall, "by_stage": par_by_stage},
        "step_efficiency": {"overall": step_overall, "by_path": None},
        "avg_tools_per_step": {"overall": tps_overall, "p50": tps_dist["p50"], "p90": tps_dist["p90"]},
        "cases": case_results,
    }


def compute_metrics(eval_dir: str) -> dict:
    # 优先使用评测器原算的 metrics.iot_efficiency（口径更权威：path 由 LLM judge 分类）。
    # 评测器口径不含整案并行合规率 / 冗余串行轮次（那两项由 parallel_metrics 脚本单独计算）。
    evaluator_items = _load_evaluator_iot_efficiency(eval_dir)
    if evaluator_items:
        return _aggregate_evaluator_metrics(eval_dir, evaluator_items)
    # 回退：评测器未输出效率指标时，基于 trajectory 自行计算
    return _compute_metrics_from_trajectory(eval_dir)


def _compute_metrics_from_trajectory(eval_dir: str) -> dict:
    cases = list(_load_cases(Path(eval_dir)))
    case_results = [_compute_case(c) for c in cases]

    # 仅对「真正进入 IoT 流程」的 case 聚合（排除 SkillRoutingError 等未执行 IoT 工具的 case）
    iot = [r for r in case_results if r["has_iot_execution"]]
    excluded = [r for r in case_results if r["is_iot_case"] and not r["has_iot_execution"]]
    # 漏调用 case（actual < optimal）：有效率/步数效率聚合时排除（属效果问题，不效率）
    eff_cases = [r for r in iot if r["actual_calls"] >= r["optimal_calls"]]
    missed_call_cases = len(iot) - len(eff_cases)
    total_cases = len(case_results)
    iot_count = len(iot)

    # 路径分布（基于全部 iot case）
    path_dist: dict[str, int] = {}
    for r in iot:
        path_dist[r["path"]] = path_dist.get(r["path"], 0) + 1

    # 指标1：有效率（仅 eff_cases，按 Σ最优/Σ实际 加权）
    sum_opt = sum(r["optimal_calls"] for r in eff_cases)
    sum_act = sum(r["actual_calls"] for r in eff_cases)
    eff_overall = round(sum_opt / sum_act, 4) if sum_act else 0
    eff_by_path = {}
    for p in path_dist:
        ps = [r for r in eff_cases if r["path"] == p]
        so, sa = sum(r["optimal_calls"] for r in ps), sum(r["actual_calls"] for r in ps)
        eff_by_path[p] = round(so / sa, 4) if sa else 0

    # 指标2：并行率（Σ合规阶段/Σ机会阶段，全部 iot case）
    sum_opp = sum(r["opportunity_stages"] for r in iot)
    sum_comp = sum(r["compliant_stages"] for r in iot)
    par_overall = round(sum_comp / sum_opp, 4) if sum_opp else 0
    par_by_stage = {}
    for stage in ["S1", "S2", "S3"]:
        so = sum(1 for r in iot if r["stage_detail"][stage]["opportunity"])
        sc = sum(1 for r in iot if r["stage_detail"][stage]["opportunity"] and r["stage_detail"][stage]["compliant"])
        par_by_stage[stage] = {"rate": round(sc / so, 4) if so else None,
                                "compliant": sc, "opportunity": so}

    # 指标3：步数效率（仅 actual_steps>=optimal_steps 的 case）
    step_cases = [r for r in iot if r["actual_steps"] >= r["optimal_steps"]]
    so_s = sum(r["optimal_steps"] for r in step_cases)
    sa_s = sum(r["actual_steps"] for r in step_cases)
    step_overall = round(so_s / sa_s, 4) if sa_s else 0
    step_by_path = {}
    for p in path_dist:
        ps = [r for r in step_cases if r["path"] == p]
        so, sa = sum(r["optimal_steps"] for r in ps), sum(r["actual_steps"] for r in ps)
        step_by_path[p] = round(so / sa, 4) if sa else 0

    # 指标4：每次规划平均工具数
    sum_calls = sum(r["total_toolcall"] for r in iot)
    sum_groups = sum(r["actual_steps"] for r in iot)
    tps_overall = round(sum_calls / sum_groups, 2) if sum_groups else 0
    tps_dist = _pct([r["tools_per_step"] for r in iot])

    return {
        "source": "skill_recompute",
        "eval_dir": eval_dir,
        "total_cases": total_cases,
        "iot_cases": iot_count,
        "excluded_no_iot_exec": len(excluded),
        "missed_call_cases": missed_call_cases,
        "missed_step_cases": iot_count - len(step_cases),
        "eff_case_count": len(eff_cases),
        "step_case_count": len(step_cases),
        "path_distribution": path_dist,
        "tool_call_efficiency": {"overall": eff_overall, "by_path": eff_by_path},
        "parallel_rate": {"overall": par_overall, "by_stage": par_by_stage},
        "step_efficiency": {"overall": step_overall, "by_path": step_by_path},
        "avg_tools_per_step": {"overall": tps_overall, "p50": tps_dist["p50"], "p90": tps_dist["p90"]},
        "cases": case_results,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="IoT 评测效率指标统计")
    ap.add_argument("eval_dir", help="评测结果目录")
    ap.add_argument("--json", default=None, help="输出机器可读 JSON 路径")
    ap.add_argument("--csv", default=None, help="输出逐 case CSV 路径")
    args = ap.parse_args()

    result = compute_metrics(args.eval_dir)

    print(f"评测目录: {args.eval_dir}")
    src = result.get("source", "skill_recompute")
    src_label = "评测器原算(metrics.iot_efficiency)" if src == "evaluator" else "skill 复算(trajectory)"
    print(f"效率指标来源: {src_label}")
    print(f"总 case: {result['total_cases']} | IoT case: {result['iot_cases']} | 排除(无IoT执行): {result['excluded_no_iot_exec']} | 漏调用case: {result['missed_call_cases']}")
    print(f"有效率聚合 case 数: {result['eff_case_count']} | 步效聚合 case 数: {result['step_case_count']}")
    print(f"路径分布: {result['path_distribution']}")
    print()
    bp_eff = result['tool_call_efficiency']['by_path']
    bp_step = result['step_efficiency']['by_path']
    print(f"指标1 工具调用有效率: {result['tool_call_efficiency']['overall']:.2%}" + (f" (按 path: {bp_eff})" if bp_eff else " (评测器口径不提供 by_path 拆分)"))
    print(f"指标2 工具调用并行率: {result['parallel_rate']['overall']:.2%} (S1/S2/S3: " +
          "/".join(f"{result['parallel_rate']['by_stage'][s]['rate']}" for s in ['S1','S2','S3']) + ")")
    print(f"指标3 规划步数效率: {result['step_efficiency']['overall']:.2%}" + (f" (按 path: {bp_step})" if bp_step else " (评测器口径不提供 by_path 拆分)"))
    print(f"指标4 每次规划平均工具数: {result['avg_tools_per_step']['overall']} (p50={result['avg_tools_per_step']['p50']}, p90={result['avg_tools_per_step']['p90']})")
    if src == "evaluator":
        print("注：评测器口径不含整案并行合规率 / 冗余串行轮次，那两项由 parallel_metrics 脚本单独计算。")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\n汇总 JSON 已写入: {args.json}")
    if args.csv:
        import csv
        fields = ["case_id", "path", "score", "optimal_steps", "actual_steps", "optimal_calls",
                  "actual_calls", "tool_call_efficiency", "step_efficiency", "parallel_rate",
                  "opportunity_stages", "compliant_stages", "tools_per_step"]
        with open(args.csv, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(result["cases"])
        print(f"逐 case CSV 已写入: {args.csv}")


if __name__ == "__main__":
    main()
