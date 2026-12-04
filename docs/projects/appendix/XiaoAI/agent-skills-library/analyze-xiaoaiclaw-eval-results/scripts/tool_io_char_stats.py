#!/usr/bin/env python3
"""统计评测目录中各 IoT 工具调用的入参/出参字符数。

遍历 <eval_dir>/cases/*/trajectory.json 的 `trajectory` 字段，
对目标工具（IoTAgent / SearchIoTDeviceTopology / SearchIoTDeviceMetaData /
SearchIoTDeviceStatus）的每次调用，统计：
  - 入参字符数：toolCall.arguments.params 序列化后的字符数
  - 出参字符数：对应 toolResult.content 文本的字符数（按 toolCallId 配对）

用法:
    python3 tool_io_char_stats.py <eval_dir> [--tools T1,T2,...] [--csv <path>]

输出：每个工具的 调用数 / 入参(min/median/max/mean) / 出参(min/median/max/mean)，
并可选导出逐条调用 CSV。
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import statistics
import sys
from typing import Any

DEFAULT_TOOLS = [
    "OperateIoTDevice",
    "IoTAgent",
    "SearchIoTDevice",
    "SearchIoTDeviceTopology",
    "SearchIoTDeviceMetaData",
    "SearchIoTDeviceStatus",
]


def normalize_arguments(raw: Any) -> dict | None:
    """arguments 可能是 dict 或 JSON 字符串。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, ValueError):
            return None
    return None


def collect_calls(trajectory: list[dict], tool_set: set[str] | None = None) -> dict[str, dict]:
    """第一遍：从 assistant 消息收集目标 toolCall，call_id -> info。

    兼容两种形态：
    - 新版嵌套：toolCall.name = xiaoai_web_call，arguments.name 为真实子工具名
      （OperateIoTDevice / SearchIoTDevice 等）；
    - 顶层调用：toolCall.name 即真实工具名，arguments 为参数本身。
    统计记录真实子工具名，不使用 xiaoai_web_call。
    """
    calls: dict[str, dict] = {}
    for msg in trajectory:
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "toolCall":
                continue
            args = normalize_arguments(part.get("arguments")) or {}
            raw_name = str(part.get("name") or "")
            nested_name = str(args.get("name") or "") if isinstance(args, dict) else ""
            if nested_name:
                tool_name = nested_name
                params = args.get("params") if isinstance(args.get("params"), dict) else {}
            else:
                tool_name = raw_name
                params = args.get("params") if isinstance(args.get("params"), dict) else args
            if tool_set is not None and tool_name not in tool_set:
                continue
            call_id = str(part.get("id", "") or part.get("toolCallId", ""))
            if not call_id:
                continue
            input_str = json.dumps(params, ensure_ascii=False)
            calls[call_id] = {
                "tool_name": tool_name,
                "input_str": input_str,
                "output_text": None,  # 待第二遍填充
            }
    return calls


def fill_outputs(trajectory: list[dict], calls: dict[str, dict]) -> None:
    """第二遍：用 toolResult 填充每个 call 的出参文本。"""
    for msg in trajectory:
        if msg.get("role") != "toolResult":
            continue
        call_id = msg.get("toolCallId", "")
        if call_id not in calls:
            continue
        content = msg.get("content")
        text_parts: list[str] = []
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    text_parts.append(part["text"])
        elif isinstance(content, str):
            text_parts.append(content)
        calls[call_id]["output_text"] = "".join(text_parts)


def stats(values: list[int]) -> dict[str, float]:
    if not values:
        return {"count": 0, "min": 0, "median": 0, "max": 0, "mean": 0, "p90": 0}
    s = sorted(values)
    n = len(s)
    return {
        "count": n,
        "min": s[0],
        "median": statistics.median(s),
        "max": s[-1],
        "mean": round(statistics.mean(s), 1),
        "p90": s[min(int(n * 0.9), n - 1)],
    }


def _load_tokenizer(model_id: str):
    """加载 HF 分词器；失败返回 None。"""
    if not model_id:
        return None
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "30")
    try:
        from transformers import AutoTokenizer
        tok = AutoTokenizer.from_pretrained(model_id, trust_remote_code=True)
        print(f"已加载分词器: {model_id} ({type(tok).__name__})", file=sys.stderr)
        return tok
    except Exception as e:
        print(f"[WARN] 加载分词器 {model_id} 失败，回退到字符数/ratio: {e}", file=sys.stderr)
        return None


def analyze(
    eval_dir: str,
    tools: list[str],
    csv_path: str | None,
    token_ratio: float,
    json_path: str | None = None,
    tokenizer_model: str = "XiaomiMiMo/MiMo-V2.5",
) -> dict:
    case_dirs = sorted(
        glob.glob(os.path.join(glob.escape(eval_dir), "cases", "*", "trajectory.json"))
    )
    if not case_dirs:
        print(f"未找到 trajectory.json: {eval_dir}/cases/*/trajectory.json", file=sys.stderr)
        sys.exit(1)

    tokenizer = _load_tokenizer(tokenizer_model)
    if tokenizer is not None:
        def to_tokens(text: str) -> int:
            if not text:
                return 0
            try:
                return len(tokenizer.encode(text, add_special_tokens=False))
            except Exception:
                return round(len(text) / token_ratio) if token_ratio > 0 else 0
        token_method = f"tokenizer:{tokenizer_model}"
    else:
        def to_tokens(text: str) -> int:
            return round(len(text) / token_ratio) if token_ratio > 0 else 0
        token_method = f"char_ratio:{token_ratio}"

    tool_set = set(tools)
    per_tool_inputs: dict[str, list[int]] = {t: [] for t in tools}
    per_tool_outputs: dict[str, list[int]] = {t: [] for t in tools}
    per_tool_in_tok: dict[str, list[int]] = {t: [] for t in tools}
    per_tool_out_tok: dict[str, list[int]] = {t: [] for t in tools}
    missing_output = {t: 0 for t in tools}
    records: list[dict] = []

    case_count = 0
    for traj_path in case_dirs:
        try:
            with open(traj_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        trajectory = data.get("trajectory") if isinstance(data, dict) else data
        if not isinstance(trajectory, list):
            continue
        case_count += 1
        case_id = os.path.basename(os.path.dirname(traj_path))

        calls = collect_calls(trajectory, tool_set)
        fill_outputs(trajectory, calls)

        for call_id, info in calls.items():
            tool = info["tool_name"]
            if tool not in tool_set:
                continue
            in_str = info["input_str"]
            out_text = info["output_text"]
            in_chars = len(in_str)
            out_chars = len(out_text) if out_text is not None else 0
            if out_text is None:
                missing_output[tool] += 1
            in_tok = to_tokens(in_str)
            out_tok = to_tokens(out_text) if out_text is not None else 0
            per_tool_inputs[tool].append(in_chars)
            per_tool_outputs[tool].append(out_chars)
            per_tool_in_tok[tool].append(in_tok)
            per_tool_out_tok[tool].append(out_tok)
            records.append({
                "case_id": case_id,
                "tool": tool,
                "call_id": call_id,
                "input_chars": in_chars,
                "output_chars": out_chars if out_text is not None else "",
                "input_tokens": in_tok,
                "output_tokens": out_tok,
            })

    # 输出汇总表
    print(f"评测目录: {eval_dir}")
    print(f"case 数: {case_count} | 统计工具: {', '.join(tools)} | token 计算: {token_method}")
    print()
    header = (
        f"{'工具':<28} {'调用数':>5} | "
        f"{'入参字符 min/中位/max/均值/p90':>36} | "
        f"{'出参字符 min/中位/max/均值/p90':>36} | "
        f"{'入参token min/中位/max/均值/p90':>34} | "
        f"{'出参token min/中位/max/均值/p90':>34} | "
        f"{'无结果':>4}"
    )
    print(header)
    print("-" * len(header))
    def fmt(s: dict) -> str:
        return f"{s['min']}/{s['median']}/{s['max']}/{s['mean']}/{s['p90']}"
    for tool in tools:
        ins = stats(per_tool_inputs[tool])
        outs = stats(per_tool_outputs[tool])
        it = stats(per_tool_in_tok[tool])
        ot = stats(per_tool_out_tok[tool])
        print(
            f"{tool:<28} {ins['count']:>5} | "
            f"{fmt(ins):>36} | {fmt(outs):>36} | "
            f"{fmt(it):>34} | {fmt(ot):>34} | "
            f"{missing_output[tool]:>4}"
        )
    print()
    print("注：入参 = arguments.params 序列化字符数；出参 = toolResult.content 文本字符数；min/中位/max/均值/p90。")
    if tokenizer is not None:
        print(f"    token 计算 = {tokenizer_model} 分词器实际编码长度（add_special_tokens=False）。")
    else:
        print(f"    token 估算 = 字符数 / {token_ratio}（中文为主混合 JSON 的经验粗估，误差 ±20%）。")
    print(f"    无结果 = 有 toolCall 但未配对到 toolResult 的调用数（出参按 0 计入统计）。")

    if csv_path:
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["case_id", "tool", "call_id",
                            "input_chars", "output_chars", "input_tokens", "output_tokens"],
            )
            writer.writeheader()
            writer.writerows(records)
        print(f"\n逐条调用记录已写入: {csv_path}")

    # 机器可读 JSON 汇总（供报告生成读取，构建汇总表与均值表）
    summary = {
        "eval_dir": eval_dir,
        "case_count": case_count,
        "token_ratio": token_ratio,
        "token_method": token_method,
        "tools": [],
    }
    for tool in tools:
        ins = stats(per_tool_inputs[tool])
        outs = stats(per_tool_outputs[tool])
        it = stats(per_tool_in_tok[tool])
        ot = stats(per_tool_out_tok[tool])
        summary["tools"].append({
            "tool": tool,
            "count": ins["count"],
            "missing_output": missing_output[tool],
            "input_chars": ins,
            "output_chars": outs,
            "input_tokens": it,
            "output_tokens": ot,
        })
    if json_path:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"汇总 JSON 已写入: {json_path}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="统计各 IoT 工具调用的入参/出参字符数")
    parser.add_argument("eval_dir", help="评测结果目录")
    parser.add_argument(
        "--tools",
        default=",".join(DEFAULT_TOOLS),
        help=f"逗号分隔的工具名，默认: {','.join(DEFAULT_TOOLS)}",
    )
    parser.add_argument("--csv", default=None, help="可选：导出逐条调用 CSV 路径")
    parser.add_argument(
        "--token-ratio",
        type=float,
        default=2.0,
        help="token 粗估系数（仅当分词器不可用时回退使用）：token = 字符数 / ratio，默认 2；设为 0 关闭 token 估算",
    )
    parser.add_argument(
        "--tokenizer",
        default="XiaomiMiMo/MiMo-V2.5",
        help="HF 分词器模型 ID，默认 XiaomiMiMo/MiMo-V2.5（实际编码计算 token）；传空字符串则禁用分词器、回退到 --token-ratio 粗估",
    )
    parser.add_argument(
        "--json",
        default=None,
        help="可选：导出机器可读汇总 JSON 路径（供报告生成读取）",
    )
    args = parser.parse_args()
    tools = [t.strip() for t in args.tools.split(",") if t.strip()]
    analyze(args.eval_dir, tools, args.csv, args.token_ratio, args.json, args.tokenizer)


if __name__ == "__main__":
    main()
