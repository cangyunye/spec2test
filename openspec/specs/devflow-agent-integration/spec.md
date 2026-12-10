# devflow-agent-integration Specification

## Purpose

让 DevFlow 从「每阶段调一次 Provider」变成「一个线程一条 Agent 会话」：阶段在同一会话中推进，Agent 输出回灌项目状态，人的输入回到会话，门禁与启动自检都建立在 ACP 会话能力上。

## Requirements

### Requirement: 线程会话绑定

DevFlow 的每个流程线程 MUST 绑定一条 Agent 会话，并 MUST 把 Agent、会话标识、工作目录、模型、模式与 transcript 路径写入线程状态；MUST NOT 再按子系统分别保存会话标识。

#### Scenario: 首次建立

- **WHEN** 线程第一次需要 Agent
- **THEN** DevFlow 创建会话并把标识写入线程状态，后续阶段复用

#### Scenario: 断点恢复

- **WHEN** 用户恢复一个已有线程
- **THEN** DevFlow 用已保存的会话标识重新连接，恢复失败时按交接规则新建并记录原因

#### Scenario: 旧线程迁移

- **WHEN** 恢复的旧线程只有旧的子系统会话字段
- **THEN** DevFlow 新建一条会话，用现有需求与产物生成交接摘要，并清除旧字段

#### Scenario: 会话不匹配

- **WHEN** 保存的工作目录或 Agent 与当前配置不一致
- **THEN** 恢复被拒绝，返回原因并提示新建会话或改回配置

### Requirement: 阶段即会话轮次

代码检索、制图、代码修改、测试设计与自动化脚本 MUST 作为同一会话的不同轮次执行；阶段重试 MUST 追加反馈到同一会话。

#### Scenario: 阶段复用上下文

- **WHEN** 线程从澄清进入检索、再进入测试设计
- **THEN** 后一阶段可引用此前阶段在同一会话中的结论与文件变更

#### Scenario: 阶段重试

- **WHEN** 某阶段产物校验失败
- **THEN** DevFlow 在同一会话追加失败原因与修正要求，不新建会话

#### Scenario: 结果归属

- **WHEN** 阶段完成
- **THEN** 结果中带有实际 Agent、模型、会话标识与轮次标识，可在界面与日志中追溯

### Requirement: 结构化产物与前置条件

每个 Agent 阶段 MUST 产出可校验的结构化结果；校验不通过时 MUST NOT 推进到后一阶段。前置阶段未成功时 MUST NOT 启动后置阶段。

#### Scenario: 产物校验失败

- **WHEN** 阶段输出缺少必填字段或格式不合法
- **THEN** 阶段标记失败并重试同一会话，后置阶段不执行

#### Scenario: 前置未成功

- **WHEN** 需求未确认、环境未确认或制图未通过
- **THEN** 对应后置阶段被阻塞，返回阻塞原因

#### Scenario: 文件变更

- **WHEN** Agent 在改码阶段修改了项目文件
- **THEN** DevFlow 以实际 diff 与 lint 结果为准生成变更集，不依赖 Agent 自述

### Requirement: 门禁回灌会话

需求确认、图种类、制图评审、环境确认、清单路由、feature 拆分与人工验收的决策 MUST 作为用户轮次写入同一会话，之后才允许进入下一阶段。

#### Scenario: 门禁通过

- **WHEN** 用户确认某阶段产物
- **THEN** 确认结论写入会话，下一阶段提示在同一会话中发出

#### Scenario: 门禁驳回

- **WHEN** 用户驳回并填写意见
- **THEN** 意见写入会话并触发同一会话的重做轮次

#### Scenario: 门禁挂起

- **WHEN** LangGraph 因门禁中断
- **THEN** 会话保持存活或可恢复，等待用户决策，不因挂起被关闭或丢弃

### Requirement: 人在环输入桥接

Agent 的权限请求与提问 MUST 通过事件总线推送到 Web 与 CLI，等待用户答复；无人处理时 MUST 按拒绝/取消处理并记录，MUST NOT 静默放行。

#### Scenario: 权限请求

- **WHEN** Agent 请求写入、执行或访问工作目录外路径
- **THEN** 界面显示请求与选项，用户选择后答复回送同一会话，轮次继续

#### Scenario: Agent 提问

- **WHEN** Agent 在阶段中请求补充信息
- **THEN** 问题与候选答案推送到界面，答复作为该轮后续输入

#### Scenario: 超时

- **WHEN** 交互请求超时无人处理
- **THEN** 权限拒绝、提问取消，界面显示超时说明，阶段继续或按 Agent 行为失败

#### Scenario: 不支持交互的 Agent

- **WHEN** 当前 Agent 未声明原生交互能力
- **THEN** 阶段按预设只读/写入策略执行，并明确提示「本 Agent 无法接受人工输入」

#### Scenario: 权限策略按阶段设置

- **WHEN** 阶段需要只读审查或需要逐次确认写入
- **THEN** DevFlow 为 OpenCode 设置 `plan` 模式或 `permission.*=ask`（Agent 本体配置），使 Agent 主动请求权限

#### Scenario: 自动执行兜底

- **WHEN** Agent 未请求权限直接写入
- **THEN** DevFlow 不宣称已获确认，仍以 `apply_code` 的 diff、lint 与人工验收门禁作为审查点

### Requirement: Agent 与模型选择

DevFlow MUST 允许为线程选择 Agent、模型与模式，并 MUST 通过 Agent 本体发现可选值；切换 Agent 或模型 MUST 触发会话交接。

#### Scenario: 选择模型

- **WHEN** 用户为线程选择 OpenCode 的某个模型
- **THEN** 该选择写入线程状态并应用到会话，结果记录实际模型

#### Scenario: 切换 Agent

- **WHEN** 用户把线程从 OpenCode 切到 Pi
- **THEN** 旧会话停止，新会话以交接摘要开始，并提示上下文已交接

#### Scenario: 模型不可用

- **WHEN** 配置的模型在当前 Agent 上不可用
- **THEN** 自检与选择界面标记失败并列出可用模型，不静默回退默认模型

### Requirement: 启动与自检

`check-providers`、`devflow doctor`、Web 启动检查与 `/api/health` MUST 通过 ACP 探测报告 Agent 的安装、版本、登录、能力与模型状态。启用启动自检（`DEVFLOW_STARTUP_AGENT_CHECK=1`）时，必选 Agent 不可用 MUST 导致启动失败；未启用时 MUST 至少可经 `doctor` / `POST /api/agents/check` 主动复核，可选 Agent 不可用 MUST 标记为禁用而非静默使用。

#### Scenario: 启动前探测

- **WHEN** 启动 Web 服务或执行启动命令
- **THEN** 对必选 Agent 执行 ACP 握手与临时会话探测，失败则中止启动并给出登录/安装提示

#### Scenario: 可选 Agent

- **WHEN** 可选 Agent 未安装或未登录
- **THEN** 启动继续，该 Agent 标记为禁用并从选择列表移除

#### Scenario: 健康报告

- **WHEN** 调用 `/api/health` 或 `check-providers`
- **THEN** 返回每个 Agent 的可用性、版本、登录状态、能力与默认模型，以及当前线程选择的 Agent 与模型

#### Scenario: 环境预检

- **WHEN** 环境预检发现目标环境不满足条件
- **THEN** 环境门禁阻塞后置阶段，预检结论作为上下文注入同一会话

#### Scenario: HTTP 配置提示

- **WHEN** 环境中仍存在 `OPENCODE_BASE_URL` 或 `OPENCODE_API_TOKEN`
- **THEN** 自检输出迁移提示，说明这两个变量已不再生效

### Requirement: OpenCode ACP 接入

DevFlow 的 OpenCode Agent MUST 只通过 ACP 调用并复用同一会话；MUST NOT 保留自定义 HTTP 或 `opencode run` 调用通道。

#### Scenario: ACP 轮次成功

- **WHEN** OpenCode ACP 可用且轮次完成
- **THEN** DevFlow 返回与现有结构一致的检索、修改或测试设计结果

#### Scenario: ACP 不可用

- **WHEN** OpenCode 不支持 ACP 或 ACP 启动失败
- **THEN** 返回可分类的不可用错误，并按现有 fallback 规则处理

#### Scenario: 无 HTTP 回退

- **WHEN** ACP 调用失败
- **THEN** DevFlow 不尝试任何 HTTP 或 `opencode run` 回退路径

### Requirement: Pi 原生接入

DevFlow 的 Pi Agent MUST 通过 Pi 自有非交互模式调用，并用 `--session-id` 复用同一会话；交互能力缺失时 MUST 如实声明并按预设策略执行。

#### Scenario: Pi 会话复用

- **WHEN** 线程后续阶段再次调用 Pi
- **THEN** 使用同一 `--session-id`，Agent 可引用此前上下文

#### Scenario: Pi 输出归一

- **WHEN** Pi 以 JSON 模式返回轮次结果
- **THEN** DevFlow 将其转换为统一事件，并生成现有结构的测试报告或变更集

#### Scenario: Pi 未安装

- **WHEN** Pi 可执行文件不存在
- **THEN** 返回不可重试的未安装错误，触发上层 fallback

### Requirement: 产物与门禁不变

改造后测试设计、代码变更与测试报告的结构 MUST 与改造前一致；门禁节点、暂停/恢复方式与通知渠道 MUST 保持不变。

#### Scenario: 测试设计产物一致

- **WHEN** 使用 OpenCode 或 Pi 生成测试设计
- **THEN** 产出仍包含功能点、用例列表、覆盖自检与运行摘要，字段结构与改造前兼容

#### Scenario: 门禁流程不变

- **WHEN** 任务进入需求、制图、环境、清单或人工验收门禁
- **THEN** 挂起、推进与回退行为与改造前一致，仅增加会话回灌
