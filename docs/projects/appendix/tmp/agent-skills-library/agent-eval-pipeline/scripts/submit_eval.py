#!/usr/bin/env python3
"""MCP 提交评测任务(create_eval_task)。混合架构:提交不开 CDP tab。

混合架构说明:
  提交(create_eval_task)+监控(get_task)+数据集发现(get_available_datasets)走 MCP;
  仅最终导出 zip 下载走 CDP(MCP 的 get_eval_task_result 对已完成任务 500,无法取全量数据)。
  详见 scripts/_mcp_client.py。

usage: submit_eval.py [--no-confirm] [--dataset <id>] [--agent <key>] [--eval <name>] ...
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import load_config, parse_cli_args, print_config
from _mcp_client import get_client, McpClient


def build_evaluators(names: list) -> list:
    """config 的 evaluator 名(如 [正式上线]IOT_意向性)本身就是平台合法 evaluator name
    (EVALUATOR_DISPLAY_NAMES 的 key),直接传即可,无需显示名→内部名映射。"""
    return [{"name": n, "weight": 1.0} for n in names]


def build_agent_config(cfg: dict) -> dict:
    """构造 create_eval_task 的 agent_config 覆盖项。"""
    run = cfg["run"]
    mcp = cfg.get("mcp", {}) or {}
    ac = {
        "env": run.get("env"),
        "device": run.get("device"),
        "model": run.get("model"),
        "pass_threshold": run.get("pass_threshold"),
        "concurrency": mcp.get("concurrency", 5),
    }
    # UID/mask:平台 agent_config 透传(手动模式带 mask_uid)
    if run.get("uid_mode") == "manual" and run.get("mask_uid"):
        ac["mask_uid"] = run["mask_uid"]
        ac["uid_mode"] = "manual"
    # skill 环境ID:skill 管理平台发布返回的 env_id(eval-xxx)。
    # agent_type=xiaoaiclaw_skill(小爱skill评测)时平台必填,字段名 skillOverrideId。
    skill_env = run.get("skill_env_id")
    if skill_env:
        ac["skillOverrideId"] = skill_env
    return {k: v for k, v in ac.items() if v is not None}


def check_skill_agent(cfg: dict):
    """agent_type=xiaoaiclaw_skill 时 skill_env_id 必填(平台硬校验,缺时报
    「小爱skill评测必须提供 skillOverrideId」);本地提前拦截给出可读提示。"""
    if cfg["agent"]["key"] == "xiaoaiclaw_skill" and not cfg.get("run", {}).get("skill_env_id"):
        raise SystemExit(
            "agent_type=xiaoaiclaw_skill(小爱skill评测)必须提供 skill 环境ID:\n"
            "  --skill-env eval-xxxxxxxxxxxx  或 config 的 run.skill_env_id\n"
            "  (skill 管理平台 publish_version_to_env 返回的 envId,见 "
            "iot-skill-autoresearch/references/skill-publish-delegate.md)"
        )


def submit(cfg: dict, client: McpClient | None = None):
    """提交一个评测任务,返回 (task_id:str, raw_result)。

    create_eval_task 是 fire-and-forget,返回 task_id(= 平台 run_id,即 URL #/runs/<id>/monitor 的 id)。
    """
    c = client or get_client()
    args = {
        "agent_type": cfg["agent"]["key"],
        "dataset_id": str(cfg["dataset"]["id"]),
        "model_id": cfg["run"].get("model", ""),
        "agent_config": build_agent_config(cfg),
        "evaluators": build_evaluators(cfg["evaluators"]),
    }
    dvn = cfg.get("dataset", {}).get("version_num")
    if dvn:
        args["dataset_version_num"] = int(dvn)
    res = c.create_eval_task(**args)
    task_id = _extract_task_id(res)
    if not task_id:
        raise RuntimeError(f"create_eval_task 未返回 task_id: {res!r}")
    return str(task_id), res


def _extract_task_id(res) -> str | None:
    if isinstance(res, dict):
        return res.get("task_id") or res.get("id") or res.get("taskId")
    if isinstance(res, str):
        s = res.strip()
        return s if s else None
    return None


def main():
    overrides = parse_cli_args(sys.argv[1:])
    cfg = load_config({
        "dataset.id": overrides.get("dataset"),
        "agent.key": overrides.get("agent"),
        "run.env": overrides.get("env"),
        "run.device": overrides.get("device"),
        "run.model": overrides.get("model"),
        "run.name": overrides.get("name"),
        "run.skill_env_id": overrides.get("skill_env"),
    })
    check_skill_agent(cfg)
    # --eval 追加评分器(可多次;这里单次解析,多次需重复 --eval)
    if overrides.get("eval"):
        ev = overrides["eval"]
        if isinstance(ev, str):
            cfg["evaluators"] = list(cfg.get("evaluators", [])) + [ev]

    if not overrides.get("no_confirm"):
        print(print_config(cfg))
        resp = input("确认提交？[y/N] ")
        if resp.strip().lower() != "y":
            print("已取消")
            return

    print(f"→ MCP create_eval_task: agent={cfg['agent']['key']} "
          f"dataset={cfg['dataset']['id']} evals={cfg['evaluators']}")
    task_id, res = submit(cfg)
    print(f"✅ 已提交,task_id={task_id}")
    print(f"   监控页: http://agent-eval.ai.srv/#/runs/{task_id}/monitor")
    print(f"TASK_ID={task_id}")


if __name__ == "__main__":
    main()
