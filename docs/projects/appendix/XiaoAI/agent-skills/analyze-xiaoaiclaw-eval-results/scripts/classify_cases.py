#!/usr/bin/env python3
"""Classify non-full-score cases into the IoT eval taxonomy.

Reads normalized_eval.json, uses problem_tags + trajectory_summary + reasoning
to assign primary_category, secondary_categories, primary_attribution, and
evidence_summary for each non-full-score case.
"""
import json
import re
import sys
from pathlib import Path


# --- Tag → Taxonomy ID mapping (multi-pattern, ordered by specificity) ---

# Hallucination patterns (status/device)
HALLUCINATION_STATUS_TAGS = {
    "事实错误", "事实不准确", "事实准确性有偏差", "事实准确性偏差", "事实准确性低",
    "虚假执行", "虚假声称成功", "回复仅为空口承诺", "幻觉",
    "幻觉：声称关闭窗帘但无控制调用证据", "事实错误-声称办公室不可控",
    "忽略设备执行失败",
}
HALLUCINATION_DEVICE_TAGS = {
    "操作了不存在的设备", "设备不存在",
}

# MissingHighConf patterns
MISSING_HIGHCONF_TAGS = {
    "高置信品类未执行", "未执行高置信品类", "未执行高置信设备",
    "高置信设备未执行", "未执行高置信设备操作",
    "未执行任何高置信设备操作", "未执行任何高置信品类",
    "遗漏设备操作", "遗漏高置信品类", "高置信品类遗漏",
    "轻微遗漏高置信品类(摄像头/扫地机)", "遗漏干燥需求处理",
    "遗漏影音品类", "未执行高置信品类灯光/音箱",
}

# NoToolCall patterns
NOTOOLCALL_TAGS = {
    "未调用IoT设备", "未调用IoT技能", "IoT技能未调用",
    "未执行任何设备操作", "未控制任何设备", "未执行任何操作",
    "未执行任何高置信设备操作",
}

# EnvFailure patterns
ENV_FAILURE_TAGS = {
    "工具调用失败", "技能不可用导致任务未完成", "功能受限",
    "灯模式设置失败导致任务未完成", "技能缺失",
}

# FormatViolation patterns
FORMAT_VIOLATION_TAGS = {
    "结果卡缺失", "回复格式不规范", "缺少结果卡", "缺失UI结果卡",
    "UI结果卡缺失", "缺少结果卡(ui标签)", "缺少精品结果卡",
    "回复缺少精品结果卡", "D4_结果卡缺失", "回复信息不完整",
    "最终回复信息量不足", "回复总结不当", "回复不完整",
    "回复格式错误", "纯文本禁问", "回复为空",
    "最终回复大量空标签/无实质内容",
}

# LogicGap / SceneIncomplete
LOGICGAP_TAGS = {
    "意图理解错误", "场景理解错误",
}
SCENE_INCOMPLETE_TAGS = {
    "场景推理偏差", "场景推理不足", "部分设备未执行",
    "场景描述设备未处理",
}

# WrongDevice
WRONG_DEVICE_TAGS = {
    "设备ID不匹配", "设备位置误判",
}

# HighRiskDirectControl
HIGH_RISK_TAGS = {
    "高风险设备操作未确认",
}

# TrueDisambiguationNotAsked
DISAMBIGUATION_TAGS = {
    "多设备未消歧直接执行",
}

# TopologyOrdering
TOPOLOGY_TAGS = {
    "未查询拓扑",
}

# ProactiveSuggestion
PROACTIVE_TAGS = {
    "过度反问", "不必要的反问",
}

# Interaction issues (various)
INTERACTION_TAGS = {
    "交互不足", "交互不完善", "交互无实质回应", "交互失败",
    "交互中断", "无有效回复",
}

# ParamValueVague
PARAM_VAGUE_TAGS = {
    "灯光操控参数未针对放松场景优化",
    "台灯高效工作模式设置不支持但未明确告知",
}


# --- Severity priority (module-level: 供 classify_pipeline 单源复用) ---
# Priority order: 0=blocker, 1=high, 2=medium, 3=umbrella, 5=non-rule
PRIORITY_ORDER = {
    "Hallucination-Device": 0, "Hallucination-Status": 0, "WrongDevice": 0,
    "HighRiskDirectControl": 0, "NoToolCall": 0, "NoEffectiveExec": 0, "TrueDisambiguationNotAsked": 0,
    "CrossCategoryMerged": 0, "TopologyOrdering": 0, "StateConfusion": 0,
    "LogicGap": 0, "DataDenial": 0,
    "MissingHighConf": 1, "OverRecall": 1, "SceneIncomplete": 1,
    "WrongSkill": 1, "RequestUserInfoParamMissing": 1,
    "ParamValueVague": 1, "FunctionPointOverLimit": 1,
    "DuplicateCallNotMerged": 1,
    "ParamError": 3, "AtomicViolation": 3,
    "ParallelSplit": 4,
    "EnvFailure": 5, "SkillRoutingError": 5,
    "AnnotationMismatch": 5, "EvaluatorTooStrict": 5,
    "ConclusionLag": 5, "LackInsight": 5,
    "ExpressionFlaw": 5, "FormatViolation": 5,
    "ProactiveSuggestion": 5, "EnglishInResponse": 5,
    "Unclassified": 8,
}

# --- Category → 一级归因映射（module-level: 供 classify_pipeline 单源复用） ---
ATTRIB_MAP = {
    "Hallucination-Status": "Agent执行问题",
    "Hallucination-Device": "Agent执行问题",
    "WrongDevice": "Agent执行问题",
    "MissingHighConf": "Agent执行问题",
    "NoToolCall": "Agent执行问题",
    "NoEffectiveExec": "Agent执行问题",
    "LogicGap": "Agent执行问题",
    "SceneIncomplete": "Prompt/业务策略缺口",
    "HighRiskDirectControl": "Prompt/业务策略缺口",
    "FormatViolation": "Agent执行问题",
    "ProactiveSuggestion": "Agent执行问题",
    "ParamValueVague": "Agent执行问题",
    "TrueDisambiguationNotAsked": "Agent执行问题",
    "TopologyOrdering": "Agent执行问题",
    "ParamError": "Agent执行问题",
    "AtomicViolation": "Agent执行问题",
    "EnvFailure": "运行环境问题",
    "SkillRoutingError": "框架问题",
    "EvaluatorTooStrict": "评测器问题",
    "AnnotationMismatch": "Case数据问题",
    "ExpressionFlaw": "Agent执行问题",
    "Unclassified": "待人工复核",
}


def aggregate_criteria(case):
    """聚合全部评测器的 problem_tags / reasoning / attribution_node（并集，不丢失）。

    修复旧实现 for 循环只保留最后一个评测器数据的缺陷（多评测器 run 分类系统性偏窄）。
    返回 dict: evaluator_names, problem_tags(去重保序), reasoning(多评测器按名分块拼接),
    attribution_node(首个非空), raw_explanation(拼接)。
    """
    crit = case.get("criteria", {}) or {}
    evaluator_names: list[str] = []
    problem_tags: list[str] = []
    reasoning_parts: list[str] = []
    attribution_nodes: list[str] = []
    raw_explanation_parts: list[str] = []
    multi = len(crit) > 1

    for ename, cval in crit.items():
        if not isinstance(cval, dict):
            continue
        evaluator_names.append(ename)
        for tag in cval.get("problem_tags", []) or []:
            if tag not in problem_tags:
                problem_tags.append(tag)
        r = str(cval.get("reasoning") or "").strip()
        if r:
            prefix = f"{ename}: " if multi else ""
            reasoning_parts.append(prefix + r)
        an = str(cval.get("attribution_node") or "").strip()
        if an:
            attribution_nodes.append(an)
        re_ = cval.get("explain", cval.get("raw_explanation", ""))
        if re_:
            raw_explanation_parts.append(str(re_))

    return {
        "evaluator_names": evaluator_names,
        "evaluator_name": evaluator_names[0] if evaluator_names else "",
        "problem_tags": problem_tags,
        "reasoning": "\n".join(reasoning_parts),
        "attribution_node": attribution_nodes[0] if attribution_nodes else "",
        "attribution_nodes": attribution_nodes,
        "raw_explanation": "\n".join(raw_explanation_parts),
    }


def classify_case(case, is_non_query=False):
    """Classify a single non-full-score case.

    is_non_query: 评测集是否非查询类（操控/场景类）。从 run_metadata.dataset_name
    关键词判定（见 main()）。非查询类 case 未调用执行类工具 IoTAgent 时归
    NoEffectiveExec（无有效执行）。
    """
    case_id = case.get("case_id", "")
    score = case.get("score")
    query = case.get("query", "")
    ts = case.get("trajectory_summary", {})
    skill_loaded = ts.get("skill_loaded", True)
    tool_names = ts.get("tool_names", [])
    has_iot_tool = ts.get("has_iot_tool", False)
    has_request_user_info = ts.get("has_request_user_info", False)
    iotagent_calls = ts.get("iotagent_calls", [])
    tool_calls_summary = ts.get("tool_calls_summary", [])
    flow_interruption = case.get("flow_interruption", False)
    error_message = case.get("error_message", "")
    stop_reason = case.get("stop_reason", "")
    final_reply = case.get("final_reply", "")

    # 聚合全部评测器数据（旧实现只保留最后一个评测器，多评测器标签静默丢失）
    agg = aggregate_criteria(case)
    evaluator_name = agg["evaluator_name"]
    problem_tags = agg["problem_tags"]
    reasoning = agg["reasoning"]
    attribution_node = agg["attribution_node"]
    raw_explanation = agg["raw_explanation"]

    # --- Hard front rule: skill_loaded=False → SkillRoutingError ---
    if not skill_loaded:
        return {
            "case_id": case_id,
            "primary_category": "SkillRoutingError",
            "secondary_categories": [],
            "primary_attribution": "框架问题",
            "evidence_summary": f"[已验证] trajectory_summary.skill_loaded=False（未加载 iot-control 技能）；评测器原始 tags={problem_tags}；归因：技能路由/加载链路问题，Agent 从未看到 IoT 业务规则",
            "confidence": "高",
            "needs_human_review": False,
            "score": score,
            "query": query,
            "problem_tags": problem_tags,
            "attribution_node": attribution_node,
            "reasoning": reasoning,
            "raw_violation_categories": problem_tags,
        }

    # --- Flow interruption → not in problem classification ---
    if flow_interruption:
        return {
            "case_id": case_id,
            "primary_category": "FlowInterruption",
            "secondary_categories": [],
            "primary_attribution": "框架问题",
            "evidence_summary": "[已验证] 流程中断：模型调用工具后无后续动作",
            "confidence": "高",
            "needs_human_review": False,
            "score": score,
            "query": query,
            "problem_tags": problem_tags,
            "attribution_node": attribution_node,
            "reasoning": reasoning,
            "raw_violation_categories": problem_tags,
        }

    # --- Map problem_tags to taxonomy ---
    tag_set = set(problem_tags)
    candidates = []  # list of (taxonomy_id, priority, evidence_tag)

    # Check hallucination
    if tag_set & HALLUCINATION_STATUS_TAGS:
        candidates.append(("Hallucination-Status", 1, list(tag_set & HALLUCINATION_STATUS_TAGS)))
    if tag_set & HALLUCINATION_DEVICE_TAGS:
        candidates.append(("Hallucination-Device", 1, list(tag_set & HALLUCINATION_DEVICE_TAGS)))

    # Check MissingHighConf（收窄：须有 IoTAgent 调用——实操品类与 high_confidence 差集非空）
    if (tag_set & MISSING_HIGHCONF_TAGS) and iotagent_calls:
        candidates.append(("MissingHighConf", 2, list(tag_set & MISSING_HIGHCONF_TAGS)))

    # Check 无有效执行 (NoEffectiveExec)：非查询类 case 未调用执行类工具 IoTAgent
    # (iotagent_calls 空 且 has_iot_tool=True=有查询类工具但无执行)；与 NoToolCall 在 has_iot_tool 上互斥
    if is_non_query and not iotagent_calls and has_iot_tool:
        ne_tags = list((tag_set & MISSING_HIGHCONF_TAGS) | (tag_set & NOTOOLCALL_TAGS))
        candidates.append(("NoEffectiveExec", 0, ne_tags or ["非查询类未调用执行类工具IoTAgent(iotagent_calls空,has_iot_tool=True)"]))

    # Check NoToolCall（无任何 IoT 工具；适用所有评测场景）
    # 核心确定性信号 has_iot_tool=False；tags 为支撑证据
    if not has_iot_tool:
        nt_tags = list(tag_set & NOTOOLCALL_TAGS)
        candidates.append(("NoToolCall", 1, nt_tags or ["has_iot_tool=False→未调用任何查询类/执行类IoT工具"]))

    # Check EnvFailure
    if tag_set & ENV_FAILURE_TAGS:
        candidates.append(("EnvFailure", 5, list(tag_set & ENV_FAILURE_TAGS)))

    # Check FormatViolation
    if tag_set & FORMAT_VIOLATION_TAGS:
        candidates.append(("FormatViolation", 5, list(tag_set & FORMAT_VIOLATION_TAGS)))

    # Check LogicGap
    if tag_set & LOGICGAP_TAGS:
        candidates.append(("LogicGap", 1, list(tag_set & LOGICGAP_TAGS)))

    # Check SceneIncomplete
    if tag_set & SCENE_INCOMPLETE_TAGS:
        candidates.append(("SceneIncomplete", 2, list(tag_set & SCENE_INCOMPLETE_TAGS)))

    # Check WrongDevice
    if tag_set & WRONG_DEVICE_TAGS:
        candidates.append(("WrongDevice", 1, list(tag_set & WRONG_DEVICE_TAGS)))

    # Check HighRiskDirectControl
    if tag_set & HIGH_RISK_TAGS:
        candidates.append(("HighRiskDirectControl", 2, list(tag_set & HIGH_RISK_TAGS)))

    # Check TrueDisambiguationNotAsked
    if tag_set & DISAMBIGUATION_TAGS:
        candidates.append(("TrueDisambiguationNotAsked", 1, list(tag_set & DISAMBIGUATION_TAGS)))

    # Check TopologyOrdering
    if tag_set & TOPOLOGY_TAGS:
        candidates.append(("TopologyOrdering", 1, list(tag_set & TOPOLOGY_TAGS)))

    # Check ProactiveSuggestion
    if tag_set & PROACTIVE_TAGS:
        candidates.append(("ProactiveSuggestion", 5, list(tag_set & PROACTIVE_TAGS)))

    # Check ParamValueVague
    if tag_set & PARAM_VAGUE_TAGS:
        candidates.append(("ParamValueVague", 2, list(tag_set & PARAM_VAGUE_TAGS)))

    # Handle umbrella tags
    if "工具调用问题" in tag_set and not any(c[0] in ("NoToolCall", "NoEffectiveExec", "EnvFailure", "TopologyOrdering", "WrongDevice", "Hallucination-Device") for c in candidates):
        # Need trajectory evidence to refine
        if not has_iot_tool:
            candidates.append(("NoToolCall", 1, ["工具调用问题→无IoT工具"]))
        elif is_non_query and not iotagent_calls:
            candidates.append(("NoEffectiveExec", 0, ["工具调用问题→非查询类无执行类工具"]))
        elif iotagent_calls:
            # Has IoTAgent calls but tool calling issues
            candidates.append(("ParamError", 3, ["工具调用问题→有IoTAgent但参数/调用异常"]))
        else:
            candidates.append(("AtomicViolation", 3, ["工具调用问题→有IoT工具但无IoTAgent"]))

    if "编排规划问题" in tag_set and not any(c[0] in ("MissingHighConf", "NoEffectiveExec", "SceneIncomplete", "NoToolCall", "LogicGap", "TopologyOrdering", "TrueDisambiguationNotAsked") for c in candidates):
        if not has_iot_tool:
            candidates.append(("NoToolCall", 1, ["编排规划问题→无IoT工具"]))
        elif is_non_query and not iotagent_calls:
            candidates.append(("NoEffectiveExec", 0, ["编排规划问题→非查询类无执行类工具"]))
        elif score == 0:
            candidates.append(("SceneIncomplete", 2, ["编排规划问题→0分场景未覆盖"]))
        else:
            candidates.append(("SceneIncomplete", 2, ["编排规划问题→场景覆盖不全"]))

    if "回复总结问题" in tag_set and not any(c[0] in ("FormatViolation", "Hallucination-Status", "LogicGap") for c in candidates):
        candidates.append(("FormatViolation", 5, ["回复总结问题→格式/输出问题"]))

    if "任务未完成" in tag_set and not any(c[0] in ("NoToolCall", "NoEffectiveExec", "MissingHighConf", "SceneIncomplete") for c in candidates):
        if not has_iot_tool:
            candidates.append(("NoToolCall", 1, ["任务未完成→无IoT工具"]))
        elif is_non_query and not iotagent_calls:
            candidates.append(("NoEffectiveExec", 0, ["任务未完成→非查询类无执行类工具"]))
        else:
            candidates.append(("SceneIncomplete", 2, ["任务未完成→有工具但场景未覆盖"]))

    if "任务未执行" in tag_set and not any(c[0] in ("NoToolCall", "NoEffectiveExec", "MissingHighConf", "SceneIncomplete") for c in candidates):
        if not has_iot_tool:
            candidates.append(("NoToolCall", 1, ["任务未执行"]))
        elif is_non_query and not iotagent_calls:
            candidates.append(("NoEffectiveExec", 0, ["任务未执行→非查询类无执行类工具"]))
        else:
            candidates.append(("SceneIncomplete", 2, ["任务未执行→有工具但场景未覆盖"]))

    # Interaction issues
    if tag_set & INTERACTION_TAGS:
        if not has_iot_tool:
            candidates.append(("NoToolCall", 1, list(tag_set & INTERACTION_TAGS)))
        elif is_non_query and not iotagent_calls:
            candidates.append(("NoEffectiveExec", 0, list(tag_set & INTERACTION_TAGS)))
        else:
            candidates.append(("FormatViolation", 5, list(tag_set & INTERACTION_TAGS)))

    # If still no candidates, try attribution_node
    if not candidates:
        if attribution_node == "回复总结问题":
            candidates.append(("FormatViolation", 5, ["attribution_node=回复总结问题"]))
        elif attribution_node == "编排规划问题":
            candidates.append(("SceneIncomplete", 2, ["attribution_node=编排规划问题"]))
        elif attribution_node == "工具调用问题":
            if not has_iot_tool:
                candidates.append(("NoToolCall", 1, ["attribution_node=工具调用问题→无IoT工具"]))
            elif is_non_query and not iotagent_calls:
                candidates.append(("NoEffectiveExec", 0, ["attribution_node=工具调用问题→非查询类无执行类工具"]))
            else:
                candidates.append(("AtomicViolation", 3, ["attribution_node=工具调用问题→有IoT工具"]))
        else:
            # Try reasoning text for "无问题" attribution with empty tags (score=3)
            r = reasoning.lower() if reasoning else ""
            r_orig = reasoning if reasoning else ""
            if "精品结果卡" in r_orig or "未输出" in r_orig and "结果卡" in r_orig or "缺少结果卡" in r_orig:
                candidates.append(("FormatViolation", 5, ["reasoning提及缺少精品结果卡"]))
            elif "失败" in r_orig and ("授权" in r_orig or "工具" in r_orig or "设备" in r_orig or "search" in r):
                candidates.append(("EnvFailure", 5, ["reasoning提及工具/设备/授权失败"]))
            elif "参数" in r_orig and ("未设" in r_orig or "略有" in r_orig or "轻微" in r_orig or "欠缺" in r_orig or "不足" in r_orig):
                candidates.append(("ParamValueVague", 2, ["reasoning提及参数未落地/略有欠缺"]))
            elif "未设具体" in r_orig or "轻微遗漏" in r_orig:
                candidates.append(("ParamValueVague", 2, ["reasoning提及参数/温度未具体设定"]))
            elif "合理" in r_orig and "未执行" in r_orig and "反问" in r_orig:
                candidates.append(("EvaluatorTooStrict", 5, ["reasoning提及合理反问但扣分"]))
            elif "夸张" in r_orig or "略有夸张" in r_orig:
                candidates.append(("ExpressionFlaw", 5, ["reasoning提及回复略有夸张"]))
            elif "未给" in r_orig and ("引导" in r_orig or "建议" in r_orig or "替代" in r_orig):
                candidates.append(("ExpressionFlaw", 5, ["reasoning提及缺少替代建议"]))
            elif "数据" in r_orig and ("不一致" in r_orig or "快照" in r_orig):
                candidates.append(("AnnotationMismatch", 5, ["reasoning提及数据不一致"]))
            elif "缺少替代建议" in tag_set:
                candidates.append(("ExpressionFlaw", 5, ["缺少替代建议"]))
            else:
                candidates.append(("Unclassified", 8, ["无法自动归类，attribution_node=无问题"]))

    # --- Select primary category by severity priority ---
    # PRIORITY_ORDER 已提升到模块级（0=blocker, 1=high, 3=umbrella, 5=non-rule）
    # Sort by priority (lower = higher severity)
    candidates.sort(key=lambda x: PRIORITY_ORDER.get(x[0], 8))
    primary = candidates[0]
    primary_category = primary[0]
    primary_tags = primary[2]

    # Secondary categories: all unique candidates except primary
    secondary = []
    seen = {primary_category}
    for c in candidates[1:]:
        if c[0] not in seen:
            secondary.append(c[0])
            seen.add(c[0])

    # --- Determine primary_attribution ---
    # ATTRIB_MAP 已提升到模块级
    primary_attribution = ATTRIB_MAP.get(primary_category, "待人工复核")

    # Override for EnvFailure: check if it's really env
    if primary_category == "EnvFailure":
        primary_attribution = "运行环境问题"
    elif primary_category in ("LogicGap", "SceneIncomplete") and score > 0 and score < 4:
        # Check if it might be evaluator issue
        pass

    # --- Build evidence summary ---
    reasoning_short = reasoning[:200] if reasoning else ""
    evidence = f"[分类依据] tags={primary_tags}; 评测器推理: {reasoning_short}; 工具链: {tool_names}; has_iot_tool={has_iot_tool}"

    # Confidence
    if primary_category in ("Hallucination-Status", "Hallucination-Device", "NoToolCall",
                            "NoEffectiveExec", "MissingHighConf", "SkillRoutingError",
                            "FormatViolation", "EnvFailure", "WrongDevice"):
        confidence = "高" if len(primary_tags) > 0 else "中"
    elif primary_category in ("Unclassified",):
        confidence = "低"
    else:
        confidence = "中"

    return {
        "case_id": case_id,
        "primary_category": primary_category,
        "secondary_categories": secondary,
        "primary_attribution": primary_attribution,
        "evidence_summary": evidence,
        "confidence": confidence,
        "needs_human_review": primary_category == "Unclassified",
        "score": score,
        "query": query,
        "problem_tags": problem_tags,
        "attribution_node": attribution_node,
        "reasoning": reasoning,
        "raw_violation_categories": problem_tags,
    }


def resolve_full_score(data, override=None):
    """解析满分值。修复旧实现硬编码 4.0（二值评分集满分 case 会全部误入分类）。

    优先级：--full-score 显式覆盖 > summary_metrics.full_score_value（adapter 已按
    观测分数推断）> 观测最高分 > 4.0（旧默认，打印告警）。返回 (value, source)。
    """
    if override is not None:
        return float(override), "--full-score"
    sm = data.get("summary_metrics") or {}
    v = sm.get("full_score_value")
    if v:
        return float(v), "summary_metrics.full_score_value"
    scores = [
        case.get("score")
        for case in data.get("cases", [])
        if isinstance(case.get("score"), (int, float))
    ]
    if scores:
        return float(max(scores)), "max(observed score)"
    return 4.0, "default(4.0, 未找到满分依据，需人工确认)"


def is_non_query_dataset(data):
    """判定评测集是否非查询类（适用 NoEffectiveExec）。

    优先按 run_metadata 关键词（场景/操控/意向性/scene/dapan 判非查询类；
    查询/check/query 判查询类）。关键词取不到时，回退按逐 case query 的控制
    意图占比判定（≥60% 且无明显状态查询占比），避免“工具合并/回归集”等命名
    无法识别时 NoEffectiveExec 被整体关闭。
    """
    rm = data.get("run_metadata", {}) or {}
    # 兼容新旧格式：dataset_name(新)/Dataset(旧)/name/Run Name 均可能承载评测集名
    ds_candidates = [
        str(rm.get("dataset_name", "") or ""),
        str(rm.get("Dataset", "") or ""),
        str(rm.get("name", "") or ""),
        str(rm.get("Run Name", "") or ""),
        str(data.get("eval_dir", "") or ""),
    ]
    ds_blob = " ".join(ds_candidates)
    keyword_hit = any(k in ds_blob for k in ("场景", "操控", "意向性", "scene", "dapan"))
    query_hit = any(k in ds_blob for k in ("查询", "check", "query"))
    if keyword_hit and not query_hit:
        return True
    if keyword_hit and query_hit:
        return False

    queries = [str(c.get("query") or "") for c in data.get("cases", []) if c.get("query")]
    if not queries:
        return False
    control = sum(1 for q in queries if is_control_query(q))
    return control / len(queries) >= 0.6


_CONTROL_QUERY_RE = re.compile(
    r"打开|关闭|关掉|开启|关上|拉开|合上|开一下|关一下|调到|设置为|切换到|"
    r"调成|设为|调至|开到|调高|调低|更亮|更暗|启动|暂停|上升|降低|制冷|"
    r"防直吹|出一份|^(?:开|关)[一-鿿]|关了(?!吗)|开了(?!吗)"
)


def is_control_query(query):
    """单条 query 是否表达设备控制意图（用于逐 case 覆盖 dataset 级判定）。

    状态查询（“开着吗/多少/状态”）不命中；祈使控制（“关灯/把灯关了/空调制冷”）
    命中。避免在混合数据集上把查询类 case 误判为 NoEffectiveExec。
    """
    q = str(query or "").strip()
    if not q:
        return False
    return bool(_CONTROL_QUERY_RE.search(q))


def main():
    argv = sys.argv[1:]
    full_score_override = None
    positional: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--full-score="):
            full_score_override = float(a.split("=", 1)[1])
        elif a == "--full-score":
            i += 1
            if i < len(argv):
                full_score_override = float(argv[i])
        else:
            positional.append(a)
        i += 1
    if len(positional) < 2:
        print("Usage: classify_cases.py <normalized_eval.json> <output.json> [--full-score v]")
        sys.exit(1)

    normalized_path, output_path = positional[0], positional[1]

    with open(normalized_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    cases = data["cases"]
    full_score, full_score_source = resolve_full_score(data, full_score_override)
    print(f"full_score={full_score} (source: {full_score_source})")

    is_non_query = is_non_query_dataset(data)

    results = []
    for case in cases:
        score = case.get("score")
        if score is None:
            continue
        if score >= full_score:
            continue
        result = classify_case(
            case,
            is_non_query=is_non_query or is_control_query(case.get("query", "")),
        )
        results.append(result)

    output = {"cases": results}
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # Print summary
    print(f"Total classified: {len(results)}")
    cat_counts = {}
    attr_counts = {}
    for r in results:
        cat_counts[r["primary_category"]] = cat_counts.get(r["primary_category"], 0) + 1
        attr_counts[r["primary_attribution"]] = attr_counts.get(r["primary_attribution"], 0) + 1

    print("\nPrimary category distribution:")
    for cat, cnt in sorted(cat_counts.items(), key=lambda x: -x[1]):
        print(f"  {cat}: {cnt}")

    print("\nAttribution distribution:")
    for attr, cnt in sorted(attr_counts.items(), key=lambda x: -x[1]):
        print(f"  {attr}: {cnt}")


if __name__ == "__main__":
    main()