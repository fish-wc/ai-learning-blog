#!/usr/bin/env python3
"""L2 LLM 结构化分类器：对 L1 无确定性命中的非满分 case 进行 taxonomy 约束分类。

设计要点（分类优化方案 v1.0 §L2）：
- 输入 = 评测器 reasoning + 确定性信号 + final_reply + query，不是只有 reasoning；
- 输出受固定 taxonomy 约束（iot_eval_taxonomy.yaml 单一来源）；
- evidence_quote 必须为输入材料的逐字片段（空白归一化后子串校验），防幻觉；
- 逃生门：reasoning_insufficient（理由不足）/ new_pattern（taxonomy 外新模式），
  命中逃生门的 case 进人工复核队列，不强判；
- temperature=0.0，prompt 带版本号，支持批次并发。

LLM 调用复用同目录内嵌的 mify_llm_client.py（vendor 自 evalhub，importlib 加载
同目录副本，避免包依赖与跨仓库绝对路径）；加载失败时 classify_with_llm 返回
llm_unavailable，pipeline 回退 tag 分类。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

PROMPT_VERSION = "cls_prompt_v1.0"
DEFAULT_MODEL = "deepseek-v4-flash"

_MIFY_CLIENT_PATH = Path(__file__).resolve().parent / "mify_llm_client.py"


def _find_taxonomy_path() -> Path | None:
    """在多个候选根中定位仓库 rubric_evaluation/iot_eval_taxonomy.yaml。

    注意：skill 目录可能是 symlink（.claude/skills 指向 agent-skills-library），
    Path(__file__).resolve() 会解析到库真实路径、脱离仓库根；因此同时用
    未解析路径与已解析路径逐级向上搜索，命中第一个真实存在的 yaml。
    """
    rel = Path("rubric_evaluation") / "iot_eval_taxonomy.yaml"
    for base in (Path(__file__).parent, Path(__file__).resolve().parent):
        for parent in (base, *base.parents):
            cand = parent / rel
            if cand.exists():
                return cand
    return None

# yaml 不可用/缺失时的兜底 taxonomy（与 iot-eval-category-standard.md v2.3.0 对齐）
FALLBACK_TAXONOMY_IDS = [
    "SkillRoutingError", "FlowInterruption", "NoToolCall", "NoEffectiveExec",
    "WrongSkill", "TopologyOrdering", "EnvFailure",
    "Hallucination-Status", "Hallucination-Device", "ConclusionLag",
    "HighRiskDirectControl", "RequestUserInfoParamMissing",
    "DuplicateCallNotMerged", "CrossCategoryMerged", "FunctionPointOverLimit",
    "TrueDisambiguationNotAsked", "ParallelSplit",
    "MissingHighConf", "OverRecall", "WrongDevice", "RecallMissing", "RecallBoundary",
    "QueryCheck-ControlDeviceMismatch", "QueryCheck-ControlIntentMismatch",
    "SceneIncomplete", "FormatViolation", "ParamError", "AtomicViolation",
    "EasyTask-ClarifyNoAction", "EvaluatorTooStrict", "EvaluatorTooLenient",
    "CaseDataIssue", "Unclassified",
]

ATTRIBUTION_ORDER = [
    "运行环境问题", "框架问题", "Case数据问题", "评测器问题",
    "Agent执行问题", "Prompt/业务策略缺口", "业务流程定义问题", "待人工复核",
]


# ---------------------------------------------------------------------------
# taxonomy 加载（yaml 单一来源，失败回退内置清单）
# ---------------------------------------------------------------------------

def load_taxonomy() -> dict[str, Any]:
    """返回 {ids: [...], version: str, source: 'yaml'|'fallback', path: str|None}。"""
    try:
        import yaml  # type: ignore

        path = _find_taxonomy_path()
        if path is not None:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            ids = [c["id"] for c in data.get("categories", []) if c.get("status", "active") == "active"]
            if ids:
                return {
                    "ids": ids,
                    "version": str(data.get("version", "unknown")),
                    "source": "yaml",
                    "path": str(path),
                }
    except Exception:
        pass
    return {"ids": list(FALLBACK_TAXONOMY_IDS), "version": "fallback-2.3.0", "source": "fallback", "path": None}


# ---------------------------------------------------------------------------
# mify_llm_client 加载（env 兼容：MIFY_API_* → API_*）
# ---------------------------------------------------------------------------

_LLM_CLIENT_CACHE: Any = None
_LLM_CLIENT_ERR: str | None = None


def _load_llm_client():
    """importlib 按路径加载 mify_llm_client；不可用时返回 None（不抛异常）。"""
    global _LLM_CLIENT_CACHE, _LLM_CLIENT_ERR
    if _LLM_CLIENT_CACHE is not None or _LLM_CLIENT_ERR is not None:
        return _LLM_CLIENT_CACHE
    try:
        # env 兼容：mify_llm_client 读取 API_KEY/API_BASE_URL，
        # 本仓库 .env 用 MIFY_API_* 命名，做一层映射（load_dotenv 已先于本模块执行）
        try:
            from dotenv import load_dotenv  # type: ignore

            load_dotenv()
        except Exception:
            pass
        if not os.getenv("API_KEY") and os.getenv("MIFY_API_KEY"):
            os.environ["API_KEY"] = os.environ["MIFY_API_KEY"]
        if not os.getenv("API_BASE_URL") and os.getenv("MIFY_API_BASE_URL"):
            os.environ["API_BASE_URL"] = os.environ["MIFY_API_BASE_URL"]

        spec = importlib.util.spec_from_file_location("mify_llm_client", _MIFY_CLIENT_PATH)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载 {_MIFY_CLIENT_PATH}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _LLM_CLIENT_CACHE = mod
    except Exception as exc:  # noqa: BLE001
        _LLM_CLIENT_ERR = str(exc)
        _LLM_CLIENT_CACHE = None
    return _LLM_CLIENT_CACHE


def llm_available() -> bool:
    return _load_llm_client() is not None


# ---------------------------------------------------------------------------
# Prompt 构建
# ---------------------------------------------------------------------------

_PROMPT_TEMPLATE = """你是 IoT 智能设备控制 Agent 评测结果的问题分类专家。请根据输入材料，把该 case 归入预定义问题分类集合中的一个主分类。

## 判定优先级（证据效力从高到低）
1. 确定性轨迹信号（工具调用序列、状态比对结果）——与评测器观点冲突时以信号为准；
2. 最终回复与工具返回的一致性；
3. 评测器打分理由（reasoning）——可能误判、过严或幻觉；
4. 评测器 problem_tags——仅作参考，可能措辞漂移。

## 可选主分类集合（primary_category 必须取其中之一，区分大小写）
{taxonomy_block}

## 一级归因（primary_attribution 必须取其中之一）
{attribution_block}

## 输入材料
【用户 query】
{query}

【最终回复 final_reply】
{final_reply}

【评测器打分理由 reasoning】
{reasoning}

【评测器 problem_tags】
{problem_tags}

【确定性轨迹信号】
{signals_summary}

## 输出要求
只输出一个 JSON 对象（不要 markdown 代码块、不要任何额外文字）：
{{
  "primary_category": "<分类集合中的 id>",
  "primary_attribution": "<一级归因>",
  "secondary_categories": ["<可选，其他命中的分类 id>"],
  "evidence_quote": "<从上方输入材料中逐字摘录的最关键证据片段，不超过80字>",
  "rationale": "<一句话说明分类理由>",
  "escape": null
}}

## 逃生门（满足其一时必须使用，不要强判）
- 若输入材料不足以支持任何可靠分类：escape = {{"type": "reasoning_insufficient", "description": "<缺什么证据>"}}，primary_category 填 "Unclassified"；
- 若问题模式明确但不在分类集合中：escape = {{"type": "new_pattern", "description": "<新模式的一句话描述>"}}，primary_category 填 "Unclassified"。
"""


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def build_prompt(case: dict, signals: dict, agg: dict, taxonomy: dict) -> str:
    """构建分类 prompt。agg 为 classify_cases.aggregate_criteria 的输出。"""
    reasoning = (agg.get("reasoning") or "").strip() or "（评测器未给出理由）"
    if len(reasoning) > 1500:
        reasoning = reasoning[:1500] + "…（截断）"
    final_reply = str(case.get("final_reply") or case.get("agent_output") or "").strip()
    if len(final_reply) > 800:
        final_reply = final_reply[:800] + "…（截断）"
    tags = agg.get("problem_tags") or []

    sig_lines = [
        f"skill_loaded={signals.get('skill_loaded')}",
        f"has_iot_tool={signals.get('has_iot_tool')}",
        f"tool_chain={signals.get('tool_chain')}",
        f"iotagent_call_count={signals.get('iotagent_call_count')}",
    ]
    if signals.get("env_failure_hits"):
        sig_lines.append(f"env_failure_hits={signals['env_failure_hits'][:3]}")
    sc = signals.get("status_compare") or {}
    if sc.get("checked"):
        sig_lines.append(
            f"status_compare: checked={sc['checked']} mismatch={sc['mismatch']} details={sc.get('details', [])[:2]}"
        )
    if signals.get("high_risk_no_confirm"):
        sig_lines.append(f"high_risk_no_confirm={len(signals['high_risk_no_confirm'])} 处")
    if signals.get("request_user_info_calls"):
        sig_lines.append(f"request_user_info_calls={len(signals['request_user_info_calls'])} 次")
    if signals.get("semi_detector_hints"):
        sig_lines.append(
            "半确定性 detector 提示（信号判据命中但非铁证，供参考）："
            + " | ".join(signals["semi_detector_hints"][:5])
        )
    em = str(case.get("error_message") or case.get("errorMessage") or "").strip()
    if em:
        sig_lines.append(f"error_message={em[:120]}")

    taxonomy_block = "\n".join(f"- {tid}" for tid in taxonomy["ids"])
    attribution_block = " / ".join(ATTRIBUTION_ORDER)
    return _PROMPT_TEMPLATE.format(
        taxonomy_block=taxonomy_block,
        attribution_block=attribution_block,
        query=str(case.get("query") or "")[:400],
        final_reply=final_reply or "（空）",
        reasoning=reasoning,
        problem_tags=json.dumps(tags, ensure_ascii=False),
        signals_summary="\n".join(sig_lines),
    )


def _source_material(case: dict, agg: dict) -> str:
    """evidence_quote 校验的合法来源：reasoning + final_reply + query + tags。"""
    parts = [
        str(case.get("query") or ""),
        str(case.get("final_reply") or case.get("agent_output") or ""),
        agg.get("reasoning") or "",
        " ".join(agg.get("problem_tags") or []),
    ]
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 响应解析与校验
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_llm_json(text: str) -> dict | None:
    """剥离 markdown 围栏后解析 JSON；失败返回 None。"""
    cleaned = _FENCE_RE.sub("", (text or "").strip()).strip()
    # 截取首个 { 到末个 }，容忍模型在 JSON 前后多说话
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def validate_result(
    obj: dict, case: dict, agg: dict, taxonomy: dict
) -> tuple[bool, str]:
    """校验 LLM 输出结构、taxonomy 约束与 evidence_quote 逐字性。"""
    cat = str(obj.get("primary_category") or "")
    escape = obj.get("escape")
    if isinstance(escape, dict) and escape.get("type") in ("reasoning_insufficient", "new_pattern"):
        return True, ""  # 逃生门不强校验 taxonomy/quote
    if cat not in taxonomy["ids"]:
        return False, f"primary_category '{cat}' 不在 taxonomy 集合中"
    if str(obj.get("primary_attribution") or "") not in ATTRIBUTION_ORDER:
        return False, f"primary_attribution '{obj.get('primary_attribution')}' 非法"
    quote = str(obj.get("evidence_quote") or "")
    if quote and _norm_ws(quote) not in _norm_ws(_source_material(case, agg)):
        return False, "evidence_quote 不是输入材料的逐字片段"
    return True, ""


# ---------------------------------------------------------------------------
# LLM 调用（重试：外层 429/5xx/timeout + 校验失败纠正重试）
# ---------------------------------------------------------------------------

_RETRYABLE_RE = re.compile(r"429|too many requests|5\d\d|timeout|timed out|rate.?limit", re.I)


def _call_llm(prompt: str, model: str, max_retries: int = 3) -> str:
    """调用 mify llm_client，外层对 429/5xx/超时做指数退避重试。"""
    mod = _load_llm_client()
    if mod is None:
        raise RuntimeError(f"llm_unavailable: {_LLM_CLIENT_ERR}")
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            return mod.llm_client(model, prompt, temp=0.0)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if _RETRYABLE_RE.search(str(exc)) and attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise
    raise last_exc or RuntimeError("llm call failed")


def classify_with_llm(
    case: dict,
    signals: dict,
    agg: dict,
    model: str = DEFAULT_MODEL,
    taxonomy: dict | None = None,
) -> dict[str, Any]:
    """单 case LLM 分类。永不抛异常——失败时返回 classification_source 标记的错误结果。"""
    taxonomy = taxonomy or load_taxonomy()
    prompt = build_prompt(case, signals, agg, taxonomy)
    correction_note = ""

    for attempt in range(2):  # 首次 + 一次纠正重试
        try:
            raw = _call_llm(prompt + correction_note, model)
        except Exception as exc:  # noqa: BLE001
            return {
                "classification_source": "llm_error",
                "llm_error": str(exc)[:200],
                "prompt_version": PROMPT_VERSION,
                "taxonomy_version": taxonomy["version"],
                "model": model,
            }
        obj = parse_llm_json(raw)
        if obj is None:
            if attempt == 0:
                correction_note = "\n\n上次输出不是合法 JSON。请只输出一个 JSON 对象，不要任何额外文字。"
                continue
            return {
                "classification_source": "llm_parse_error",
                "llm_raw_excerpt": raw[:300],
                "prompt_version": PROMPT_VERSION,
                "taxonomy_version": taxonomy["version"],
                "model": model,
            }
        ok, reason = validate_result(obj, case, agg, taxonomy)
        if ok:
            escape = obj.get("escape") if isinstance(obj.get("escape"), dict) else None
            return {
                "classification_source": "llm",
                "primary_category": str(obj.get("primary_category") or "Unclassified"),
                "primary_attribution": str(obj.get("primary_attribution") or "待人工复核"),
                "secondary_categories": [
                    str(s) for s in (obj.get("secondary_categories") or []) if str(s) in taxonomy["ids"]
                ],
                "llm_evidence_quote": str(obj.get("evidence_quote") or "")[:120],
                "llm_rationale": str(obj.get("rationale") or "")[:200],
                "llm_escape": escape,
                "llm_new_pattern": escape.get("description") if escape and escape.get("type") == "new_pattern" else None,
                "prompt_version": PROMPT_VERSION,
                "taxonomy_version": taxonomy["version"],
                "model": model,
            }
        if attempt == 0:
            correction_note = f"\n\n上次输出校验失败：{reason}。请修正后重新只输出 JSON。"
            continue
        return {
            "classification_source": "llm_validation_error",
            "llm_error": reason,
            "llm_raw_excerpt": json.dumps(obj, ensure_ascii=False)[:300],
            "prompt_version": PROMPT_VERSION,
            "taxonomy_version": taxonomy["version"],
            "model": model,
        }
    return {"classification_source": "llm_error", "llm_error": "unreachable"}


def classify_batch(
    payloads: list[dict[str, Any]],
    model: str = DEFAULT_MODEL,
    workers: int = 4,
    taxonomy: dict | None = None,
) -> list[dict[str, Any]]:
    """并发批量分类。payload 元素：{case, signals, agg}；返回与输入等长同序的结果列表。"""
    taxonomy = taxonomy or load_taxonomy()
    results: list[dict[str, Any] | None] = [None] * len(payloads)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        fut_map = {
            pool.submit(classify_with_llm, p["case"], p["signals"], p["agg"], model, taxonomy): i
            for i, p in enumerate(payloads)
        }
        done = 0
        for fut in as_completed(fut_map):
            i = fut_map[fut]
            try:
                results[i] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results[i] = {"classification_source": "llm_error", "llm_error": str(exc)[:200]}
            done += 1
            print(f"[classify_batch] {done}/{len(payloads)} 完成", file=sys.stderr, flush=True)
    return [r or {"classification_source": "llm_error", "llm_error": "no result"} for r in results]
