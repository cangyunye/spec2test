---
id: "feat-agent-ui_agent-dropdown-cannot-switch-back-and-models-leak"
domain: "feat-agent-ui"
slug: "agent-dropdown-cannot-switch-back-and-models-leak"
title: "选了 pi 之后面板里 opencode 不见了，切不回来；切 Agent 后模型列表仍是上一个 Agent 的模型（pi 下面显示 OpenCode API "
status: "resolved"
created: "2026-12-14T23:41:43+08:00"
resolved: "2026-12-14T23:43:57+08:00"
commit: "5253454"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d8ae26217ffeDtqGI6e674pjo5"
---

# feat-agent-ui_agent-dropdown-cannot-switch-back-and-models-leak

## 问题

选了 pi 之后面板里 opencode 不见了，切不回来；切 Agent 后模型列表仍是上一个 Agent 的模型（pi 下面显示 OpenCode API / Big Pickle）；希望 Agent 选择像参考图那样分组下拉：已安装可点、未安装灰显带命令、当前项打勾。

## 环境

| 项 | 值 |
|----|----|
| git commit | 5253454 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-14T23:41:43+08:00 |
| 会话 | ses_d8ae26217ffeDtqGI6e674pjo5 |

## 调查过程

- [23:41] 建档
- [23:41] 记录日志 (chat): 根因两处：① devflow/agent_runtime.list_agents 只探测 [settings.AGENT_NAME, 'pi']，切到 pi 后 opencode 从 /api/agents 消失；② app.js 的 AGENT_UI.models 是全局单例，切 Agent 后沿用上一个 Agent 的模型（pi 下显示 opencode/* 的 zen 模型）。
- [23:41] 记录日志 (bash): 修复后复现验证：pi ↔ opencode 双向切换成功，/api/agents 始终返回全量 Agent。
- [23:41] 新增 E2E 用例: 顶栏 Agent 面板：pi → opencode 往返切换成功且模型列表随 Agent 变化
- [23:41] 新增 E2E 用例: Agent 面板分组：已安装可点、未安装灰显并给安装/登录命令、占位项归入「本版本不支持」
- [23:43] 记录证据 1 项
- [23:43] 结案

## 日志与摘录

### [chat] 2026-12-14T23:41:51+08:00 · 根因两处：① devflow/agent_runtime.list_agents 只探测 [settings.AGENT_NAME, 'pi']，切到 pi 后 opencode 从 /api/agents 消失；② app.js 的 AGENT_UI.models 是全局单例，切 Agent 后沿用上一个 Agent 的模型（pi 下显示 opencode/* 的 zen 模型）。

```
list_agents: names = [settings.AGENT_NAME, "pi"] -> 切到 pi 后返回 [pi] 单条，UI 无 opencode 行可点。
AGENT_UI.models 只在为空时 loadAgentModels(active.name)，换 Agent 时缓存不失效。
```

### [bash] 2026-12-14T23:41:51+08:00 · 修复后复现验证：pi ↔ opencode 双向切换成功，/api/agents 始终返回全量 Agent。

```
$ curl -X POST /api/agents/active -d '{"name":"pi","model":""}' -> {"active":{"name":"pi","model":""}}
$ curl /api/agents -> agents=[('opencode',True),('pi',True),('zcode',False),('oh-my-pi',False),('deepseek-harness',False)]
$ curl -X POST /api/agents/active -d '{"name":"opencode","model":""}' -> active=opencode

CDP 无头 Chrome 实测：
chip: Agent opencode · Mock 兜底
click pi -> chip: Agent pi ; model buttons on pi: 80（pi 自己的模型，不再串 opencode 的 46 条）
click OpenCode -> chip: Agent opencode ; model buttons on opencode: 46
rows: [✓ OpenCode 当前, Pi, zcode 不可用, oh-my-pi 不可用, deepseek-harness 不可用]
```

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|
| 1 | 顶栏 Agent 面板：pi → opencode 往返切换成功且模型列表随 Agent 变化 | 1. 打开 http://127.0.0.1:8100，点顶栏 Agent chip 2. 点 Pi 行 3. 再点 OpenCode 行 4. 观察模型区条目数 | 每次切换后 chip 显示对应 Agent；opencode 显示 46 条自己的模型，pi 显示 pi 自己模型（不出现上一个 Agent 的列表）；当前项打勾并标「当前」 | pass |
| 2 | Agent 面板分组：已安装可点、未安装灰显并给安装/登录命令、占位项归入「本版本不支持」 | 打开 Agent 面板，观察分组与行状态 | 已安装组内行可点击切换；未安装行灰显（opacity）且下方显示安装+登录命令；占位 Agent（zcode/oh-my-pi/deepseek-harness）归入「本版本不支持」并标「尚未接入（占位）」 | pass |

## 证据截图

![修复后的 Agent 面板：已安装（OpenCode ✓ 当前 / Pi 可点）、本版本不支持（zcode/oh-my-pi/deepseek-harness 灰显 + 占位说明）、权限模式、模型搜索。截图由无头 Chrome CDP 在真实服务上拍摄。](shots/001.png)

## 修复方案

① devflow/agent_runtime.list_agents 改为探测 agent_hub.known_agents() 全量，并在 probe_agent 里补 title 与 hint（opencode/pi 的安装+登录命令）；② 顶栏面板改成参考图那种选择列表：按「已安装 / 未安装 · 装好即可切换 / 本版本不支持」分组，行内 ✓ + 「当前」，已安装行点击即切换（不再有「使用此 Agent」按钮），未安装行灰显下方给命令；③ 切 Agent 时一并清空 AGENT_MODEL（回到该 Agent 默认模型）并在 app.js 引入 AGENT_UI.modelsFor，模型列表按 Agent 归属缓存，换 Agent 必清空；④ 基础面板去掉重复的 Agent/模型行，health-pop 加 max-height 滚动。

## 复盘

两个都是「状态没跟着当前选择走」：后端把「当前 Agent」当成枚举源，前端把模型列表当成全局单例。列表类数据要按身份（agent 名）做 key，选择源的枚举要独立于当前值。另外 .agent-model 的旧截图里 pi 下出现 opencode 模型，不是模型目录过期，而是缓存串了。
