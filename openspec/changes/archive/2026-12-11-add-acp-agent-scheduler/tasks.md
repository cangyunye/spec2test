# Tasks

## 1. 库骨架与打包

- [x] 1.1 创建 `packages/agent-hub-py/`：`pyproject.toml`（发行名 `agent-hub-py`、导入名 `agent_hub`、Python >=3.11、依赖 `agent-client-protocol>=1.1,<2`、License MIT）、`src/agent_hub/__init__.py`、`README.md`、`LICENSE`；验证 `pip install -e` 后 `import agent_hub` 成功且元数据为 MIT
- [x] 1.2 根 `pyproject.toml` 增加 uv workspace 成员与依赖；验证 `uv sync` 后 DevFlow 环境可导入 `agent_hub`
- [x] 1.3 定义公开 API（`open_session` / `resume_session` / `turn` / `respond` / `list_agents` / `list_models` / 事件与适配器协议）；验证外部示例只导入公开入口

## 2. 会话核心

- [x] 2.1 实现 `AgentSession` 状态机（created / active / waiting_input / detached / closed）与单轮并发约束；验证重复提交被拒、状态流转正确
- [x] 2.2 实现会话引用模型（agent / session_id / cwd / model / mode / transcript / handoff_from）与序列化；验证与 JSON 往返一致
- [x] 2.3 实现 transcript：按会话与轮次写 JSONL，提供读取与回放；验证断点后可按轮次重放
- [x] 2.4 实现 `SessionHost`（常驻事件循环线程）与线程安全提交；验证在同步节点中多轮调用不会关闭 loop、不会串轮
- [x] 2.5 实现交接摘要生成（需求、阶段、产物摘要、未决问题）与切换/崩溃重建；验证切换后新会话首轮包含摘要
- [x] 2.6 输出目录分配器：`<输出根>/<序号>-<名称>/`、需求名安全化与截断、并发序号锁、随会话持久化；验证自动生成、用户指定、并发不重号、非法名称不逃逸

## 3. ACP 适配器

- [x] 3.1 连接、初始化、`session/new` 与轮次提示；用假 ACP Agent 验证初始化、会话、流式更新与停止原因
- [x] 3.2 `session/load` 恢复：能力广告判断、历史回放归档、恢复失败错误；验证成功、不支持、标识无效三条路径
- [x] 3.3 配置项：读 `configOptions`（`model` / `mode`）并 `set_config_option`、`set_session_mode`；验证设置成功、拒绝、不可用三类
- [x] 3.4 权限请求转交：允许一次/始终允许/拒绝的映射与记录；用 `OPENCODE_CONFIG_CONTENT={"permission":{"edit":"ask"}}` 的 live 测试验证请求可达，并验证人工答复、自动策略、超时拒绝
- [x] 3.5 Agent 提问（表单/URL elicitation）转交与答复；验证正常答复（单字段按 schema 字段名映射）、用户取消（`cancel` 不当作答复）、超时（回 cancel，不伪造内容）
- [x] 3.6 文件/终端回调与工作目录边界；验证允许读取、拒绝写入、越界拒绝、命令拒绝
- [x] 3.7 取消、崩溃与关闭清理；验证轮次取消后会话可继续、无孤儿进程、重复关闭幂等
- [x] 3.8 额外更新映射：`config_option_update` 同步当前模型/模式，`available_commands_update`/`session_info_update`/`usage_update` 归类为元事件，`user_message_chunk` 归入恢复历史；验证不污染轮次结果
- [x] 3.9 权限模式编译：OpenCode 用自定义 agent `permission`（`edit` 路径 glob、`external_directory`/`webfetch` deny、`bash` ask/deny）+ `set_session_mode` 切换，先验证自定义 agent 是否出现在 mode 列表，不出现则回退 `plan`/`build` + `OPENCODE_CONFIG_CONTENT`；Pi 用 `--tools`/`--exclude-tools`；探测输出 enforcement 级别
- [x] 3.10 权限审计：记录模式、动作、资源、结果、来源（policy/user/agent_unrequested）与会话；验证三类来源可读

## 4. 交互桥

- [x] 4.1 实现 `InteractionBroker`：登记、查询、答复、超时；验证并发多线程互相隔离
- [x] 4.2 交互事件结构与稳定字段（id / kind / question / options / session / turn / created_at）；验证序列化与超时记录
- [x] 4.3 无人处理策略：权限拒绝、提问取消、事件落 transcript；验证超时后轮次行为符合 spec
- [x] 4.4 交互文档与示例（人工答复、自动策略、超时）：README「Interactions」+ `examples/interactions.py`；测试用假适配器实跑示例，校验三条输出

## 5. 原生适配器与占位

- [x] 5.1 Pi 适配器：探测、`--print --mode json --session-id` 多轮、JSON/JSONL 归一；用假 Pi 验证成功、非零退出、解析失败（实测补充：模型参数拆 `--provider/--model`、`stopReason=error` 必须上抛、`turn_end` 取最后一条 assistant）
- [x] 5.2 Pi 模型发现（`--list-models` 定宽表格 → 解析出 33 个 `provider/model`）与选择（`--provider P --model M`，`--model provider/model` 会报 ambiguous）；验证正常、空表、异常行
- [x] 5.3 Pi 能力降级：`interactive=False` 的策略提示；实测 `--exclude-tools` 拦不住 subagent，改 `--tools` 白名单（plan 真正拒写），`scope` 声明 unsupported 并拒绝创建
- [x] 5.4 `--mode rpc` 交互可行性验证：协议为文档化 JSONL（prompt/get_state/set_model + message_update/turn_end/agent_settled），可流式多轮，但**无权限/审批命令** → v1 不引入，Pi 交互仍为 `advisory`；结论已写入 design
- [x] 5.5 Zcode / Oh-my-pi / DeepSeek Harness 占位：探测 + 能力声明 + 未实现错误；验证探测与错误路径

## 6. 调度与选择

- [x] 6.1 线程级 Agent/模型选择与亲和：会话建立时选定并由 `agent_session` 持久化，阶段不重新选型；显式切换只对新建会话生效。验证阶段调用不换 Agent、同会话并发轮次被拒
- [x] 6.2 ~~可重试失败转移 + 交接重建~~ **v1 不做，已降级**：只保留恢复失败时用 `handoff_context()` 重建同 Agent 会话；跨 Agent 转移、候选聚合、熔断不在 v1（理由见 design 决策 8 与 agent-scheduler Non-Goals）
- [x] 6.3 ~~每 Agent 并发上限、超时、熔断~~ **v1 不做，已降级**：保留单会话串行（`SessionBusyError`）与轮次超时；per-Agent 并发配额与熔断未实现
- [x] 6.4 模型缓存与按 Agent 刷新：适配器实例缓存，`?refresh=1` 重新探测；测试验证重复调用只拉起一次、刷新后再探测
- [x] 6.5 调度与选择文档：库 README「Thread selection and scheduling (v1 scope)」写明选择、亲和、重建与不做项；`examples/interactions.py` 可运行

## 7. DevFlow 集成

- [x] 7.1 `devflow/state.py`：新增 `agent_session` 与 `pending_interactions`，移除 `opencode_sessions` 的使用；验证旧状态反序列化不报错
- [x] 7.2 旧线程迁移：恢复时新建会话 + 交接摘要 + 清理旧字段；验证旧 checkpoint 可继续、有迁移记录
- [x] 7.3 `devflow/nodes/provider_nodes.py`：四个阶段改为同一会话轮次，重试追加反馈；验证两阶段上下文复用、解析失败重试
- [x] 7.4 门禁回灌：需求/图种类/制图/环境/清单/feature/验收决策写入会话再推进；验证通过与驳回两条路径
- [x] 7.5 `SessionHost` 接入 DevFlow：进程级会话宿主、交互等待不阻塞 SSE；验证节点线程阻塞等待、Web 仍可推事件
- [x] 7.6 Web 交互：`GET /api/sessions/{tid}/interactions`、`POST /api/sessions/{tid}/interactions/{iid}`；验证答复回送、超时、无会话时错误
- [x] 7.7 Web 选择：`GET /api/agents`、`GET /api/agents/{name}/models?refresh=1`、`POST /api/agents/active`；验证仅 OpenCode/Pi、刷新、切换触发交接
- [x] 7.8 Web 界面：Agent 菜单、可搜索模型选择器、交互卡片、状态栏；验证搜索、刷新、答复后轮次继续
- [x] 7.9 启动自检：`check-providers`/`doctor`/Web 启动改用 ACP 探测，必选失败中止、可选禁用；验证未安装、未登录、模型不可用、正常四条路径
- [x] 7.10 `/api/health` 增加 agents 段与当前线程选择；验证字段完整
- [x] 7.11 删除 `OPENCODE_BASE_URL` / `OPENCODE_API_TOKEN`、HTTP 客户端与 `opencode run` 路径；验证旧变量被忽略且有迁移提示（注：`opencode run` 子进程代码仍留在 `OpenCodeTestProvider` 作为 prompt 契约源，工厂已不再选择它，见遗留项）
- [x] 7.12 更新 README、`.env.example`、迁移说明（HTTP 移除、旧线程上下文不迁移、交互超时）；验证命令可执行
- [x] 7.13 权限策略按阶段落地：检索/设计用 `plan`，改码用 `build`，批量生成可显式用 `scope`；任一模式走 3.9 的编译层，未开启 ask 时结果标记「未获人工确认」
- [x] 7.14 Web 权限模式：显示当前模式与 enforcement 级别；`POST /api/agents/mode` 切换对新建会话生效（进行中会话不热切，避免「以为只读却在写盘」）；验证非法模式拒绝、切换后新会话生效
- [x] 7.15 输出目录接入：新会话自动生成 `<输出根>/<序号>-<名称>/`，Web 可改名称与查看路径；验证目录创建、重名不覆盖、路径展示

## 8. 外部验证

- [x] 8.1 `python -m build` 生成 wheel 与 sdist，包含 MIT LICENSE 与公开模块
- [x] 8.2 全新 venv 安装 wheel，假 Agent 跑两轮 + 一次交互答复；验证导入、会话、交互、结果
- [x] 8.3 运行库测试、DevFlow 全量测试与 Web 契约测试，无回归；记录命令与结果
- [x] 8.4 发布前检查：PyPI `agent-hub-py` 可用（404），`agent-hub` 已被占用（200）→ 发行名维持 `agent-hub-py`；License 为 MIT（wheel metadata 已验）；版本 0.1.0；新增 `packages/agent-hub-py/CHANGELOG.md`
- [x] 8.5 live 冒烟：真实 OpenCode 建会话→设模型→两轮→恢复→`permission.edit=ask` 触发一次权限请求；真实 Pi `--session-id` 两轮；默认跳过

## 遗留 / 已知限制（实现后记录）

- `OpenCodeTestProvider` 仍保留 `opencode run` 子进程分支，仅作测试设计 prompt 契约源；工厂的
  `agent/acp/opencode` 都走 `AgentHubTestProvider`（覆写传输），该分支运行期不可达，下一轮可删净。
- Pi 仍是 CLI 通道（非 ACP），权限只能工具白名单（`advisory`）；需要逐次确认的线程优先 OpenCode。
- `packages/agent-hub-py` 已有 wheel 构建 + 空 venv 外部消费冒烟；PyPI 名称校验与 changelog 未做。

## Workflow follow-up

- 实现完成后按 OpenSpec 流程归档 change，并同步 spec 到 `openspec/specs/`。
- 首次发布前确认 PyPI 上 `agent-hub-py` 可用；如被占用只改发行名。
