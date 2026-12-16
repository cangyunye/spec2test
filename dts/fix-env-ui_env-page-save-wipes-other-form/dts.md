---
id: "fix-env-ui_env-page-save-wipes-other-form"
domain: "fix-env-ui"
slug: "env-page-save-wipes-other-form"
title: "环境与代码源页面同时编辑环境与仓库时，只保存其中一个（如保存仓库）会清空另一个表单的未保存填写"
status: "resolved"
created: "2026-12-16T22:40:30+08:00"
resolved: "2026-12-16T22:41:19+08:00"
commit: "77006c8"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d824531b8ffe0jQZEtQdN2Rkjz"
---

# fix-env-ui_env-page-save-wipes-other-form

## 问题

环境与代码源页面同时编辑环境与仓库时，只保存其中一个（如保存仓库）会清空另一个表单的未保存填写

## 环境

| 项 | 值 |
|----|----|
| git commit | 77006c8 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-16T22:40:30+08:00 |
| 会话 | ses_d824531b8ffe0jQZEtQdN2Rkjz |

## 调查过程

- [22:40] 建档
- [22:41] 记录日志 (chat): 整体重绘未保留表单草稿
- [22:41] 记录日志 (bash): 保存任一侧均保留两侧未保存草稿
- [22:41] 结案

## 日志与摘录

### [chat] 2026-12-16T22:41:13+08:00 · 整体重绘未保留表单草稿

```
根因：renderEnvManager 每次保存/删除后整体重绘环境+仓库表单，未保存的另一侧表单 DOM 被清空。修复：loadEnvManager 重绘前快照 envEdit*/repoEdit* 字段与提示，重绘后恢复，保存/删除任一侧均保留两侧草稿。
```

### [bash] 2026-12-16T22:41:19+08:00 · 保存任一侧均保留两侧未保存草稿

```
Playwright 实服回归：填环境草稿+仓库草稿 → 点保存仓库后 envEditId/envEditName/envEditText 仍为 draft-env/未保存环境草稿/这是未保存的环境描述；再填仓库草稿 → 点保存环境后 repoEditId/repoEditDesc 仍为 draft-repo-2/仓库说明草稿；无 JS 报错。
```

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

loadEnvManager 重绘前用 snapshotEnvForm 保存 envEdit*/repoEdit* 字段值与提示文本，renderEnvManager 后 restoreEnvForm 写回；保存环境、保存仓库、删除操作触发的列表刷新都会保留两侧未保存草稿。

## 复盘

整块容器 innerHTML 重绘前先快照用户可编辑字段；环境与仓库是两个独立表单，刷新列表不应清空表单。
