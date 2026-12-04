#!/usr/bin/env python3
"""提交后处理:导出 zip → 下载 → 解压 → 触发分析。

混合架构:本模块是 CDP 唯一保留环节。
  - 提交与监控已由 MCP 完成(submit_eval.py / monitor.py),本模块不再监控、不再依赖提交时开的 tab;
  - 下载时按 run_id 临时开一个 monitor 页 tab(需要平台 origin + 登录 cookie 才能 fetch export),
    fetch 完立即关闭;
  - MCP 的 get_eval_task_result 对已完成任务 500、对运行中任务 score=null,无法取全量数据,故导出仍走 CDP。

usage(混合,推荐):
  download_extract.py <run_id> [--no-wait] [--no-analyze] [--download-dir <path>] [--extract-dir <path>]
    <run_id>     评测任务 ID(MCP create_eval_task 返回值 / 平台 run_id)
    --no-wait    跳过 CDP 等待完成(调用方已用 MCP monitor 确认完成时用)
    --no-analyze 不触发分析 skill

usage(遗留,直接给一个已在 monitor 页的 tab):
  download_extract.py --target <targetId> [--run <id>] [--no-analyze]
"""
import base64
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import cdp_new, cdp_eval, cdp_info, cdp_close, load_config, parse_cli_args


# -------- 监控完成(CDP,仅遗留 --target 模式或 --no-wait 未传时用) --------

MONITOR_JS = r"""
(function() {
  var progressText = '';
  var runStatus = '';
  var bodyText = document.body.innerText;
  var pm = bodyText.match(/进度[:：]\s*(\d+\/\d+\s*\(\d+%\))/);
  if (pm) progressText = pm[1];
  document.querySelectorAll('.card-body, [class*=card]').forEach(function(el) {
    if (runStatus) return;
    if (el.innerText && /进度[:：]/.test(el.innerText) && el.innerText.length < 400) {
      var lines = el.innerText.split('\n').map(function(s){return s.trim();}).filter(Boolean);
      if (lines.length >= 2) runStatus = lines[1];
    }
  });
  return JSON.stringify({progress: progressText, status: runStatus});
})()
"""


def _is_done_cdp(status: dict) -> bool:
    if status.get("status") in ("已完成", "已失败", "已取消"):
        return True
    if re.search(r"\d+/\d+ \(100%\)", status.get("progress", "")):
        return True
    return False


def wait_for_done(target: str, run_id: int, interval: int) -> dict:
    print(f"→ CDP 监控 Run {run_id}(每 {interval}s,状态变完即退出)")
    last_sig = None
    while True:
        raw = cdp_eval(target, MONITOR_JS)
        st = json.loads(raw) if isinstance(raw, str) else (raw or {})
        sig = (st.get("status"), st.get("progress"))
        if sig != last_sig:
            ts = time.strftime("%H:%M:%S")
            print(f"  [{ts}] {st.get('status', '?')}  {st.get('progress', '?')}")
            last_sig = sig
        if _is_done_cdp(st):
            print("  ✅ 任务已完成")
            return st
        time.sleep(interval)


# -------- 打开 monitor 页 tab --------

def open_monitor_tab(run_id: int) -> str:
    """按 run_id 开一个 monitor 页 tab,等 SPA 加载 + API 全局就绪,返回 targetId。"""
    url = f"http://agent-eval.ai.srv/#/runs/{int(run_id)}/monitor"
    print(f"→ 打开 monitor 页(下载用): {url}")
    target = cdp_new(url)
    info = cdp_info(target)
    if not info.get("ready", "").startswith("complete"):
        raise RuntimeError(f"monitor 页未加载完成: {info}")
    # 等 SPA 定义 API 全局(export fetch 依赖)
    for _ in range(20):
        api_ready = cdp_eval(target, "String(typeof API !== 'undefined')", timeout=8)
        if api_ready in ("true", True):
            break
        time.sleep(0.75)
    return target


# -------- 下载导出文件(fire-and-poll + 逐 chunk,彻底规避 CDP proxy ~30s await 超时) --------
# 实测:CDP proxy 的 Runtime.evaluate 单次 await 超时 ~30s(sleep45s → HTTP 500)。
# export zip 有两个慢点都会超时:① 服务端生成 zip(大数据集可能 >30s 才发 header);
#   ② 一次读完整 body。两者都不能在单次 eval 里 await。故用 fire-and-poll 解耦:
#   ① FIRE:fetch 不 await,存 promise+state 到 window,立即返回 'fired'(秒级);
#      页面 event loop 在后台解析 fetch,即便服务端生成 60s 也无关;
#   ② 轮询 STATUS:每次 eval 只读 window._evReady(秒级),ready 后取 status/disp;
#   ③ 循环 CHUNK:每次 reader.read() 一个 chunk(~16KB,秒级)→ base64 回传;
#   ④ Python 拼装写盘。全程无单次 eval >30s。

FETCH_FIRE_JS = r"""
(() => {
  const url = (typeof API !== 'undefined' ? API : '/api') + '/runs/__RUN_ID__/export/excel';
  window._evReady = false; window._evErr = null;
  window._evStatus = null; window._evDisp = null; window._evR = null; window._evN = 0;
  window._evFetch = fetch(url, {credentials: 'include'}).then(r => {
    window._evR = r.body.getReader(); window._evN = 0;
    window._evStatus = r.status; window._evDisp = r.headers.get('content-disposition');
    window._evReady = true;
  }).catch(e => { window._evErr = String(e); window._evReady = true; });
  return 'fired';
})()
"""

FETCH_STATUS_JS = r"""
(window._evReady
  ? JSON.stringify({ready: true, status: window._evStatus, disp: window._evDisp, err: window._evErr})
  : JSON.stringify({ready: false}))
"""

FETCH_CHUNK_JS = r"""
(async () => {
  const rd = window._evR;
  if (!rd) return JSON.stringify({err: 'no reader (fire+wait first)'});
  const {done, value} = await rd.read();
  if (done) {
    const total = window._evN;
    window._evR = null;
    return JSON.stringify({done: true, total: total});
  }
  window._evN += value.length;
  let bin = '';
  for (let i = 0; i < value.length; i++) bin += String.fromCharCode(value[i]);
  return JSON.stringify({done: false, size: value.length, cum: window._evN, b64: btoa(bin)});
})()
"""


def _parse_filename(disp: str, run_id: int) -> str:
    """从 content-disposition 抽文件名;优先 RFC 5987 filename*(UTF-8 百分号编码),回退 filename。"""
    if disp:
        m = re.search(r'filename\*=(?:UTF-8\'\')([^;]+)', disp, re.IGNORECASE)
        if m:
            from urllib.parse import unquote
            return unquote(m.group(1).strip())
        m = re.search(r'filename="?([^";]+)"?', disp)
        if m:
            return m.group(1).strip()
    return f"run_{run_id}.zip"


def download_export(target: str, run_id: int, download_dir: Path,
                    fetch_timeout: int = 300) -> Path:
    """从浏览器 fetch 导出接口,fire-and-poll + 逐 chunk 写盘(规避 proxy ~30s await 超时)。

    fetch_timeout: 等服务端生成 zip 的最长时间(秒);大数据集生成慢时调大。
    """
    download_dir.mkdir(parents=True, exist_ok=True)
    # 1. FIRE:后台发 fetch,立即返回
    fire_js = FETCH_FIRE_JS.replace("__RUN_ID__", str(int(run_id)))
    cdp_eval(target, fire_js, timeout=10)
    # 2. 轮询 STATUS 直到 fetch 就绪(服务端生成 zip 可能 >30s,在后台跑不超时)
    deadline = time.time() + fetch_timeout
    waited = 0
    data = None
    while time.time() < deadline:
        out = cdp_eval(target, FETCH_STATUS_JS, timeout=10)
        data = out if isinstance(out, dict) else json.loads(out or "{}")
        if data.get("ready"):
            if data.get("err"):
                raise RuntimeError(f"导出 fetch 失败(run {run_id}): {data['err']}")
            break
        time.sleep(2)
        waited += 2
    else:
        raise RuntimeError(
            f"导出接口 {fetch_timeout}s 未就绪(服务端生成超时或网络问题,run {run_id})。"
        )
    if data.get("status") != 200:
        raise RuntimeError(
            f"导出接口返回 {data.get('status')}(run {run_id});可能是任务未完成或平台服务端问题。"
        )
    fname = _parse_filename(data.get("disp") or "", run_id)
    out_path = download_dir / fname
    if waited > 8:
        print(f"  → 服务端生成 zip 用时 ~{waited}s")
    # 3. 循环读 chunk,每次一个 reader.read()(~16KB,秒级)
    parts = []
    written = 0
    n = 0
    while True:
        out = cdp_eval(target, FETCH_CHUNK_JS, timeout=30)
        chunk = out if isinstance(out, dict) else json.loads(out or "{}")
        if chunk.get("err"):
            raise RuntimeError(f"读 chunk 失败: {chunk['err']}")
        if chunk.get("done"):
            break
        parts.append(base64.b64decode(chunk["b64"]))
        written += int(chunk["size"])
        n += 1
        if n % 50 == 0:
            print(f"    [{n} chunks] {written} bytes")
    out_path.write_bytes(b"".join(parts))
    print(f"  → 下载 {fname} ({written} bytes, {n} chunks)")
    print(f"  → 已下载: {out_path} ({out_path.stat().st_size} bytes)")
    return out_path


# -------- 解压 --------

def extract_zip(zip_path: Path, extract_dir: Path) -> Path:
    extract_dir.mkdir(parents=True, exist_ok=True)
    target = extract_dir / zip_path.stem
    if target.exists():
        i = 1
        while (extract_dir / f"{zip_path.stem}_{i}").exists():
            i += 1
        target = extract_dir / f"{zip_path.stem}_{i}"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(target)
    print(f"  → 已解压: {target}/")
    csv = list(target.rglob("所有数据.csv"))
    if csv:
        print(f"  → 找到 {len(csv)} 个'所有数据.csv':{[str(p) for p in csv[:3]]}")
    return target


# -------- 触发分析 skill --------

def emit_analyze_request(eval_dir: Path, run_id, skill_name: str = "analyze-xiaoaiclaw-eval-results") -> int:
    """打印分析请求;agent 看到后调对应 skill。"""
    csvs = list(eval_dir.rglob("所有数据.csv"))
    if not csvs:
        print(f"  ⚠️ 目录 {eval_dir} 下没有'所有数据.csv',无法触发分析 skill")
        return 1
    parts = [f"skill={skill_name}", f"eval_dir={eval_dir}"]
    if run_id is not None:
        parts.append(f"run_id={run_id}")
    parts.append(f"csv={csvs[0]}")
    print(f"  📝 请触发分析 skill: /{skill_name} {eval_dir}")
    print(f"    ANALYZE_REQUEST|{'|'.join(parts)}")
    return 0


# -------- 混合架构主入口:按 run_id 下载 --------

def download_run(run_id, download_dir=None, extract_dir=None,
                 no_wait=False, monitor_interval=300, target=None) -> Path:
    """开 monitor tab → (可选等完成) → fetch export → 解压。返回 eval_dir Path。

    target 不为 None 时复用该 tab(遗留模式);否则按 run_id 新开。
    """
    run_id = int(run_id)
    cfg = load_config()
    post = cfg.get("post_submit", {}) or {}
    download_dir = Path(os.path.expanduser(str(download_dir or post.get(
        "download_dir", "~/ai/AgentLoopEval/evaluation_runs"))))
    extract_dir = Path(os.path.expanduser(str(extract_dir or post.get(
        "extract_dir", "~/ai/AgentLoopEval/evaluation_runs"))))

    own_tab = target is None
    if own_tab:
        target = open_monitor_tab(run_id)
    try:
        if not no_wait:
            wait_for_done(target, run_id, monitor_interval)
        else:
            print(f"→ 跳过等待(调用方已确认完成),直接导出 run {run_id}")
        print(f"→ 触发导出 (run {run_id})")
        zip_path = download_export(target, run_id, download_dir)
        print(f"→ 解压到 {extract_dir}")
        eval_dir = extract_zip(zip_path, extract_dir)
        return eval_dir
    finally:
        if own_tab:
            cdp_close(target)
            print(f"  → 已关闭下载 tab")


def main():
    overrides = parse_cli_args(sys.argv[1:])
    cfg = load_config()
    post = cfg.get("post_submit", {}) or {}
    if not post.get("enabled", True) and not overrides.get("force"):
        print("post_submit.enabled=false,跳过;用 --force 强制执行")
        return

    # 解析 run_id:位置参数 或 --run;遗留 --target 模式从 tab URL 抽
    target = overrides.get("target")
    positional = [a for a in sys.argv[1:] if not a.startswith("--")]
    if overrides.get("run"):
        run_id = int(overrides["run"])
    elif positional and positional[0].isdigit():
        run_id = int(positional[0])
    elif target:
        info = cdp_info(target)
        m = re.search(r"#/runs/(\d+)", info.get("url", ""))
        run_id = int(m.group(1)) if m else None
    else:
        print("usage: download_extract.py <run_id> [--no-wait] [--no-analyze] [--download-dir <p>]\n"
              "       download_extract.py --target <targetId> [--run <id>]", file=sys.stderr)
        sys.exit(1)
    if not run_id:
        raise RuntimeError("未识别到 run_id,用位置参数或 --run 显式指定")

    no_wait = bool(overrides.get("no_wait"))
    eval_dir = download_run(
        run_id,
        download_dir=overrides.get("download_dir"),
        extract_dir=overrides.get("extract_dir"),
        no_wait=no_wait,
        monitor_interval=int(post.get("monitor_interval", 300)),
        target=target,
    )

    if post.get("auto_analyze", True) and not overrides.get("no_analyze"):
        emit_analyze_request(eval_dir, run_id, post.get("analyze_skill", "analyze-xiaoaiclaw-eval-results"))
    else:
        print("\n" + "=" * 60)
        print("⚠️  分析已跳过(--no-analyze 或 auto_analyze=false)")
        print("=" * 60)
        print(f"   评测目录: {eval_dir}")
        print(f"   必须手动调用: Skill('analyze-xiaoaiclaw-eval-results', args='{eval_dir}')")
        print("=" * 60)

    print(f"\n✅ 完成。最终评测目录: {eval_dir}")
    print(f"   监控: http://agent-eval.ai.srv/#/runs/{run_id}/monitor")


if __name__ == "__main__":
    main()
