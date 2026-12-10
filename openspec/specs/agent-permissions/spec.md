# agent-permissions Specification

## Purpose

在项目层定义统一的权限模式（Auto / Scope / Build / Plan），由每个 Agent 适配器编译成该 Agent 原生的权限控制，并如实声明能强制到什么程度；Scope 模式把读写限制在「上传文档 + 输出目录」内。

## Requirements

### Requirement: 权限模式

库 MUST 提供四种会话级权限模式，模式 MUST 随会话持久化并可在会话中切换：

- `plan`：只读，不允许写入与执行。
- `scope`：可读上传文档与输出目录，只允许写输出目录，禁止网络与外部目录。
- `build`：可读写项目，写入与执行按策略请求确认。
- `auto`：全自动，只有显式拒绝规则生效，不产生交互请求。

默认模式 MUST NOT 是 `auto`。

#### Scenario: 默认模式

- **WHEN** 调用方未指定权限模式
- **THEN** 会话使用 `build`，并在自检或界面中显示当前模式

#### Scenario: 切换模式

- **WHEN** 调用方在同一会话切换到另一模式
- **THEN** 适配器应用新规则，后续轮次按新模式裁决；无法热切换时返回明确错误并提示重建会话

#### Scenario: Auto 需显式开启

- **WHEN** 调用方选择 `auto`
- **THEN** 必须显式传入该模式，库不因缺省或回退自动进入 `auto`

### Requirement: 权限编译与强制级别

适配器 MUST 把权限模式编译为该 Agent 的原生控制，并 MUST 声明每个模式的强制级别：`enforced`（Agent 侧真实拒绝）、`advisory`（仅客户端回调把关）、`unsupported`（无法保证）。

#### Scenario: Pi 编译

- **WHEN** 使用 Pi 与 `plan` 模式
- **THEN** 适配器传只读工具白名单（`read,glob,grep,list`），实测写入与执行均不可达
- **AND** `scope` 因无法限定可写目录被声明为 `unsupported`，请求时直接报错而不是放宽

#### Scenario: OpenCode 编译

- **WHEN** 使用 OpenCode 与 `scope` 模式
- **THEN** 适配器设置只写输出目录的 `edit` 规则、拒绝外部目录与网络，并用 `plan`/`build` 模式配合

#### Scenario: 不支持的组合

- **WHEN** Agent 无法强制 `scope`（例如只有工具白名单）
- **THEN** 适配器标记为 `unsupported` 或 `advisory`，在自检与界面中说明，不宣称已隔离

#### Scenario: 客户端回调兜底

- **WHEN** Agent 通过客户端文件/终端回调访问资源
- **THEN** 库按当前模式裁决，越界请求直接拒绝并记录

### Requirement: 能力探测

健康探测 MUST 报告每个 Agent 对四种模式的支持级别与限制，供启动检查和模式选择使用。

#### Scenario: 探测输出

- **WHEN** 调用方执行健康探测
- **THEN** 返回每个 Agent 的模式矩阵、强制级别与不可用原因

#### Scenario: 选择不可用模式

- **WHEN** 调用方为某 Agent 选择其不支持的强制级别模式
- **THEN** 返回明确错误或降级提示，不静默按更宽松模式运行

### Requirement: Scope 的路径边界

`scope` 模式 MUST 由调用方提供允许读的文档路径与允许读写的输出目录；库 MUST 规范化真实路径，拒绝符号链接逃逸、相对路径越界与外部目录访问。

#### Scenario: 写入输出目录

- **WHEN** Agent 写入输出目录内的文件
- **THEN** 允许写入并记录路径

#### Scenario: 写入项目源码

- **WHEN** `scope` 模式下 Agent 尝试写输出目录之外的路径
- **THEN** 拒绝并返回越界错误，不执行写入

#### Scenario: 符号链接逃逸

- **WHEN** 输出目录内存在指向外部的符号链接，Agent 尝试通过它写入
- **THEN** 按真实路径判定为越界并拒绝

#### Scenario: 文档只读

- **WHEN** `scope` 模式下 Agent 尝试修改上传文档
- **THEN** 拒绝写入，读取仍允许

### Requirement: 权限审计

每次裁决 MUST 记录模式、动作、资源、结果、来源（策略 / 用户 / Agent 未请求）与会话标识，并可从 transcript 或独立审计文件读取。

#### Scenario: 自动允许

- **WHEN** 规则直接允许某次操作
- **THEN** 记录 `source=policy` 与命中的规则

#### Scenario: 人工裁决

- **WHEN** 用户在交互中允许或拒绝
- **THEN** 记录 `source=user` 与所选选项

#### Scenario: Agent 未请求

- **WHEN** Agent 直接执行了本应确认的操作
- **THEN** 记录 `source=agent_unrequested`，供事后审查
