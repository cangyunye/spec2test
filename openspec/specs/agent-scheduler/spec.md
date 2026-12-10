# agent-scheduler Specification

## Purpose

为一个流程线程选对 Agent 并保持会话亲和：线程内始终用同一条会话推进，恢复失败时用交接上下文重建，而不是静默换 Agent 续写。

## Requirements

### Requirement: 线程级 Agent 选择

调用方 MUST 在建立会话时选定 Agent 与模型，并 MUST 在线程内保持；阶段级调用不得各自重新选型。

#### Scenario: 线程固定 Agent

- **WHEN** 线程选定 OpenCode 与某模型
- **THEN** 后续所有阶段都使用该 Agent 与会话，不因阶段不同换 Agent

#### Scenario: 显式切换

- **WHEN** 用户或调用方显式切换 Agent 或模型
- **THEN** 新选择只用于新建会话；已建立的会话继续用原 Agent，不被静默迁移

#### Scenario: 不支持的模式

- **WHEN** 请求该 Agent 无法强制的权限模式（如 Pi 的 `scope`）
- **THEN** 建立会话直接失败并说明原因，不放宽到更宽松的模式继续运行

### Requirement: 会话亲和

调度器 MUST 把同一线程的所有轮次路由到同一条会话；恢复线程时 MUST 优先恢复原会话，不得默认新建。

#### Scenario: 恢复优先

- **WHEN** 线程带着已保存的会话标识恢复
- **THEN** 调度器先尝试恢复该会话，恢复失败才用交接上下文重建

#### Scenario: 禁止拆分

- **WHEN** 同一会话已有轮次在运行
- **THEN** 后到的轮次被拒绝（`SessionBusyError`），不并行写同一条会话

### Requirement: 结果收敛

每个轮次 MUST 返回统一结果，至少包含会话标识、停止原因、事件序列与用量；失败 MUST 抛出带 Agent 名的类型化错误，而不是返回空成功结果。

#### Scenario: 成功结果

- **WHEN** 阶段被某个 Agent 成功完成
- **THEN** 返回文本、`stop_reason`、会话标识、事件序列与用量

#### Scenario: 失败结果

- **WHEN** Agent 调用失败（进程退出、provider 报错、超时）
- **THEN** 抛出带 Agent 与原因的异常，或将轮次标记为超时，不返回视为成功的空结果
