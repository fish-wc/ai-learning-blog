#!/usr/bin/env python3
"""Merge config-file defaults with CLI args for submit_batch_eval.sh.

优先级：CLI 参数 > config.yaml > submit_batch_eval.sh 内置默认值。

用法:
    python3 resolve_submit_args.py [--config <path>] -- <cli_args...>

默认读取 $CLAUDE_SKILL_DIR/config.yaml；若文件不存在则纯 CLI 透传。
stdout 输出最终 argv（shlex.join 单行，可直接拼到 submit_batch_eval.sh 后）。
stderr 输出合并来源摘要，便于日志核查。

Skill 专有参数（--no-feishu / --business-doc-dir / --config）在此消费，
不转发给 submit_batch_eval.sh。--no-poll 由 Skill 自行追加，本脚本不从
config 读取，但若 CLI 显式传入则原样转发。
"""
from __future__ import annotations

import argparse
import os
import shlex
import sys

import yaml

# submit_batch_eval.sh 取值型参数（吃下一个 token）
VALUE_OPTS = {
    "--dataset",
    "--override-config",
    "--task-name",
    "--input-file",
    "--output-base-dir",
    "--base-model",
    "--device",
    "--host",
    "--port",
}
# submit_batch_eval.sh 布尔型参数（store-true）
FLAG_OPTS = {"--no-start-server", "--no-poll", "--sequential"}
# Skill 专有，消费后不转发
SKILL_OPTS = {"--no-feishu"}
SKILL_VALUE_OPTS = {"--business-doc-dir", "--config"}

# 配置文件 key -> CLI 选项（标量）
CFG_KEY_VALUE = {
    "override-config": "--override-config",
    "task-name": "--task-name",
    "input-file": "--input-file",
    "output-base-dir": "--output-base-dir",
    "base-model": "--base-model",
    "device": "--device",
    "host": "--host",
    "port": "--port",
}
# 配置文件 key -> CLI 布尔选项（仅这两个可从 config 读取；--no-poll 不读）
CFG_KEY_FLAG = {
    "sequential": "--sequential",
    "no-start-server": "--no-start-server",
}


def default_config_path() -> str:
    sd = os.environ.get("CLAUDE_SKILL_DIR")
    if sd:
        return os.path.join(sd, "config.yaml")
    return "config.yaml"


def parse_cli(argv):
    """解析 CLI argv 为结构化形式。

    返回 (cli_values, cli_flags, cli_datasets, no_feishu, business_doc_dir, extra)。
    """
    cli_values: dict[str, str] = {}
    cli_flags: set[str] = set()
    cli_datasets: list[str] = []
    no_feishu = False
    business_doc_dir = None
    extra: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            # 分隔符（隔开 --config 与用户参数），跳过后继续正常解析
            i += 1
            continue
        if a in VALUE_OPTS:
            if i + 1 >= len(argv):
                sys.exit(f"[resolve_submit_args] {a} 缺少值")
            v = argv[i + 1]
            if a == "--dataset":
                cli_datasets.append(v)
            else:
                cli_values[a] = v
            i += 2
        elif a in FLAG_OPTS:
            cli_flags.add(a)
            i += 1
        elif a in SKILL_OPTS:
            no_feishu = True
            i += 1
        elif a in SKILL_VALUE_OPTS:
            if i + 1 >= len(argv):
                sys.exit(f"[resolve_submit_args] {a} 缺少值")
            if a == "--business-doc-dir":
                business_doc_dir = argv[i + 1]
            # --config 已在 argparse 层吃掉，正常不会到这里
            i += 2
        else:
            sys.exit(f"[resolve_submit_args] 未知参数: {a}")
    return cli_values, cli_flags, cli_datasets, no_feishu, business_doc_dir, extra


def load_config(path: str):
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def merge(cli_values, cli_flags, cli_datasets, cfg):
    """合并 config 与 CLI，返回 (final_args, notes)。"""
    final_args: list[str] = []
    notes: list[str] = []

    if cfg is None:
        # 无配置文件：纯 CLI 透传
        for d in cli_datasets:
            final_args += ["--dataset", d]
        for opt, v in cli_values.items():
            final_args += [opt, v]
        final_args += sorted(cli_flags)
        if cli_datasets or cli_values or cli_flags:
            notes.append("(无配置文件，纯 CLI 透传)")
        else:
            notes.append("(无配置文件且无 CLI 参数)")
        return final_args, notes

    # datasets: CLI 完全覆盖配置（不合并）
    if cli_datasets:
        for d in cli_datasets:
            final_args += ["--dataset", d]
        notes.append(f"datasets: CLI 指定 {len(cli_datasets)} 个，覆盖配置")
    else:
        ds = cfg.get("datasets")
        if isinstance(ds, list):
            for d in ds:
                final_args += ["--dataset", str(d)]
            notes.append(f"datasets: 配置指定 {len(ds)} 个")
        elif ds is not None and ds != "":
            final_args += ["--dataset", str(ds)]
            notes.append("datasets: 配置指定 1 个")
        else:
            notes.append("datasets: 未指定")

    # 标量参数：CLI > config
    for key, opt in CFG_KEY_VALUE.items():
        if opt in cli_values:
            final_args += [opt, cli_values[opt]]
            notes.append(f"{key}: CLI")
        elif cfg.get(key) is not None:
            final_args += [opt, str(cfg[key])]
            notes.append(f"{key}: 配置")
        # else: 两处都无 → 不输出，用脚本内置默认

    # 布尔参数：CLI 出现即 on；否则看 config；--no-poll 不从 config 读
    for opt in sorted(cli_flags):
        final_args.append(opt)
        notes.append(f"{opt.lstrip('--')}: CLI(on)")
    for key, opt in CFG_KEY_FLAG.items():
        if opt in cli_flags:
            continue  # CLI 已处理
        if bool(cfg.get(key, False)):
            final_args.append(opt)
            notes.append(f"{key}: 配置(on)")

    return final_args, notes


def main():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--config", default=None)
    known, rest = p.parse_known_args(sys.argv[1:])

    cli_values, cli_flags, cli_datasets, no_feishu, business_doc_dir, extra = parse_cli(rest)
    cfg_path = known.config or default_config_path()
    cfg = load_config(cfg_path)
    final_args, notes = merge(cli_values, cli_flags, cli_datasets, cfg)

    # skill 专有信息仅打到 stderr 供 agent 读取（不进 argv）
    print(f"[resolve_submit_args] config={cfg_path}", file=sys.stderr)
    print(f"[resolve_submit_args] no_feishu={no_feishu}", file=sys.stderr)
    if business_doc_dir:
        print(f"[resolve_submit_args] business_doc_dir={business_doc_dir}", file=sys.stderr)
    for n in notes:
        print(f"  - {n}", file=sys.stderr)

    if extra:
        final_args += extra

    # stdout: 最终 argv，shell-safe
    print(shlex.join(final_args))


if __name__ == "__main__":
    main()
