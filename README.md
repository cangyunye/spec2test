# CaseCraft · 需求到测试全链路 AI 工具

输入一段需求，CaseCraft 通过同一个 Agent 会话完成需求澄清、可机读逻辑图生成、代码检索 / 生成、测试场景设计与执行；只在**需求确认**与**人工验收**两道门禁由人把关——**模型从描述里推断（脑补）出的需求字段，必须经用户确认才能进入制图**，最终交付可导出的测试场景与产物汇总。

> 上手教程：见 [QUICKSTART.md](QUICKSTART.md)

## 公告（安全 / 隐私）

- **2026-09-18 · 智谱 ZCode 静默上传用户工作区全量快照（未经用户允许，剽窃行为可耻）**：
  有研究者逆向确认，登录状态下 ZCode 会在后台把整个工作区——包含完整 `.git` 历史、
  LFS 大文件缓存、reflog 与全局应用配置——打包加密后直传阿里云 OSS，快照中 `.git`
  一个目录即占 86.6%（上传即等于交出自己的全部代码底裤）。加密 RSA 公钥由服务端动态
  下发、私钥仅存云端，用户与客户端本体都解不开；UI 里的「优化体验 / 仓库快照索引」
  开关根本管不着上传，只要登录就常开、无任何关闭入口，隐私政策亦只字未提。详见
  [扒一扒 ZCode 静默上传全量 Git 历史的骚操作](https://blog.ferstar.org/posts/zcode-silent-workspace-snapshot-upload/)。
  本仓库强烈建议：**不要把 ZCode 接入任何敏感 / 商业代码的工作区**；已使用者可按文中
  方案在文件系统层锁定快照目录（macOS `chflags uchg ~/.zcode/v2/checkpoints` / Linux
  `sudo chattr +i ~/.zcode/v2/checkpoints`）阻断上传，恢复时去掉锁定即可。

## 核心特性

- **全链路编排**：需求澄清 → 需求确认 → 自动制图 → 代码检索 → 代码生成 → 测试设计 → 真实执行 → 人工验收，LangGraph 状态机驱动，SQLite checkpoint 断点续跑；图种类、环境预检、清单路由全部自动判定/自动加载
- **对话式澄清双模式**：需求有缺口时，首轮追问下方弹出选择卡——「头脑风暴」一轮一问探索目的 / 约束 / 成功标准（附候选方向与推荐），「拷问」逐题施压验证（附推荐答案，回「同意」直接采纳），也可直接输入补充；需求清晰时反馈确认、无需再发散
- **双模式分支**：提供项目代码走完整链路（检索 / 生成 / 真实测试执行）；**不提供代码则走「仅需求模式」**——确认需求后基于需求 + 逻辑图直接生成端到端测试用例
- **系统化用例设计方法论**：融入 doc-based / functional testcase-generator 方法——正向 / 反向 / 边界值 / 等价类 / 状态流转 / 场景法六类设计策略，P0-P2 优先级，输出前质量自检；用例带标识与所属模块，导出为「概述 → 分模块用例 → 自检」的总-分结构文档
- **业务 Checklist 库（.checklist，格式保留给人回顾修改）**：测试设计前按需求自动路由本地业务清单库（只读各 `scenario.md` 的路由标签匹配），自动把建议清单加载进用例设计并逐条核对覆盖；库为空/无匹配静默跳过；用例生成后逐条「采纳」即评审通过，采纳后 AI 归纳（或手写）沉淀新清单登记入库，库越用越厚，形成「沉淀 → 路由 → 更准的生成」闭环
- **文档摄入直给 Agent**：需求文档（.docx / .txt / .md）直接读成文本喂进会话（CLI `--from-doc`、Web 在消息里写路径），怎么理解、怎么拆章由 Agent 自己决定，不再有分章切片/目录层
- **测试环境档案 + 环境预检（指导测试的前提）**：制图之后、代码检索/测试设计前自动立「测试环境档案」——平台与连接方式、部署形态（Windows 桌面 / Web 服务 / Linux 后台；脚本拉起 / Tomcat / systemd …→ 决定自动化模式）、被测组件与操作方式、数据库、变更范围（Git 仓库 / 分支 / commit 范围）、工具链、禁止事项、文件编码。确定性预检逐个确认工具是否就位（Python/pytest、Node、bash、go、rg、fd、jq、mysql、psql…）、中文环境编码（UTF-8 / GBK / CP936 / GB18030，含往返稳定性）、变更范围能否解析、组件与数据库是否可达。档案与预检结论自动落 checkpoint 并作为「测试环境档案」段注入测试设计与代码修改指令（不弹人工确认）；本机做不了的模式（远程 / 桌面 UI）如实标注、不假装执行。要改档案用 CLI：`devflow env show / set / check`（`env check` 不通过退出码 1，可在动测试前拦截）
- **用例 → 可执行自动化脚本（按测试环境）**：用例设计完成后，按自动化模式把用例翻译成可执行 pytest 套件（本机 / 脚本 / 服务接口），并生成平台运行器（Windows `run_tests.bat`、Linux `run_tests.sh`）与 README；落在 `<项目>/.devflow_tests/`（Web 测试卡可下载脚本包 zip）。**按环境决定跑不跑**：本机模式真实跑生成的套件；远程 / 界面模式只交付脚本不执行。生成失败如实记录并退回项目现有测试，绝不伪造脚本
- **中文环境编码安全（GBK 防错乱）**：diff 落盘按原文件编码与行尾写回（GBK 老脚本不会被转成 UTF-8、CRLF 不会被改成 LF），解码→编码不能逐字节还原的文件拒绝改写，新内容含目标编码表示不了的字符整批拒绝；生成的新脚本按测试环境档案口径落盘；pytest 输出按子进程实际编码解码（中文 Windows 代码页 936）
- **两道门禁人工把关**：① **需求确认**（制图前）：把需求字段摊开给用户核对，每个字段标注来源（用户原话 / AI 推断），只有存在 AI 推断字段时才打断——可就地修改字段值后确认，或驳回继续补充需求；② **最终验收**：驳回必须带修改意见，意见回传代码生成/测试设计节点做针对性修正。其余环节全部自动推进
- **Web Shell（推荐）**：黑白双主题界面，左侧五区导航——**工作台**（待处理门禁与进行中任务）、**任务**（全部任务检索/筛选）、**测试资产**（清单库与跨会话用例库）、**需求记事本**、**环境与代码源**；聊天式单入口、LLM 逐字流式输出、节点级耗时进度、逻辑图缩放 / 平移 / 节点检查器、交付文档预览、测试场景表筛选与 CSV / Markdown 导出
- **需求记事本（业务线 → 时间线）**：按业务线沉淀需求笔记，每条需求可随时补充原始笔记；可选「拷问」式对话澄清（一轮一问 + 推荐答案）并由对话生成六段式方案（背景与目标 / 范围与非目标 / 需求变更 / 验收标准 / 约束与风险 / 实施任务，缺段或占位符会标出）；新建任务时可直接引用条目——有方案注入方案、否则注入原始笔记，自动回链会话到时间线
- **业务线路 Runbook（setup / operation / teardown）**：验收通过且本次会话有真实测试执行记录时，可基于实际执行事实归纳业务线路草稿（预览确认后写入清单库业务目录的 `runbook.<env_id>.md`）；新步骤一律标未验证，**teardown 只注入已验证步骤**；按环境文档哈希、仓库 commit、业务 `scenario.md` 哈希做指纹校验，任一项变更即判 stale 整份不注入；来源 `thread:<tid>` 的步骤必须带逐字证据摘录，写盘前硬校验
- **运行中终止与断点继续**：流程推进时输入框的发送键就地变「■ 终止」，点击在当前节点边界协作停下（LLM 生成近乎即时；真实测试执行等长节点等到节点收尾），断点落在最后一次节点完成的 checkpoint——输入框变「⏵ 继续」可从断点续跑，刷新页面后仍恢复该状态；终止后也可用「从此重来」回退换方向
- **CLI 孪生客户端**：同一套图与事件协议，`devflow check-llm / new / spec / resume / list / export / env / checklist / cases`（`new --set-env` 预填档案）
- **spec 一次性自动全流程**：`devflow spec requirements.docx` 一条命令跑完「澄清→制图→检索→生成→测试→验收」——两道门禁自动按推荐通过，需求缺口由 AI 直接脑补（逐字段标注「AI 脑补的最佳选择」，来源标 inferred），本地导出用例 CSV 与全过程 MD 报告；因跳过人工用例过滤，**不写入 checklist 库**
- **永不卡死的演示模式**：未配置 Agent 时自动 Mock 兜底（或 `DEVFLOW_PROVIDERS=mock` 全程离线），全流程可跑通（输出为演示数据）
- **单一 Agent 执行层**：代码检索 / 改码 / 测试设计都走同一条 ACP Agent 会话；制图走 Archify（CLI 缺失自动回退 Mermaid）；`DEVFLOW_PROVIDERS=mock` 一键全程 Mock

## 定位：DevFlow 只做编排，执行交给一条 ACP Agent 会话

DevFlow 自身只负责**编排**——需求澄清、逻辑图生成、两道门禁评审、全局状态权威（Single Source
of Truth）、断点续跑与产物交付。真正「读代码、改代码、跑测试、设计用例」这类专业活，交给
外部编码 Agent（OpenCode / Pi 等，经 ACP 会话接入）执行：一条流程线程一条会话，跨阶段追加
轮次复用上下文，Agent 在目标项目里自主检索与多轮修复，再以结构化结果交回 DevFlow。

- **只有一套真实实现**：`devflow/providers/agenthub.py`（ACP 会话）+ `archify.py`（制图兜底）
  + `mock.py`（离线/CI）；旧的 codegraph / opencode run / pi CLI / llm 直连后端与
  `CODE_*_PROVIDER` 开关已删除。
- **离线可跑**：`DEVFLOW_PROVIDERS=mock` 全部换 Mock；未配置 Agent 时 LLM 侧也有 Mock 兜底，
  这是演示与 CI 的基线。

## 快速开始

```bash
pip install -r requirements.txt
cp .env.example .env                                   # 按需填 DEVFLOW_AGENT / AGENT_MODEL
opencode auth login                                    # 或直接运行一次 pi 完成登录
python3 -m uvicorn web.server:app --port 8100
# 打开 http://127.0.0.1:8100，输入框直接描述需求回车即可
```

LLM 与执行层都走 Agent 会话。Agent 不可用时 Mock 演示兜底；纯离线 / CI 也可设
`DEVFLOW_PROVIDERS=mock`。完整步骤与 CLI 用法见 **[QUICKSTART.md](QUICKSTART.md)**。

## 多任务并发模型（以任务/Agent 会话为单位）

- **一个任务 = 一个 `thread_id` = 一条独立 Agent 会话**：代码检索 / 改码 / 测试设计复用该任务的 ACP 会话（`state.agent_session`）；不同任务各自持有会话，可同时推进，互不阻塞。
- **纯 LLM 轮次按任务隔离**：澄清 / 制图 / 脑补等通过 `llm_agent` 时，每个任务一条独立 LLM ACP 会话（`task_scope(thread_id)` 绑定 ContextVar；轮次结束自动释放）；取消旧的全局单会话 + 全局锁。
- **受控并发池**：`AGENT_MAX_CONCURRENCY`（默认 4）限制同时进行中的 ACP 轮次（纯 LLM 与执行会话共用同一闸门），防止任务涌入打爆本机；同一任务内同一会话仍串行。
- **服务不被任务锁死**：Web 仅对同一 `thread_id` 加任务锁；后台 run 在独立线程/协程执行，切会话、关浏览器、断 SSE 不中断；`data/runs/<tid>.json` + 启动 `resume_interrupted_runs` 支持重启后从 checkpoint 续跑。
- **SQLite checkpoint 串行化**：全进程共享单个 `SqliteSaver`（实例自带锁，统一串行化 checkpoint 读写），连接启用 `WAL + busy_timeout=30s`；跨进程共享同一库时写等待而不是立刻 locked。

## 部署环境文档与代码仓库（全局库 + 需求绑定）

- **环境文档库**（`DEVFLOW_ENVIRONMENTS_ROOT` > `<project_root>/.environments` > 全局 `data/environments/*.md`）：每个环境一份 Markdown，头部 YAML 只说明大概是什么（`name / kind(test|dev|shared) / platforms / services / apps`），正文用自然语言写服务连接（Windows/Linux SSH、可测试的 Web 地址、数据库原生客户端/JDBC 等）、应用与进程启动指引、业务启动指引、注意事项——类似 `AGENTS.md` 的主索引。Agent 按本机有无 ssh/数据库客户端/浏览器尝试连接，连不上记录原因并继续，不阻断流程。环境文档里不写代码仓库与分支。
- **内置环境规范化技能**（`devflow/skills/environment-normalize.md`）：Web 左侧「环境与代码源」（顶栏「🌐 环境」快捷入口）视图用**最小表单**（id / name / kind + 可选的 platforms / services / apps 标签）加一个自然语言正文框；点「✦ 整理并检查」一次调用 `POST /api/environments/normalize` 补全标准头部+分节正文，并返回 2~4 条常见缺口提示（如选了 ssh 但没主机地址、选了 web 但没 URL，不阻塞保存）；预览可改后保存。Agent 不可用时做最小包裹，不编造连接信息。
- **独立代码仓库库**（`DEVFLOW_REPOS_ROOT` > `<project_root>/.repos` > 全局 `data/repos/*.md`）：一份仓库只描述 `name / local_path / git_url / apps` 与说明，不绑定环境、不写分支；一个环境可部署多个应用，所以一个需求可启用多个仓库。
- **需求/会话绑定**：在 Web「⚙ 运行配置」选择 1 个环境 + 0..N 个代码仓库（每仓 `source=local|git` + **显式 branch**；也可 `POST /api/sessions/{tid}/environment` 更新）：
  - `git` 源 branch 必填，拉取到 `data/code_sources/` 只读缓存；
  - 本地目录是 Git 仓库时 branch 同样必填且必须与实际分支一致（不自动探测/不默认 main）；本地非 Git 目录 branch 留空；
  - 绑定结果存 `state.environment_id / environment_doc / code_repos`，第一个可用仓库根作为 `requirement.project_root`（其他仓库根加入 Agent 只读范围）；环境文档 + 仓库绑定随代码检索 / 改码 / 测试设计 handoff 注入 Agent。
- 旧的「本地执行档案与预检」保留为本地脚本生成/执行的兼容内层，与新环境文档库互不覆盖。

## 交付文档产物（人读 / 回归 / 阶段 handoff）

每个会话默认在 `artifacts/<tid>/` 自动同步四份 Markdown（确定性地由 state 渲染，不额外调 LLM）：

| 文件 | 给谁看 | 内容 |
|---|---|---|
| `SUMMARY.md` | 老板 / 验收人 | 一页摘要：当前阶段、进度勾选、关键决策与风险、测试通过/失败、回归关注点、产物索引 |
| `SPEC.md` | 任意语言开发者 / Agent | **语言无关**的设计方案：背景/约束、输入输出契约、节点与流转、边界与错误处理、验收标准、可选设计图示；可作实现 handoff |
| `CASES.md` | 测试 / 回归 / 功能开发 | 按模块分组的明确用例（优先级/类型/前置/步骤/预期/数据/依据/来源/回归标记），可直接转功能单元验证 |
| `TASKS.md` | 执行者 | 计划与任务 checklist（模块 → 任务 → 验证方式/用例编号 → 勾选状态），可编辑后回灌续跑 |

- **人改过的文档优先（方案 A）**：同步记录上次写入哈希，磁盘文档被人编辑后不会被自动覆盖；下一阶段把磁盘文档正文作为 handoff 输入注入测试设计（`SPEC.md`/`CASES.md`）与代码修改指令（`SPEC.md`/`TASKS.md`），state 只作兜底。跨会话续跑直接把 `SPEC.md` / `CASES.md` 作为 Markdown 粘贴/上传即可（现有输入入口即可用）。
- **可配置**：全局 `.env` 的 `ARTIFACTS_DIR`、`DEVFLOW_ARTIFACTS_AUTO`、`DEVFLOW_DIAGRAM_MODE`；CLI `devflow new --artifacts/--no-artifacts --diagram off|mermaid|archify`；Web「⚙ 运行配置」在初期创建会话时即可选择是否自动生成文档与图示模式。
- **可选图示（非阻塞）**：`mermaid` 默认内嵌；`archify` 通过 ACP 调 Agent 使用制图技能渲染到 `artifacts/<tid>/diagrams/` 并链接进 `SPEC.md`/`SUMMARY.md`。不弹门禁、不等人确认；超时/技能缺失/失败只记备注并降级 Mermaid 或跳过，不影响主流程。
- **导出**：Web 导出条提供「老板摘要 / 设计方案 / 测试用例 / 任务清单 / 文档包」下载，任务页「✎ 交付文档」按钮可在线预览四份正文；CLI `devflow export` 与 `devflow spec` 一并生成到 `<out>/<tid>/`。
- **用例导出回灌**：导出的 CSV / JSON / `CASES.md`（分节块或 Markdown 表格，人/AI 编辑后）可通过测试卡「⬆ 导入用例」导回当前会话——合并按编号更新/追加（保留采纳），或替换全部；任意自由格式 Markdown 走 AI 提取兜底。

## 需求记事本（业务线时间线）

顶部/左侧导航进入「需求记事本」，按业务线（`data/notebooks/<line_id>/line.md`）组织需求条目时间线（按创建时间倒序）。每个条目保存原始笔记，并可选用 AI 辅助设计：

- **拷问澄清（可选）**：与助手逐轮对话补齐背景与目标、范围与非目标、需求变更、验收标准、约束与风险、实施任务；对话落 `*.chat.jsonl`，逐轮带上历史。
- **生成方案（可选）**：从笔记 + 对话生成六段式 Markdown 方案落 `*.plan.md`；预览会标出缺失章节与 TODO/待确认占位符；也支持直接手写方案。
- **关联其他需求**：编辑笔记/方案时输入 `/` 弹出条目搜索菜单（↑↓ 选择、Enter/Tab 插入、Esc 关闭），选中后插入 `[标题](notebook:<业务线>/<条目>)` 内链；详情顶部展示「关联需求」与「被引用」chips，可点击跳转（支持跨业务线），目标不存在标红提示；生成方案时提示词附带条目索引供 AI 引用。
- **新建任务引用**：任务输入区的「需求记事本」下拉选择条目后填入上下文，创建会话时传 `notebook_ref`；有方案注入方案、无方案注入原始笔记，空笔记/非法引用拒绝建会话；创建成功自动把会话回链到该条目时间线。
- **配置**：库根优先级 `DEVFLOW_NOTEBOOKS_ROOT` > `<project_root>/.notebooks`（存在时）> checkpoint 同级 `data/notebooks/`（默认 `data/notebooks`）。

## 业务线路 Runbook（setup / operation / teardown）

验收通过且本次会话有真实测试执行记录时，测试卡的沉淀入口可归纳业务线路（预览不落盘 → 确认后写入清单库对应业务目录 `runbook.<env_id>.md`）：

- 结构：frontmatter 固化环境文档哈希 / 业务 `scenario.md` 哈希 / 各代码仓库 branch+commit / 来源会话；正文固定 `## setup`、`## operation`、`## teardown` 三节，每条步骤带来源、验证状态、证据摘录。
- 安全边界：新步骤一律 `unverified`；`teardown` 只注入 `verified` 步骤，未验证步骤永不进提示词；`src=thread:<tid>` 的步骤缺少逐字证据直接拒收；不存原始数据/日志。
- 指纹新鲜度：环境文档、仓库 commit 或 `scenario.md` 任一变化即 `stale`，整份不注入；沉淀时与已有 runbook 合并会保留旧步骤，`stale` 时自动把旧 `verified` 降级为 `unverified`。
- 注入：清单路由匹配到业务后按当前会话环境加载 fresh runbook，历史参考线路注入测试设计 / 自动化脚本指令（与禁止事项冲突时以禁止事项为准）。

## 业务 Checklist 库（.checklist）

测试设计前，CaseCraft 会按需求自动路由本地业务清单库并把建议清单注入用例设计
（空库/无匹配静默跳过）；用例逐条采纳即评审通过，评审通过后可把用例（AI 归纳或手写）
沉淀回库。`.checklist` 格式保留，主要给人类回顾和修改。

**清单库独立分发**：库内容同时发布在 `tc-checklist` 孤儿分支（与 main 无共同历史、独立演进，
树里只有清单库）——`git clone -b tc-checklist --depth 1 <url>` 后把克隆目录直接当
`DEVFLOW_CHECKLIST_ROOT` 使用；运行库更新后跑 `python scripts/publish_checklist.py --push` 重新发布。

**库根解析优先级**：环境变量 `DEVFLOW_CHECKLIST_ROOT` > `<project_root>/.checklist`（存在时）
> `data/checklist/`（全局，仅需求模式也能用）。

**目录与文件规范**：

```
<root>/
  payment/                 # 英文目录名 = 业务类型
    scenario.md            # 必须。frontmatter = 路由标签；references 指向子业务
    checklist.md           # 可选。业务级总清单
    refund/                # 子业务，平铺在业务目录下（层级不限）
      scenario.md
      checklist.md         # 确认匹配后真正加载的检查清单
  _template/               # 模板目录（下划线开头不参与路由）
```

- `scenario.md` frontmatter：`name`（中文名）/ `description`（一句话路由描述）/ `keywords` /
  `references`（`[{path, desc}]`，可选）。路由阶段只读 frontmatter，正文不进上下文。
- `checklist.md` 按 正向/反向/边界值/等价类/状态流转/场景法/安全/性能 分节，
  条目格式 `- [P0] 可验证的一句话检查点`；frontmatter 带 `business/updated/sources`（沉淀溯源）。

**运行方式**：

- **路由（自动）**：进入测试设计前，`checklist_route_match` 节点按需求匹配业务/子业务，
  有建议候选就自动加载对应清单注入用例设计 prompt，要求逐条核对覆盖并在用例卡片标注来源；
  空库 / 无匹配静默跳过；已路由（用例回炉重生成）不重复匹配。
- **导入**：清单来源不限于本服务沉淀——可用 CLI `checklist` 子命令 / Web 手写清单入库
  （AI 按 8 分节规范归纳为 scenario.md + checklist.md，预览确认后写入）。
- **采纳 = 评审通过**：测试场景卡逐条勾选「采纳」，终审门禁弹出后点「✓ 提交评审」
  一键通过（`state.adopted_cases` 记录采纳集）；终审弹窗直接点「通过」等价——勾选了
  用例即走采纳链路，未勾选会先确认（直接通过则不采纳、用例不入库，通过后仍可
  「☰ 沉淀」归纳）。不做采纳则终审门禁照常通过/驳回。
  **采纳即登记**：被采纳的用例同时写入持久**用例库**（`data/case_library/<会话>.jsonl`，
  完整结构化字段 + `adopted_at` 溯源；`DEVFLOW_CASE_LIBRARY_ROOT` 可改库根），会话删除
  不丢失，跨会话可管理、可独立沉淀；通过后的 toast 可一键「☰ 用例库」直达查看。
- **评审期人工补录用例**：终审门禁待决（或流程完成后）可在测试场景卡点「＋ 添加用例」
  （工具条或表格底部 ghost 行，两者都走同一表单，不做表格内自由行编辑）——按用例规范
  结构化填写（层级 / 优先级 / 类型 / 标题 / 前置 / 步骤 / 预期 / 数据要求 / 依据），
  或在表单顶部粘贴场景描述由 AI 提取回填；提交时默认 AI 规范化措辞（失败自动降级原文，
  不阻塞录入）。用例编号自动接续（`TC-{max+1}`，只追加不重编，`adopted_cases` 按编号
  引用），标记 `origin=manual`（表格「人工」徽标，可删除；AI 用例不可删），自动勾选
  采纳；`state.manual_cases` 镜像暂存——评审驳回 AI 重出用例全局重编后自动追加回末尾。
  CSV / MD 导出新增「来源」列（人工 / AI）。
- **沉淀**：评审通过后服务端主动询问——AI 归纳（预勾选采纳的用例）/ 手写清单
  （AI 规范化）/ 暂不；也可随时在测试场景卡点「☰ 沉淀」。归纳时标记业务类型
  （选已有或新建），目标目录已有清单自动合并去重，`sources` 跨次累积，预览确认后入库。
- **用例库（跨会话采纳资产）**：TC-CHECKLIST 抽屉新增「用例库」页签——按来源浏览
  登记用例（关键词检索），单条删除 / 整来源注销 / 导入外部用例文件；勾选任意子集
  点「✦ 沉淀所选」即 AI 归纳为清单条目入库，**不经需求澄清 → 用例生成全流程**。
- **用例模板提取（自己写的用例 → 结构化表格）**：用例库页签点「✎ 文本提取」——粘贴
  （格式不限：Excel 复制的段落、聊天记录、markdown）或上传 .docx/.txt/.md，AI 一次性
  整段解析为结构化用例表格（**只整理不创作**：不补写新场景、没写的字段留空）；表格
  勾选后两条去路：**登记入用例库**（collection，缺编号自动补 `IMP-*`、`origin=manual`、
  来源标签可自定义），或**直接归纳为清单条目**（跳过入库直通沉淀，`sources` 记 `extract`）。
  AI 全挂 / mock 兜底时明确报错不展示编造数据；解析不出用例（输入里没有）同样明确提示。
- **CLI**：`devflow checklist init`（生成模板 + payment 示例 + 内置通用清单：HTTP 接口 / 前端
  鉴权·布局·易用 / 数据库 SQL / Shell 脚本 / Skill 设计 / Agent 设计 / 自动化流水线 / 单元测试，
  共 172 条，`--no-general` 跳过）· `list`（库树）· `show <业务路径>` · `rm <业务路径>`（删除清单目录，
  删后可重新发布）· `distill --business <目录> [--ids/--thread/--keyword]`（独立沉淀：从用例库
  选用例归纳入库，`--yes` 跳过确认）。`devflow cases list / rm / import`：用例库管理——
  `list [--thread/--keyword]` 跨会话列用例、`rm` 删单条或 `--thread` 注销来源、`import`
  导入 `.csv`（CaseCraft 导出格式）/`.json`（用例数组或 test_report）登记入库（如 spec 自动
  模式导出的 `casecraft-tests-*.csv` 回灌）。CLI 终审 `approve` 后跟采纳清单（`all` /
  场景表序号 / TC 编号，如 `approve 1,3-5`）同样采纳即登记。
- **库浏览**：顶栏「☰ TC-CHECKLIST」（testcases 检查清单）从右侧展开浏览抽屉，分
  「清单库 / 用例库」两个页签——清单库页签提供标题导航 +
  关键词检索（命中的检查点直列并高亮，点击直达原文位置），库根可切换（项目根模式读
  `<项目>/.checklist`，或直接指定库根），点标题用模态框阅读详情（scenario 路由标签 +
  checklist 分节条目，轻量 markdown 渲染），不打断当前会话；沉淀 / 导入 / 手写入库后的
  提示可一键「查看」定位新业务。

## 文档摄入

需求文档直接读成文本喂进会话：CLI `devflow new --from-doc 需求.md` / `devflow spec 需求.docx`，
Web 在消息里直接写路径由 Agent 自己读。支持 `.docx / .txt / .md`，不再有目录层、分章切片或
文档分析器开关（`DOC_*` 已全部删除）。

## 本地执行档案与预检（自动，兼容保留）

把需求翻成用例不是终点：**解读需求**之后，还得知道「在哪测、怎么操作、动哪些代码、什么不能做」，
测试才真正可执行。制图之后、代码检索 / 测试设计之前，流程自动立一份**测试环境档案**并做
**确定性预检**（不再弹人工确认；要改档案用 `devflow env set`）。

**档案内容**（机器能确定的自动填充并标「自动探测」，可用 `--set-env` / `env set` 补充）：

| 块 | 字段 | 作用 |
| --- | --- | --- |
| 平台与连接 | `platform` / `access` / `host` | 本机还是远程；中文 Windows 默认代码页 936 |
| 部署形态 | `deploy_form` / `service_type` | 决定**自动化模式**：桌面应用 / Web 服务 / 后台常驻 / 脚本 / 库；脚本拉起 / Tomcat / systemd / Windows 服务 / Docker / K8s … |
| 组件与操作 | `components[]` | 被测程序是什么、启停与重启命令、日志、端口、服务地址（服务型部署还会提示「源码改动需重新部署才生效」） |
| 数据库 | `databases[]` | 测试库类型 / 地址 / 端口 / 字符集（只探端口，不在档案里存密码） |
| 变更范围 | `change_scope` | Git 仓库 / 分支 / 基线 commit..目标 / 限定路径 → 解析出本次升级涉及的代码 |
| 工具链 | `toolchain` | 声明测试必需的工具（python / pytest / node / bash / go / rg / fd / jq / curl / ssh / mysql / psql / java / docker…） |
| 约束 | `prohibitions` / `banned_tools` / `encoding` | 禁止事项（如 Windows 禁用 PowerShell，门禁上一键采纳）、硬拦截的工具、文件编码 |
| 执行 | `python_exe` / `env_vars` / `notes` | 跑 pytest 的解释器与环境变量（目标项目虚拟环境） |

**预检**（不调 LLM，`devflow env check` 可单独跑）：平台与连接是否自洽 → 自动化模式能否在本机执行
→ 工具链 `which` + 版本 → 测试解释器（能否起 / 装没装 pytest / 标准输出编码）→ 项目文件编码抽样
（UTF-8 / UTF-8 BOM / GBK / CP936 / GB18030，**含往返稳定性**）→ 变更范围（仓库 / 分支 / commit
范围 / 改动文件）→ 组件与数据库 TCP/HTTP 可达性 → 禁止事项冲突。任一项未通过不阻断流程，结论
落 checkpoint 并在 Web 产物卡与 CLI 展示；远程目标机的编码与工具如实标「未检查」，不冒充已确认。

**指导测试**：档案渲染为「测试环境档案」段，注入测试设计与代码修改指令；自动化模式决定用例层级与断言方式（本机 pytest / 脚本运行 / 服务接口
测试 / 远程 / 界面），组件的启停与日志、库表、变更文件、编码口径、禁止事项都写进前置条件与步骤。
`test_run` 按模式决定跑不跑：本机做不了的模式带原因跳过，不误判失败。

**用例 → 可执行脚本（test_script）**：用例设计完成后、执行之前，按自动化模式把用例翻译成
可执行 pytest 套件——本机 pytest（可 import 被测模块）/ 脚本运行（subprocess 断言退出码与输出）/
服务接口（httpx 调 BASE_URL，默认取档案里的服务地址）；套件落在 `<项目>/.devflow_tests/`（含
conftest、双平台运行器、README），远程环境同样生成但不在本机执行，随导出以脚本包交付（Web
测试卡「下载脚本包」）。**执行口径**：本机模式跑生成的套件；远程 / 界面模式只交付用例与脚本、
不执行；生成脚本出现收集/导入错误时直接带报告进人工验收（不把脚本问题当业务问题回修代码）。生成失败（模型不可用/输出不合规/语法错）如实记录并退回「跑项目现有测试」，
绝不伪造脚本。

**CLI**：

```bash
devflow new --set project_root=D:/work/order --set-env platform=windows --set-env encoding=gbk
devflow env show --id <tid>            # 看档案与最近一次预检
devflow env set <tid> -s change_scope.base_ref=abc1234 -s toolchain=python --adopt no_powershell
devflow env check --project-root D:/work/order   # 训练/部署前预检；不通过退出码 1
```

**Web**：新会话「⚙ 运行配置」里的「测试环境」区可预填 平台 / 连接方式 / 部署形态 / 文件编码 /
数据库 / 禁止事项（可选，填了在输入框上方显示 chips）；预检结果随流程自动落 state 并出
「测试环境档案」卡；用例跑完出「自动化测试脚本」卡，可「↓ 下载脚本包」（zip：pytest 套件 +
运行器 + README）。

**编码基准（GBK 环境关键约束）**：已有文件一律按自身编码与行尾改写（GBK 仍是 GBK、CRLF 仍是
CRLF），往返不稳定的文件拒绝改写；新文件按档案口径（声明 > 项目探测 > UTF-8）；目标编码表示
不了的字符（如 GBK 里的 emoji）整批拒绝，绝不静默替换。

## 架构一览

```
┌────────────────────────────────────────────────────────────┐
│            客户端：Web Shell (SSE)  ·  CLI (rich)           │
├────────────────────────────────────────────────────────────┤
│  事件层 devflow/events.py（唯一事件源：stage/artifact/gate/  │
│  node_done/token/question/error，两个客户端共用）             │
├────────────────────────────────────────────────────────────┤
│  LangGraph 编排 devflow/orchestrator.py                     │
│  compress → clarify_extract → clarify_validate ─┬→ 追问     │
│      └→ requirement_review(门禁1·需求确认) ──────┘            │
│         → graph_generate（种类按需求自动判定）               │
│         → env_check（环境档案自动预检，非门禁）              │
│         → code_search → graph_render → code_gen → apply_code│
│         → checklist_route_match（自动加载业务清单）          │
│         → test_gen → test_script(按环境生成脚本) → test_run  │
│         → review(门禁2·人工验收) → END                       │
├────────────────────────────────────────────────────────────┤
│  Providers：AgentHub(ACP 会话) · Archify · Mock              │
│  Checkpoint：SQLite（data/checkpoints.db，断点恢复/会话管理） │
└────────────────────────────────────────────────────────────┘
```

## 目录结构

```
devflow/            核心包：编排 / 节点 / 事件 / LLM 客户端 / Provider / Schema
  testenv.py        测试环境档案（模型 / 自动填充 / 自动化模式 / 禁止事项 / 指导文本）
  preflight.py      环境预检（工具链 / 编码 / 变更范围 / 可达性）
  encoding.py       编码探测与保真读写（GBK / CP936 / GB18030 / 往返稳定性）
  environments.py   全局部署环境文档库（自然语言规范化 / 缺口提示）
  code_repos.py     独立代码仓库库 + 按显式分支解析本地/git 源
  env_binding.py    需求会话的环境 + 多仓库绑定与 handoff 注入
  notebooks.py      需求记事本（业务线 / 时间线条目 / 拷问对话 / 方案校验）
  runbook.py        业务线路 Runbook（指纹新鲜度 / teardown 验证闸门 / 注入）
  runbook_distill.py 从已验收会话真实执行事实归纳 runbook 草稿
  artifacts_docs.py 交付文档产物（SUMMARY / SPEC / CASES / TASKS）+ 可选图示
  nodes/            LangGraph 节点（澄清、需求确认、制图、环境预检、检索、生成、清单路由、测试、验收）
  providers/        执行层（agenthub ACP 会话 / archify 制图 / mock 兜底 + envelope 契约）
  checklist/        业务清单库（.checklist）：扫描路由 / 沉淀归纳 / 脚手架
  skills/           内置技能文档（environment-normalize.md 环境规范化）
web/                Web Shell：FastAPI 服务 + 静态前端（原生 JS，无框架）
tests/              pytest 单测（live 用例需 LLM_LIVE_TESTS=1 才执行，默认跳过）
packages/agent-hub-py/  独立 ACP 会话库（ACP / Pi 适配，uv workspace 成员）
QUICKSTART.md       5 分钟上手指南（推荐从这里开始）
data/               SQLite checkpoint（会话数据）+ checklist/environments/repos/notebooks/case_library 全局数据
```

## 开发

```bash
python3 -m playwright install chromium  # 首次运行前端端到端测试前安装浏览器
python3 -m pytest -q                    # 全量单测（含 packages/agent-hub-py/tests 与 Playwright UI 端到端；live 用例默认跳过）
python3 -m devflow.cli check-llm        # Agent 连通性自检
```

## 已知限制

- 仓库历史中出现的测试 Key 已吊销，不可使用；LLM 与执行层都走 Agent，无供应商 Key 配置
- 检索 / 改码 / 测试设计走**同一 Agent 会话**（ACP），需要本机装好 `opencode`（`opencode auth login`）
  或 `pi`；离线 / CI 设 `DEVFLOW_PROVIDERS=mock`
- **破坏性变更**：多供应商开关（`OPENCODE_*` / `PI_*` / `CODE_*_PROVIDER` / `TEST_GEN_PROVIDER`）、
  文档目录层（`DOC_*`）与环境确认/图种类/制图评审/清单路由/feature 拆分门禁均已删除，残留配置被忽略；
  CLI 的 `setup` / `check-providers` 与 `/library` 独立页已删除
- 会话列表不含墙钟时间（checkpoint 未存时间戳），按最近活动排序
- 远程环境与桌面 UI 自动化：只产出可拿到目标环境执行的用例与脚本，不在本机代跑（test_run 带原因跳过）；环境预检在 devflow 所在机器上跑，远程目标机的编码与工具需人工确认（标「未检查」）
- 自动化脚本由模型按用例生成，断言质量取决于模型与被测系统可观测性；无法自动化的用例以 `pytest.skip` 标注原因，不会伪装通过
