#!/usr/bin/env python3
"""proof1203 证据复核脚本：对 evidence/ 内材料重跑关键校验，全部 PASS 即证据自洽。

用法：python3 verify_evidence.py   （仅读 evidence/ 目录，无网络、无副作用）
"""
import hashlib
import json
import re
from pathlib import Path

EV = Path(__file__).parent / "evidence"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# E4: 本地 SKILL.md 长度/哈希
sk = EV / "local-SKILL.md"
sk_txt = sk.read_text()
check("E4 本地 SKILL.md 为 20757 字符", len(sk_txt) == 20757, f"实际 {len(sk_txt)}")
check("E4 本地 SKILL.md sha256 前缀 788dff17",
      sha256(sk).startswith("788dff1717a95134"), sha256(sk)[:16])

# E5: 轨迹 A 中 references 读取被拦 + E4: SKILL.md 读取成功
ta = json.loads((EV / "rid_15bfd085d5854ca2-trajectory.json").read_text())
sa = json.dumps(ta, ensure_ascii=False)
check("E5 拦截错误原文存在",
      "Path outside workspace and not in readAllowPaths" in sa)
check("E5 错误路径指向 override 的 references/tool-spec.md",
      "overrides/eval-5f5d62c1e199/skills/iot-control/references/tool-spec.md" in sa)
check("E4 轨迹 A 含 override SKILL.md 读取调用",
      "overrides/eval-5f5d62c1e199/skills/iot-control/SKILL.md" in sa)
check("E6 模型 thinking 原文存在",
      "tool-spec read failed (path outside workspace)" in sa)

# E7: 运行时 tool-spec 与本地不一致
rt = (EV / "runtime-read-tool-spec-7673chars.txt").read_text()
lt = (EV / "local-tool-spec.md").read_text()
check("E7 运行时 tool-spec 7673 字符", len(rt) == 7673, f"实际 {len(rt)}")
check("E7 候选 tool-spec 4770 字符", len(lt) == 4770, f"实际 {len(lt)}")
check("E7 两者内容不一致", rt != lt)
check("E7 两者开头一致（同名文件）", rt[:60] == lt[:60])

# E8: skill_read 基线变体特征
sr = (EV / "runtime-skill_read-25468chars.txt").read_text()
check("E8 skill_read 变体 25468 字符", len(sr) == 25468, f"实际 {len(sr)}")
check("E8 变体缺少候选语句「App 内操作→`ui-agent`；」", "App 内操作→`ui-agent`；" not in sr)
check("E8 候选含「App 内操作→`ui-agent`；」", "App 内操作→`ui-agent`；" in sk_txt)
check("E8 变体 References 列 11 个文件",
      len(set(re.findall(r"references/([a-z0-9\-\.]+\.md)", sr))) == 11,
      str(sorted(set(re.findall(r"references/([a-z0-9\-\.]+\.md)", sr)))))

# E3: 系统提示词注册表指向 override
reg = (EV / "systemprompt-available-skills-excerpt.txt").read_text()
check("E3 注册表 <location> 指向 override 路径",
      "/workspace/xiaoaiclaw/saas_hotload/overrides/eval-5f5d62c1e199/skills/iot-control/SKILL.md" in reg)
check("E3 注册表 description 为候选版（含完整描述）",
      "米家智能家居设备的查询与控制" in reg)

# E1/E2: 平台回执
rec = (EV / "platform-publish-record-v123.txt").read_text()
check("E1 发布回执含 v123 + eval-5f5d62c1e199",
      "v123" in rec and "eval-5f5d62c1e199" in rec)
detail = json.loads((EV / "run-35911-detail.json").read_text())
check("E2 任务绑定 skillOverrideId=eval-5f5d62c1e199",
      detail["agent_config"].get("skillOverrideId") == "eval-5f5d62c1e199")
check("E2 agent_type=xiaoaiclaw_skill", detail.get("agent_type") == "xiaoaiclaw_skill")

# E10: 五五开统计（按 4 条代表轨迹之外，抽查导出包不可得，改为文档声明项）
check("E10 代表轨迹 4 条齐备",
      len(list(EV.glob("rid_*-trajectory.json"))) == 4)

ok = all(r[1] for r in results)
print(f"\n{sum(r[1] for r in results)}/{len(results)} 项通过" + ("" if ok else "（有 FAIL，证据文件可能被改动）"))
raise SystemExit(0 if ok else 1)
