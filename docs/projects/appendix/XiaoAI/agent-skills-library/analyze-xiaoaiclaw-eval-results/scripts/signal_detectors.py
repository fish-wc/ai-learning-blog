#!/usr/bin/env python3
"""L1 信号检测层：在轨迹上无条件运行的确定性/半确定性 detector 集合。

设计原则（分类优化方案 v1.0）：
- detector 无条件运行，命中即分类；评测器 tag/reasoning 仅作佐证；
- 确定性信号优先级永远高于评测器观点与 LLM 判断；
- 所有信号集中预提取（extract_signals），classify_pipeline / LLM 分类器 / 人工复核
  消费同一份信号，保证口径一致。

数据形状（normalized_eval.json 的 case，兼容 pre_extracted_cases.json 的扁平形状）：
- case.trajectory_summary.tool_calls_summary: [{tool, params, result_preview, is_error}]（按执行顺序）
- case.trajectory_summary.iotagent_calls: [{device_id_list, refined_request}]
- case.trajectory_summary.{skill_loaded, has_iot_tool, tool_names, final_reply_excerpt}
- case.{final_reply, error_message|errorMessage, stop_reason|stopReason, expected_result_summary}
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from iot_tools import (
    EXEC_TOOL_NAMES,
    IOT_TOOL_NAMES,
    ORDERING_EXEC_TOOL_NAMES,
    STATUS_TOOL_NAMES,
    TOPOLOGY_TOOL_NAMES,
    absorb_status_key,
    describe_device,
    exec_control_text,
    exec_device_ids,
    exec_merge_keys,
    exec_refined_request,
    is_exec_call,
    parse_status_snapshots,
)

# ---------------------------------------------------------------------------
# 数据访问器（兼容 normalized / pre-extracted 两种形状）
# ---------------------------------------------------------------------------

IOT_TOOL_NAMES = set(IOT_TOOL_NAMES)
EXEC_TOOLS = set(ORDERING_EXEC_TOOL_NAMES)


def _ts(case: dict) -> dict:
    return case.get("trajectory_summary") or {}


def tool_calls(case: dict) -> list[dict]:
    """工具调用序列（按执行顺序）。优先 normalized 内嵌，回退扁平形状。"""
    calls = _ts(case).get("tool_calls_summary")
    if calls is None:
        calls = case.get("tool_calls_summary")
    return calls or []


def _is_exec_call(tc: dict) -> bool:
    return is_exec_call(str(tc.get("tool") or ""), tc.get("params") or {})


def iotagent_calls(case: dict) -> list[dict]:
    """执行类调用列表（旧名保留；同时含 IoTAgent 与 OperateIoTDevice(operate)）。

    normalized_eval 由适配器预填；缺失时从 tool_calls_summary 兜底，
    避免旧/新工具名切换导致执行调用被静默丢弃。
    """
    prepared = _ts(case).get("iotagent_calls")
    if prepared is not None:
        return prepared or []
    out: list[dict] = []
    for tc in tool_calls(case):
        params = tc.get("params") or {}
        if not _is_exec_call(tc):
            continue
        out.append(
            {
                "tool": tc.get("tool"),
                "device_id_list": exec_device_ids(params),
                "refined_request": exec_refined_request(params),
            }
        )
    return out


def device_lookup(case: dict) -> dict:
    return _ts(case).get("device_lookup") or {}


def has_iot_tool(case: dict) -> bool:
    v = _ts(case).get("has_iot_tool", case.get("has_iot_tool"))
    if v is None:
        return any(tc.get("tool") in IOT_TOOL_NAMES for tc in tool_calls(case))
    return bool(v)


def skill_loaded(case: dict) -> bool:
    return bool(_ts(case).get("skill_loaded", case.get("skill_loaded", True)))


def final_reply(case: dict) -> str:
    return str(
        case.get("final_reply")
        or _ts(case).get("final_reply_excerpt")
        or case.get("agent_output")
        or ""
    )


def error_message(case: dict) -> str:
    return str(case.get("error_message") or case.get("errorMessage") or "")


def stop_reason(case: dict) -> str:
    return str(case.get("stop_reason") or case.get("stopReason") or "")


# ---------------------------------------------------------------------------
# 环境失败关键词（category-standard §3.2 + verify_cases._ENV_FAILURE_PATTERNS 并集）
# ---------------------------------------------------------------------------

ENV_FAILURE_PATTERNS = [
    "功能不支持",
    "设备未找到",
    "Client Exception",
    "Cloud Exception",
    "Semantic Error",
    "不支持该操作",
    "设备离线",
    "无响应",
    "检查授权",
    "需要授权",
    "暂未支持",
    "暂不支持",
]

ENV_ERROR_MSG_PATTERNS = ["429", "too many requests", "timeout", "aborted", "限流"]

# 高危品类关键词（category-standard：R-highrisk-definition；示例锚点电暖器/足浴盆）
HIGH_RISK_KEYWORDS = [
    "电暖器", "电暖", "取暖器", "暖风机", "电热毯", "水暖毯",
    "足浴盆", "浴霸", "热水器", "烤箱", "电磁炉",
]

# 品类词族（用于 DuplicateCallNotMerged / CrossCategoryMerged / TrueDisambiguation）
CATEGORY_FAMILIES: dict[str, list[str]] = {
    "灯": ["灯", "台灯", "吸顶灯", "射灯", "夜灯"],
    "空调": ["空调"],
    "电视": ["电视"],
    "风扇": ["风扇", "循环扇"],
    "窗帘": ["窗帘"],
    "加湿器": ["加湿"],
    "净化器": ["净化"],
    "扫地机": ["扫地"],
    "音箱": ["音箱", "音响"],
    "插座开关": ["插座", "开关"],
    "电暖器": ["电暖", "取暖器", "暖风机"],
    "新风机": ["新风"],
    "浴霸": ["浴霸"],
    "投影仪": ["投影"],
    "香薰机": ["香薰"],
    "洗衣机": ["洗衣", "烘干"],
    "热水器": ["热水器"],
    "冰箱": ["冰箱"],
    "摄像头": ["摄像"],
    "传感器": ["传感器", "温湿度计"],
    "除湿机": ["除湿"],
    "饮水机": ["饮水", "净饮", "净水"],
}

# 功能点维度（FunctionPointOverLimit：单条 refined_request 功能点 >3）
FUNCTION_POINT_PATTERNS: dict[str, str] = {
    "开关": r"打开|开启|关闭|关掉|开一下|关一下",
    "亮度": r"亮度",
    "色温": r"色温",
    "颜色": r"颜色|色彩|调成.{0,4}色",
    "模式": r"模式",
    "温度": r"温度|调到.{0,3}度|\d+\s*[℃°]",
    "风速档位": r"风速|档位|风量|挡位",
    "音量": r"音量|声音",
    "定时": r"定时|倒计时|\d+\s*(分钟|小时)后",
    "湿度": r"湿度",
    "摇头": r"摇头",
    "童锁": r"童锁",
    "屏显": r"屏显|屏幕",
    "方向角度": r"角度|方向",
}

_ACTION_VERBS = ["打开", "开启", "关闭", "关掉", "调高", "调低", "设置", "切换"]

_CONFIRM_RE = re.compile(r"是否|吗|确认|要不要|好不好|行不行")
_DEVICE_KW_RE = re.compile(
    r"灯|空调|窗帘|电暖|足浴|电热|水暖|暖风|风扇|加湿|净化|新风|电视|扫地|洗衣|"
    r"烘干|插座|开关|温控|投影|香薰|鱼缸|饮水|净水|榨汁|烤箱|电饭|微波|压力锅|"
    r"电磁炉|洗碗机|开窗|浴霸|热水器|冰箱|摄像|除湿"
)


# ---------------------------------------------------------------------------
# 信号预提取
# ---------------------------------------------------------------------------

def extract_signals(case: dict, parallel_cases: list[dict] | None = None) -> dict[str, Any]:
    """集中预提取分类所需全部轨迹信号（一次计算，多处消费）。"""
    tcs = tool_calls(case)
    tool_seq = [str(tc.get("tool") or "") for tc in tcs]
    lookup = device_lookup(case)
    exec_indices = [i for i, tc in enumerate(tcs) if _is_exec_call(tc)]

    def _first(names: set[str]) -> int | None:
        return next((i for i, t in enumerate(tool_seq) if t in names), None)

    def _first_exec() -> int | None:
        """首个执行语义工具：真实执行调用，或 MetaData（顺序校验用）。"""
        for i, tc in enumerate(tcs):
            name = str(tc.get("tool") or "")
            if name in {"SearchIoTDeviceMetaData"}:
                return i
            if _is_exec_call(tc):
                return i
        return None

    # RequestUserInfo 参数解析
    rui_calls: list[dict[str, Any]] = []
    for i, tc in enumerate(tcs):
        if tc.get("tool") != "RequestUserInfo":
            continue
        params = tc.get("params") or {}
        qt = str(
            params.get("question_text")
            or params.get("query")
            or params.get("message")
            or ""
        )
        rui_calls.append(
            {
                "idx": i,
                "question_text": qt,
                "has_device_name": bool(_DEVICE_KW_RE.search(qt)),
                "is_confirm_pattern": bool(_CONFIRM_RE.search(qt)),
            }
        )

    # 环境失败关键词命中
    env_hits: list[str] = []
    for tc in tcs:
        preview = str(tc.get("result_preview") or "")
        for pat in ENV_FAILURE_PATTERNS:
            if pat in preview:
                env_hits.append(f"{tc.get('tool')}: {pat}")
                break
    em = error_message(case).lower()
    for pat in ENV_ERROR_MSG_PATTERNS:
        if pat in em:
            env_hits.append(f"errorMessage: {pat}")
    sr = stop_reason(case)
    if sr in ("aborted", "error"):
        env_hits.append(f"stopReason={sr}")

    # 状态比对（Hallucination-Status 比对器）
    status_compare = compare_status_claims(case)

    # 高危品类直接操控（前置无 RequestUserInfo）
    first_rui_idx = _first({"RequestUserInfo"})
    high_risk_hits: list[dict[str, Any]] = []
    for i, tc in enumerate(tcs):
        if not _is_exec_call(tc):
            continue
        params = tc.get("params") or {}
        control_text = exec_control_text(params, lookup)
        hit_kw = [kw for kw in HIGH_RISK_KEYWORDS if kw in control_text]
        if hit_kw and (first_rui_idx is None or first_rui_idx > i):
            high_risk_hits.append(
                {
                    "idx": i,
                    "keywords": hit_kw,
                    "refined_request": control_text[:120],
                    "tool": tc.get("tool"),
                }
            )

    # 执行调用结构化解析（旧版 refined_request / 新版 device_lookup+exec_params）
    refined_parsed: list[dict[str, Any]] = []
    for i, tc in enumerate(tcs):
        if not _is_exec_call(tc):
            continue
        params = tc.get("params") or {}
        refined = exec_refined_request(params)
        control_text = exec_control_text(params, lookup)
        families = _match_families(control_text)
        # 新版没有自然语言 refined_request，无法可靠推断功能点数/动作词，留空（保守不误判）
        fp_dims = (
            [dim for dim, pat in FUNCTION_POINT_PATTERNS.items() if re.search(pat, refined)]
            if refined
            else []
        )
        actions = [v for v in _ACTION_VERBS if v in refined] if refined else []
        refined_parsed.append(
            {
                "idx": i,
                "tool": tc.get("tool"),
                "round_index": tc.get("round_index"),
                "interaction_mode": str(params.get("interaction_mode") or ""),
                "refined_request": refined[:200],
                "control_text": control_text[:200],
                "families": families,
                "function_points": fp_dims,
                "actions": actions,
                "device_id_list": exec_device_ids(params),
                "merge_keys": exec_merge_keys(params),
            }
        )

    # 拓扑设备重名解析（TrueDisambiguationNotAsked；preview 截断时降权）
    topo_names: list[str] = [str(v.get("name") or "") for v in lookup.values()]
    topo_truncated = False
    for tc in tcs:
        if tc.get("tool") not in TOPOLOGY_TOOL_NAMES:
            continue
        preview = str(tc.get("result_preview") or "")
        topo_names += re.findall(r'"name"\s*:\s*"([^"]{1,30})"', preview)
        if len(preview) >= 499:
            topo_truncated = True
    topo_names = [n for n in topo_names if n]

    # ParallelSplit 信号（来自 parallel_metrics.json 逐 case 明细）
    parallel_patterns: list[str] = []
    if parallel_cases:
        cid = str(case.get("case_id") or case.get("request_id") or "")
        cm = next((c for c in parallel_cases if str(c.get("case_id")) == cid), None)
        if cm:
            parallel_patterns = list(cm.get("violation_patterns") or [])

    return {
        "skill_loaded": skill_loaded(case),
        "flow_interruption": bool(case.get("flow_interruption", False)),
        "has_iot_tool": has_iot_tool(case),
        "tool_call_count": len(tcs),
        "tool_chain": tool_seq,
        "iotagent_call_count": len(iotagent_calls(case)),
        "exec_call_count": len(exec_indices),
        "first_topology_idx": _first(set(TOPOLOGY_TOOL_NAMES)),
        "first_exec_idx": _first_exec(),
        "first_iotagent_idx": exec_indices[0] if exec_indices else None,
        "request_user_info_calls": rui_calls,
        "env_failure_hits": env_hits,
        "status_compare": status_compare,
        "high_risk_no_confirm": high_risk_hits,
        "refined_requests": refined_parsed,
        "topology_device_names": topo_names,
        "topology_preview_truncated": topo_truncated,
        "parallel_violation_patterns": parallel_patterns,
        "device_lookup": lookup,
    }


# ---------------------------------------------------------------------------
# Hallucination-Status 状态比对器（保守 v1：仅双方都明确且冲突时判 mismatch）
# ---------------------------------------------------------------------------

_ONOFF_CLAIM_RE = re.compile(
    r"([一-鿿A-Za-z0-9]{1,12}?)(?:现在|目前|当前)?(?:是|处于|状态为|为|：|:)?\s*"
    r"(开着|关着|已开启|已关闭|开启了|关闭了|打开着|已打开|在线|离线|已开机|已关机)"
)
_ON_TRUE = {"开着", "已开启", "开启了", "打开着", "已打开", "在线", "已开机"}
_ON_FALSE = {"关着", "已关闭", "关闭了", "离线", "已关机"}

# 维度词必须强制匹配：若设为可选，正则会在维度词内部（如 PM2.5 的 "2"）先匹配到
# 无维度的裸数字，导致 dim=None 的断言无法参与比对。
_NUM_CLAIM_RE = re.compile(
    r"(温度|湿度|PM2\.?5|pm2\.?5|PM10|甲醛|CO2|二氧化碳|电量)[^0-9]{0,8}"
    r"(\d+(?:\.\d+)?)\s*(℃|°C|°|度|%|％|μg/m³|ug/m3|mg/m³)?"
)


def _tool_statuses(case: dict) -> list[dict[str, Any]]:
    """从查询工具返回中提取状态数据。

    优先使用适配器解析的完整快照（status_snapshots；preview 截断 500 字符，
    无法覆盖设备树）；旧缓存缺失时回退 preview 解析 + 正则兜底。
    新旧查询工具（SearchIoTDevice / SearchIoTDeviceStatus）返回同构。
    """
    prepared = _ts(case).get("status_snapshots")
    if prepared:
        return prepared
    out: list[dict[str, Any]] = []
    for tc in tool_calls(case):
        if tc.get("tool") not in STATUS_TOOL_NAMES:
            continue
        preview = str(tc.get("result_preview") or "")
        parsed = parse_status_snapshots(preview)
        if parsed:
            out.extend(parsed)
            continue
        entry: dict[str, Any] = {"device_id": "", "name": "", "on": None, "numeric": {}}
        for m in re.finditer(r'"(\w{2,20})"\s*:\s*(true|false|\d+(?:\.\d+)?)', preview):
            absorb_status_key(entry, m.group(1), m.group(2))
        out.append(entry)
    return out


def _reply_claims(reply: str) -> dict[str, Any]:
    """从最终回复提取状态断言（开关 + 数值）。保守：只取显式表述。"""
    plain = re.sub(r"<[^>]+>", " ", reply)
    onoff: list[tuple[str, bool]] = []
    for m in _ONOFF_CLAIM_RE.finditer(plain):
        word, state = m.group(1), m.group(2)
        if state in _ON_TRUE:
            onoff.append((word, True))
        elif state in _ON_FALSE:
            onoff.append((word, False))
    numeric: dict[str, float] = {}
    for m in _NUM_CLAIM_RE.finditer(plain):
        dim, value = m.group(1), m.group(2)
        if dim:
            dim = "PM2.5" if dim.lower().startswith("pm2") else dim
            dim = "CO2" if dim in ("二氧化碳",) else dim
            numeric.setdefault(dim, float(value))
    return {"onoff": onoff, "numeric": numeric}


def compare_status_claims(case: dict) -> dict[str, Any]:
    """比对 final_reply 状态断言与工具返回。

    checked>0 且 mismatch==0 → 支持「评测器幻觉指控被信号驳斥」的冲突检测；
    checked==0 → inconclusive（不出具意见）。
    """
    reply = final_reply(case)
    if not reply.strip():
        return {"checked": 0, "mismatch": 0, "details": [], "note": "final_reply 为空"}
    tool_stats = _tool_statuses(case)
    if not tool_stats:
        return {"checked": 0, "mismatch": 0, "details": [], "note": "无状态查询工具返回"}

    claims = _reply_claims(reply)
    details: list[str] = []
    checked = 0
    mismatch = 0

    # 开关比对：仅当工具侧有明确 on/off 且回复侧有开关断言（单状态调用时直接比；
    # 多调用时仅统计全局一致性，保守不产生 mismatch）
    tool_on = [e["on"] for e in tool_stats if e["on"] is not None]
    if claims["onoff"] and tool_on:
        if len(tool_on) == 1:
            actual = tool_on[0]
            for word, claimed in claims["onoff"]:
                checked += 1
                if claimed != actual:
                    mismatch += 1
                    details.append(
                        f"回复称「{word}{'开' if claimed else '关'}」但工具返回 on={actual}"
                    )
        else:
            # 多设备：回复断言互斥（如同设备既开又关）也算不一致
            by_word: dict[str, set] = {}
            for word, claimed in claims["onoff"]:
                by_word.setdefault(word, set()).add(claimed)
            for word, states in by_word.items():
                if len(states) > 1:
                    checked += 1
                    mismatch += 1
                    details.append(f"回复对「{word}」开关状态自相矛盾: {states}")

    # 数值比对：同维度允许多来源取并集，差异 >0.6 判 mismatch
    tool_numeric: dict[str, set] = {}
    for e in tool_stats:
        for dim, v in e["numeric"].items():
            tool_numeric.setdefault(dim, set()).add(v)
    for dim, claimed_v in claims["numeric"].items():
        actuals = tool_numeric.get(dim)
        if not actuals:
            continue
        checked += 1
        if all(abs(claimed_v - a) > 0.6 for a in actuals):
            mismatch += 1
            details.append(f"回复称{dim}={claimed_v} 与工具返回 {sorted(actuals)} 不符")

    return {"checked": checked, "mismatch": mismatch, "details": details}


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------

def _hit(category: str, determinism: str, summary: str, evidence: dict) -> dict[str, Any]:
    return {
        "category": category,
        "determinism": determinism,  # deterministic | semi
        "summary": summary,
        "evidence": evidence,
    }


def detect_no_tool_call(case: dict, signals: dict) -> dict | None:
    """NoToolCall：未调用任何查询类/执行类 IoT 工具（has_iot_tool=False）。"""
    if not signals["has_iot_tool"]:
        return _hit(
            "NoToolCall", "deterministic",
            "has_iot_tool=False→未调用任何查询类/执行类IoT工具",
            {"has_iot_tool": False, "tool_chain": signals["tool_chain"]},
        )
    return None


def detect_no_effective_exec(case: dict, signals: dict, is_non_query: bool) -> dict | None:
    """NoEffectiveExec：非查询类 case 有查询类工具但无真实执行调用。

    执行调用含旧版 IoTAgent 与新版 OperateIoTDevice(interaction_mode=operate)；
    confirm_*/list_device 是交互卡，不计入执行。
    """
    if is_non_query and signals["has_iot_tool"] and signals["exec_call_count"] == 0:
        return _hit(
            "NoEffectiveExec", "deterministic",
            "非查询类未调用执行类工具(exec_calls空,has_iot_tool=True)",
            {"exec_call_count": 0, "has_iot_tool": True, "is_non_query": True},
        )
    return None


def detect_topology_ordering(case: dict, signals: dict) -> dict | None:
    """TopologyOrdering：执行/metadata 早于拓扑，或执行后回退补拓扑。"""
    topo_idx = signals["first_topology_idx"]
    exec_idx = signals["first_exec_idx"]
    agent_idx = signals["first_iotagent_idx"]
    chain = signals["tool_chain"]
    if exec_idx is not None and (topo_idx is None or exec_idx < topo_idx):
        return _hit(
            "TopologyOrdering", "deterministic",
            f"首个执行工具({chain[exec_idx]}@idx{exec_idx}) 早于/无拓扑查询"
            + (f"(idx{topo_idx})" if topo_idx is not None else ""),
            {"first_exec_idx": exec_idx, "first_topology_idx": topo_idx},
        )
    if agent_idx is not None and topo_idx is not None and topo_idx > agent_idx:
        return _hit(
            "TopologyOrdering", "deterministic",
            f"执行阶段(idx{agent_idx})后回退补查拓扑(idx{topo_idx})",
            {"first_iotagent_idx": agent_idx, "first_topology_idx": topo_idx},
        )
    return None


def detect_env_failure(case: dict, signals: dict) -> dict | None:
    """EnvFailure：工具返回/errorMessage 含明确环境失败信号。"""
    hits = signals["env_failure_hits"]
    if hits:
        return _hit(
            "EnvFailure", "deterministic",
            f"环境失败信号: {hits[:5]}",
            {"env_failure_hits": hits},
        )
    return None


def detect_hallucination_status(case: dict, signals: dict) -> dict | None:
    """Hallucination-Status：回复状态断言与工具返回冲突（保守比对器）。"""
    sc = signals["status_compare"]
    if sc.get("mismatch", 0) > 0:
        return _hit(
            "Hallucination-Status", "deterministic",
            f"状态比对不一致 {sc['mismatch']} 处: {sc['details'][:3]}",
            {"status_compare": sc},
        )
    return None


def detect_high_risk_direct_control(case: dict, signals: dict) -> dict | None:
    """HighRiskDirectControl：操控高危品类且前置无 RequestUserInfo（关键词半确定）。"""
    hits = signals["high_risk_no_confirm"]
    if hits:
        return _hit(
            "HighRiskDirectControl", "semi",
            f"高危品类直接操控且无前置反问: {[h['keywords'] for h in hits]}",
            {"high_risk_no_confirm": hits},
        )
    return None


def detect_request_user_info_param_missing(case: dict, signals: dict) -> dict | None:
    """RequestUserInfoParamMissing：question_text 缺设备名 / 非是否确认句式。"""
    calls = signals["request_user_info_calls"]
    if not calls:
        return None
    malformed: list[str] = []
    for c in calls:
        qt = c["question_text"]
        if not qt.strip():
            malformed.append("question_text 为空")
        elif not c["is_confirm_pattern"]:
            malformed.append(f"非是否确认句式: {qt[:40]}")
        elif not c["has_device_name"]:
            malformed.append(f"未命名具体设备: {qt[:40]}")
    if malformed:
        return _hit(
            "RequestUserInfoParamMissing", "semi",
            f"反问参数缺陷: {malformed[:3]}",
            {"malformed": malformed, "request_user_info_calls": calls},
        )
    return None


def detect_duplicate_call_not_merged(case: dict, signals: dict) -> dict | None:
    """DuplicateCallNotMerged：本可合并却拆分多条执行调用。

    - 旧版 IoTAgent：同品类+同动作的多条调用（refined_request 可解析时）；
    - 新版 OperateIoTDevice：同一轮 assistant 消息内多条执行调用。新版技能要求
      一次调用合并全部品类/设备（exec_params），同轮拆分即为未合并。
    不同轮次（用户多轮追加指令）不判，避免把正常多轮交互误伤。
    """
    parsed = signals["refined_requests"]
    pairs: list[dict[str, Any]] = []

    legacy = [p for p in parsed if p.get("refined_request")]
    for i in range(len(legacy)):
        for j in range(i + 1, len(legacy)):
            shared_f = set(legacy[i]["families"]) & set(legacy[j]["families"])
            shared_a = set(legacy[i]["actions"]) & set(legacy[j]["actions"])
            if shared_f and shared_a:
                pairs.append(
                    {
                        "call_idx": [legacy[i]["idx"], legacy[j]["idx"]],
                        "shared_families": sorted(shared_f),
                        "shared_actions": sorted(shared_a),
                        "tool": legacy[i].get("tool"),
                    }
                )

    by_round: dict[Any, list[dict]] = {}
    for p in parsed:
        if p.get("tool") != "OperateIoTDevice":
            continue
        rid = p.get("round_index")
        if rid is None:
            continue
        by_round.setdefault(rid, []).append(p)
    for rid, group in by_round.items():
        if len(group) > 1:
            pairs.append(
                {
                    "round_index": rid,
                    "call_idx": [p["idx"] for p in group],
                    "reason": "同一轮拆分多条 OperateIoTDevice（技能要求单次合并 exec_params）",
                    "tool": "OperateIoTDevice",
                }
            )

    if pairs:
        return _hit(
            "DuplicateCallNotMerged", "semi",
            f"执行调用未合并 {len(pairs)} 组: {pairs[:2]}",
            {"duplicate_pairs": pairs},
        )
    return None


def detect_cross_category_merged(case: dict, signals: dict) -> dict | None:
    """CrossCategoryMerged：单条旧版 refined_request 跨多个品类。

    仅适用于旧版 IoTAgent。新版 OperateIoTDevice 的技能明确要求一次调用合并
    全部品类/设备，跨品类是期望行为，不得判违规（否则系统性误判）。
    """
    for p in signals["refined_requests"]:
        if not p.get("refined_request"):
            continue
        if len(p["families"]) >= 2:
            return _hit(
                "CrossCategoryMerged", "semi",
                f"单条 refined_request 跨品类 {p['families']}: {p['refined_request'][:60]}",
                {"refined_request": p},
            )
    return None


def detect_function_point_over_limit(case: dict, signals: dict) -> dict | None:
    """FunctionPointOverLimit：单条旧版 refined_request 功能点 >3（P4 规则）。

    仅适用于旧版 IoTAgent；新版无自然语言 refined_request，且技能要求合并多头
    功能点，不做该判定。
    """
    for p in signals["refined_requests"]:
        if not p.get("refined_request"):
            continue
        if len(p["function_points"]) > 3:
            return _hit(
                "FunctionPointOverLimit", "semi",
                f"单条 refined_request 含 {len(p['function_points'])} 个功能点 "
                f"{p['function_points']}: {p['refined_request'][:60]}",
                {"refined_request": p},
            )
    return None


def detect_true_disambiguation_not_asked(case: dict, signals: dict) -> dict | None:
    """TrueDisambiguationNotAsked：拓扑重名设备 + 无反问 + 多设备全量操控（保守）。"""
    names = signals["topology_device_names"]
    if not names or signals["request_user_info_calls"]:
        return None
    dup = sorted({n for n in names if names.count(n) >= 2})
    if not dup:
        return None
    controlled = set()
    for p in signals["refined_requests"]:
        controlled.update(str(d) for d in p["device_id_list"])
    if len(controlled) < 2:
        return None
    note = f"拓扑重名设备 {dup[:3]}，无 RequestUserInfo 消歧，批量操控 {len(controlled)} 台"
    if signals["topology_preview_truncated"]:
        note += "（拓扑 preview 已截断，证据降权）"
    return _hit(
        "TrueDisambiguationNotAsked", "semi",
        note,
        {
            "duplicate_names": dup,
            "controlled_device_count": len(controlled),
            "topology_preview_truncated": signals["topology_preview_truncated"],
        },
    )


def detect_parallel_split(case: dict, signals: dict) -> dict | None:
    """ParallelSplit：parallel_metrics violation_patterns 非空（S1/S2/S3_split）。"""
    patterns = signals["parallel_violation_patterns"]
    if patterns:
        return _hit(
            "ParallelSplit", "deterministic",
            f"并行拆分: {patterns}",
            {"violation_patterns": patterns},
        )
    return None


def _match_families(text: str) -> list[str]:
    out = []
    for fam, kws in CATEGORY_FAMILIES.items():
        if any(kw in text for kw in kws):
            out.append(fam)
    return out


# detector 注册顺序即 severity 并列时的决胜顺序（blocker 先注册）
DETECTOR_REGISTRY: list[tuple[str, Callable[..., dict | None]]] = [
    ("NoToolCall", lambda case, sig, non_q: detect_no_tool_call(case, sig)),
    ("Hallucination-Status", lambda case, sig, non_q: detect_hallucination_status(case, sig)),
    ("TopologyOrdering", lambda case, sig, non_q: detect_topology_ordering(case, sig)),
    ("NoEffectiveExec", lambda case, sig, non_q: detect_no_effective_exec(case, sig, non_q)),
    ("HighRiskDirectControl", lambda case, sig, non_q: detect_high_risk_direct_control(case, sig)),
    ("TrueDisambiguationNotAsked", lambda case, sig, non_q: detect_true_disambiguation_not_asked(case, sig)),
    ("CrossCategoryMerged", lambda case, sig, non_q: detect_cross_category_merged(case, sig)),
    ("FunctionPointOverLimit", lambda case, sig, non_q: detect_function_point_over_limit(case, sig)),
    ("DuplicateCallNotMerged", lambda case, sig, non_q: detect_duplicate_call_not_merged(case, sig)),
    ("RequestUserInfoParamMissing", lambda case, sig, non_q: detect_request_user_info_param_missing(case, sig)),
    ("EnvFailure", lambda case, sig, non_q: detect_env_failure(case, sig)),
    ("ParallelSplit", lambda case, sig, non_q: detect_parallel_split(case, sig)),
]


def run_detectors(
    case: dict,
    is_non_query: bool = False,
    parallel_cases: list[dict] | None = None,
) -> dict[str, Any]:
    """运行全部 detector，返回 {signals, hits, refuted}。

    hits: 按注册顺序排列（severity 并列时先注册者优先）。
    refuted: 信号驳斥评测器指控的冲突列表（如状态比对无矛盾但评测器判幻觉），
             供 classify_pipeline 生成分歧复核队列与 EvaluatorTooStrict 候选。
    """
    signals = extract_signals(case, parallel_cases)
    hits: list[dict] = []
    for name, fn in DETECTOR_REGISTRY:
        try:
            h = fn(case, signals, is_non_query)
        except Exception as exc:  # detector 自身异常不中断流水线
            h = {"category": name, "determinism": "error", "summary": f"detector 异常: {exc}", "evidence": {}}
        if h:
            hits.append(h)

    refuted: list[dict] = []
    sc = signals["status_compare"]
    if sc.get("checked", 0) > 0 and sc.get("mismatch", 0) == 0:
        refuted.append(
            {
                "signal": "status_compare",
                "claim_category": "Hallucination-Status",
                "note": f"状态比对 {sc['checked']} 项全部一致，若评测器判 Hallucination-Status 则疑似评测器问题",
            }
        )
    return {"signals": signals, "hits": hits, "refuted": refuted}


if __name__ == "__main__":
    import sys

    with open(sys.argv[1], "r", encoding="utf-8") as f:
        _case = json.load(f)
    _out = run_detectors(_case, is_non_query=True)
    print(json.dumps(_out, ensure_ascii=False, indent=2, default=str))