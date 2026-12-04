# AgentEval（远程评测平台）集成边界（精简方案 v0.12）

本文中的“委托”指本技能生成调用参数并调用已有外部技能；本技能不重新实现远程评测。
**远程评测与部署委托本身仍由外部流程完成**：v0.12 最小配置只声明
`evaluation.recipe / evaluator / publish_env / eval_env / publish_delegate /
evaluation_delegate`，候选的远程执行与结果导出由外部流程完成；本地侧已实现
的是消费端——`compare` 归一化导出目录、校验加载证明并产出配对比较产物，
门禁 / holdout 判定只消费这些产物。本文是该边界的人读契约。

## 委托链（配置声明，不硬编码）

| 目的 | 配置键 | 说明 |
|---|---|---|
| 部署 / 发布候选 | `evaluation.publish_delegate` | 目标环境、构建、发布和健康检查；回执不等于加载证明。当前指定实现：小爱 skill 管理平台 MCP（SOP、回执契约与平台约束见 `skill-publish-delegate.md`，每候选独立 env_id）。 |
| 远程提交、监控、导出 | `evaluation.evaluation_delegate` | 提交和监控评测任务，导出最终评测目录。 |

委托名与契约版本在真实接入前必须经契约测试 pin；版本漂移先契约测试，
不能靠解析器猜测。

### 禁用委托与后处理契约

- **不得调用 `analyze-xiaoaiclaw-eval-results` 等专用结果分析技能**。
  问题分析由本技能的 analyze 模块基于归一化数据完成，不依赖外部正式报告
  分类体系。
- 提交评测时必须关闭外部后处理（如 `post_process: external_analysis_disabled`
  与 `--skip-analyze` 或经契约测试确认的等价配置）；无法可靠关闭时委托契约
  不通过，不得真实提交。

## 候选版本注入契约（compare 消费侧已实现）

远程结果只有在以下条件全部满足时，才可用于门禁判断：

1. 候选版本有唯一 `candidate_id` 和技能包 SHA-256（即 compile 产出的
   `candidate_skill_hash`）；
2. 远程执行记录了分支、提交、部署版本或覆盖层版本；
3. 候选版本已按约定方式注入或物化，且运行环境能够证明**实际加载**的技能包
   哈希与 `candidate_skill_hash` 相等——该证明以 JSON 形式经
   `bin/ar compare --binding-proof <file>` 传入（`candidate_skill_hash`
   字段）：缺失则比较产物 `binding.verified=false`（prescreen 硬检查不过，
   门禁只能 blocked），证明哈希与候选不一致即 exit 2 不出产物；
4. 发布环境到评测环境的映射（`publish_env` → `eval_env`）由回执确认；
5. 基线版本与候选版本使用相同的数据集 / 评测器 / 模型 / 设备 / `UID` 策略；
6. 导出目录与远程任务、本地 run 能一一关联。

实际加载哈希证明是评测结果进入可用率门禁的前置条件，不是准备委托信息时
已经存在的输入。**部署健康检查（healthz）或普通部署回执不能充当加载证明**。
如果没有候选版本注入或实际加载哈希证明：

```text
不要输出"候选版本已评测"的不可解释结论。
只输出远程评测委托信息和 blocked（阻塞）原因。
```

## 共享环境互斥

发布环境（ptr / preview）会被后发布者覆盖。`promote` 已按
`evaluation.publish_env` 持有内部互斥锁（`<artifact_root>/locks/`）；
外部远程评测流程同样必须持有该锁至少到评测目录导出，锁不可用或
候选被覆盖时立即 `blocked`，不进入评测结论。

采用 skill 管理平台**每候选独立环境ID**发布（`skill-publish-delegate.md`）
后，候选与基线各占一个 env_id，评测期间不再共享被覆盖风险，锁语义收窄为
发布动作互斥；使用共享 ptr / preview 空间的旧委托（如 `claw-iot-deploy`）
时本节原互斥要求继续成立。

## 确认信息模板（真实远程提交前）

```text
目标技能：（配置 project.target_skill）
候选版本：candidate_id
技能包哈希：sha256:...
发布环境 publish_env / 评测环境 eval_env：...（映射须与回执一致）
候选版本注入方式：工作树 / 分支 / 部署版本 / 覆盖层
skillId / 平台版本 / 环境ID env_id：...（发布回执见 skill-publish-delegate.md）
目标分支 / 提交 / 部署版本：...
评测配置 recipe / 数据集 / 评测器 evaluator / 模型：...
设备 / 设备标识 UID 策略：...
后处理：external_analysis_disabled（--skip-analyze）
委托契约版本：...
实际加载技能哈希证明方式：...
预计副作用：部署 / 提交评测 / 产生外部资源

请确认是否继续。
```
