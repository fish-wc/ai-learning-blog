# 可运行示例：3 用例迷你优化循环

配合教程 [../05-动手示例.md](../05-动手示例.md) 使用（命令的真实输出都记在那里）。

## 目录内容

```
example/
├── config.json           # 最小合法配置（评测器 eval-demo，usable 规则 score_gte_3）
├── split_manifest.json   # 三切分：analysis={case-001..003} / selection={case-101,102} / holdout={case-201}
├── target-skill/iot-demo/        # 目标技能（迷你假技能，frontmatter + 4 个标题）
│   ├── SKILL.md
│   └── references/routing.md
├── eval_export/          # 仿真评测导出（analysis 切分的 3 个用例）
│   ├── 所有数据.csv
│   └── cases/case-00{1,2,3}/{eval_result.json, trajectory.json}
├── compare_evals/        # compare 环节的双侧仿真评测导出
│   ├── selection/{baseline,candidate}/cases/case-10{1,2}/…
│   └── holdout/{baseline,candidate}/cases/case-201/…
├── analysis_draft.json   # Agent 分析草稿示例（collect 的输入）
├── edit_proposal.json    # Agent 受限补丁提案示例（propose 的输入）
├── binding-proof.json    # 加载绑定证明示例（compare 的输入）
├── facts-accept.json     # 手工门禁事实：严格改善（→ accept）
├── facts-reject.json     # 手工门禁事实：未改善（→ reject）
├── facts-blocked.json    # 手工门禁事实：绑定未验证（→ blocked）
├── drive_state.py        # ⚠️ 教学捷径：驱动 resume 等无 CLI 的状态机事件
└── runs/                 # 运行产物（示例已完整跑通一遍，含真实发布与备份）
```

## 三个 analysis 用例的设计意图

| 用例 | 得分 | 特征 | 路由到 |
|---|---|---|---|
| case-001 | 1 | 工具调用返回错误（`isError: true`） | `tool` |
| case-002 | 2 | 工具成功但最后一个 assistant 事件无文字回复 | `final_reply` |
| case-003 | 5 | 干净成功轨迹（usable） | `none`（不进反思） |

## 快速跑一遍（全链路）

```bash
cd learning/learning1119/example
AR=../../../iot-skill-autoresearch/bin/ar
RUN=runs/run-20261119-0001

rm -rf runs                                        # 可选：从头重跑
$AR run create --config config.json --run-id run-20261119-0001
$AR snapshot --run $RUN --split-manifest split_manifest.json
$AR analyze prepare --run $RUN --eval-dir eval_export
$AR analyze collect --run $RUN --draft analysis_draft.json
cat $RUN/analysis/report.md                        # ★ 人读分析报告

$AR propose --run $RUN --draft edit_proposal.json  # 受限补丁提案
$AR compile --run $RUN --candidate cand-0001       # 隔离候选 + lint

$AR compare --run $RUN --candidate cand-0001 --split selection \
    --baseline-eval compare_evals/selection/baseline \
    --candidate-eval compare_evals/selection/candidate --binding-proof binding-proof.json
$AR gate --run $RUN --candidate cand-0001          # 门禁（派生事实）

$AR compare --run $RUN --candidate cand-0001 --split holdout \
    --baseline-eval compare_evals/holdout/baseline \
    --candidate-eval compare_evals/holdout/candidate --binding-proof binding-proof.json
$AR holdout --run $RUN --candidate cand-0001       # 泛化确认

$AR stage --run $RUN --candidate cand-0001
$AR promote --run $RUN --candidate cand-0001 --apply \
    --approval apr-20261124-001 \
    --expected-current-hash sha256:0f05fca627d97bc91be70a9a0a2917d5d50cafbb4d7c5829ac7ec3f18dcb9a08
```

⚠️ `promote --apply` 会**真实改写** `target-skill/iot-demo/`（先自动备份到
`$RUN/staging/cand-0001/backup/`）。演示完请按回执 `rollback_pointer` 恢复，
否则下次重跑会因技能哈希变化而全线漂移。`--expected-current-hash` 若与你的
`run_state.json` 里 `live_skill.skill_hash` 对不上，以你的为准。
