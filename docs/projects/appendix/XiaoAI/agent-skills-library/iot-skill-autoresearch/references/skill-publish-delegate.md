# 发布委托：小爱 skill 管理平台 MCP（方案 A）

`evaluation.publish_delegate` 的当前指定实现。候选技能的"上传版本 → 发布到
环境ID"由**小爱 skill 管理平台（线上 agent 服务）MCP**完成，产出可评测的
`env_id`；本地 `bin/ar` 与 evaluation_delegate 一样只声明委托，真实调用由
外部流程 / 智能体按本文 SOP 执行。

## 通道选型结论

- **devx-mcp 不承担发布**：其能力面只有 `ip-info` / `ip-info-v2` 只读查询
  （线上故障定位用），没有任何发布 / 写入工具；"没有发布权限"是设计使然，
  不作为发布通道候选。
- **发布走 skill 管理平台**：http://open.ai.srv/skill/list（Skill 管理）。
  平台流程：注册 Skill → 上传版本（.zip / .md）→ 发布到环境ID → AgentEval
  评测填 skill 环境ID。平台已支持 MCP 方式（安装指南见《Skill管理+AgentEval
  独立评测 操作手册》更新日志内链：
  https://mi.feishu.cn/wiki/GIVHwnpCeiijUlkwnINcDKqvnNU）。

### 已接入：`xiaoai_skill_platform` MCP

- 端点：`https://one.mi.com/hubs-server/mcp/streamableHttp/xiaoai_skill_platform`
  （与 `agent-eval-mcp` 同一 hubs-server；已连通验证）。
- 鉴权：`X-ClawToken: <token>`（**不是** `Authorization: Bearer`——后者会被
  下游以 `missing X-ClawToken` / `unauthorized` 拒绝，工具列表能拉到但业务
  调用全 401）。凭证从安装指南 / hubs 平台获取，**不入库**（配置在本机
  `~/.claude.json`）。
- skill 发布链工具映射（其余 `tp_*` 工具属 Tool 平台 API 管理，与本委托无关）：

| SOP 步骤        | 工具                                                     | 参数要点                                                                                                                     |
| --------------- | -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| 注册 Skill      | `create_skill`                                         | `name`、`skillId`（英文唯一，≤64 字符，创建后不可改）                                                                   |
| 上传版本        | `upload_version`                                       | `skillId`、`fileBase64`（**zip 的 base64**）、`changelog`（版本说明）                                            |
| 发布到环境ID    | `publish_version_to_env`                               | `skillId`、`versionLabel`、`target: "new"`（生成新环境ID）或 `"existing"` + `envId`                                |
| 调整 env 绑定   | `edit_version_from_env`                                | `envId`、`skillId`、`operationType: add \| remove`、`versionLabel`（add 时必填）                                      |
| 回执核验 / 追溯 | `download_version` / `skills_info` / `env_id_info` | `skills_info` 的 `type: skill_list \| version_list \| publish_records`；`env_id_info` 的 `type: env_list \| env_detail` |

注意：`upload_version` 仅收 **zip**（base64），单文件 .md 上传只存在于平台 UI。

### 链路实测记录（2026-12-03）

- `iot-control`（skillId 一致，平台 id=8）→ 扁平 zip 上传 →
  `publish_version_to_env target=new` 全链路走通：**v123 →
  `eval-5f5d62c1e199`**（changelog 标注冒烟用途）。
- 平台历史佐证：`publish_records` 显示 gepa 系列候选（v113–v122，channel=MCP）
  已按**每候选独立 env_id** 批量发布——本文的 env_id 策略与既有实践一致。
- 目标技能固定为 xiaoaiclaw 仓 `xiaoaiclaw-ops/skills/iot-control`
  （skillId=`iot-control`）。
- 绑定验证评测：task 35911（agent_type=xiaoaiclaw_skill、数据集 319、
  skillOverrideId=`eval-5f5d62c1e199`，均分 2.667）——实测结论见下文
  「候选内容在评测运行时的生效面」。

## 主流程

一次性（每个目标技能一次）：

1. **注册 Skill**：`skillId` 必须等于目标技能**目录名**（如 `skills/ai-search`
   → `ai-search`），创建后不可修改。注册前先核对目录名。

每个候选（远程评测委托前的发布动作）：

2. **打包**：zip **扁平结构**，`SKILL.md` 在一级目录（不得套外层文件夹）。
3. **上传版本**（`upload_version`）：传 zip 的 base64；changelog 建议写
   `candidate_id + 变更摘要`，回执记下返回的 `versionLabel`。
4. **发布到新环境ID**（`publish_version_to_env`，`target: "new"`）：
   每次候选**新建** env_id，不复用已有 env_id。
5. **记发布回执**（见下节），把 `env_id` 交给 evaluation_delegate
   （AgentEval 提交时填 skill 环境ID）。

### 为什么每候选独立 env_id

- 发布到已有 env_id 会触发**替换**（旧版本 → 已撤销），共享 env_id 互相覆盖；
- 候选 / 基线各占一个 env_id，消除"共享发布环境被后发布者覆盖"的互斥问题
  （见 `agent-eval-integration.md`「共享环境互斥」）；
- 回执中 `env_id` 与 `candidate_id` 一一对应，供 `compare` 对账
  `publish_env → eval_env` 映射。

## 发布回执契约（publish receipt）

回执 **不等于加载证明**（`agent-eval-integration.md` 原则不变）：平台"已发布"
只证明版本绑定到 env_id，不证明评测运行时实际加载的技能包哈希。

```json
{
  "delegate": "xiaoai_skill_platform",
  "skill_id": "ai-search",
  "candidate_id": "…",
  "candidate_skill_hash": "sha256:…",
  "platform_version": "v7",
  "env_id": "eval-31334ed60240",
  "publish_env": "ptr",
  "eval_env": "ptr",
  "artifact": "candidate.zip",
  "operator": "…",
  "published_at": "…",
  "replaced": null
}
```

| 字段                           | 说明                                                             |
| ------------------------------ | ---------------------------------------------------------------- |
| `skill_id`                   | 平台注册的 skillId（= 技能目录名）                               |
| `platform_version`           | 平台版本号（vN），可回溯到上传快照                               |
| `env_id`                     | 本次发布绑定的环境ID；评测提交的 skill 环境ID 就用它             |
| `publish_env` / `eval_env` | 映射须一致；当前平台仅支持小爱 claw PTR（ptr → ptr）            |
| `candidate_skill_hash`       | compile 产出的技能包 SHA-256，`compare --binding-proof` 对账用 |
| `replaced`                   | 替换操作记录（正常流程应为 `null`，见平台约束）                |

回执核验：`platform_version` / `env_id` 取自上传 / 发布返回值（`upload_version`
返回 `data="vN"`；`publish_version_to_env` 返回 `data={envId,status}`）；操作人
与时间可用 `skills_info(type=publish_records)` 追溯。注意 `download_version`
返回的 zip 经文本转义后**非 UTF-8 字节已损坏**，只能粗看结构、**不能**算哈希
对账；上传物完整性以本地 `candidate.zip` 留档为准。运行时加载证明仍需评测侧
另行导出。

## 平台约束（发布前检查清单）

| 约束                                         | 后果 / 对策                                                                                                     |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| skillId = 技能目录名，创建后不可改           | 注册前核对；不符只能换 skillId 重注册                                                                           |
| skill 文件内名称与描述必须与线上一致         | 不一致 → 不替换而**追加**（追加 = 不可用）。**候选补丁不得修改 frontmatter 的 name / description** |
| zip 扁平，SKILL.md 一级目录                  | 套文件夹会存成错误结构（预览可见）                                                                              |
| 仅支持小爱 claw PTR 环境                     | `publish_env` / `eval_env` 固定 ptr                                                                         |
| 发布到已有 env_id 会替换（旧版本 → 已撤销） | 每候选新 env_id；确需替换时回执 `replaced` 记录                                                               |
| 只有从未发布过的版本可删除；环境ID 可废弃    | env_id 废弃后不可再评测，必须重发新 env_id                                                                      |
| 定制设备 skill                               | `skill-<device>.md` 改名为 `skill.md`，评测时选无对应设备 skill 的设备类型，触发默认 skill.md 兜底          |

## 实测结论：候选内容在评测运行时的生效面（2026-12-03，task 35911）

以 v123 → `eval-5f5d62c1e199` 的 10 例评测（数据集 319，均分 2.667）逐轨迹
取证，四条加载通道实测结果：

| 加载通道 | 指向 | 实测结果 |
|---|---|---|
| `available_skills` 注册表 `<location>` → `read()` | override：`/workspace/xiaoaiclaw/saas_hotload/overrides/<env_id>/skills/iot-control/SKILL.md` | ✅ 逐字节命中候选包——**候选 SKILL.md 生效**（注册表 description 也已替换为候选的） |
| `read()` override 下 `references/*.md` | 同上目录 | ❌ 被 `readAllowPaths` 拦截（"Path outside workspace"）——**候选 references 不可读** |
| `read()` 线上树 `/app/xiaoaiclaw-ops/skills/iot-control/references/*` | PTR 基线 | ⚠️ 可读但内容为**线上旧版**（tool-spec 7673 ≠ 候选 4770 字符），与候选不一致 |
| `skill_read {name}` | PTR 基线注册 | ⚠️ 返回**基线变体**（25468 字符，非候选）——10 例中 **5 例**走了这条通道，等于半数 case 未吃到候选 |

由此固化三条结论：

1. **references 级补丁当前在评测中不生效**（候选 references 读不到，模型还会
   读到线上旧版与候选打架、白烧步骤）。**不得采用"内联进单文件"规避**——
   技能文件夹结构（SKILL.md + references/）是 skill 管理的既定组织方式，
   内联会破坏它。正确出路是修复平台加载链（已向平台方提交证据报告
   `learning/proof1203/`），或在修复前对 references 级改动走兜底发布通道。
   涉及 references 的候选在修复前视为**发布通道阻塞**，不得进入评测结论。
2. **逐 case 加载证明升级为硬需求**："发布了 ≠ 用上了"（skill_read 双通道污染）。
   binding-proof 必须落到 **case 粒度**（从轨迹确认实际加载内容与
   `candidate_skill_hash` 一致），否则配对比较混入基线行为，结论不可信。
   拿不到加载证明时 fail-closed → `blocked` 不变。
3. **平台侧两个缺口（proof1203 反馈内容）**：① override 的 `references/` 不在
   readAllowPaths（SKILL.md 在）；② `skill_read` 不走 override、返回基线变体。

遗留事项：实际加载哈希的导出方式（结论 2 的工程载体）——在轨迹无哈希的前提下，
过渡方案是按内容指纹（关键段落/标记）做 case 级核验。

## 附：评测提交的 skill 环境ID 字段（已解决）

`agent_config.skillOverrideId`，`agent_type=xiaoaiclaw_skill`（小爱skill
评测）时平台必填（缺省报「小爱skill评测必须提供 skillOverrideId」）。
`agent-eval-pipeline` 的 `submit_eval.py` 已支持 `run.skill_env_id` →
`skillOverrideId`（CLI `--skill-env`）。run 详情 API
（`GET /api/runs/<id>` 的 `agent_config`）可回读该字段作绑定回执。

## 与状态机 / 锁的关系

- 发布动作发生在 holdout 确认后、远程评测委托前；`promote` 的内部环境锁
  （按 `evaluation.publish_env` 命名）保留，串行化发布动作本身。
- 每候选独立 env_id 后，评测期间"被后发布者覆盖"的风险由 env_id 粒度隔离
  消除；锁语义收窄为发布动作互斥。旧的共享 ptr / preview 空间委托
  （如 `claw-iot-deploy`）仍按 `agent-eval-integration.md` 的原互斥要求执行。
- 配置中 `evaluation.publish_delegate` 建议值：`xiaoai_skill_platform`。
