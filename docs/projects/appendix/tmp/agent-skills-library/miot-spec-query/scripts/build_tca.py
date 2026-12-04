#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
构建 TCA mock 数据 (list[object] 结构, 与 MCP 文档 §5.2.1 一致)。

输入: model 字符串数组, 形如 ["zhimi.airp.rma3", "lumi.motion.acn001"]
       (兼容旧格式 [{"model": "..."}, ...] 和 {"models": [...]} / {"devices": [...]})
输出: [ { "model": "...", "launch": [...], "action_list": [...] }, ... ]
       直接作为 props.miot.mock_data.miot_eval_tca 使用 (mock 不需要 name, 已忽略)

数据来源:
  iceberg_zjyprc_hadoop.miot.scenelaunch_full   -> launch[]
  iceberg_zjyprc_hadoop.miot.sceneaction_full   -> action_list[]
经数据工场 Datum Skills 的 sol CLI (sql.query operation, 底层 kyuubi 服务) 拉取。
前提: 已安装 Datum Skills 并用 `sol auth set` 配好认证 (workspace_id + region + token),
      见 https://mi.feishu.cn/wiki/CQJHwtl9Ti3zswk6prAcDrxQntg

用法:
  python3 build_tca.py --input models.json --date 20260610 --output miot_eval_tca.json
  echo '["zhimi.airp.rma3"]' | python3 build_tca.py --date 20260610
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any


# region/workspace 用于构造 datum URL: datum://<region>.<workspace>
# 需与 `sol auth` 配置的认证 binding 对应 (见 Datum Skills 安装指南)
KYUUBI_REGION_DEFAULT = "chnbj"
KYUUBI_WORKSPACE_DEFAULT = "10058"
# scenelaunch/sceneaction 所在 catalog 与查询引擎, 作为 sol sql.query 的 catalog=/engine= 参数
KYUUBI_CATALOG = "iceberg_zjyprc_hadoop"
KYUUBI_ENGINE = "presto"

# spec_type -> protocol_type
SPEC_TYPE_TO_PROTOCOL = {"spec": 2, "profile": 1}


# ---------- 工具函数 ----------

_SOL_PATH: str | None = None


def resolve_sol() -> str:
    """定位数据工场 Datum Skills 的 sol CLI 可执行文件并校验身份。

    优先级: 环境变量 SOL_BIN > PATH 中的 sol。校验方式: `sol --help` 输出含
    "Universal API CLI" (系统 /usr/games/sol 是纸牌游戏, 不含此串, 会被拒)。
    结果缓存, 避免每次查询都跑 --help。
    """
    global _SOL_PATH
    if _SOL_PATH:
        return _SOL_PATH
    candidates = []
    env_bin = os.environ.get("SOL_BIN")
    if env_bin:
        candidates.append(env_bin)
    which = shutil.which("sol")
    if which:
        candidates.append(which)
    for path in candidates:
        if not path or not os.path.exists(path):
            continue
        try:
            proc = subprocess.run([path, "--help"], capture_output=True, text=True, timeout=10)
        except Exception:
            continue
        if proc.returncode == 0 and "Universal API CLI" in proc.stdout:
            _SOL_PATH = path
            return path
    raise SystemExit(
        "未找到数据工场 Datum Skills 的 sol CLI。\n"
        "请先安装并配置认证:\n"
        "  pipx install sol-datum --include-deps --index-url "
        "https://pkgs.d.xiaomi.net/artifactory/api/pypi/pypi-virtual/simple\n"
        "  sol datum:// skill.install\n"
        "  sol auth set   # 配 workspace_id / region / token\n"
        "并确保 sol 在 PATH (~/.local/bin) 或设置 SOL_BIN 环境变量指向其路径。\n"
        "注意: 系统 /usr/games/sol 是纸牌游戏, 不是本工具。"
    )


def datum_query(sql: str, region: str, workspace: str, catalog: str, engine: str) -> dict[str, Any]:
    """调用 `sol <datum://region.workspace> sql.query` 执行 SELECT, 返回 JSON dict.

    sol 把真实结果放在顶层 `data` 字段; 认证缺失/查询出错时 `data` 是
    {error, hint} 且 returncode 仍为 0, 故需主动检测 data.error 抛错,
    避免静默返回空结果被误当作"该 model 无 TCA"。
    """
    sol_path = resolve_sol()
    cmd = [
        sol_path, "--format", "json",
        f"datum://{region}.{workspace}",
        "sql.query",
        f"sql={sql}",
        f"catalog={catalog}",
        f"engine={engine}",
    ]
    # 把 sol 所在目录 prepend 到 PATH: datum-sql 底层调 kyuubi-cli,
    # 而 kyuubi-cli 与 sol 同目录 (sol-datum 包一并安装), 不加 PATH 会报 "kyuubi CLI not found"
    sol_dir = os.path.dirname(sol_path)
    env = os.environ.copy()
    env["PATH"] = sol_dir + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        sys.stderr.write(f"[sol error] sql={sql}\nstderr={proc.stderr}\n")
        proc.check_returncode()
    result = json.loads(proc.stdout)
    # sol 正常时顶层 data = {columns, rows}; 出错时 data = {error, hint} (rc 仍为 0)
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, dict) and data.get("error"):
        hint = data.get("hint") or ""
        raise SystemExit(
            f"sol sql.query 返回错误: {data.get('error')}\n"
            + (f"提示: {hint}" if hint else "")
        )
    return result


def rows_as_dicts(result: dict[str, Any]) -> list[dict[str, Any]]:
    """把 sol sql.query 的 JSON 结果转成 dict 行列表。

    兼容多种返回结构: 直接 {columns, rows} / 外层包 {data:{columns,rows}} /
    rows 已是 dict / 列名是 str 或 {name:..}。sol sql.query 底层 via kyuubi-cli
    (JSON output), 实际结构以本机实测为准, 必要时在此微调。
    """
    if not isinstance(result, dict):
        return []
    if "columns" not in result and isinstance(result.get("data"), dict):
        result = result["data"]
    cols_raw = result.get("columns") or []
    cols = [c["name"] if isinstance(c, dict) else str(c) for c in cols_raw]
    out: list[dict[str, Any]] = []
    for row in result.get("rows") or []:
        if isinstance(row, dict):
            out.append(row)
        elif cols:
            out.append(dict(zip(cols, row)))
        elif isinstance(row, (list, tuple)):
            out.append(dict(enumerate(row)))
    return out


def parse_json_field(s: str | None) -> Any:
    """字段值是字符串形式的 JSON, 解析失败时回退原值."""
    if s is None or s == "":
        return None
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return s


def quote_sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


# ---------- 数据装配 ----------

def build_launch_item(row: dict[str, Any]) -> dict[str, Any]:
    """scenelaunch_full 一行 -> launch[] 一项 (mock 结构, 字段对齐米家原版)."""
    value = parse_json_field(row.get("value"))
    attr_new = parse_json_field(row.get("attr"))

    # value_type: 接口里有 attr_new (含 params) 即 99; 布尔/数值/字符串各自映射
    if isinstance(attr_new, dict) and attr_new.get("attr_id"):
        value_type = 99
    elif isinstance(value, bool):
        value_type = 4
    elif isinstance(value, (int, float)):
        value_type = 1
    elif isinstance(value, str):
        value_type = 2
    else:
        value_type = row.get("value_type") or 0

    spec_type = row.get("spec_type") or ""
    protocol_type = SPEC_TYPE_TO_PROTOCOL.get(spec_type, 0)
    intro = row.get("intro") or ""

    item: dict[str, Any] = {
        "sc_id": row.get("sc_id"),
        "tr_id": row.get("tr_id"),
        "src": row.get("src") or "",
        "key": row.get("key") or "",
        "value": value,
        "value_type": value_type,
        "protocol_type": protocol_type,
        "name": intro,
        "name_when_v2": intro,
        "name_if_v2": intro,
    }
    if attr_new is not None:
        item["attr_new"] = attr_new
    return item


def build_action_item(row: dict[str, Any]) -> dict[str, Any]:
    """sceneaction_full 一行 -> action_list[] 一项 (mock 结构)."""
    value = parse_json_field(row.get("value"))
    spec_type = row.get("spec_type") or ""
    protocol_type = SPEC_TYPE_TO_PROTOCOL.get(spec_type, 0)
    intro = row.get("intro") or ""
    return {
        "sa_id": row.get("sa_id"),
        "tr_id": row.get("tr_id"),
        "name": intro,
        "keyName": intro,
        "protocol_type": protocol_type,
        "payload": {
            "command": row.get("command") or "",
            "value": value,
        },
    }


def fetch_launch(models: list[str], date: str, region: str, workspace: str,
                catalog: str, engine: str) -> dict[str, list[dict[str, Any]]]:
    in_clause = ",".join(quote_sql_str(m) for m in models)
    sql = (
        "SELECT sc_id, tr_id, src, key, value, attr, rank, intro, model, "
        "spec_type, value_type "
        "FROM iceberg_zjyprc_hadoop.miot.scenelaunch_full "
        f"WHERE date = {date} AND model IN ({in_clause}) "
        "AND (available IS NULL OR available <> -1)"
    )
    by_model: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for row in rows_as_dicts(datum_query(sql, region, workspace, catalog, engine)):
        by_model[row["model"]].append((row.get("rank") or 0, build_launch_item(row)))
    out: dict[str, list[dict[str, Any]]] = {}
    for model, items in by_model.items():
        items.sort(key=lambda t: (t[0], t[1].get("sc_id") or 0))
        out[model] = [it for _, it in items]
    return out


def fetch_action(models: list[str], date: str, region: str, workspace: str,
                catalog: str, engine: str) -> dict[str, list[dict[str, Any]]]:
    in_clause = ",".join(quote_sql_str(m) for m in models)
    sql = (
        "SELECT sa_id, tr_id, command, value, intro, rank, model, spec_type "
        "FROM iceberg_zjyprc_hadoop.miot.sceneaction_full "
        f"WHERE date = {date} AND model IN ({in_clause}) "
        "AND (available IS NULL OR available <> -1)"
    )
    by_model: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for row in rows_as_dicts(datum_query(sql, region, workspace, catalog, engine)):
        by_model[row["model"]].append((row.get("rank") or 0, build_action_item(row)))
    out: dict[str, list[dict[str, Any]]] = {}
    for model, items in by_model.items():
        items.sort(key=lambda t: (t[0], t[1].get("sa_id") or 0))
        out[model] = [it for _, it in items]
    return out


def build_tca(models: list[str], date: str, region: str, workspace: str,
              catalog: str = KYUUBI_CATALOG, engine: str = KYUUBI_ENGINE) -> list[dict[str, Any]]:
    # 去重保留输入顺序
    seen: set[str] = set()
    model_order: list[str] = []
    for m in models:
        if not m:
            continue
        if m not in seen:
            seen.add(m)
            model_order.append(m)

    if not model_order:
        return []

    launch_by_model = fetch_launch(model_order, date, region, workspace, catalog, engine)
    action_by_model = fetch_action(model_order, date, region, workspace, catalog, engine)

    return [
        {
            "model": m,
            "launch": launch_by_model.get(m, []),
            "action_list": action_by_model.get(m, []),
        }
        for m in model_order
    ]


# ---------- CLI ----------

def load_models(path: str | None) -> list[str]:
    """读取并规范化输入为 model 字符串列表.

    支持的输入形态:
      ["model1", "model2"]                    主流推荐
      [{"model": "..."}, ...]                  兼容旧 device 格式 (忽略其他字段)
      {"models":  [...]}  / {"devices": [...]} 包一层 wrapper
    """
    if path and path != "-":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = json.load(sys.stdin)

    if isinstance(data, dict):
        data = data.get("models") or data.get("devices") or []
    if not isinstance(data, list):
        raise ValueError("输入必须是 model 字符串数组, 形如 [\"zhimi.airp.rma3\", ...]")

    out: list[str] = []
    for item in data:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and item.get("model"):
            out.append(str(item["model"]))
        else:
            raise ValueError(f"无法解析的输入项: {item!r}")
    return out


def default_date() -> str:
    return (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 TCA mock 数据 (list[object] 结构, 见 MCP 文档 §5.2.1)")
    parser.add_argument("--input", "-i", help="model 列表 JSON 文件路径; 省略则读 stdin")
    parser.add_argument("--output", "-o", help="结果 JSON 输出路径; 省略则打印到 stdout")
    parser.add_argument("--date", default=default_date(), help="数据分区日期 yyyymmdd, 默认昨天")
    parser.add_argument("--region", default=KYUUBI_REGION_DEFAULT,
                        help=f"数据工场 region, 构成 datum URL datum://<region>.<workspace> (默认 {KYUUBI_REGION_DEFAULT})")
    parser.add_argument("--workspace", default=KYUUBI_WORKSPACE_DEFAULT,
                        help=f"数据工场 workspace_id (默认 {KYUUBI_WORKSPACE_DEFAULT})")
    parser.add_argument("--catalog", default=KYUUBI_CATALOG,
                        help=f"数据工场 catalog, 作为 sol sql.query 的 catalog= 参数 (默认 {KYUUBI_CATALOG})")
    parser.add_argument("--engine", default=KYUUBI_ENGINE,
                        help=f"SQL 引擎 auto/spark/presto/doris/hologres (默认 {KYUUBI_ENGINE})")
    args = parser.parse_args()

    models = load_models(args.input)
    result = build_tca(models, args.date, args.region, args.workspace, args.catalog, args.engine)
    out_text = json.dumps(result, ensure_ascii=False, indent=2)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(out_text)
        sys.stderr.write(f"已写入 {args.output} ({len(out_text)} chars)\n")
    else:
        print(out_text)
    return 0


if __name__ == "__main__":
    sys.exit(main())