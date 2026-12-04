#!/usr/bin/env python3
"""agent-eval-pipeline 共享工具：CDP Proxy 调用 + config 加载 + JS eval。

所有脚本通过 HTTP API 操作本地 Chrome：
  POST http://localhost:3456/eval?target=<id>   body = <JS expression>
  GET  http://localhost:3456/info?target=<id>
  POST http://localhost:3456/new                body = <url>
  GET  http://localhost:3456/close?target=<id>
"""
import json
import sys
import urllib.request
import urllib.parse
import os
from pathlib import Path

CDP_BASE = "http://localhost:3456"
SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.yaml"


def load_config(overrides: dict | None = None) -> dict:
    """加载 config.yaml；支持 dict 形式的覆盖（CLI 参数传入）。"""
    import yaml
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if overrides:
        for k, v in overrides.items():
            if v is None:
                continue
            if "." in k:
                section, key = k.split(".", 1)
                cfg.setdefault(section, {})[key] = v
            else:
                cfg[k] = v
    return cfg


def print_config(cfg: dict) -> str:
    ds = cfg["dataset"]
    ag = cfg["agent"]
    rl = cfg["run"]
    adv = cfg["advanced"]
    return (
        "📋 当前默认配置（修改请编辑 ~/.claude/skills/agent-eval-pipeline/config.yaml）：\n"
        f"  数据集:    {ds['name']} (id={ds['id']})\n"
        f"  Agent:     {ag['display']} (key={ag['key']})\n"
        f"  评分器:    {', '.join(cfg['evaluators'])}\n"
        f"  模型/环境/设备: {rl['model']} / {rl['env']} / {rl['device']}\n"
        f"  UID 分配:  {rl['uid_mode']} × {rl['uid_count']}"
        + (f"  (mask={rl['mask_uid']})" if rl['uid_mode'] == "manual" else "") + "\n"
        f"  归因/稳定性: {'开' if adv['auto_attribution'] else '关'} / "
        f"{'开' if adv['stability_test'] else '关'}\n"
        f"  阈值:      {rl['pass_threshold']}\n"
    )


def cdp_new(url: str) -> str:
    """创建新 tab 并等加载完成，返回 targetId。"""
    req = urllib.request.Request(
        f"{CDP_BASE}/new",
        data=url.encode("utf-8"),
        method="POST",
        headers={"Content-Type": "text/plain"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())
        return out["targetId"]


def cdp_eval(target: str, js: str, timeout: float = 30) -> str:
    """在 tab 里执行 JS 表达式并返回结果。"""
    req = urllib.request.Request(
        f"{CDP_BASE}/eval?target={urllib.parse.quote(target)}",
        data=js.encode("utf-8"),
        method="POST",
        headers={"Content-Type": "text/plain"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read())
            if "error" in out:
                raise RuntimeError(f"CDP eval error: {out['error']}")
            return out.get("value", "")
    except Exception as e:
        raise RuntimeError(f"CDP eval failed (target={target[:8]}...): {e}") from e


def cdp_info(target: str) -> dict:
    req = urllib.request.Request(f"{CDP_BASE}/info?target={urllib.parse.quote(target)}")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def cdp_close(target: str) -> None:
    try:
        urllib.request.urlopen(f"{CDP_BASE}/close?target={urllib.parse.quote(target)}", timeout=10)
    except Exception:
        pass


def parse_cli_args(argv: list) -> dict:
    """简易 CLI 解析：--key value 形式。"""
    out: dict = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            key = a[2:].replace("-", "_")
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                out[key] = argv[i + 1]
                i += 2
            else:
                out[key] = True
                i += 1
        else:
            i += 1
    return out


def main():
    """示例：单独运行此文件可看当前 config。"""
    overrides = parse_cli_args(sys.argv[1:])
    cfg = load_config(overrides)
    print(print_config(cfg))


if __name__ == "__main__":
    main()
