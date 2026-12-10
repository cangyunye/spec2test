# agent-library Specification

## Purpose

把「多 Agent 长会话 + 人在环输入」交付为独立 Python 发布包，使 DevFlow 之外的工具项目可以安装、导入和扩展，而不被 DevFlow 的编排框架与重依赖绑定。

## Requirements

### Requirement: 发行标识与许可证

发行包 MUST 以发行名 `agent-hub-py`、导入名 `agent_hub` 发布，并 MUST 包含 MIT 许可证文件与元数据。

#### Scenario: 安装并使用导入名

- **WHEN** 调用方安装构建产物
- **THEN** 可以 `import agent_hub` 访问公开 API，且包元数据中的发行名为 `agent-hub-py`、License 为 MIT

#### Scenario: 许可证随包分发

- **WHEN** 检查 wheel 与 sdist
- **THEN** 两者都包含 MIT 许可证文本，且与 `pyproject.toml` 声明的 License 一致

### Requirement: 独立依赖边界

发行包 MUST 不导入 DevFlow，且 MUST 不把 LangGraph、LangChain、FastAPI 等编排或 Web 依赖作为必需依赖。

#### Scenario: 干净环境安装

- **WHEN** 在一个只安装发行包及其声明依赖的干净环境中导入库
- **THEN** 导入成功，且不需要安装 DevFlow

#### Scenario: 无 DevFlow 引用

- **WHEN** 检查发行包源码与构建产物
- **THEN** 不存在对 DevFlow 模块或 DevFlow 环境变量的引用

### Requirement: 公开 API

发行包 MUST 提供文档化的公开入口，覆盖配置、Agent/模型发现、会话创建与恢复、轮次与交互答复、事件订阅与自定义适配器；内部实现模块 MUST NOT 成为调用方必须依赖的接口。

#### Scenario: 外部项目调用

- **WHEN** 外部项目只使用文档化的公开入口
- **THEN** 可以完成配置、列出 Agent 与模型、建立会话、发起多轮、答复交互、读取事件与关闭会话

#### Scenario: 版本兼容

- **WHEN** 发行包发布新的次版本
- **THEN** 已文档化的公开入口保持向后兼容，破坏性变更只在主版本发生

### Requirement: 会话与交互 API

发行包 MUST 提供会话级 API，使调用方可以把同一会话贯穿多个阶段，并能接收和答复权限请求与 Agent 提问。

#### Scenario: 多轮会话

- **WHEN** 调用方用同一会话连续发起多个轮次
- **THEN** 后续轮次可以引用前序上下文，结果中包含会话标识与轮次标识

#### Scenario: 交互回调

- **WHEN** Agent 发起权限请求或提问
- **THEN** 库通过调用方提供的回调或异步交互对象交付请求，并把调用方的答复回送 Agent

#### Scenario: 事件订阅

- **WHEN** 调用方订阅事件
- **THEN** 可以按到达顺序收到思考、消息、工具调用、交互请求、结果与错误

#### Scenario: 事件落盘

- **WHEN** 调用方启用 transcript
- **THEN** 库把事件按会话与轮次写入文件，并提供读取/回放入口

### Requirement: Agent 与模型发现

发行包 MUST 提供「列出可用 Agent」与「列出某 Agent 可用模型」的公开 API，MUST NOT 在库内硬编码模型清单。

#### Scenario: 列出 Agent

- **WHEN** 调用方请求列出 Agent
- **THEN** 返回每个已注册 Agent 的名称、可用性、版本、能力与不可用原因（若不可用）

#### Scenario: 列出模型

- **WHEN** 调用方请求列出某个可用 Agent 的模型
- **THEN** 返回该 Agent 当前可选的模型标识与显示名，并标记默认模型；结果来自 Agent 本体

#### Scenario: 未登录

- **WHEN** Agent 已安装但未登录，导致无法获取模型
- **THEN** 返回鉴权错误并给出对应 Agent 的登录提示，不返回伪造的模型列表

### Requirement: 构建与安装验证

发行包 MUST 能构建 wheel 与 sdist，并在全新虚拟环境中安装后通过最小烟测。

#### Scenario: 构建成功

- **WHEN** 在仓库中执行标准构建命令
- **THEN** 生成 wheel 与 sdist，且构建过程无错误

#### Scenario: wheel 安装烟测

- **WHEN** 在全新虚拟环境安装构建出的 wheel 并运行最小示例
- **THEN** 示例完成导入、配置一个假 Agent、建立会话、执行两轮并答复一次交互

### Requirement: 外部消费示例

发行包 MUST 附带一个可运行的外部消费示例，展示不依赖 DevFlow 的会话、模型选择与交互答复方式。

#### Scenario: 示例可运行

- **WHEN** 在安装发行包的环境中运行示例
- **THEN** 示例选择 Agent 与模型、建立会话、完成多轮任务、处理一次交互请求并打印事件

### Requirement: 配置与密钥边界

发行包 MUST 只读取调用方显式传入的配置或其自身命名空间（`AGENT_HUB_*`）的配置，MUST NOT 读取 DevFlow 专属环境变量，MUST NOT 要求调用方提供 API key 或 base URL。

#### Scenario: 无 DevFlow 环境

- **WHEN** 环境中不存在任何 DevFlow 变量，但提供了库自身的配置
- **THEN** 库正常初始化并执行任务

#### Scenario: 凭据由 Agent 本体管理

- **WHEN** 调用方配置了一个 Agent 及其模型
- **THEN** 库使用该 Agent 自己的登录状态与凭据执行任务，不读取、不保存、不转发 API key 或 base URL

#### Scenario: 缺少必选配置

- **WHEN** 调用方未提供必选 Agent 配置
- **THEN** 库返回配置错误，说明缺失字段与最小示例，不静默降级
