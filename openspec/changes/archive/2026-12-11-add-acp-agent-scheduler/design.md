# Design

## Context

当前实现（`devflow/providers/opencode.py`、`pi.py`）与流程约束：

- 节点通过 `CodeSearchProvider` / `CodeEditProvider` / `TestGenProvider` 调 Provider，每次调用独立执行，`session_id` 按子系统存在 `state.opencode_sessions = {search, code_gen, test_gen}`（`devflow/state.py:170-173`，读写点 `devflow/nodes/provider_nodes.py:111/262/439`）。
- 流程是固定 LangGraph（`devflow/orchestrator.py:486-723`），门禁用 `interrupt()`：需求确认、图种类、制图评审、环境确认、清单路由、feature 拆分、人工验收。Web 用 `GET /api/sessions/{tid}/events`（SSE）推事件，`POST /api/sessions/{tid}/gates` 恢复。
- 启动/自检：`check-providers` 只做 HTTP GET 或 `which`（`devflow/providers/check.py:66-117`）；Web 启动只打印 `first_run_notice`；`/api/health` 只报 LLM 与 checkpoint。
- 本机实测 OpenCode ACP 2.5.1：`loadSession: true`、`session/new` 返回 `configOptions`（`id=model`、`mode`）、`session/set_config_option` 与 `session/set_mode` 可用、`session/options` 不存在。
- 实测（模型 `opencode-go/deepseek-v4.1-flash`）：同会话两轮能保留上下文；`session/load` 可恢复并回放历史；`plan` 模式直接拒绝写入（不产生 tool_call）；`build` 模式**默认直接写入且不发送 `request_permission`**；仅当 `OPENCODE_CONFIG_CONTENT={"permission":{"edit":"ask"}}` 时才发送 `allow_once / allow_always / reject_once`。
- 实测事件类型还包括 `available_commands_update`、`session_info_update`、`usage_update`、`config_option_update`、`user_message_chunk`，需要映射或忽略。
- Pi 支持 `--session-id <id>` 复用/续写会话、`--mode rpc` 双向模式、`pi auth check --json`。
- 实测 Pi 1.9.0：模型 id 在其目录里是 `provider/model`，但 `--model provider/model` 会被模糊匹配命中同名模型并报 `ambiguous`，必须拆成 `--provider P --model M`；`--list-models` 是定宽表格（首列 provider、次列 model），不是 `provider/model` 列表。
- 实测 Pi 1.9.0：provider 调用失败（401 等）**进程仍 exit 0**，只在 JSON 事件里给 `stopReason=error` + `errorMessage`；不检查会当成"成功的空回复"。
- 实测 Pi 1.9.0：`pi auth check` 返回 `ready` 只证明凭据存在，不证明有效（曾遇到两份过期 key 仍报 ready）。真实可用性只能靠一次试跑验证。
- 实测 Pi 1.9.0（`opencode-go/deepseek-v4.1-flash`）：两轮上下文保持、`close`→`resume` 复用同一 `--session-id` 且上下文仍在、build 模式工具写入成功、`plan` 白名单下拒写、结构化 JSON 可解析。
- Pi `--mode rpc` 是文档化的 JSONL 协议（`prompt`/`get_state`/`set_model` 命令 + `message_update`/`turn_end`/`agent_settled` 事件），可做流式多轮；但命令集里**没有权限/审批命令**，所以交互能力仍只能是 `advisory`，v1 不引入 RPC 适配。
- 官方 SDK `agent-client-protocol` 1.1.0：`spawn_agent_process`、`ClientSideConnection`、`load_session`、`set_config_option`、`set_session_mode`、权限与 elicitation schema。

## Goals / Non-Goals

**Goals:**

- 一个流程线程一条 Agent 会话，阶段是轮次；Agent 能看到前面所有阶段的结论、驳回意见与文件变更。
- Agent 的输出结构化后回灌项目状态；用户的答复与门禁决策回到同一会话。
- 权限请求与 Agent 提问成为一等交互，超时按拒绝/取消处理，不静默放行。
- 启动、自检、健康检查以 ACP 握手 + 临时会话为准：能验证登录、能力与模型。
- 库独立可发布；DevFlow 的产物结构与门禁节点不变。

**Non-Goals:**

- 不做 ACP server；不覆盖 ACP 全部方法。
- 不做多 Agent 并行双跑（与「同一会话」冲突；仅保留线程级 fallback）。
- 不代理模型、不保存凭据、不做 MCP 桥接。
- 不在本期真实接通 Zcode / Oh-my-pi / DeepSeek Harness。

## Decisions

### 1. 会话是核心对象，不是任务的附属品

**选择**：库公开 `AgentSession`：

```python
session = await hub.open_session(agent="opencode", cwd=..., model=..., mode=...)
session = await hub.resume_session(agent="opencode", session_id=..., cwd=...)

async for event in session.turn(prompt, attachments=[...]):
    if event.type == "interaction_request":
        await session.respond(event.id, answer)
```

`turn()` 是阻塞式多轮：一轮结束才允许下一轮；交互请求在轮内挂起，答复后继续同一轮。

**理由**：DevFlow 的每个阶段都需要上一阶段的上下文；一次性调用会逼着项目用 prompt 重述历史。会话是唯一能同时表达「上下文延续」「人在环」「取消与恢复」的抽象。

**替代方案**：保留四个独立 Provider 方法，只共享 `session_id`。拒绝原因：无法表达轮内交互与并发约束，也无法保证阶段顺序。

### 2. 线程绑定、状态字段与迁移

**选择**：`GlobalState` 用单一字段替换 `opencode_sessions`：

```python
class AgentSessionRef(TypedDict, total=False):
    agent: str
    session_id: str
    cwd: str
    model: str | None
    mode: str | None
    transcript: str | None
    status: Literal["active", "detached", "closed"]
    handoff_from: str | None
```

- 首次使用 Agent 时创建并写入状态；每次 `turn` 后更新 `mode`/`model` 与 transcript 路径。
- 恢复线程：先 `resume_session`；失败则用状态生成交接摘要新建会话，`handoff_from` 记录旧标识。
- 旧线程没有该字段：新建会话 + 交接摘要，忽略并清理 `opencode_sessions`。
- 工作目录或 Agent 与记录不一致：拒绝恢复，返回明确错误（避免在错误仓库里续写上下文）。

**理由**：状态是单黑板（`GlobalState`），会话引用必须和产物一起被 checkpoint 持久化，时间旅行与回退才不会丢上下文。

### 3. ACP 是参考语义，非 ACP Agent 按能力降级

**选择**：会话接口按 ACP 语义定义；适配器声明能力：

```python
class SessionCapabilities(TypedDict):
    resume: bool          # ACP: loadSession；Pi: --session-id
    interactive: bool     # 轮内权限/提问
    model_select: bool
    mode_select: bool
    write: bool
```

- OpenCode：全部为真（`loadSession` + `request_permission` + `configOptions` + `set_mode`）。
- Pi：`resume=True`（`--session-id`）、`model_select=True`（`--model`）、`interactive=False`（`--print` 模式），除非显式切到 `--mode rpc`。
- 阶段声明所需能力，调度器不满足就跳过；DevFlow 对 `interactive=False` 的 Agent 使用预设只读/写入策略并提示用户。

**理由**：Pi 没有 ACP，不能假装有；但会话复用与模型选择可以用原生参数做到，不能因为协议不同就退化成一次性调用。

### 4. OpenCode 只走 ACP，删除 HTTP 与 run 通道

**选择**：
- 启动 `opencode acp`，用 `session/new`；恢复用 `session/load`。
- 模型：读 `session/new` 返回的 `configOptions`（`category=model`），`set_config_option("model", ...)` 应用；`session/options` 不存在、初始 `configOptions` 不生效，因此固定为「建会话 → 读 → 设置」。
- 模式：`set_session_mode("plan"|"build")`；设计/评审用 `plan`，改码用 `build`。
- 权限：`request_permission` 转人工或按策略自动裁决。**实测 OpenCode 默认 build 模式不会请求权限**，因此 DevFlow 必须显式设置 Agent 本体权限策略：只读阶段用 `plan` 模式（Agent 自拒写入），改码阶段用 `build` + `OPENCODE_CONFIG_CONTENT={"permission":{"edit":"ask","bash":"ask"}}` 才会逐次请求；未设 `ask` 时写入是自动执行的，人的审查点在 `apply_code` 的 diff 门禁。权限模式统一由决策 10 的编译层生成。
- 删除 `OPENCODE_BASE_URL` / `OPENCODE_API_TOKEN`、HTTP 客户端与 `opencode run` 调用。

**理由**：两套通道会产生权限与结果质量差异；ACP 已覆盖会话、配置、模式与恢复。

### 5. 人在环：交互代理与会话宿主

**选择**：新增进程级 `SessionHost`（每进程一个长驻事件循环线程）与 `InteractionBroker`：

- `SessionHost`：持有所有活跃 `AgentSession`，节点用阻塞接口提交轮次；避免 `provider_nodes` 现有的 `asyncio.run` 把会话所在的 loop 关掉。
- `InteractionBroker`：以 `tid` 为键登记待处理交互；`turn` 内发出 `interaction_request` 时，通过 `RunBus` 推送 SSE，节点线程阻塞等待答复。
- Web：`GET /api/sessions/{tid}/interactions` 查询待处理；`POST /api/sessions/{tid}/interactions/{iid}` 答复；CLI 在交互式循环里做同样的问答。
- 超时：权限 → 拒绝，提问 → 取消；结果里记录 `interaction_timeout`，界面提示。
- 自动策略：按会话权限模式裁决（见决策 10），自动决策也记录来源。
- **交互只在 Agent 主动请求时发生**：实测 OpenCode 默认不请求写入权限，库不能凭空拦截工具调用。因此交互能力必须由 Agent 本体权限配置开启（`permission.*=ask`），未开启时以只读模式 + 落盘后 diff 门禁兜底，并在自检里说明当前 Agent 是否会产生权限请求。

**理由**：交互发生在 Agent 轮次内部，而门禁发生在 LangGraph 节点之间；两者不能用同一个 `interrupt` 机制，必须有一个跨线程的等待与答复通道。

**替代方案**：把权限请求也做成图门禁。拒绝原因：权限请求是轮内的、可能多次的、需要实时流式上下文，塞进图状态会把节点拆碎。

### 6. 阶段产物、前置条件与门禁回灌

**选择**：
- 每个阶段有固定的 prompt 模板与 JSON 产物契约（沿用现有 `CodeSearchResult` / `CodeEditResult` / `TestReport` 结构）。
- 节点在 `turn` 结束后解析产物；解析失败 → 同一会话追加「失败原因 + 修正要求」重试，超过次数进入错误路径。
- 门禁仍是 LangGraph `interrupt()`，不改挂起/恢复机制；决策落地后，节点先向同一会话追加一条 `user_decision` 轮次，再发下一阶段提示。
- 环境预检（`devflow/preflight.py`）保持本机确定性检查；其结论作为下一轮上下文注入会话，不作为 Agent 输出。

**理由**：门禁是项目对用户的约束，不能被 Agent 绕过；但 Agent 必须知道用户为什么驳回，否则重做仍会犯同样的错。

### 7. 启动与自检改为 ACP 探测

**选择**：
- `check-providers` 改为 `check-agents`（保留旧命令别名）：对每个 Agent 执行 `initialize` → 读取 `authMethods` → 建临时会话读 `configOptions` → 关闭；报告 `installed / version / auth / capabilities / models / ok`。
- Web 启动：必选 Agent 任一失败 → 拒绝启动并打印修复命令；可选失败 → 标记禁用。
- `devflow doctor` 复用同一报告；`/api/health` 增加 `agents` 段；新增 `POST /api/agents/check` 做即时复检。
- 环境预检（测试环境）与 Agent 自检分开：前者是项目/目标环境事实，后者是 Agent 可用性。

**理由**：`which` 只能证明二进制存在；真实失败大多发生在未登录、模型不可用、ACP 握手不兼容。启动时暴露比运行到一半再失败便宜。

### 8. 调度：线程级选择，v1 不做跨 Agent 转移

**选择**：每个线程在建立会话时选定一次 Agent/模型并保持，阶段级调用不重新选型；恢复线程优先恢复原会话，恢复失败才用交接上下文重建同 Agent 的新会话。显式切换只对新建会话生效，进行中的会话不被静默迁移。v1 **不做**跨 Agent 自动失败转移、每 Agent 并发上限与熔断、线程级会话摘要接口。

**理由**：DevFlow 每条流程线程只配一个 Agent，"跨 Agent 兜底"目前没有真实使用场景；半套调度器（有候选顺序、没熔断/冷却/聚合）比没有更难验证，也容易被误认为已具备故障隔离。重建能力已经由 `handoff_context()` 与恢复失败路径提供，真需要时补候选顺序与状态机即可。

**改版时机**：出现"同一流程需要多 Agent 兜底"或"单 Agent 故障拖垮整批任务"的真实诉求。

### 9. 测试与验证

- 库侧：假 ACP Agent（返回 `configOptions`、发权限/提问、支持 `loadSession`）与假 Pi（`--session-id` 回显）覆盖：会话创建/恢复、多轮、交互超时、取消、交接、模型/模式设置、缓存刷新。
- DevFlow 侧：节点级测试用假会话验证「产物解析失败重试」「门禁回灌」「交互桥接」「旧状态迁移」；Web 契约测试覆盖新端点。
- 外部验证：`python -m build` → 新 venv 安装 → 假 Agent 跑两轮 + 一次交互。
- live 测试（默认跳过）：真实 OpenCode 建会话 → 设非默认模型 → 两轮 → 恢复；真实 Pi `--session-id` 两轮。

### 10. 权限：项目级四态模式，由适配器编译成 Agent 原生控制

**ACP 提供的是权限「通道」，不是权限「策略」**：`session/request_permission` 由 Agent 主动发起，客户端只能裁决；客户端文件/终端回调（`fs/read_text_file`、`fs/write_text_file`、`terminal/*`）是客户端真正能强制拦截的地方。协议不定义 ACL，也不保证 Agent 一定询问——实测 OpenCode 默认 build 模式直接写盘、零请求。因此：

**选择**：
- 库暴露四种会话级模式，随会话持久化、可切换：
  - `plan`：只读，禁止写入与执行。
  - `scope`：只读上传文档，只写输出目录，禁网络与外部目录。
  - `build`：可读写项目，写入/执行按规则请求确认（默认）。
  - `auto`：全自动，只有显式 deny 生效，不产生交互。
- 适配器 MUST 把模式编译为该 Agent 的原生控制，并在探测结果里声明强制级别：`enforced`（Agent 侧真的拒绝）/ `advisory`（仅客户端回调把关）/ `unsupported`（只能提示）。
- OpenCode 编译路径：自定义 agent 条目（如 `devflow-scope`）带 `permission` 对象——`edit` 用路径 glob（`{"*":"deny","<产出目录>/**":"allow"}`）、`external_directory` 与 `webfetch` 置 deny、`bash` 置 ask 或 deny；`auto` 用 `"*":"allow"`（或 `--auto`），`plan` 用内置 plan agent。切换用 `set_session_mode`；**自定义 agent 是否出现在会话 mode 列表需实现时验证（任务 3.9）**，不出现则退化为内置 `plan`/`build` + `OPENCODE_CONFIG_CONTENT` 注入。
- Pi 编译路径：**只能用 `--tools` 白名单**。实测 `--exclude-tools write,edit,bash` 拦不住——主 agent 会用 `subagent` 把活派给带默认工具的子 agent，文件照样被写；`--tools read,glob,grep,list` 会连 subagent 一起去掉，实测写/执行真的做不到。矩阵：`plan=enforced`、`scope=unsupported`（无路径限制）、`build/auto=advisory`。请求 `scope` 时创建会话直接报错，不静默放宽。
- 统一兜底：客户端 fs/terminal 回调按当前模式裁决真实路径，这是跨 Agent 唯一可靠的强制点；越界与符号链接逃逸直接拒绝。
- 输出目录：`<输出根>/<序号>-<名称>/`，会话创建时分配并持久化，`scope` 以它为唯一可写根；序号用目录扫描 + 文件锁分配，避免并发重号。

**不做**：跨 Agent 的「权限插件框架」。权限插件是 Agent 本体扩展（OpenCode 的 `tool.execute.before` 之类），每个 Agent 一套、跨 Agent 不可移植，且用户装不装插件不可控；v1 只做原生配置编译，插件作为可选增强记录在文档里。

**理由**：用户要的是「一个模式，所有 Agent 都听话」，但底层只有各 Agent 自己的配置能真正拒绝；把差异收敛在适配器的编译表里，上层调用方只认四个模式。

## Risks / Trade-offs

- [长驻会话占用内存/进程] → 每线程最多一条会话；空闲超时关闭并保留会话标识；恢复失败走交接。 
- [交互等待把图挂住] → 交互有超时（默认 120s，可配），超时拒绝/取消；SSE 与心跳不依赖节点线程。
- [`provider_nodes` 用 `asyncio.run` 会关闭会话 loop] → 会话统一跑在 `SessionHost` 的常驻 loop，节点用 `run_coroutine_threadsafe` 提交；这是实现期必须优先解决的约束。
- [Pi 无原生交互，权限无法逐次确认] → 能力声明 + 预设工具白名单；需要逐次确认的线程优先选 OpenCode。
- [库的四种模式与 Agent 自带的 build/plan 同名易混] → 库模式是项目语义，适配器维护映射表，界面同时显示「项目模式 → Agent 模式」。
- [`scope` 的第一道是路径 glob，精度取决于 Agent 实现] → 真实路径（含符号链接解析）判定 + 客户端回调兜底；无法强制的 Agent 标 `advisory`。
- [`auto` 模式无人审查] → 默认不启用，仅显式选择；结果标记「未获人工确认」，diff/lint 与验收门禁保留。
- [ACP `loadSession` 在长历史下回放慢或失败] → 恢复超时则交接重建；transcript 保留用于审计。
- [门禁与会话状态不一致（用户改了状态后回退 checkpoint）] → 回退时按 `agent_session.session_id` 是否仍存在决定恢复或交接；不强行续写。
- [旧线程 `opencode_sessions` 迁移丢上下文] → 交接摘要包含需求与已有产物；README 明确说明。
- [删除 HTTP 通道破坏现有部署] → 明确列为破坏性变更，自检输出迁移提示，不保留静默回退。
- [发行名 `agent-hub-py` 被占用] → 只改发行名，保留导入名 `agent_hub`。

## Migration Plan

1. 建库骨架与会话模型：`packages/agent-hub-py/`、LICENSE、`AgentSession`、假适配器、事件与交互测试。
2. ACP 适配器：连接、`session/new`、`session/load`、模型/模式、权限/提问、取消、清理。
3. Pi 适配器：`--session-id`、`--list-models`、JSON 归一、能力声明。
4. `SessionHost` + `InteractionBroker` + transcript；库对外阻塞与异步两种调用方式。
5. DevFlow 状态迁移：`agent_session`、旧字段清理、恢复与交接；节点改为会话轮次。
6. Web：Agent/模型选择、交互请求与答复、健康报告；启动自检。
7. 权限模式与输出目录：四态编译表（OpenCode agent 权限 / Pi 工具白名单）、客户端回调边界、序号分配与审计；探测报告带强制级别。
8. 删除 HTTP 与旧配置；更新 `check-providers`/`doctor`/README/`.env.example`。
9. 构建安装验证与 live 冒烟；先发库 0.1.0，再发 DevFlow。

回滚：库与 DevFlow 分开发版；DevFlow 回滚即回到旧 Provider 实现（git 历史保留），但旧会话上下文不迁移。

## Open Questions

- 交互超时的默认值（120s）与是否允许按阶段覆盖，需要在实现时用真实使用节奏校准。
- ~~Pi `--mode rpc` 交互可行性~~ → 已确认：RPC 协议稳定且文档化，但没有权限/审批命令，交互能力不因此提升；v1 继续用 `--print --mode json` + `--session-id`。
- 自定义 agent 能否作为 `session/set_session_mode` 的 mode 列表项（决定 `scope` 用「切换 agent」还是「注入配置」实现），实现时先验证。
- 输出根默认位置（项目内 `output/` 还是线程目录下），需要与现有 `data/` 布局确认。
