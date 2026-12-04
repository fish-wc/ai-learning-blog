#!/usr/bin/env python3
"""MCP 监控评测任务(get_task 轮询)。混合架构:不开 CDP tab。

usage: monitor.py <task_id> [--once] [--interval 30]

行为:
- 通过 MCP get_task 按 create_user 过滤最近任务,本地筛 task_id(平台共享,需缩小范围);
- 进度 status∈{completed,failed,cancelled} 或 completed_cases>=total 时判定完成;
- 默认持续轮询,--once 只查一次。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import parse_cli_args, load_config
from _mcp_client import get_client, McpClient


# MCP status 枚举:running/completed/failed/cancelled(以及 pending/queued/resuming/cancelling)
DONE_STATUSES = {"completed", "failed", "cancelled"}


def is_done(task: dict | None) -> bool:
    if not task:
        return False
    if task.get("status", "") in DONE_STATUSES:
        return True
    prog = task.get("progress", "") or ""
    if "/" in prog:
        try:
            done, total = prog.split("/")
            if int(total) > 0 and int(done) >= int(total):
                return True
        except (ValueError, IndexError):
            pass
    return False


def fetch_task(task_id, client: McpClient, create_user: str | None = None) -> dict | None:
    """查指定 task_id 的最新状态。

    优先按 create_user 过滤(一次调用拿回本人全部最近任务,平台共享时可靠);
    未配 create_user 时回退:跨 status(running→completed→failed→cancelled)各查一次。
    """
    tid = str(task_id)
    if create_user:
        try:
            res = client.get_tasks(create_user=create_user, limit=50)
        except RuntimeError:
            res = None
        tasks = _as_task_list(res)
        for t in tasks:
            if str(t.get("task_id")) == tid:
                return t
        return None
    # 回退:跨 status
    for st in ("running", "completed", "failed", "cancelled"):
        try:
            res = client.get_tasks(status=st, limit=50)
        except RuntimeError:
            continue
        for t in _as_task_list(res):
            if str(t.get("task_id")) == tid:
                return t
    return None


def _as_task_list(res):
    if isinstance(res, list):
        return res
    if isinstance(res, dict):
        return res.get("tasks", []) or res.get("data", [])
    return []


def render(task: dict) -> str:
    tid = task.get("task_id", "?")
    st = task.get("status_label") or task.get("status", "?")
    prog = task.get("progress", "?")
    comp = task.get("completed_cases", "?")
    total = task.get("total_cases", "?")
    score = task.get("score")
    lines = [
        f"📊 Task {tid} — {st}",
        f"  进度:        {prog}",
        f"  已完成/总数: {comp}/{total}",
    ]
    if score is not None:
        lines.append(f"  分数:        {score}")
    return "\n".join(lines)


def wait_done(task_id, interval: int = 30, client: McpClient | None = None,
              skip: bool = False, create_user: str | None = None) -> dict | None:
    """轮询到完成;返回最终 task dict。skip=True 立即返回(None)。"""
    if skip:
        return None
    c = client or get_client()
    if create_user is None:
        try:
            create_user = (load_config().get("mcp", {}) or {}).get("create_user")
        except Exception:
            create_user = None
    print(f"  → MCP 监控 task {task_id}(每 {interval}s)")
    last_sig = None
    while True:
        task = fetch_task(task_id, c, create_user)
        sig = (task.get("status"), task.get("progress"), task.get("completed_cases")) if task else None
        if sig != last_sig:
            ts = time.strftime("%H:%M:%S")
            if task:
                print(f"    [{ts}] {task.get('status_label') or task.get('status','?')}  "
                      f"{task.get('progress','?')}  (已完成 {task.get('completed_cases','?')})"
                      + (f"  分数 {task.get('score')}" if task.get("score") is not None else ""))
            else:
                print(f"    [{ts}] ⚠️ task {task_id} 未找到(可能已归档/task_id 有误)")
            last_sig = sig
        if is_done(task):
            print(f"    ✅ 已完成(status={task.get('status')})")
            return task
        time.sleep(interval)


def main():
    if len(sys.argv) < 2:
        print("usage: monitor.py <task_id> [--once] [--interval 30]", file=sys.stderr)
        sys.exit(1)
    task_id = sys.argv[1]
    overrides = parse_cli_args(sys.argv[2:])
    once = bool(overrides.get("once"))
    interval = int(overrides.get("interval", 30))

    c = get_client()
    try:
        create_user = (load_config().get("mcp", {}) or {}).get("create_user")
    except Exception:
        create_user = None

    last_sig = None
    while True:
        task = fetch_task(task_id, c, create_user)
        sig = (task.get("status"), task.get("progress")) if task else None
        ts = time.strftime("%H:%M:%S")
        if sig != last_sig:
            if task:
                print(f"\n[{ts}]")
                print(render(task))
            else:
                print(f"[{ts}] ⚠️ task {task_id} 未找到")
            last_sig = sig
        else:
            print(f"[{ts}] 状态无变化({task.get('status','?') if task else '?'})", end="\r")
        if once or is_done(task):
            if is_done(task):
                print("\n✅ 任务已完成")
            elif once:
                print("\n(只查询一次,退出)")
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
