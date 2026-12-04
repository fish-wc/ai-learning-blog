#!/usr/bin/env python3
"""批量串行提交 AgentEval 评测任务(混合架构)。

读 config.yaml 的 `batch` 段,按列表顺序逐个执行:
  对每个 task:合并覆盖默认 → MCP 提交(create_eval_task)→ MCP 监控(get_task 到完成)
              → CDP 下载导出(download_extract,临时开 monitor tab)→ 解压 → 触发分析
  全部完成前不开下一个;任一失败按 fail_fast 决定是否停。

混合架构:
  提交+监控走 MCP(_mcp_client);下载走 CDP(download_extract,仅此环节需要浏览器登录态)。
  消除了 CDP 表单自动化的脆弱点(选数据集/选 Agent/配评分器/startRun)。

usage: batch_submit.py [--no-confirm] [--only 1,3] [--skip-analyze] [--skip-monitor]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import load_config, parse_cli_args
from _mcp_client import get_client, McpClient
import submit_eval
import monitor as monitor_mod
import download_extract


def deep_merge(base: dict, override: dict) -> dict:
    """把 override 合并到 base(override 为 None 不覆盖;dict 深合并)。"""
    out = dict(base)
    for k, v in (override or {}).items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def submit_one(task: dict, base_cfg: dict, client: McpClient) -> dict:
    """MCP 提交单个 task;返回 {task_id, task, cfg} 或 raise。"""
    cfg = deep_merge(base_cfg, task)
    if "name" in task:
        cfg["run"]["name"] = task["name"]

    print(f"\n{'=' * 60}")
    print(f"📦 Task: {task.get('name', '(unnamed)')}")
    print(f"  dataset: {cfg['dataset']['name']} (id={cfg['dataset']['id']})")
    print(f"  agent:   {cfg['agent']['display']} ({cfg['agent']['key']})")
    print(f"  eval:    {', '.join(cfg['evaluators'])}")
    print(f"  model:   {cfg['run']['model']}")
    print(f"  env/dev: {cfg['run']['env']} / {cfg['run']['device']}")

    task_id, res = submit_eval.submit(cfg, client=client)
    print(f"  ✅ 已提交(MCP),task_id={task_id}")
    return {"task_id": task_id, "task": task, "cfg": cfg}


def post_process(task_id, post: dict, skip_analyze: bool,
                 client: McpClient) -> dict:
    """MCP 监控完成 → CDP 下载导出 → 解压 → 触发分析。

    --skip-monitor 时由调用方直接跳过本函数(提交即返回)。
    """
    interval = int(post.get("monitor_interval", 300))
    create_user = post.get("create_user") or (
        (load_config().get("mcp", {}) or {}).get("create_user")
    )

    # 1. MCP 监控到完成
    final = monitor_mod.wait_done(
        task_id, interval=interval, client=client,
        skip=False, create_user=create_user,
    )

    # 2. CDP 下载(MCP 已确认完成,no_wait=True 跳过 CDP 等待)
    download_dir = post.get("download_dir", "~/ai/AgentLoopEval/evaluation_runs")
    extract_dir = post.get("extract_dir", download_dir)
    eval_dir = download_extract.download_run(
        task_id, download_dir=download_dir, extract_dir=extract_dir,
        no_wait=True,
        monitor_interval=interval,
    )

    # 3. 触发分析
    if not skip_analyze and post.get("auto_analyze", True):
        analyze_skill = post.get("analyze_skill", "analyze-xiaoaiclaw-eval-results")
        download_extract.emit_analyze_request(eval_dir, task_id, analyze_skill)

    return {"extract": str(eval_dir), "final": final}


def main():
    overrides = parse_cli_args(sys.argv[1:])
    cfg = load_config()
    batch = cfg.get("batch", {}) or {}

    if not batch.get("enabled", False) and not overrides.get("force"):
        print("batch.enabled=false,退出;用 --force 强制执行")
        return

    tasks = batch.get("tasks", []) or []
    if not tasks:
        print("batch.tasks 为空,请到 config.yaml 配置")
        return

    only = overrides.get("only")
    if only:
        idx = [int(x) - 1 for x in str(only).split(",") if x.strip().isdigit()]
        tasks = [t for i, t in enumerate(tasks) if i in idx]
        print(f"→ 只跑指定 task: {idx}")

    fail_fast = bool(batch.get("fail_fast", False))
    skip_monitor = bool(overrides.get("skip_monitor"))
    skip_analyze = bool(overrides.get("skip_analyze"))

    print(f"📦 批量提交(混合架构 MCP+CDP):共 {len(tasks)} 个 task(fail_fast={fail_fast})")
    for i, t in enumerate(tasks, 1):
        print(f"  [{i}] {t.get('name', '(unnamed)')}")
    if not overrides.get("no_confirm"):
        resp = input("确认开始？[y/N] ")
        if resp.strip().lower() != "y":
            print("已取消")
            return

    client = get_client()
    post = cfg.get("post_submit", {}) or {}
    results = []
    for i, task in enumerate(tasks, 1):
        print(f"\n[Task {i}/{len(tasks)}] {task.get('name', '(unnamed)')}")
        try:
            r = submit_one(task, cfg, client)
            if post.get("enabled", True) and not skip_monitor:
                pp = post_process(r["task_id"], post, skip_analyze, client)
                r.update(pp)
            results.append(r)
        except Exception as e:
            print(f"  ❌ Task {i} 失败: {e}")
            results.append({"task": task, "error": str(e)})
            if fail_fast:
                break

    # 汇总
    print(f"\n{'=' * 60}")
    print(f"📊 批量执行结果")
    for i, r in enumerate(results, 1):
        name = r.get("task", {}).get("name", "(unnamed)")
        if "error" in r:
            print(f"  [{i}] ❌ {name}: {r['error']}")
        else:
            print(f"  [{i}] ✅ {name} → task {r['task_id']}"
                  + (f"  |  {r.get('extract','')}" if r.get("extract") else ""))
    success = sum(1 for r in results if "error" not in r)
    print(f"\n成功 {success}/{len(results)}")


if __name__ == "__main__":
    main()
