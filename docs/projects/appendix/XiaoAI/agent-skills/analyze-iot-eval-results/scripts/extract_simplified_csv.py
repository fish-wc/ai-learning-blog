#!/usr/bin/env python3
"""从评测结果的"所有数据.csv"中提取关键信息，生成简化版 CSV 简报。

简化方案：
  1. 保留 request_id, query, xxx_score, xxx_explanation, agent_output, status
     （xxx 为动态发现的评测器名，如"IoT多轮评测器"、"安全评测器"等）
  2. 从 trajectory 提取工具调用关键信息：调用了什么工具、参数、响应成功/失败
  3. 对失败 case 做问题分类回写（从 explanation 提取 violations）

输出字段（固定部分）：
  request_id, query, status, total_score,
  <evaluator>_score,          ← 每个 *_score 列原样保留
  <evaluator>_explanation,    ← 每个 *_explanation 列提取摘要
  <evaluator>_violations,     ← 每个 *_explanation 提取 violations 摘要
  agent_output_brief,
  tool_chain, tool_chain_visual, tool_count,
  error_category

用法：
  python3 extract_simplified_csv.py <eval_dir>
  python3 extract_simplified_csv.py <所有数据.csv路径> [输出目录]
"""

import csv
import json
import re
import sys
import os
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from taxonomy_registry import get_default_registry

csv.field_size_limit(sys.maxsize)


# ─── 动态列发现 ────────────────────────────────────────────────

def discover_evaluator_columns(fieldnames: list[str]) -> list[str]:
    """从 CSV 表头中动态发现评测器列。

    匹配模式：以 _score 或 _explanation 结尾的列名。
    排除 total_score（它是汇总列，不是评测器列）。
    返回去重的评测器名列表（去掉 _score/_explanation 后缀）。

    例：发现 "IoT多轮评测器_score" 和 "IoT多轮评测器_explanation"，
    返回 ["IoT多轮评测器"]。
    """
    # 固定列名，不应被当作评测器
    EXCLUDED_NAMES = {"total"}

    evaluator_names = []
    seen = set()
    for f in fieldnames:
        if f.endswith("_score"):
            name = f[:-len("_score")]
            if name not in seen and name not in EXCLUDED_NAMES:
                evaluator_names.append(name)
                seen.add(name)
        elif f.endswith("_explanation"):
            name = f[:-len("_explanation")]
            if name not in seen and name not in EXCLUDED_NAMES:
                evaluator_names.append(name)
                seen.add(name)
    return evaluator_names


def build_output_fieldnames(evaluator_names: list[str]) -> list[str]:
    """根据发现的评测器名构建输出字段列表。

    对每个评测器输出 3 列：
      <name>_score          ← 原样
      <name>_violations     ← 从 explanation 提取的违规摘要
      <name>_explanation    ← explanation 提取摘要（非全文）
    """
    fixed = [
        "request_id", "query", "status", "total_score",
    ]
    evaluator_fields = []
    for name in evaluator_names:
        evaluator_fields.extend([
            f"{name}_score",
            f"{name}_violations",
            f"{name}_explanation",
        ])
    tail = [
        "agent_output_brief",
        "tool_chain", "tool_chain_visual", "tool_count",
        "error_category",
    ]
    return fixed + evaluator_fields + tail


# ─── 工具链提取 ────────────────────────────────────────────────

def extract_tool_chain(trajectory_json: str) -> list[dict]:
    """从 trajectory JSON 中提取工具调用链。

    返回列表，每项：
      {
        "step": int,
        "tool": str,           # 工具名 (xiaoai_web_call 显示 api_name)
        "params_summary": str, # 参数摘要
        "result_status": str,  # success / error / image / missing / unknown
      }
    """
    try:
        traj = json.loads(trajectory_json)
    except (json.JSONDecodeError, TypeError):
        return []

    if not isinstance(traj, list):
        return []

    calls: Dict[str, dict] = {}
    results: Dict[str, dict] = {}

    for item in traj:
        role = item.get("role")

        if role == "assistant":
            content = item.get("content", [])
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "toolCall":
                        call_id = c.get("id", "")
                        name = c.get("name", "unknown")
                        args = c.get("arguments", {})
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}

                        api_name = ""
                        params_summary = ""

                        if name == "xiaoai_web_call":
                            api_name = args.get("name", "")
                            params = args.get("params", {})
                            if isinstance(params, str):
                                try:
                                    params = json.loads(params)
                                except json.JSONDecodeError:
                                    params = {}
                            params_summary = _summarize_xiaoai_web_params(api_name, params)
                        elif name == "read":
                            fp = args.get("file_path", "") or args.get("path", "")
                            params_summary = fp.split("/")[-1] if fp else ""
                        elif name == "cloud_memory_search":
                            params_summary = args.get("query", "")[:50] or ""
                        elif name == "script_run":
                            params_summary = args.get("script", "")[:50] or ""
                        elif name == "file_info":
                            params_summary = (args.get("file_path", "") or "").split("/")[-1]
                        elif name == "skill_read":
                            params_summary = args.get("skill_name", "") or ""
                        elif name == "memory_search":
                            params_summary = args.get("query", "")[:50] or ""
                        elif name == "xiaoai_image_fetch":
                            params_summary = args.get("url", "")[:50] if args.get("url") else ""
                        elif name == "cloud_memory_store":
                            params_summary = args.get("key", "")[:30] or ""
                        elif name == "skill_search":
                            params_summary = args.get("query", "")[:50] or ""
                        else:
                            params_summary = json.dumps(args, ensure_ascii=False)[:60]

                        calls[call_id] = {
                            "tool": name,
                            "api": api_name,
                            "params_summary": params_summary,
                        }

        elif role == "toolResult":
            call_id = item.get("toolCallId", "")
            content = item.get("content", "")
            is_error = item.get("isError", False)
            result_status, _ = _classify_tool_result(content, is_error)
            result_info = {"result_status": result_status}
            # 提取 IoTAgent 的设备回复 data.reply
            call_info = calls.get(call_id, {})
            if call_info.get("api") == "IoTAgent" and isinstance(content, str):
                try:
                    rd = json.loads(content)
                    reply = rd.get("data", {}).get("reply", "")
                    if reply:
                        result_info["iot_reply"] = reply[:50]
                except (json.JSONDecodeError, TypeError):
                    pass
            results[call_id] = result_info

    chain = []
    step = 0
    for item in traj:
        role = item.get("role")
        if role == "assistant":
            content = item.get("content", [])
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "toolCall":
                        call_id = c.get("id", "")
                        call_info = calls.get(call_id, {"tool": "unknown", "api": "", "params_summary": ""})
                        result_info = results.get(call_id, {"result_status": "unknown"})
                        step += 1
                        chain.append({
                            "step": step,
                            "tool": call_info["api"] if call_info["api"] else call_info["tool"],
                            "params_summary": call_info["params_summary"],
                            "result_status": result_info["result_status"],
                            "iot_reply": result_info.get("iot_reply", ""),
                        })
    return chain


def _summarize_xiaoai_web_params(api_name: str, params: dict) -> str:
    """为 xiaoai_web_call 的不同 api 生成易读的参数摘要。"""
    parts = []

    if api_name == "IoTAgent":
        if "refined_request" in params:
            parts.append(f'"{params["refined_request"]}"')
        if "device_id_list" in params:
            dev_ids = params["device_id_list"]
            if isinstance(dev_ids, list):
                parts.append(f"dev=[{len(dev_ids)}个]")
            else:
                parts.append(f"dev={dev_ids}")
    elif api_name == "SearchIoTDeviceTopology":
        pass
    elif api_name in ("SearchIoTDeviceMetaData", "SearchIoTDeviceStatus"):
        if "device_id_list" in params:
            dev_ids = params["device_id_list"]
            if isinstance(dev_ids, list):
                parts.append(f"dev=[{len(dev_ids)}个]")
            else:
                parts.append(f"dev={dev_ids}")
        if "refined_request" in params:
            parts.append(f'"{params["refined_request"][:30]}"')
    elif api_name == "RequestUserInfo":
        if "question_text" in params:
            q = params["question_text"]
            parts.append(f'问"{q[:40]}"' if len(q) > 40 else f'问"{q}"')
    elif api_name == "ControlIoTDevice":
        if "device_id_list" in params:
            dev_ids = params["device_id_list"]
            if isinstance(dev_ids, list):
                parts.append(f"dev=[{len(dev_ids)}个]")
        if "action" in params:
            parts.append(str(params["action"])[:30])
    else:
        for key in ["refined_request", "device_id_list", "question_text", "announcement"]:
            if key in params:
                val = params[key]
                if isinstance(val, str):
                    parts.append(f'{key}="{val[:30]}"')
                elif isinstance(val, list):
                    parts.append(f"{key}=[{len(val)}个]")
        if not parts:
            parts.append(json.dumps(params, ensure_ascii=False)[:60])

    return ", ".join(parts)


def _classify_tool_result(content: Any, is_error: bool) -> tuple[str, str]:
    """分类工具结果的状态。返回 (status, detail)。"""
    if isinstance(content, str):
        if "(see attached image)" in content:
            return "image", "(图片)"
        if "missing tool result" in content:
            return "missing", "(结果丢失)"
        if is_error:
            detail = content[:50]
            if '"msg"' in content:
                try:
                    d = json.loads(content)
                    detail = d.get("msg", "")[:50]
                except json.JSONDecodeError:
                    pass
            return "error", detail
        if '"status":"SUCCESS"' in content or '"status": "SUCCESS"' in content:
            return "success", ""
        if '"code":200' in content or '"code": 200' in content:
            return "success", ""
        if '"code":40' in content:
            detail = content[:50]
            if '"msg"' in content:
                try:
                    d = json.loads(content)
                    detail = d.get("msg", "")[:50]
                except json.JSONDecodeError:
                    pass
            return "error", detail
        if "error" in content[:100].lower() or "api not found" in content:
            return "error", content[:50]
        return "ok", content[:50]
    return "unknown", ""


# ─── 可视化格式化 ──────────────────────────────────────────────

STATUS_ICONS = {
    "success": "✅",
    "ok": "✅",
    "image": "📷",
    "error": "❌",
    "missing": "⚠️",
    "unknown": "❓",
}


def format_tool_chain_visual(chain: list[dict]) -> str:
    """将工具调用链格式化为易读的可视化字符串（每步一行，带状态图标）。

    IoTAgent 调用额外显示设备回复 data.reply，格式为「回复内容」。
    """
    if not chain:
        return ""

    lines = []
    for item in chain:
        icon = STATUS_ICONS.get(item["result_status"], "❓")
        tool = item["tool"]
        params = item["params_summary"]
        if params:
            line = f'{item["step"]}.{tool}({params})→{icon}'
        else:
            line = f'{item["step"]}.{tool}→{icon}'
        if item.get("iot_reply"):
            line += f' 「{item["iot_reply"]}」'
        lines.append(line)

    return "\n".join(lines)


def format_tool_chain_inline(chain: list[dict]) -> str:
    """将工具调用链格式化为单行紧凑格式（→连接）。

    IoTAgent 调用额外显示设备回复 data.reply，格式为「回复内容」。
    """
    if not chain:
        return ""

    parts = []
    for item in chain:
        icon = STATUS_ICONS.get(item["result_status"], "❓")
        tool = item["tool"]
        params = item["params_summary"]
        if params:
            s = f"{tool}({params}){icon}"
        else:
            s = f"{tool}{icon}"
        if item.get("iot_reply"):
            s += f'「{item["iot_reply"]}」'
        parts.append(s)

    return " → ".join(parts)


# ─── Explanation 通用解析 ──────────────────────────────────────

def _parse_violations_from_text(explanation_raw: str) -> list:
    """从纯文本格式的 explanation 中提取违规列表。

    处理 claw_iot_annotation_check 等评测器的非 JSON explanation，
    格式如：
      违规分类:
      [
        {"category": "MissingHighConf", "details": "...", "confidence": 1.0, ...},
        ...
      ]

    Returns:
        violations list，每项为 {"category": str, "details": str, "confidence": float, ...}
    """
    if not explanation_raw:
        return []

    # 查找 "违规分类:" 标记后的 JSON 数组
    import re
    match = re.search(r'违规分类[:\s]*\n', explanation_raw)
    if not match:
        return []

    start = match.end()
    if start >= len(explanation_raw) or explanation_raw[start] != '[':
        return []

    # 平衡括号解析 JSON 数组
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(explanation_raw)):
        c = explanation_raw[i]
        if escape:
            escape = False
            continue
        if c == '\\':
            escape = True
            continue
        if c == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if c == '[':
            depth += 1
        elif c == ']':
            depth -= 1
            if depth == 0:
                json_str = explanation_raw[start:i + 1]
                try:
                    arr = json.loads(json_str)
                    if isinstance(arr, list):
                        return [v for v in arr if isinstance(v, dict)]
                except json.JSONDecodeError:
                    pass
                return []
    return []


def _format_violations(violations: list) -> str:
    """将 violations 列表格式化为摘要字符串。"""
    parts = []
    for v in violations:
        if isinstance(v, dict):
            cat = v.get("category", "")
            details = v.get("details", "")[:60]
            conf = v.get("confidence", "")
            conf_str = f"(置信度:{conf})" if conf != "" else ""
            parts.append(f"{cat}{conf_str}: {details}" if cat else details)
    return " | ".join(parts)


def parse_explanation(explanation_raw: str) -> Tuple[str, list]:
    """通用解析 *_explanation 列，提取 violations 摘要和原始列表。

    支持两种格式：
      1. JSON 格式（嵌套/扁平）：
         {"data": {"outputs": {"violations": [...]}}} 或 {"violations": [...]}
      2. 纯文本格式（claw_iot_annotation_check 等评测器）：
         违规分类:\\n[{\"category\": \"...\", ...}]

    返回：
      (violations_summary: str, violations_list: list)
      violations_summary 格式: "分类(置信度:0.95): 详情 | ..."
    """
    if not explanation_raw:
        return "", []

    violations = None

    # 方式 1：尝试解析为完整 JSON
    try:
        exp_data = json.loads(explanation_raw)
        if isinstance(exp_data, dict):
            # 拆 data.outputs 路径
            outputs = exp_data
            data = exp_data.get("data", {})
            if isinstance(data, dict) and "outputs" in data:
                outputs = data["outputs"]
            elif "outputs" in exp_data:
                outputs = exp_data["outputs"]
            if isinstance(outputs, dict):
                v = outputs.get("violations", [])
                if isinstance(v, list) and v:
                    violations = v
    except (json.JSONDecodeError, TypeError):
        pass

    # 方式 2：从纯文本中提取"违规分类:"后的 JSON 数组
    if not violations:
        violations = _parse_violations_from_text(explanation_raw)

    if not violations:
        return "", []

    summary = _format_violations(violations)
    return summary, violations


def format_explanation_brief(explanation_raw: str) -> str:
    """将 *_explanation 提取为文本摘要。

    优先从 JSON 的 data.outputs.reasoning 提取；
    其次从纯文本的"打分依据:"段落提取；
    降级返回原文本（截断 500 字）。
    """
    if not explanation_raw:
        return ""

    # 方式 1：JSON → data.outputs.reasoning
    try:
        exp_data = json.loads(explanation_raw)
        if isinstance(exp_data, dict):
            outputs = exp_data
            data = exp_data.get("data", {})
            if isinstance(data, dict) and "outputs" in data:
                outputs = data["outputs"]
            elif "outputs" in exp_data:
                outputs = exp_data["outputs"]
            if isinstance(outputs, dict):
                reasoning = outputs.get("reasoning", "")
                if reasoning:
                    return str(reasoning)
    except (json.JSONDecodeError, TypeError):
        pass

    # 方式 2：纯文本 → 提取"打分依据:"段落
    m = re.search(
        r'打分依据:\s*\n(.*?)(?=违规分类|参考标注|$)',
        explanation_raw, re.DOTALL
    )
    if m:
        return m.group(1).strip()

    # 降级：返回原文本
    return explanation_raw


# ─── 问题分类 ──────────────────────────────────────────────────

def parse_problem_tags(explanation_raw: str) -> list[str]:
    """从 explanation JSON 的 data.outputs.problem_tags 提取问题标签。

    与 parse_explanation 互补：violations 是结构化违规（置信度+详情），
    problem_tags 是评测器直接输出的问题分类标签列表。

    返回标签列表，如 ["任务完成-任务编排欠缺", "体验质量-信息遗漏"]。
    """
    if not explanation_raw:
        return []

    try:
        exp_data = json.loads(explanation_raw)
    except (json.JSONDecodeError, TypeError):
        return []

    if not isinstance(exp_data, dict):
        return []

    outputs = exp_data
    data = exp_data.get("data", {})
    if isinstance(data, dict) and "outputs" in data:
        outputs = data["outputs"]
    elif "outputs" in exp_data:
        outputs = exp_data["outputs"]

    if not isinstance(outputs, dict):
        return []

    tags = outputs.get("problem_tags", [])
    if isinstance(tags, list):
        return [t for t in tags if isinstance(t, str)]
    return []


def parse_attribution(explanation_raw: str) -> str:
    """从 explanation JSON 的 data.outputs.attribution_node 提取归因节点。"""
    if not explanation_raw:
        return ""

    try:
        exp_data = json.loads(explanation_raw)
    except (json.JSONDecodeError, TypeError):
        return ""

    if not isinstance(exp_data, dict):
        return ""

    outputs = exp_data
    data = exp_data.get("data", {})
    if isinstance(data, dict) and "outputs" in data:
        outputs = data["outputs"]
    elif "outputs" in exp_data:
        outputs = exp_data["outputs"]

    if isinstance(outputs, dict):
        return outputs.get("attribution_node", "") or ""

    return ""


def classify_errors(
    row: dict,
    chain: list[dict],
    all_violations: list,
    all_problem_tags: list[str] | None = None,
) -> str:
    """对所有非满分 case 进行问题分类回写。

    分类来源优先级：
      1. 评测器 problem_tags（如"任务完成-任务编排欠缺"）→ 通用中文映射
      2. 评测器 violations 的 category → 中文映射
      3. 工具链基础设施降级分类

    基础设施降级：
      - 未完成(模型中断)
      - API不可用
      - 参数缺失
      - 工具结果丢失
      - 工具调用失败
      - 未执行设备控制 / 未查询设备 / 回复不佳(工具正常)
    """
    status = row.get("status", "")
    score = row.get("total_score", "")

    if status == "failed":
        return "未完成(模型中断)"

    try:
        score_val = float(score) if score else None
    except ValueError:
        score_val = None

    # 满分 → 空分类（通过）
    if score_val is not None and score_val >= 1.0:
        return ""

    # ── 优先级 1：problem_tags ──
    if all_problem_tags:
        parts = []
        for tag in all_problem_tags:
            label = _map_problem_tag(tag)
            if label and label not in parts:
                parts.append(label)
        if parts:
            return "+".join(parts)

    # ── 优先级 2：violations 的 category ──
    if all_violations:
        cats = [v.get("category", "") for v in all_violations if isinstance(v, dict)]
        parts = []
        seen_cats = set()

        for cat in cats:
            label = _map_violation_category(cat)
            if label and label not in seen_cats:
                parts.append(label)
                seen_cats.add(label)

        if parts:
            return "+".join(parts)

    # ── 优先级 3：工具链基础设施降级 ──
    has_missing = any(c["result_status"] == "missing" for c in chain)

    if any(c["result_status"] == "error" for c in chain):
        error_details = [
            _classify_tool_result_str(c) for c in chain
            if c["result_status"] == "error"
        ]
        if any("api not found" in d for d in error_details):
            return "API不可用"
        if any("key not found" in d for d in error_details):
            return "参数缺失"
        return "工具调用失败"

    if has_missing:
        return "工具结果丢失"

    if chain:
        has_iot_agent = any(c["tool"] == "IoTAgent" for c in chain)
        has_topology = any(
            c["tool"] in ("SearchIoTDeviceTopology", "SearchIoTDeviceMetaData")
            for c in chain
        )
        if not has_iot_agent and has_topology:
            return "未执行设备控制"
        if not has_topology and not has_iot_agent:
            return "未查询设备"
        return "回复不佳(工具正常)"

    return "执行失败"


# problem_tags → 中文映射表
_PROBLEM_TAG_MAP = {
    "任务完成-任务编排欠缺": "任务编排欠缺",
    "任务完成-执行链路失败": "执行链路失败",
    "任务完成-工具分发错误": "工具分发错误",
    "任务完成-意图理解错误": "意图理解错误",
    "任务完成-操作选择错误": "操作选择错误",
    "体验质量-信息遗漏": "信息遗漏",
    "体验质量-机械生硬": "机械生硬",
    "流程合规-风险未确认": "风险未确认",
    "流程合规-工具执行异常": "工具执行异常",
    "流程合规-冗余调用": "冗余调用",
    "事实准确-幻觉编造": "幻觉编造",
    "事实准确-数据错误": "数据错误",
}


def _map_problem_tag(tag: str) -> str:
    """将 problem_tag 映射为 taxonomy 中文标签；未知标签保留可读后缀。"""
    registry = get_default_registry()
    return registry.map_problem_tag_to_label(tag)


def _classify_tool_result_str(chain_item: dict) -> str:
    """从 chain item 中提取错误信息字符串（用于分类判断）。"""
    # chain 中没有存 result_detail，只能做粗略判断
    return ""


# 违规类别 → 中文映射表，覆盖已知类别，未知保留原名
_VIOLATION_CATEGORY_MAP = {
    # 多轮评测
    "MultiRound-DeadLoop": "死循环",
    "MultiRound-NoIoTAgent": "未调用IoTAgent",
    "MultiRound-DeviceMismatch": "设备不匹配",
    "MultiRound-IntentMismatch": "意图不匹配",
    "MultiRound-IntentLost": "意图丢失",
    "MultiRound-UnnecessaryClarify": "反问不合理",
    "MultiRound-MissedClarify": "应反问未反问",
    # 通用
    "FormatViolation": "格式违规",
    "SkillRoutingError": "技能路由错误",
    # 单轮评测
    "NoIoTAgent": "未调用IoTAgent",
    "DeviceMismatch": "设备不匹配",
    "IntentMismatch": "意图不匹配",
    "DeadLoop": "死循环",
    # claw_iot_annotation_check 评测器分类
    "MissingHighConf": "遗漏高置信设备",
    "EnvFailure": "环境执行失败",
    "Hallucination-Device": "设备幻觉",
    "NoToolCall": "未调用IoTAgent",
    "WrongDevice": "操作错误设备",
    "AtomicViolation": "原子能力违规",
    "ParamError": "参数错误",
    "OverRecall": "过度召回",
    "HighRiskDirectControl": "高风险直接控制",
    "SceneIncomplete": "场景覆盖不完整",
    "WrongSkill": "技能选择错误",
}


def _map_violation_category(category: str) -> str:
    """将 violation category 映射为 taxonomy 中文标签，未知类别保留原名。"""
    registry = get_default_registry()
    return registry.map_violation_category_to_label(category)


# ─── Agent Output 提取 ─────────────────────────────────────────

def extract_agent_output_brief(raw: str, max_len: int = 200) -> str:
    """从 agent_output 中提取简洁回复摘要。

    优先提取 <concise_summary> 标签内容，否则截断原文。
    """
    if not raw:
        return ""

    if "<concise_summary>" in raw:
        start = raw.index("<concise_summary>") + len("<concise_summary>")
        end = raw.index("</concise_summary>") if "</concise_summary>" in raw else len(raw)
        text = raw[start:end].strip()
    else:
        text = raw

    if len(text) > max_len:
        text = text[:max_len] + "..."
    return text


# ─── 主流程 ────────────────────────────────────────────────────

def process_eval_dir(eval_dir: str) -> str:
    """处理评测目录，生成简化 CSV。

    Args:
        eval_dir: 包含 所有数据.csv 的评测目录路径

    Returns:
        输出 CSV 文件路径
    """
    eval_path = os.path.abspath(eval_dir)
    input_csv = os.path.join(eval_path, "所有数据.csv")

    if not os.path.exists(input_csv):
        raise FileNotFoundError(f"所有数据.csv 不存在于 {eval_path}")

    with open(input_csv, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    # 动态发现评测器列
    fieldnames = reader.fieldnames or []
    evaluator_names = discover_evaluator_columns(fieldnames)
    output_fieldnames = build_output_fieldnames(evaluator_names)

    print(f"读取 {len(rows)} 条记录")
    print(f"发现评测器: {evaluator_names}")

    output_rows = []
    error_counter = Counter()
    tool_usage_counter = Counter()

    for row in rows:
        # 1. 提取工具调用链
        chain = extract_tool_chain(row.get("trajectory", ""))
        chain_visual = format_tool_chain_visual(chain)
        chain_inline = format_tool_chain_inline(chain)
        tool_count = len(chain)

        for c in chain:
            tool_usage_counter[c["tool"]] += 1

        # 2. Agent output 摘要
        agent_output_brief = extract_agent_output_brief(row.get("agent_output", ""))

        # 3. 解析每个评测器的 explanation，汇总所有 violations + problem_tags
        all_violations = []
        all_problem_tags = []
        evaluator_fields = {}
        for name in evaluator_names:
            score_col = f"{name}_score"
            exp_col = f"{name}_explanation"

            # score 原样保留
            evaluator_fields[score_col] = row.get(score_col, "")

            # 解析 explanation
            exp_raw = row.get(exp_col, "")
            violations_summary, violations_list = parse_explanation(exp_raw)
            explanation_brief = format_explanation_brief(exp_raw)

            evaluator_fields[f"{name}_violations"] = violations_summary
            evaluator_fields[f"{name}_explanation"] = explanation_brief

            all_violations.extend(violations_list)
            all_problem_tags.extend(parse_problem_tags(exp_raw))

        # 4. 错误分类（对所有非满分 case，合并所有评测器的 violations + problem_tags）
        error_cat = classify_errors(row, chain, all_violations, all_problem_tags)
        if error_cat:
            error_counter[error_cat] += 1

        # 5. 组装输出行
        out_row = {
            "request_id": row.get("request_id", ""),
            "query": row.get("query", ""),
            "status": row.get("status", ""),
            "total_score": row.get("total_score", ""),
        }
        out_row.update(evaluator_fields)
        out_row.update({
            "agent_output_brief": agent_output_brief,
            "tool_chain": chain_inline,
            "tool_chain_visual": chain_visual,
            "tool_count": str(tool_count),
            "error_category": error_cat,
        })
        output_rows.append(out_row)

    # 写入 CSV
    output_path = os.path.join(eval_path, "评测结果简表.csv")
    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=output_fieldnames)
        writer.writeheader()
        writer.writerows(output_rows)

    # 打印统计摘要
    print(f"\n✅ 简化简表已写入: {output_path}")
    print(f"   共 {len(output_rows)} 条记录")
    print(f"   输出字段: {len(output_fieldnames)} 个")

    # 从汇总指标.csv 读取平均步数
    summary_csv = os.path.join(eval_path, "汇总指标.csv")
    if os.path.exists(summary_csv):
        try:
            with open(summary_csv, "r", encoding="utf-8-sig") as sf:
                s_reader = csv.DictReader(sf)
                s_rows = list(s_reader)
            steps_col = None
            for col in (s_reader.fieldnames or []):
                if "步数" in col or "steps" in col.lower():
                    steps_col = col
                    break
            if steps_col:
                step_vals = [float(r[steps_col]) for r in s_rows if r.get(steps_col, "").strip()]
                if step_vals:
                    avg_steps = sum(step_vals) / len(step_vals)
                    print(f"\n📊 平均步数(steps): {avg_steps:.2f} (来自汇总指标.csv, {len(step_vals)}条)")
        except Exception as e:
            print(f"   (读取汇总指标.csv 步数失败: {e})")

    total = len(rows)
    status_dist = Counter(r.get("status", "") for r in rows)
    print(f"\n📊 状态分布:")
    for s, cnt in status_dist.most_common():
        print(f"   {s}: {cnt} ({cnt/total*100:.1f}%)")

    score_dist = Counter(r.get("total_score", "") for r in rows)
    print(f"\n📊 分数分布:")
    for s, cnt in sorted(score_dist.items(), key=lambda x: x[0]):
        print(f"   {s or '(空)'}: {cnt} ({cnt/total*100:.1f}%)")

    if error_counter:
        print(f"\n🔍 错误分类:")
        for cat, cnt in error_counter.most_common():
            print(f"   {cat}: {cnt}条 ({cnt/total*100:.1f}%)")

    print(f"\n🔧 工具使用 Top 15:")
    for tool, cnt in tool_usage_counter.most_common(15):
        print(f"   {tool}: {cnt}次")

    # 每个评测器的分数分布
    for name in evaluator_names:
        score_col = f"{name}_score"
        ev_score_dist = Counter(r.get(score_col, "") for r in rows)
        nonzero = sum(1 for r in rows if r.get(score_col, "") not in ("", None))
        print(f"\n📊 {name} 分数分布 ({nonzero}条有分数):")
        for s, cnt in sorted(ev_score_dist.items(), key=lambda x: x[0] if x[0] else "zzz"):
            print(f"   {s or '(空)'}: {cnt}")

    return output_path


def main():
    if len(sys.argv) < 2:
        print("用法:")
        print("  python3 extract_simplified_csv.py <eval_dir>")
        print("  python3 extract_simplified_csv.py <所有数据.csv路径> [输出目录]")
        sys.exit(1)

    arg1 = sys.argv[1]

    if os.path.isdir(arg1):
        output_path = process_eval_dir(arg1)
    elif os.path.isfile(arg1):
        eval_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(arg1)
        import tempfile, shutil
        tmp_dir = tempfile.mkdtemp()
        shutil.copy2(arg1, os.path.join(tmp_dir, "所有数据.csv"))
        output_path = process_eval_dir(tmp_dir)
        final_output = os.path.join(eval_dir or os.path.dirname(arg1), "评测结果简表.csv")
        shutil.move(os.path.join(tmp_dir, "评测结果简表.csv"), final_output)
        shutil.rmtree(tmp_dir)
        output_path = final_output
        print(f"\n✅ 最终输出: {output_path}")
    else:
        print(f"错误: 路径不存在 {arg1}")
        sys.exit(1)


if __name__ == "__main__":
    main()
