# config.yaml → 页面控件 ID 映射

> 改 config.yaml 字段时，对应控件的"type / value 校验"也要跟着看这里。

## 整体映射

```yaml
platform:
  url:                → POST /new  (打开的 URL)
dataset:
  id:                 → selectWizardDsOption(<id>)
  name:               → 仅展示用，不传给页面
agent:
  key:                → selectWizardAgent('<key>')
  display:            → 仅展示用
evaluators:           → addEvalToConfig('<name>') × N
run:
  name:               → #run-name.value
  uid_mode:           → radio: input[value=auto|manual]
  uid_count:          → #run-concurrency.value
  mask_uid:           → #run-mask-uid.value
  model:              → #run-model.value (option value 是完整路径)
  env:                → #run-env.value
  device:             → #run-device.value
  pass_threshold:     → #run-pass-threshold.value
advanced:
  auto_attribution:   → #run-auto-attribution.checked
  stability_test:     → #run-stability.checked
```

## model 选项值（与下拉框完全一致）

```yaml
- mify/xiaomi/mimo-v2.5-pro
- mify/xiaomi/mimo-v2.5
- mify/xiaomi/mimo-v2.5-xiaoai-test
- mify/volcengine_maas/doubao-seed-2-0-lite-260215
- mify/volcengine_maas/doubao-seed-2-0-pro-260215
- mify/xiaomi/MiniMax-M2.5
- mify/zhipuai/glm-5
- mify-claude/ppio/pa/claude-opus-4-6
- mify-nothinking/xiaomi/mimo-v2.5-xiaoai-test
- deepseek/deepseek-v4-flash
- deepseek/deepseek-v4-pro
- tongyi/qwen3.7-plus
- tongyi/qwen3.7-max
- mify/minimax/MiniMax-M3
- mify/zhipuai/glm-5.2
- mify-openai/ppio/pa/gpt-5.5
```

注意：下拉显示的是短名（`mimo-v2.5`），但 `<option>` 的 value 是完整路径（`mify/xiaomi/mimo-v2.5`）。
config.yaml 必须写**完整路径**。

## env / device 选项

- env: `ptr` | `p4t` | `prev`
- device: `phone` | `car` | `glasses` | `tv` | `soundbox_with_screen` | `iot_camera`

## agent key 映射（页面 onclick 真实值）

| display | key |
|---|---|
| XA4.1慢系统 | `xiaoaiclaw` |
| XA4.1全链路 | `xiaoainlp` |
| Claude Code | `claudecode` |
| OpenClaw | `openclaw` |
| MiClaw | `miclaw` |

## CLI 参数覆盖规则

`scripts/_common.py:parse_cli_args` 把 `--key value` 转成 `{key: value}`，
再通过 `load_config` 的 override 机制按 `.` 分段写入：

```
--dataset 320     → dataset.id=320
--agent openclaw  → agent.key=openclaw
--env ptr         → run.env=ptr
```

特殊：
- `--no-confirm`：`config` 不变，只跳过交互式确认；
- `--wait`：触发后保持 tab，每 30s 拉一次进度；
- `--eval "X"`：覆盖 evaluators 列表（单值）。
