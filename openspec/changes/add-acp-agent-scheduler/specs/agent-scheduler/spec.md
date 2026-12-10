# Spec Delta

## Purpose

为一个流程线程选对 Agent 并保持会话亲和：线程内始终用同一条会话推进，失败时才按规则转移，并在转移时保留上下文。

## ADDED Requirements

### Requirement: 线程级 Agent 选择

调度器 MUST 在流程线程建立时选定一个 Agent 与模型，并 MUST 保持到线程结束或显式切换；阶段级调用不得各自重新选型。

#### Scenario: 线程固定 Agent

- **WHEN** 线程选定 OpenCode 与某模型
- **THEN** 后续所有阶段都使用该 Agent 与会话，不因阶段不同换 Agent

#### Scenario: 显式切换

- **WHEN** 用户或调用方显式切换 Agent 或模型
- **THEN** 调度器按交接规则建立新会话，并记录切换原因

### Requirement: 会话亲和

调度器 MUST 把同一线程的所有轮次路由到同一条会话；恢复线程时 MUST 优先恢复原会话，不得默认新建。

#### Scenario: 恢复优先

- **WHEN** 线程带着已保存的会话标识恢复
- **THEN** 调度器先尝试恢复该会话，恢复失败才走交接重建

#### Scenario: 禁止拆分

- **WHEN** 同一线程的两个阶段同时请求调度
- **THEN** 调度器串行化到同一会话，或拒绝后到请求

### Requirement: 失败转移与交接

首选 Agent 遇到可重试失败时，调度器 MUST 按配置顺序尝试下一个 Agent，并用交接上下文建立新会话；不可重试错误 MUST 终止并返回原因。

#### Scenario: 可重试失败

- **WHEN** 首选 Agent 超时或崩溃
- **THEN** 调度器生成交接上下文，选择下一个 Agent 建立会话，并在结果中记录首次失败原因

#### Scenario: 不可重试错误

- **WHEN** 候选 Agent 返回配置错误或协议不兼容
- **THEN** 调度器停止转移，返回该错误，不继续消耗后续 Agent

#### Scenario: 全部候选失败

- **WHEN** 所有候选 Agent 均失败
- **THEN** 返回聚合错误，包含每个候选的错误分类、耗时与会话标识

### Requirement: 每 Agent 隔离

每个 Agent MUST 拥有独立的并发上限、超时与熔断状态；一个 Agent 的故障 MUST NOT 阻塞其他 Agent。

#### Scenario: 并发上限

- **WHEN** 同一 Agent 的并发会话达到配置上限
- **THEN** 新会话等待或被拒绝，其他 Agent 不受影响

#### Scenario: 熔断打开

- **WHEN** 某 Agent 连续失败达到阈值
- **THEN** 该 Agent 进入熔断状态，后续线程直接跳过；其他 Agent 继续可用

#### Scenario: 熔断恢复

- **WHEN** 熔断冷却期结束且探测任务成功
- **THEN** 该 Agent 恢复可调度状态

### Requirement: 结果收敛

调度器 MUST 为每个阶段轮次返回统一结果，至少包含实际 Agent、模型、会话标识、轮次标识、耗时、事件序列、成功状态与错误分类。

#### Scenario: 成功结果

- **WHEN** 阶段被某个 Agent 成功完成
- **THEN** 返回成功状态、Agent、模型、会话与轮次标识、耗时与完整事件序列

#### Scenario: 失败结果

- **WHEN** 阶段最终失败
- **THEN** 返回失败状态、错误分类、最后一次错误摘要与已尝试的 Agent 列表

#### Scenario: 会话级汇总

- **WHEN** 线程结束
- **THEN** 调度器可返回该线程的会话摘要：轮次数量、各阶段状态、交互次数与交接次数
