#!/usr/bin/env python3
"""取消正在进行的评测任务(MCP 无 cancel 接口,走 CDP 调平台 stop API)。

平台 stopRun(id) 的内核:POST /api/runs/<id>/stop(无 body,带登录 cookie)。
  运行中任务 → 200 {"detail":"Run cancellation requested","id":<id>},status 转 cancelling→cancelled
  已完成/已取消任务 → 400 {"detail":"Run is not active"}

为什么走 CDP 不走 MCP:agent-eval-mcp 只有 create/get_task/get_available_datasets/
get_eval_task_result/retry 五个工具,无 cancel/stop;retry 只支持 retry/resume。
平台支持取消(status 有 cancelled/cancelling),但入口只在 UI/平台 API,需浏览器登录 cookie。

usage: cancel_task.py <task_id> [--no-confirm] [--wait]
  <task_id>   要取消的任务 ID(MCP create_eval_task 返回值 / 平台 run_id)
  --no-confirm 跳过二次确认
  --wait      等待 status 彻底转为 cancelled(MCP 复核,默认只查一次)
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import cdp_new, cdp_eval, cdp_close, parse_cli_args
from _mcp_client import get_client
import monitor as monitor_mod


# 监控页里执行 stop:fetch POST /api/runs/<id>/stop,带 cookie,返回状态+body
STOP_JS_TEMPLATE = r"""
(async () => {
  const r = await fetch('/api/runs/__RUN_ID__/stop', {method:'POST', credentials:'include'});
  let body = ''; try { body = await r.text(); } catch(e) {}
  return JSON.stringify({status: r.status, body: body.slice(0, 300)});
})()
"""


def _resolve_create_user() -> str | None:
    """从 config 取 mcp.create_user(MCP 复核按它过滤本人任务)。"""
    try:
        from _common import load_config
        return (load_config().get("mcp", {}) or {}).get("create_user")
    except Exception:
        return None


def stop_via_cdp(run_id: int) -> dict:
    """开 monitor tab → POST /api/runs/<id>/stop → 关 tab。返回 {status, body, detail}。"""
    url = f"http://agent-eval.ai.srv/#/runs/{int(run_id)}/monitor"
    print(f"→ 打开 monitor 页(取消用): {url}")
    target = cdp_new(url)
    try:
        # 等 SPA + API 全局就绪(stop fetch 不强依赖 API 全局,但等加载更稳)
        for _ in range(20):
            ready = cdp_eval(target, "String(typeof API !== 'undefined')", timeout=8)
            if ready in ("true", True):
                break
            time.sleep(0.75)
        js = STOP_JS_TEMPLATE.replace("__RUN_ID__", str(int(run_id)))
        out = cdp_eval(target, js, timeout=30)
        data = out if isinstance(out, dict) else json.loads(out or "{}")
        # 解析 detail
        detail = data.get("detail")
        if not detail and data.get("body"):
            try:
                bj = json.loads(data["body"])
                detail = bj.get("detail")
            except (ValueError, TypeError):
                detail = data["body"]
        data["detail"] = detail
        return data
    finally:
        cdp_close(target)
        print("  → 已关闭取消 tab")


def verify_cancelled(task_id, client=None, wait: bool = False,
                     create_user: str | None = None) -> dict | None:
    """MCP get_task 复核状态。wait=True 轮询到终态(cancelled/cancelling 落定)。"""
    c = client or get_client()
    if create_user is None:
        create_user = _resolve_create_user()
    if not wait:
        t = monitor_mod.fetch_task(task_id, c, create_user)
        if t:
            print(f"  复核: status={t.get('status')} ({t.get('status_label')}) "
                  f"progress={t.get('progress')} completed={t.get('completed_cases')}/{t.get('total_cases')}")
        else:
            print(f"  复核: task {task_id} 未找到")
        return t
    # 轮询最多 60s 等 cancelling→cancelled
    deadline = time.time() + 60
    last = None
    while time.time() < deadline:
        t = monitor_mod.fetch_task(task_id, c, create_user)
        st = t.get("status") if t else None
        if st != last:
            print(f"  复核: status={st} ({t.get('status_label') if t else '?'}) "
                  f"progress={t.get('progress') if t else '?'}")
            last = st
        if st == "cancelled":
            print("  ✅ 已彻底取消(status=cancelled)")
            return t
        if st in monitor_mod.DONE_STATUSES and st != "cancelling":
            # 落到其他终态(completed/failed)——可能刚好跑完
            print(f"  ⚠️ 任务已落到终态 {st}(可能恰好在取消前跑完)")
            return t
        time.sleep(2)
    print(f"  ⚠️ 60s 内未转到 cancelled(当前 {last}),可能仍在 cancelling;稍后用 monitor.py {task_id} --once 复核")
    return t


def cancel_task(task_id, no_confirm: bool = False, wait: bool = False,
                client=None, create_user: str | None = None) -> dict | None:
    """取消一个任务:确认 → CDP stop → MCP 复核。返回最终 task dict(或 None)。"""
    tid = str(task_id)
    c = client or get_client()
    if create_user is None:
        create_user = _resolve_create_user()

    # 1. 先查当前状态(给用户看到要取消的是啥;已完成的不必取消)
    t = monitor_mod.fetch_task(tid, c, create_user)
    if t:
        print(f"📋 task {tid}: status={t.get('status')} ({t.get('status_label')}) "
              f"progress={t.get('progress')} dataset={t.get('dataset_name')} "
              f"agent={t.get('agent_type')}")
        if t.get("status") in monitor_mod.DONE_STATUSES:
            print(f"  → 任务已处于终态 {t.get('status')},无需取消")
            return t
    else:
        print(f"⚠️ task {tid} 未找到(可能已归档/task_id 有误);仍尝试 stop 接口")

    # 2. 二次确认(取消不可逆)
    if not no_confirm:
        resp = input(f"确认取消 task {tid}?此操作不可逆 [y/N] ")
        if resp.strip().lower() != "y":
            print("已取消操作")
            return t

    # 3. CDP stop
    print(f"→ 取消 task {tid}(CDP POST /api/runs/{tid}/stop)")
    res = stop_via_cdp(int(tid))
    print(f"  stop 接口: HTTP {res.get('status')} detail={res.get('detail')!r}")
    if res.get("status") == 200:
        print("  ✅ 取消请求已受理(Run cancellation requested)")
    elif res.get("status") == 400:
        print("  ⚠️ 400:任务可能已不在活跃状态(Run is not active)")
    else:
        print(f"  ⚠️ 异常状态码 {res.get('status')},body={res.get('body','')[:150]}")

    # 4. MCP 复核
    print("→ MCP 复核状态...")
    return verify_cancelled(tid, c, wait=wait, create_user=create_user)


def main():
    overrides = parse_cli_args(sys.argv[1:])
    positional = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not positional or not positional[0].isdigit():
        print("usage: cancel_task.py <task_id> [--no-confirm] [--wait]", file=sys.stderr)
        sys.exit(1)
    task_id = positional[0]
    no_confirm = bool(overrides.get("no_confirm"))
    wait = bool(overrides.get("wait"))
    cancel_task(task_id, no_confirm=no_confirm, wait=wait)


if __name__ == "__main__":
    main()
