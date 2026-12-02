# 第三课：用两条日志拆穿一个漂亮的分数

本课有两条路线：**只复盘**不需要加载模型，建议先做；**重新训练**是最后的可选练习。两者都在 PowerShell 中操作，不要把命令粘进 Python 的 `>>>` 提示符。

## 第一步：打开已经完成的实验

```powershell
cd E:\Code\blog\verl\workspace\shell-length
$run = 'runs\1796202426734031000'
Get-Content "$run\meta.json"
..\..\.venv\Scripts\python.exe analyze.py $run
```

`$run` 只是给目录起个短名字。`..\..\` 表示向上两级，从 `shell-length` 回到 `verl`，在那里找配置好的 Python。分析脚本只读已有文件，不会训练，也不会改权重。先确认 `meta.json` 的模型路径以 `shell-length\model` 结尾；若指向 `local-demo` 下的 `initial`，那是随机模型的流程检查，不是本课用的预训练模型。元数据里的 GPU 名称表示电脑检测到的硬件，不表示训练用的设备；本次正式运行用的是 CPU。

输出中 `sft normal {'pass': 5, 'wrong_file': 19}` 怎么读？SFT 分支考了 24 道无故障题，其中 5 次完成任务，19 次拿到了行数却选错了文件。`no_evidence` 则是未拿到计数就交卷，`budget` 是三步用完还没交卷。先理解这四个词，再看百分比。

## 第二步：从总数钻到一道题

```powershell
$sft = Get-Content "$run\sft.json" -Raw | ConvertFrom-Json
$grpo = Get-Content "$run\grpo.json" -Raw | ConvertFrom-Json
$sft  | Where-Object seed -eq 10001 | Format-Table seed,fault,actions,reward,reason
$grpo | Where-Object seed -eq 10001 | Format-Table seed,fault,actions,reward,reason
```

`ConvertFrom-Json` 把日志文本变成一条条记录；`Where-Object` 只挑这道题。每种策略会出现两行，因为同一组文件考了两遍。`fault` 表示是否打开故障开关，`actions` 按先后顺序列出动作，`reward` 是 0 或 1，`reason` 是判分原因。日志没有直接存三个数字；若想独立核对标准答案，可用出题器相同的规则重建：

```powershell
..\..\.venv\Scripts\python.exe -c "import random; print(random.Random(10001).sample(range(2,50),3))"
```

输出 `[24, 6, 9]`，依次对应 A、B、C。这与训练用的 `--seed 17` 不同：10001 决定题目的文件内容，17 用于训练中的随机过程。

| 题 10001 | 继续 SFT | GRPO |
|---|---|---|
| 正常 | `W → A`，错 | `W → B`，对 |
| 故障 | `W → W → C`，错 | `W → W → B`，对 |

如果只看这一题，GRPO 好像样样都懂。**现在把筛选条件换成 10000**：这道题的正确答案是 C，GRPO 仍两次选 B，均错；SFT 则两次选 C，均对。这个反例提示我们检查全部记录，而不是挑一条成功案例讲故事。

## 第三步：问“它是不是总交同一个文件？”

```powershell
$grpo | Where-Object { -not $_.fault } | Group-Object { $_.actions[-1] } | Select-Object Name,Count
```

`[-1]` 取最后一个动作，在这里就是提交的文件。预期只出现 `B  24`。把 `$grpo` 换成 `$sft`，会看到 A 共 21 次、C 共 3 次。再去看 `warmup.json`，热身策略在正常条件下全部选 C。至此才有证据解释为什么热身分数最高：24 道题恰有 12 道答案是 C，固定查一次再选 C 就能达到 12/24。**这些记录支持“观察到固定选择”，不支持“已经知道模型内部怎样推理”。**

回头再读分析脚本的两行：

- `paired (sft,grpo) normal`：键 `(1,0)` 表示同一题 SFT 对、GRPO 错，共 5 题；`(0,1)` 共 9 题；其余 10 题两者都错。不是同一批题就不能这样配对。
- `recovered after observed error`：这里的分子是遭遇错误后**最终任务成功**的题数，而不是仅仅“重试成功取得计数”的题数。Base 从不先查，因此分母是 0；`0/0` 应读成“不适用”，不是恢复率 0%。

## 第四步（可选）：自己从头跑一次

```powershell
$env:USE_TF='0'
$env:SFT_DEVICE='cpu'
..\..\.venv\Scripts\python.exe experiment.py --seed 17
```

`experiment.py` 会打印新运行目录，依次报告 `base`、`warmup`、`sft`、`grpo`。方括号里两个数分别是正常和故障条件下的成功题数，分母各为 24。CPU 运行期间阶段之间可能暂时没有输出。等出现 `informative groups` 并正常退出，再把第一步的 `$run` 改成**刚打印的新目录**做分析。没有 `meta.json` 的目录不要当完整结果。`sft.pt` 和 `grpo.pt` 是两个策略头，不是两份完整 Qwen 权重。

遇到问题先分清是哪一步：找不到 `analyze.py`，先用 `Get-Location` 检查是否在 `shell-length`；找不到 `.venv`，核对是不是用了 `verl` 下的环境；模型加载失败，仍可以完成前三步，只读旧日志即可。不要为看一个分数重装整套环境。

## 最后，用三句话写你的结论

1. **事实：** 两个分支都在 24 道故障题上成功重读，但最终分别只答对 12 道和 9 道。
2. **解释及边界：** 至少对这些题，会重试不等于会使用数字；不能由一个训练种子、一个任务模板推出 SFT 或 GRPO 普遍更好。
3. **下一次怎么验证：** 换新的文件集，对每组三个长度测六种文件名排列；检查输出是否跟着最小值变化。保持同一故障规则和三步预算，不同时改模型、奖励和测试题后再试图解释差异。

返回 [学习入口](./README.md) · 对照 [首轮完整结果摘要](./01-pilot-results.md)
