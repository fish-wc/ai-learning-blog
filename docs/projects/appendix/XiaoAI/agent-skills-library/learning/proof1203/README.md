# 小爱 skill 管理平台：skill 包子目录文件（references/）在评测环境不生效——问题报告

- 报告人：zhangzhiyu7
- 日期：2026-12-03
- 反馈对象：小爱 skill 管理平台 / 评测环境（SaaS hotload）开发同学
- 现象一句话：**通过平台上传并发布完整技能包（含 `references/` 子目录）后，评测运行时只有 `SKILL.md` 的改动生效；`references/` 下的文件读不到，模型实际读到的是线上旧版内容；另外 `skill_read` 工具连 `SKILL.md` 都不走 override。**

## 背景

我们在做 iot-control skill 的自动化迭代（候选 → 发布 → AgentEval 评测 → 门禁），
发布通道使用 skill 管理平台：

```text
上传 zip（SKILL.md + references/*.md 扁平结构）→ publish_version_to_env(target=new)
→ 得到 env_id → AgentEval 提交（agent_type=xiaoaiclaw_skill, skillOverrideId=env_id）
```

本次实测链路（全部可复现）：

| 环节 | 值 |
|---|---|
| 技能 | `iot-control`（平台 skillId=iot-control，id=8） |
| 上传物 | 扁平 zip 7 文件（SKILL.md、CHANGELOG.md、references/×4、history/×1），sha256=`8cb440db…ab79` |
| 平台版本 | **v123**（changelog：autoresearch 方案A 发布链路冒烟） |
| 环境ID | **eval-5f5d62c1e199**（publish target=new） |
| 评测任务 | **task 35911**（agent_type=xiaoaiclaw_skill，数据集 319 共 10 例，均分 2.667） |
| 评测时间 | 2026-12-03 10:18–10:25 |

## 结论（运行时四条加载通道的实测结果）

| 加载通道 | 指向 | 实测结果 |
|---|---|---|
| ① 技能注册表 `<location>` → `read()` | override：`/workspace/xiaoaiclaw/saas_hotload/overrides/eval-5f5d62c1e199/skills/iot-control/SKILL.md` | ✅ **生效**：返回内容与候选包 `SKILL.md` 逐字节一致（20757 字符） |
| ② `read()` override 下 `references/*.md` | 同上目录的 `references/` | ❌ **被拦截**：`Path outside workspace and not in readAllowPaths`（错误原文见 E5）。注：同前缀的 `SKILL.md` 却可读 |
| ③ `read()` 线上树 `/app/xiaoaiclaw-ops/skills/iot-control/references/*` | PTR 线上技能目录 | ⚠️ 可读但内容为**线上旧版**：tool-spec 返回 7673 字符，候选包内为 4770 字符（比对见 E7） |
| ④ `skill_read {name:"iot-control"}` | 线上基线 | ⚠️ **不走 override**：返回 25468 字符的基线变体，与候选有实质差异（见 E8）；10 例中 **5 例**走此通道 |

### 对"只能更新 SKILL.md、references 不能同步更新"这一理解的精确化

基本正确，精确口径是：

1. `SKILL.md` 的更新**只在 ① `read(<location>)` 通道生效**；
2. `references/` 不是"没有同步"，而是**同步了也读不到**——override 目录的
   references 路径被沙箱读取白名单（readAllowPaths）拦截，模型退而读线上树，
   拿到的是**线上旧版文件**（内容与候选包不一致，E7）；
3. 补充发现：`skill_read`（④）连 `SKILL.md` 都不走 override（E8）。

### 影响

- **任何涉及 `references/*.md` 改动的 skill 迭代，无法通过该平台做评测验证**：
  改动不生效，且模型会读到与候选 `SKILL.md` 不一致的线上旧 references，
  互相干扰、白烧推理步骤（E6）。
- **评测结论被污染**：10 例中 5 例实际加载的是线上基线（走 `skill_read`），
  A/B（候选 vs 基线）配对比较混入基线行为，分数差不可归因。

## 诉求（按优先级）

1. **readAllowPaths 放开 override 技能目录树**：`/workspace/xiaoaiclaw/saas_hotload/overrides/<env_id>/skills/<skill>/`
   整个目录可读（当前只有 `SKILL.md` 在白名单，`references/` 不在）。
2. **`skill_read` 走 override**：与注册表 `<location>` 保持一致，返回 env_id
   绑定的版本；或明确告知使用方该通道固定返回线上版。
3. （可选，对评测侧价值大）提供**运行时实际加载文件的哈希/清单**导出，
   评测侧需要逐 case 的"加载证明"来确认候选真的被用上。

## 文件索引

| 文件 | 内容 |
|---|---|
| [01-复现步骤.md](01-复现步骤.md) | 从上传到导出的完整复现链路（工具/接口、参数、时间线） |
| [02-证据清单.md](02-证据清单.md) | E1–E11 逐条证据：原文引用 + 证据文件指针 + 比对方法 |
| [evidence/](evidence/) | 原始材料：平台回执、任务详情、4 条完整轨迹、双侧文件、错误原文 |
| `verify_evidence.py` | 复核脚本：对 evidence/ 内材料重跑长度/哈希/关键词校验 |

## 附：平台操作手册相关原文（《Skill管理+AgentEval独立评测 操作手册》FAQ）

> **替换skill文件逻辑**：基于 skillid（而非 skill 名称）与线上目录名称进行匹配
> （Skillid = skill 的目录名称）skill文件中 名称与描述必须与原有相同
> 匹配成功则替换原始 skill.md，未匹配则追加（但追加会导致不可用）。

> **上传文件支持**：仅支持单一 skill.md 文件，且文件名必须为【skill.md】，
> 其他文件不会被打包到评测环境中。

手册 FAQ 说"其他文件不会被打包到评测环境中"，与上传快照展示 `references/` 的
现象矛盾；本实测补充的是**运行时视角**的结论：即使打包物化，`references/` 也
读不到（通道 ②），且 `skill_read` 不反映 override（通道 ④）。
