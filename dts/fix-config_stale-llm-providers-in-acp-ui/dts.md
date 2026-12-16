---
id: "fix-config_stale-llm-providers-in-acp-ui"
domain: "fix-config"
slug: "stale-llm-providers-in-acp-ui"
title: "用户质疑：已经走 ACP 模式，Web 面板为何还显示旧的 LLM 供应商/模型链（opencode-go、deepseek、siliconflow 等 8 条"
status: "resolved"
created: "2026-12-14T23:18:02+08:00"
resolved: "2026-12-14T23:31:18+08:00"
commit: "5253454"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d8ae26217ffeDtqGI6e674pjo5"
---

# fix-config_stale-llm-providers-in-acp-ui

## 问题

用户质疑：已经走 ACP 模式，Web 面板为何还显示旧的 LLM 供应商/模型链（opencode-go、deepseek、siliconflow 等 8 条）以及 pi 作为检索/改码/测试后端，要求完整重构、删除旧东西。

## 环境

| 项 | 值 |
|----|----|
| git commit | 5253454 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-14T23:18:02+08:00 |
| 会话 | ses_d8ae26217ffeDtqGI6e674pjo5 |

## 调查过程

- [23:18] 建档
- [23:21] 记录日志 (bash): 面板 opencode-go 显示「已停用·鉴权失败」的根因：.env 里的 zen/go API Key 已过期（401 api_key_expired），不是套餐失效；本地 opencode CLI 用自身 OAuth 凭据，与 DevFlow 直连用的 key 无关。
- [23:31] 记录证据 1 项
- [23:31] 记录终端文本快照
- [23:31] 结案

## 日志与摘录

### [bash] 2026-12-14T23:21:00+08:00 · 面板 opencode-go 显示「已停用·鉴权失败」的根因：.env 里的 zen/go API Key 已过期（401 api_key_expired），不是套餐失效；本地 opencode CLI 用自身 OAuth 凭据，与 DevFlow 直连用的 key 无关。

```
$ curl https://opencode.ai/zen/go/v1/models -H 'Authorization: Bearer sk-Fr6...' -H 'x-opencode-session: devflow-local'
models_status=401
{"error":{"type":"authentication_error","code":"api_key_expired","message":"This API key has expired. Create a new API key in OpenCode Console and replace it in your client or secret store. Signing in again will not renew this key."}}
$ curl .../chat/completions (deepseek-v4-flash, max_tokens=5)
chat_status=401
{... api_key_expired ...}
```

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

[文本快照: 重构后验证：/api/providers 已删除，health 只报 Agent 后端；真实 ACP 链路可用。](shots/001-233118.txt)

## 修复方案

LLM 层并入 ACP Agent：新增 devflow/llm_agent.py（只读 plan 会话、空临时 cwd、串行轮次），llm_client 的 invoke_json/invoke_text 改走它，保留 JSON 校验重试与 Mock 兜底；删除 config 的供应商解析/上下文窗口表/LLM_API_KEY 等配置、web 的 /api/providers* 三个端点与 health 里的供应商列表、前端兜底链面板与检测按钮、.env(.example) 里的 LLM_PROVIDERS_JSON/LLM_*、OPENCODE_BASE_URL/TOKEN，三能力路由改回 agent；check-llm/doctor/setup 文案与自检改为 Agent 口径；删除/精简 6 个供应商链相关测试。

## 复盘

两层容易混淆：LLM（澄清/制图/用例）曾是直连 HTTP，执行层才是 ACP；面板同时显示两层，看起来像旧残留。根因还有个实例级问题：.env 里 opencode-go 的 zen/go API Key 已过期（401 api_key_expired），而本地 opencode CLI 用的是自己的 OAuth 凭据——「本地有套餐」不代表 DevFlow 直连用的 Key 有效。并进 Agent 后这类 Key 过期问题整体消失。
