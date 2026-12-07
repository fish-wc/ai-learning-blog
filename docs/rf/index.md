---
order: 60
---

# 强化学习

这里记录从 Policy Gradient、REINFORCE 到 PPO 的学习过程。

对于强化学习的理解：智能体和马尔科夫决策过程进行交互的过程。

## 主线笔记

- [PPO 学习笔记（一）：Policy Gradient 到底在优化什么？](/rf/ppo)——理解 PPO 优化的目标，以及 Clip 到底在 Clip 什么。
- [PPO 学习笔记（二）：Advantage 与 GAE](/rf/advantage)——一场 Bias 和 Variance 之间的博弈。
- [PPO 深入笔记](/rf/ppo-notes/)——MDP、Return-to-go、REINFORCE、TRPO、GAE 到 LLM PPO 的逐篇推导，附常见问题速查。

## 后训练与推理强化学习

- [大模型后训练与强化学习（Day 8–15）](/rf/llm-post-training/)——InstructGPT、Reward Model、DPO、GRPO、DeepSeek-R1 与 RLVR。

## 动手实验

- [一个能判对错的 Terminal Agent](/rf/exp/)——对照 SFT 与 GRPO 两种教法的四课实验与首轮结果。

## 基础模型

Transformer、Scaling Law 与预训练数据系列已归入[大模型 · 预训练系列](/llm/pretraining/)。
