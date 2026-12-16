---
id: "fix-doc-ui_doc-drawer-header-wrap-fullscreen"
domain: "fix-doc-ui"
slug: "doc-drawer-header-wrap-fullscreen"
title: "会话右侧交付文档抽屉标题/下载按钮文字换行，需要下载按钮改成 SVG 图标并支持全屏查看"
status: "resolved"
created: "2026-12-16T22:56:50+08:00"
resolved: "2026-12-16T22:58:34+08:00"
commit: "77006c8"
branch: "feat/multi-agent-protocol"
platform: "darwin"
session: "ses_d824531b8ffe0jQZEtQdN2Rkjz"
---

# fix-doc-ui_doc-drawer-header-wrap-fullscreen

## 问题

会话右侧交付文档抽屉标题/下载按钮文字换行，需要下载按钮改成 SVG 图标并支持全屏查看

## 环境

| 项 | 值 |
|----|----|
| git commit | 77006c8 |
| 分支 | feat/multi-agent-protocol |
| 平台 | darwin |
| 建档时间 | 2026-12-16T22:56:50+08:00 |
| 会话 | ses_d824531b8ffe0jQZEtQdN2Rkjz |

## 调查过程

- [22:56] 建档
- [22:58] 记录日志 (bash): 图标按钮与全屏切换验证通过
- [22:58] 结案

## 日志与摘录

### [bash] 2026-12-16T22:58:34+08:00 · 图标按钮与全屏切换验证通过

```
Playwright 600px 视口：抽屉宽度 576px；标题高度 21.4px 不换行；下载按钮无文字、含 SVG、30x30；全屏按钮切换后宽度 600px，再点恢复；下载触发 SUMMARY-w-3b0c034d.md；无 JS 报错。
```

## 测试场景与 E2E 用例

| # | 用例 | 步骤 | 预期 | 结果 |
|---|------|------|------|------|

## 证据截图

## 修复方案

交付文档抽屉下载按钮改为 SVG 图标按钮，新增全屏/退出全屏图标按钮（fullscreen 类宽 100vw、正文限宽居中）；标题与副标题加 nowrap/ellipsis、按钮固定不收缩；修正 .lib-drawer.doc-drawer 同权宽度选择器使常规抽屉按 760px/96vw 展示。

## 复盘

复用组件类写宽度时注意 CSS 加载顺序与选择器优先级；工具条按钮优先用固定尺寸图标按钮，避免窄抽屉中文字换行。
