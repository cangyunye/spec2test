# agent-runtime Specification

## Purpose

用统一会话抽象、事件模型、能力声明、Agent/模型发现与健康探测，屏蔽不同编码 Agent 的协议差异，使调用方对 ACP Agent 与非 ACP Agent 使用同一套多轮会话接口。

## Requirements

### Requirement: 统一会话抽象

所有 Agent 适配器 MUST 实现同一套会话接口：创建、恢复、发起轮次、答复交互、取消当前轮与关闭；调用方 MUST NOT 依赖 Agent 的具体协议。

#### Scenario: 同一接口不同 Agent

- **WHEN** 调用方分别用 ACP Agent 与非 ACP Agent 执行同一阶段
- **THEN** 两者都通过相同的会话接口接收提示、产生事件并返回结果

#### Scenario: 会话可恢复

- **WHEN** 调用方用已保存的会话标识恢复
- **THEN** 适配器按自身协议恢复上下文，或明确声明不支持并返回错误

#### Scenario: 非 ACP 能力缺失

- **WHEN** 非 ACP Agent 不支持原生交互或恢复
- **THEN** 适配器在能力声明中如实标记，并在调用时返回降级说明，不伪装支持

### Requirement: 统一事件模型

所有 Agent 适配器 MUST 输出同一组事件类型：思考、消息、工具调用、交互请求、结果与错误；事件字段 MUST 在适配器之间保持一致。

#### Scenario: ACP 思考事件

- **WHEN** ACP Agent 发送思考内容更新
- **THEN** 适配器输出 `thinking` 事件，包含会话标识、轮次标识与文本内容

#### Scenario: 工具调用事件

- **WHEN** 任意适配器观察到 Agent 开始或更新一次工具调用
- **THEN** 输出 `tool_call` 事件，包含工具标识、标题、状态与可选参数

#### Scenario: 交互请求事件

- **WHEN** Agent 需要权限或用户补充信息
- **THEN** 适配器输出 `interaction_request` 事件，包含交互标识、类型、问题与可选项，并保持轮次挂起

#### Scenario: 非 ACP 错误归一

- **WHEN** 非 ACP Agent 以非零退出码或协议错误结束
- **THEN** 适配器输出 `error` 事件，包含可分类的错误类型与原始摘要

### Requirement: 能力声明

每个 Agent MUST 声明会话能力：是否支持恢复、是否支持原生交互、是否支持模型选择、是否支持模式选择、是否可写文件；调度器 MUST 拒绝把阶段路由给缺少必要能力的 Agent。

#### Scenario: 能力匹配

- **WHEN** 阶段需要人工确认权限，而候选 Agent 支持原生交互
- **THEN** 该 Agent 可被选中执行阶段

#### Scenario: 能力不匹配

- **WHEN** 阶段需要写入项目文件，而候选 Agent 只声明只读能力
- **THEN** 调度器跳过该 Agent，并在结果中说明跳过原因

### Requirement: Agent 与模型选择

库 MUST 允许调用方按名称选择 Agent，并 MUST 允许为该 Agent 指定模型与模式；未指定时 MUST 使用该 Agent 当前默认值。

#### Scenario: 指定模型

- **WHEN** 调用方选择 OpenCode 并指定一个由该 Agent 列出的模型
- **THEN** 该会话使用该模型执行，结果中记录实际 Agent 与模型

#### Scenario: 刷新模型

- **WHEN** 调用方请求刷新某个 Agent 的模型列表
- **THEN** 库丢弃该 Agent 的缓存并重新从 Agent 本体发现，返回最新列表

#### Scenario: 模型不可用

- **WHEN** 调用方指定的模型不在该 Agent 当前可用列表中，或设置模型失败
- **THEN** 返回可分类的错误与可用模型摘要，不静默回退到默认模型

#### Scenario: 模型发现失败

- **WHEN** 适配器无法从 Agent 获取模型列表
- **THEN** 返回空列表与警告，不阻塞显式指定模型的任务

### Requirement: 凭据与配置来源

库 MUST 只通过 Agent 本体的登录状态与配置文件获取凭据；库与调用方配置 MUST NOT 包含 API key、token 或 base URL 字段。

#### Scenario: 未登录 Agent

- **WHEN** Agent 未登录导致会话创建或模型发现失败
- **THEN** 返回鉴权错误，并给出该 Agent 的登录命令提示

#### Scenario: 配置中不含凭据

- **WHEN** 检查库接受的配置模型
- **THEN** 不存在 API key、token 或 base URL 字段，凭据不会出现在事件、结果或日志中

### Requirement: 必选与可选 Agent

配置 MUST 区分必选 Agent 与可选 Agent；必选 Agent 不可用时初始化 MUST 失败，可选 Agent 不可用时 MUST 自动禁用且不阻塞初始化。

#### Scenario: 必选 Agent 缺失

- **WHEN** 配置声明的必选 Agent 找不到可执行文件、未登录或握手失败
- **THEN** 初始化返回失败，列出缺失项与修复提示

#### Scenario: 可选 Agent 缺失

- **WHEN** 可选 Agent 未安装或未配置
- **THEN** 初始化成功，该 Agent 标记为禁用，调度时不会选中

### Requirement: 健康探测

库 MUST 提供不执行真实任务的健康探测，返回每个 Agent 的可用性、版本、登录状态、会话能力与默认模型。

#### Scenario: 探测已安装 Agent

- **WHEN** 调用方请求探测某个 Agent
- **THEN** 返回可用状态、版本、二进制路径、能力声明与默认模型

#### Scenario: 探测未鉴权 Agent

- **WHEN** Agent 已安装但缺少登录或凭据
- **THEN** 返回不可用状态，原因标记为未鉴权，并给出修复提示

#### Scenario: 探测不产生副作用

- **WHEN** 调用方执行健康探测
- **THEN** 不发起真实编码任务、不修改目标项目文件；为发现模型而建立的临时会话 MUST 在探测结束后关闭

### Requirement: 适配器扩展

新增 Agent 适配器 MUST 能通过注册接入，不需要修改调度器的事件模型、配置结构或路由逻辑。

#### Scenario: 注册自定义适配器

- **WHEN** 调用方注册一个实现统一会话接口的自定义适配器
- **THEN** 调度器可以按名称选中它并正常收集事件

#### Scenario: 未知 Agent

- **WHEN** 调用方请求一个未注册的 Agent 名称
- **THEN** 库返回未知 Agent 错误，并列出已注册名称
