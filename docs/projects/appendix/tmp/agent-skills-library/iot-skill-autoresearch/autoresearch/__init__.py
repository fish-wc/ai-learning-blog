"""iot-skill-autoresearch 自包含运行时包（精简方案 v0.12 §4）。

Markdown / SKILL.md 只负责触发、路由和安全边界；本包承载全部确定性逻辑：
11 态状态机、事件日志、文件锁、schema 校验和唯一产物写入通道。
预算账本 / 25 态远程编排 / regression 切分不纳入 MVP（见方案 §1 边界）。
"""

__version__ = "0.12.0"
