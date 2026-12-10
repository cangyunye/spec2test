# Proposal

## Why

DevFlow 把 OpenCode 和 Pi 的调用写死在两个 Provider 里，每个阶段单独起一次调用：检索、改码、测试设计各自维护 `session_id`，阶段之间只靠落盘产物传递上下文；OpenCode 还额外要求项目侧配置 `OPENCODE_BASE_URL` / `OPENCODE_API_TOKEN`。这套形态在真实使用中暴露三个问题：

1. **上下文断裂**：同一线程的各阶段不是同一条对话，Agent 无法引用上一阶段的推理、被驳回的原因与被采纳的方案，只能靠反复重述需求。
2. **没有人的位置**：权限请求被默认拒绝，Agent 的追问无处投递，用户只能在门禁点看到结果，无法在任务进行中介入。
3. **检查与流程脱节**：启动自检只探测 HTTP 端口或二进制是否存在，不验证登录、模型与能力；门禁只暂停图，不把用户决策反馈给 Agent。

DevFlow 本身是「从 spec 到测试到自动化的全流程约束与用户引导系统」，流程的固定性来自前置阶段必须成功才能进入后置阶段，而不是来自把每个阶段焊死在某个 Provider 上。正确形态是：**与 Agent 建立一条贯穿线程的会话，阶段作为轮次推进，Agent 的输出回灌项目状态，用户的输入回到同一条会话，所有检查建立在 ACP 会话能力上。**

## What Changes

- 新增独立发行包 `agent-hub-py`（导入名 `agent_hub`，`packages/agent-hub-py/`，MIT），以**会话**为核心：创建/恢复、多轮、交互答复、取消、关闭、事件回放。
- 删除「一次任务一次调用」的适配器模型，改为 `AgentSession`：同一会话跨阶段复用，会话标识随线程持久化，重启后恢复。
- 统一事件模型增加 `interaction_request`；权限请求与 Agent 提问必须交给人，超时按拒绝/取消处理，**不再默认拒绝后静默继续**。
- **OpenCode 只走 ACP**：删除自定义 HTTP 通道、`opencode run` 通道与 `OPENCODE_BASE_URL` / `OPENCODE_API_TOKEN`；鉴权、模型、模式、会话恢复全部来自 `opencode` 本体（`session/load`、`set_config_option`、`set_session_mode`）。
- Pi 走自有非交互模式，用 `--session-id` 复用同一会话；无法原生交互时在能力声明中如实标记并按预设策略执行。
- 权限改为项目级四态模式 `plan / scope / build / auto`（默认 `build`），由各适配器编译成 Agent 原生控制并声明强制级别；`scope` 只读上传文档、只写需求输出目录 `<输出根>/<序号>-<名称>/`，`auto` 必须显式开启。
- 不做跨 Agent 的权限插件框架：权限插件是 Agent 本体扩展，不可跨 Agent 移植；v1 只做原生配置编译，客户端文件/终端回调作为统一兜底。
- 门禁适配会话：需求确认、图种类、制图评审、环境确认、清单路由、feature 拆分、人工验收的决策作为用户轮次写回同一会话，再进入下一阶段。
- 启动与自检适配 ACP：`check-providers`、`devflow doctor`、Web 启动检查、`/api/health` 改为 ACP 握手 + 临时会话探测（登录、能力、模型）；必选 Agent 失败则中止启动，可选 Agent 自动禁用。
- DevFlow 状态模型从 `opencode_sessions: {search, code_gen, test_gen}` 改为单一 `agent_session`；Web 增加 Agent/模型选择与交互答复入口。
- **不做** ACP server 模式、完整 ACP 方法集、真实接通 Zcode/Oh-my-pi/DeepSeek Harness、MCP 桥接、结果打分。

## Capabilities

### New Capabilities

- `agent-session`: 会话与流程线程绑定、同会话多轮、输出回灌、人在环输入、阶段推进与门禁、会话交接与清理。
- `acp-client`: ACP 客户端子集——连接、会话建立与恢复、轮次与流式更新、配置项（模型/模式）、权限与提问、文件/终端回调、取消与清理。
- `agent-runtime`: 统一会话抽象、事件模型、能力声明、Agent/模型发现、健康探测，以及 ACP 与非 ACP 适配器的归一化边界。
- `agent-scheduler`: 线程级 Agent 选择、会话亲和、恢复失败重建与统一轮次结果（v1 不做跨 Agent 失败转移与熔断，见 design 决策 8）。
- `agent-permissions`: 四态权限模式、按 Agent 编译与强制级别、`scope` 路径边界、权限审计。
- `agent-library`: 独立发行包的公开 API、依赖边界、构建与外部项目导入验证，确保不依赖 DevFlow。
- `devflow-agent-integration`: DevFlow 阶段、门禁、启动自检、Web 交互与线程状态映射到新库。

### Modified Capabilities

无。项目当前尚无已归档的 OpenSpec 能力 spec。

## Impact

- 新增 `packages/agent-hub-py/`（库源码、测试、README、pyproject、LICENSE）。
- 修改根 `pyproject.toml`（uv workspace / 依赖）、`uv.lock`。
- 修改 `devflow/state.py`（`agent_session`、`pending_interactions`）、`devflow/orchestrator.py`、`devflow/nodes/provider_nodes.py` 与各门禁节点、`devflow/config.py`、`devflow/providers/*`、`devflow/doctor.py`。
- 修改 `web/server.py` 与 `web/static/`：Agent/模型选择、交互请求与答复、健康报告。
- 删除 OpenCode 自定义 HTTP 实现与其配置项；读取这两个变量的现有部署需要改为 Agent 本体登录。
- **状态迁移**：旧线程的 `opencode_sessions` 不再使用，恢复时按交接规则新建会话；旧线程仍可继续，但 Agent 上下文从头开始。
- 新增库侧单元测试、DevFlow 集成测试与一个最小外部消费示例；现有门禁与产物测试保持通过。
