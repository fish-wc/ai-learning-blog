#!/usr/bin/env python3
"""agent-eval-mcp streamable-HTTP 客户端(混合架构:MCP 提交+监控+数据集发现)。

协议(MCP streamable-HTTP):
  initialize(取 Mcp-Session-Id)→ notifications/initialized(无响应)→ tools/call(带 X-ClawToken)。
  响应为 SSE(`event: message\\ndata: <json>`),取最后一条 data: 行。
  工具结果有 preamble:
    "Tool 'X' executed successfully\\nExecution time: Nms\\n...\\nResult:\\n<JSON>\\n\\nOutput Parameter Definition:\\n<schema>"
  本模块剥离 preamble,直接返回解析后的 JSON 对象。

凭证来源(按优先级):
  1. env AGENT_EVAL_MCP_URL / AGENT_EVAL_TOKEN
  2. ~/.claude.json 内 mcpServers.agent-eval-mcp(url + headers.X-ClawToken)——`claude mcp add` 写入处,单一源
  3. config.yaml 的 mcp.url / mcp.token
"""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.yaml"
CLAUDE_JSON = Path.home() / ".claude.json"

_RESULT_RE = re.compile(r"Result:\s*\n(.*?)\n\nOutput Parameter Definition", re.DOTALL)


def _scan_claude_json():
    """从 ~/.claude.json 找 agent-eval-mcp 的 url + X-ClawToken。

    Claude Code 把 project-scoped MCP 存在 projects[<cwd>].mcpServers;全局的在顶层 mcpServers。
    防御性遍历所有 mcpServers 映射,找 type=http 且 name=agent-eval-mcp 的条目。
    """
    if not CLAUDE_JSON.exists():
        return None, None
    try:
        with open(CLAUDE_JSON, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None, None

    candidates = []
    top = data.get("mcpServers") if isinstance(data, dict) else None
    if isinstance(top, dict) and isinstance(top.get("agent-eval-mcp"), dict):
        candidates.append(top["agent-eval-mcp"])
    projects = data.get("projects") if isinstance(data, dict) else None
    if isinstance(projects, dict):
        for proj in projects.values():
            ms = proj.get("mcpServers") if isinstance(proj, dict) else None
            if isinstance(ms, dict) and isinstance(ms.get("agent-eval-mcp"), dict):
                candidates.append(ms["agent-eval-mcp"])

    for c in candidates:
        if c.get("type") != "http":
            continue
        url = c.get("url")
        headers = c.get("headers") or {}
        token = headers.get("X-ClawToken") or headers.get("x-clawtoken")
        if url and token:
            return url, token
    return None, None


def _load_mcp_endpoint():
    """返回 (url, token)。env > ~/.claude.json > config.yaml。"""
    url = os.environ.get("AGENT_EVAL_MCP_URL")
    token = os.environ.get("AGENT_EVAL_TOKEN")
    if not url or not token:
        j_url, j_token = _scan_claude_json()
        url = url or j_url
        token = token or j_token
    if not url or not token:
        try:
            import yaml
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            mcp = cfg.get("mcp", {}) or {}
            url = url or mcp.get("url")
            token = token or mcp.get("token")
        except Exception:
            pass
    if not url or not token:
        raise RuntimeError(
            "未找到 agent-eval-mcp 凭证。任选其一:\n"
            "  1) env AGENT_EVAL_MCP_URL / AGENT_EVAL_TOKEN\n"
            "  2) `claude mcp add --transport http agent-eval-mcp <url> -H X-ClawToken:<token>`\n"
            "  3) config.yaml: mcp: { url: ..., token: ... }"
        )
    return url, token


class McpClient:
    """agent-eval-mcp 客户端。懒握手;session 跨 call 复用。"""

    def __init__(self, url=None, token=None, timeout=30):
        self.url = url
        self.token = token
        self.timeout = timeout
        self._session = None

    @classmethod
    def from_config(cls):
        url, token = _load_mcp_endpoint()
        return cls(url, token)

    def _post(self, body):
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "X-ClawToken": self.token,
        }
        if self._session:
            h["Mcp-Session-Id"] = self._session
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), headers=h, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self._session = sid
                return r.read().decode()
        except urllib.error.HTTPError as e:
            resp = e.read().decode()[:800]
            raise RuntimeError(f"MCP HTTP {e.code}: {resp}") from e

    def _ensure(self):
        if self._session:
            return
        self._post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "agent-eval-pipeline", "version": "1.0.0"},
            },
        })
        # notifications/initialized:无 id,服务端不回 data,忽略响应
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    @staticmethod
    def _parse(raw, tool):
        lines = [l for l in raw.split("\n") if l.startswith("data:")]
        payload = lines[-1][5:].strip() if lines else raw.strip()
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            return {"_raw": payload[:4000]}
        if "error" in obj:
            err = obj["error"]
            raise RuntimeError(f"MCP {tool} error: {err.get('message') or err}")
        result = obj.get("result", obj)
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = content[0].get("text", "")
            m = _RESULT_RE.search(text)
            if m:
                inner = m.group(1).strip()
                try:
                    return json.loads(inner)
                except json.JSONDecodeError:
                    return {"_text": inner[:4000]}
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"_text": text[:4000]}
        return result

    # --- 通用 ---

    def call(self, tool, arguments=None, rid=10):
        """调一个 MCP 工具,返回解析后的结果对象(preamble 已剥离)。"""
        self._ensure()
        raw = self._post({
            "jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}},
        })
        return self._parse(raw, tool)

    def tools_list(self):
        """列出工具定义(含 inputSchema)。"""
        self._ensure()
        raw = self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        lines = [l for l in raw.split("\n") if l.startswith("data:")]
        payload = lines[-1][5:].strip() if lines else raw.strip()
        obj = json.loads(payload)
        return obj.get("result", {}).get("tools", [])

    # --- 语义化封装(5 个工具)---

    def create_eval_task(self, agent_type, dataset_id, model_id, agent_config,
                         evaluators, dataset_version_num=None):
        args = {
            "agent_type": agent_type,
            "dataset_id": str(dataset_id),
            "model_id": model_id,
            "agent_config": agent_config,
            "evaluators": evaluators,
        }
        if dataset_version_num is not None:
            args["dataset_version_num"] = dataset_version_num
        return self.call("create_eval_task", args)

    def get_tasks(self, status=None, name=None, agent_type=None,
                  dataset_name=None, create_user=None, limit=50):
        args = {"limit": limit}
        if status:
            args["status"] = status
        if name:
            args["name"] = name
        if agent_type:
            args["agent_type"] = agent_type
        if dataset_name:
            args["dataset_name"] = dataset_name
        if create_user:
            args["create_user"] = create_user
        return self.call("get_task", args)

    def find_task(self, task_id):
        """跨 status 在最近任务里找指定 task_id;找不到返回 None。

        running 优先(监控中常见 1 次命中);未命中再查 completed/failed/cancelled。
        """
        tid = str(task_id)
        for st in ("running", "completed", "failed", "cancelled"):
            try:
                res = self.get_tasks(status=st, limit=50)
            except RuntimeError:
                continue
            tasks = res if isinstance(res, list) else (
                res.get("tasks", []) if isinstance(res, dict) else []
            )
            for t in tasks:
                if str(t.get("task_id")) == tid:
                    return t
        return None

    def get_available_datasets(self, **filters):
        return self.call("get_available_datasets", filters)

    def get_eval_task_result(self, task_id, include_versions=False, limit=5, offset=0):
        return self.call("get_eval_task_result", {
            "task_id": str(task_id),
            "include_versions": include_versions,
            "limit": limit, "offset": offset,
        })

    def retry(self, task_id, action="retry"):
        return self.call("retry", {"task_id": str(task_id), "action": action})


def get_client():
    return McpClient.from_config()


if __name__ == "__main__":
    c = get_client()
    print(f"✅ MCP 连接 OK  url={c.url}  session={c._session}")
    for st in ("running", "completed"):
        try:
            res = c.get_tasks(status=st, limit=3)
            print(f"\n--- get_task status={st} ---")
            print(json.dumps(res, ensure_ascii=False, indent=2)[:1500])
        except Exception as e:
            print(f"status={st} err: {e}")
