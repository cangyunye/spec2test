---
id: "feat-workbench_new-task-env-business-preselect"
domain: "feat-workbench"
slug: "new-task-env-business-preselect"
title: "工作台新建任务时应提供环境选择与用例库业务类型选择，避免后续用例生成缺乏指导、只靠自主判断"
status: "resolved"
created: "2026-12-16T19:47:08+08:00"
resolved: "2026-12-16T19:47:16+08:00"
commit: "77006c8"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d8157806affe0P1gijXHWvaF9G"
---

# feat-workbench_new-task-env-business-preselect

## 问题

工作台新建任务时应提供环境选择与用例库业务类型选择，避免后续用例生成缺乏指导、只靠自主判断

## 环境

| 项 | 值 |
|----|----|
| git commit | 77006c8 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-16T19:47:08+08:00 |
| 会话 | ses_d8157806affe0P1gijXHWvaF9G |

## 调查过程

- [19:47] 建档
- [19:47] 结案

## 日志与摘录

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

前端在 composer 上方新增 newTaskSetup 前置选择条（无会话时显示）：部署环境下拉（复用 fEnvironment，从 cfgPop 移出到显眼位置）与业务类型下拉（fBusiness，读取 /api/library 树填充业务/子业务，默认“自动判断”）。createAndStart 发送 environment_id 与 checklist_businesses；服务端 CreateSession 校验 rel_dir 并写入 state.checklist_selected；checklist_route_match 在显式选择时跳过 LLM 路由直接 load_checklists，无选择时保持原有 AI 路由。新增单测覆盖显式选择/无清单/会话参数校验。

## 复盘

环境选择原本藏在 ⚙ 配置弹层里难以发现；业务类型此前只存在自动 LLM 路由，没有前置选择入口。显式选择应绕过自动路由但保留自动判断分支。
