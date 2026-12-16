---
id: "feat-assets_case-lib-row-not-clickable"
domain: "feat-assets"
slug: "case-lib-row-not-clickable"
title: "测试资产的清单库和用例库能否点击查看"
status: "resolved"
created: "2026-12-16T19:42:20+08:00"
resolved: "2026-12-16T19:43:14+08:00"
commit: "77006c8"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d8157806affe0P1gijXHWvaF9G"
---

# feat-assets_case-lib-row-not-clickable

## 问题

测试资产的清单库和用例库能否点击查看

## 环境

| 项 | 值 |
|----|----|
| git commit | 77006c8 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-16T19:42:20+08:00 |
| 会话 | ses_d8157806affe0P1gijXHWvaF9G |

## 调查过程

- [19:42] 建档
- [19:43] 结案

## 日志与摘录

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

清单库业务行原本即可点击打开详情模态；用例库行改为 div 并绑定 openLibraryCaseDetail，复用 caseDetailModal 只读展示层级/优先级/类型/模块/前置条件/步骤/预期/数据要求/设计依据，隐藏采纳与删除按钮；勾选框 click 停止冒泡以保留勾选沉淀。node --check 通过，未做浏览器 E2E。

## 复盘

用例库行原是 <label>+checkbox，点击即勾选无详情入口；复用时需区分会话详情（可采纳/删除）与库详情（只读）。
