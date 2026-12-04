请完整走完3轮 iot-control 技能的 autoresearch 闭环，一轮闭环：**基线测试 → badcase 分析 → 开修改分支打补丁 → 候选发布更新环境 → 复测验证补丁 → 补丁归因**。以下环境事实已于 2026-12-03 预检通过，请直接使用、不要重新探测。如果业务类badcase全部修复了，可以不用走3轮，可以提前终止。

## 一、环境事实（已预检，全部可用）

**目标技能**

- 路径：`/home/zzy/code/xiaoaiclaw/xiaoaiclaw-ops/skills/iot-control`（skillId=iot-control，SKILL.md + references/×4 + CHANGELOG.md，**保持文件夹结构**）
- xiaoaiclaw 仓（git@git.n.xiaomi.com:ai-service/xiaoaiclaw.git），需要拉取最新main分支，然后部署到部署空间，然后测试。
- 本地工作区有一个无害的 `xiaoaiclaw-ops/README.md` 表格格式化差异和未跟踪的 `learning/`，不要提交它们。

**候选发布（镜像路线）**——preview 空间 MCP 禁发，用网页模拟

1. 候选改动 commit 到修改分支（分支构建 tag 约定 `personal-<短sha>`）。
2. 构建：miflow「main 流水线」`project_id=513494, pipeline_id=c8ddacd4-98b3-4565-b5e2-51c7282d8fbf`（或部署空间绑定流水线 `beb84e7a-c77b-44db-9966-18693eca34b9`）→ 约 8-10 分钟出镜像 `micr.cloud.mioffice.cn/xiaoai-claw/xiaoai-claw:<tag>`。
3. 发布：`python3 -I /home/zzy/code/autoresearch-workspace/devx_matrix_deploy.py deploy --tag <tag>`（模拟人工点击 DevX 发布弹窗；MCP matrix_fast_deploy 对 preview 空间会被政策拦截，不要走）。
4. 发布后核验（cicd-mcp）：`matrix_get_deploy_units`（102226 / 134736）→ `matrix_get_pod_list` 确认 **`imageSource.commitSha` == 候选 commit**（部署绑定锚点）→ `matrix_exec_curl_health`（deploy_id=102226, deploy_unit_id=134736, pod=<新pod>, port=18789, **container="main"**, path=health）。

- 102226 是团队 iot 评测空间（1 副本）；发布候选前看一眼版本历史，避免与他人冲突。

**两条硬纪律**

1. **基线漂移**：`bin/ar compare/gate/holdout` 会校验目标技能目录 == snapshot 冻结清单（fail-closed）。候选 commit 必然触碰技能目录，因此 compare/gate/holdout 前临时 `git checkout <基线commit> -- xiaoaiclaw-ops/skills/iot-control/` 恢复基线，跑完立即还原候选文件并核对哈希；**在迭代日志里明确记录该处理，不要默默绕过**。
2. **binding-proof**：`bin/ar compare --binding-proof <file>` 需要"实际加载技能包哈希"证明（JSON `candidate_skill_hash` 字段）。镜像路线证明链：候选 commit → 镜像 tag → pod `imageSource.commitSha` 与候选 commit 一致 + 本地候选技能包 SHA-256。证明缺失 compare 只能 blocked（fail-closed 不变，不得写"候选已评测"结论）。

**其他环境事实**（已修好，别动）

- hubs 系 MCP 鉴权是 **X-ClawToken**（`~/.claude.json` 已配好 agent-eval-mcp / xiaoai_skill_platform）。
- skill 平台路线（skillOverrideId 评测）存在 references 不生效 + skill_read 双通道污染（证据包 `agent-skills-library/learning/proof1203/`），**本流程走镜像路线不受影响，不要切回 skill 平台路线**。

## 二、执行信息

maskuid：188002227738067286||241140628368860390||242356994533727782||240637321141908299||240637328022217621||240763153579485232||240888993833744047||241014826676421470||240595399626029963

测试数据：http://agent-eval.ai.srv/#/datasets/1955/detail

测评器：[正式上线]IOT_意向性

## 三、红线

- 不自动 promote 生产；不动 `xiaoai-claw-ptr*` 其他共享空间；不改 `~/.claude.json` 的 MCP 鉴权配置。
- 任何 blocked/fail-closed 状态如实报告原因，不得输出不可解释的"候选已评测/已修复"结论。
