---
id: "fix-tasks_delete-task-count-not-decreasing"
domain: "fix-tasks"
slug: "delete-task-count-not-decreasing"
title: "任务页点击删除后提示已删除任务,但任务列表/计数没有实际减少(仍为50个任务)"
status: "resolved"
created: "2026-12-17T22:15:27+08:00"
resolved: "2026-12-17T22:17:19+08:00"
commit: "95f0a8c"
branch: "main"
platform: "darwin"
session: "ses_d7ba47c7dffeyvV8MZRgibYeXq"
---

# fix-tasks_delete-task-count-not-decreasing

## 问题

任务页点击删除后提示已删除任务,但任务列表/计数没有实际减少(仍为50个任务)

## 环境

| 项 | 值 |
|----|----|
| git commit | 95f0a8c |
| 分支 | main |
| 平台 | darwin |
| 建档时间 | 2026-12-17T22:15:27+08:00 |
| 会话 | ses_d7ba47c7dffeyvV8MZRgibYeXq |

## 调查过程

- [22:15] 建档
- [22:17] 记录日志 (chat): 定位到 list_sessions 的 50 条截断
- [22:17] 记录日志 (bash): 删除后总数下降且条目从列表消失
- [22:17] 结案

## 日志与摘录

### [chat] 2026-12-17T22:17:19+08:00 · 定位到 list_sessions 的 50 条截断

```
根本原因: checkpoints.db 实际有 458 个 thread, /api/sessions 只返回 rows[:50], 前端把 data.length 当总数显示为「共 50 个任务」。删除确实删除了 checkpoint/writes, 但更早的第 51 个会补位, 页面永远显示 50, 且 50 名之外的旧任务无法在 UI 删除。
```

### [bash] 2026-12-17T22:17:19+08:00 · 删除后总数下降且条目从列表消失

```
before 458 / after create 459 True / after delete 458 False; pytest tests/test_web_sessions.py 11 passed
```

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

web/server.py list_sessions 去掉 rows[:50] 截断, 返回全部会话(实测 458 条查询+组装约 0.06s); 前端「共 N 个任务」随真实总数变化, 删除条目不再被旧任务补位。

## 复盘

接口做隐式条数上限时, 前端不要把返回数组长度当作总数; 要么返回 total, 要么明确标注仅展示最近 N 条。
