---
id: "feat-assets_case-library-selected-download"
domain: "feat-assets"
slug: "case-library-selected-download"
title: "用例库缺少勾选用例并下载为 CSV/Markdown/JSON 的功能；且需明确重新导入时覆盖旧用例的唯一字段"
status: "resolved"
created: "2026-12-16T22:12:05+08:00"
resolved: "2026-12-16T22:12:31+08:00"
commit: "77006c8"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d8157806affe0P1gijXHWvaF9G"
---

# feat-assets_case-library-selected-download

## 问题

用例库缺少勾选用例并下载为 CSV/Markdown/JSON 的功能；且需明确重新导入时覆盖旧用例的唯一字段

## 环境

| 项 | 值 |
|----|----|
| git commit | 77006c8 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-16T22:12:05+08:00 |
| 会话 | ses_d8157806affe0P1gijXHWvaF9G |

## 调查过程

- [22:12] 建档
- [22:12] 结案

## 日志与摘录

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

用例库列表顶部新增下载条：全选/已选计数 + ↓ CSV / ↓ Markdown / ↓ JSON；按勾选记录导出，CSV 追加 thread_id 列，JSON 保留完整记录（含 thread_id），Markdown 为阅读版。后端 _CSV_HEADER_MAP 识别 thread_id/来源会话；import_cases_file 按记录 thread_id 分组回原来源，以 (thread_id, case_id) 复合键覆盖，未带 thread_id 的外部文件仍按 label 新建来源。新增单测验证 CSV/JSON 覆盖与来源隔离，27 项相关测试通过。

## 复盘

case_id 只在单来源内唯一（各会话都有 TC-001），全局唯一键必须是 (thread_id, case_id)；导出必须携带 thread_id 才能无损回灌覆盖。
