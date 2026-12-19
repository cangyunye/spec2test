# QUICKSTART · 5 分钟上手

> 前置：Python ≥ 3.11。本指南对应当前版本的 Web Shell 与 CLI；全貌见 [README.md](README.md)。

## 1. 安装与配置

```bash
cd spec2autotest
pip install -r requirements.txt
cp .env.example .env
opencode auth login          # 或直接运行一次 pi 完成登录
```

DevFlow 不直连任何 LLM 供应商：澄清 / 制图 / 用例 / 脑补都在 **ACP Agent 会话**里完成，
检索 / 改码 / 测试设计也复用同一条会话（一条流程线程一条会话）。所以没有 Key、`base_url`、
模型池要填——模型由 Agent 本体凭据 + `AGENT_MODEL` 决定。按需在 `.env` 里调整：

```bash
DEVFLOW_AGENT=opencode                        # opencode | pi
#AGENT_MODEL=opencode-go/deepseek-v4.1-flash    # 留空 = Agent 本体默认
LLM_USE_MOCK_FALLBACK=1                       # Agent 不可用时用演示数据兜底（生产可设 0）
DEVFLOW_PROVIDERS=agent                       # =mock 时检索/改码/用例全走 Mock（离线/CI）
DEVFLOW_ARTIFACTS_AUTO=1                      # 阶段推进时自动同步 artifacts/<tid>/ 四份人读文档
DEVFLOW_DIAGRAM_MODE=mermaid                  # off | mermaid（默认）| archify（ACP 技能，非阻塞）
```

自检：

```bash
python3 -m devflow.cli check-llm         # Agent 一轮最小调用（约 50 token）
```

Web 服务启动时若未检测到 `.env`，会打印一次性 Mock 模式提示（不影响启动）。

## 2. 启动 Web UI

```bash
python3 -m uvicorn web.server:app --port 8100
```

打开 **http://127.0.0.1:8100**。若 8000 等端口被其他项目占用，换任意空闲端口即可（下文以 8100 为例）。

启动后右上角有一个配置状态徽章：

- **Agent 名称**（如 `Agent opencode`）：LLM 与执行层都走该 Agent 会话，输出为真实结果；
- 带 **Mock 兜底** 字样：Agent 不可用时 LLM 步骤返回演示数据，流程仍可跑通。

界面左侧是五区导航：

| 入口 | 用途 |
|---|---|
| **工作台** | 待处理门禁与进行中 / 可继续任务，点「＋ 新建任务」开始一轮；顶部可快捷进入「全部任务」 |
| **任务** | 全部任务列表，支持按标题 / 环境 / 仓库检索与状态筛选；点任务恢复完整对话、产物与挂起门禁 |
| **测试资产** | TC-CHECKLIST 清单库与跨会话用例库（浏览、检索、导入、文本提取、沉淀所选） |
| **需求记事本** | 按业务线维护需求时间线，可选拷问澄清与六段式方案，供新建任务引用 |
| **环境与代码源** | 维护全局部署环境文档与独立代码仓库库（新建任务时可绑定） |

顶栏另有「☰ TC-CHECKLIST」「🌐 环境」「Agent/模型」与暗 / 亮主题切换快捷入口。

## 3. 走通第一个全流程

1. **（可选）先准备全局资产**：
   - **环境与代码源**：新增部署环境文档（最小表单可填 id / name / kind + 标签 + 自然语言正文，点「✦ 整理并检查」自动补全标准头部与缺口提示）；在「代码仓库」页签登记本地目录或 git 地址。环境不写仓库、仓库不写分支，新建任务时再显式选择。
   - **需求记事本**：新建业务线并添加需求条目，可写原始笔记、与助手多轮拷问澄清、生成六段式方案；不生成方案时也可直接引用原始笔记。
2. **新建任务**：在工作台或任务页点「＋ 新建任务」进入输入区，可先在输入框上方选择：
   - **部署环境**：从环境文档库选择（也可不选，沿用下方本地执行档案）；
   - **业务类型**：显式指定清单库业务（不选则 AI 自动路由）；
   - **需求记事本**：选择条目后把方案 / 原始笔记填入输入框，可编辑后发送；
   - **⇪ 导入需求文档**：支持 `.md` / `.txt` / `.docx`，或直接把文件拖到输入框上；也可直接描述需求。
3. **⚙ 运行配置**（可选）：输入框右侧 ⚙ 可设置 project_root、目标模块、边界场景、验收标准、测试环境档案字段等；
   这些字段与新建任务前置选择一样**仅在新会话创建时生效**，已设置项会以 chips 显示在输入框上方，可逐个删除。
4. **需求澄清**：AI 会针对缺失信息追问，在输入框里回答即可；顶部步骤条实时显示当前阶段。
   - 需求**有缺口**时：首轮追问下方会弹**澄清方式选择卡**——「🧠 头脑风暴」逐条探讨或
     「🔥 拷问」逐题深挖；不选也行，直接在输入框补充内容即可；
     之后随时可用指令切换，「退出头脑风暴 / 退出拷问」回到普通列表模式；
     这两种模式下轮次上限更宽（`CLARIFY_DIALOG_MAX_ROUNDS`，默认 12）。
5. **需求确认（门禁 1/2）**：澄清完备后、制图前弹出确认窗，把需求字段逐项摊开。
   - 每个字段标注来源：**「AI 推断」= 模型从描述里提炼/脑补的内容**，需重点核对；
   - **只有存在 AI 推断字段时才会弹这个窗**——全字段都出自你的原话时直接放行，不打扰；
   - 可就地修改任意字段，点「确认需求」后**只有被改动的字段**会写回；
   - 也可点「驳回，先补充需求」——本轮结束，补充描述后重新澄清，再走一次确认。
6. **自动推进**：确认需求后，逻辑图（种类按需求自动判定）、环境预检、代码检索 / 生成、
   业务清单路由、测试设计与真实执行全部自动推进，每个节点完成都会显示耗时。
   **仅需求模式**：如果不提供项目代码（⚙ 配置里不填 project_root，或澄清时说明没有现有代码），
   自动跳过代码检索与生成，直接基于需求 + 逻辑图设计**端到端测试用例**；
   人工验收驳回时会回到测试用例设计（而不是代码生成）。
7. **人工验收（门禁 2/2）**：展示变更文件数、测试通过 / 失败、覆盖率等统计；可驳回带意见回修。
8. **导出与沉淀交付物**：验收通过后，测试场景表支持按层级 / 优先级 / 关键词筛选，导出 **CSV / Markdown**、
   一键复制；底部「导出交付物」条可打包整会话的 **Markdown 汇总 / JSON**；任务页「✎ 交付文档」可在线预览
   SUMMARY / SPEC / CASES / TASKS 四份文档。测试卡可勾选「采纳」用例并登记入跨会话用例库；
   验收通过且有真实测试执行记录的会话可打开「业务线路（runbook）」沉淀，预览确认后写入清单库对应业务目录
   （新步骤一律未验证，teardown 仅已验证步骤会被注入）。

其他常用操作：

- **会话 / 任务管理**：任务页点任一任务恢复完整上下文（对话、产物、阶段，挂起中的门禁也会弹回）；删除任务会同时清理 checkpoint（二次确认）；
- **测试资产**：「☰ TC-CHECKLIST」与左侧「测试资产」可切换「清单库 / 用例库」页签，浏览业务清单、检索检查点、导入/文本提取用例、勾选沉淀；
- **需求记事本**：左侧「需求记事本」按业务线维护条目；方案校验会标出缺失章节与 TODO 占位符；
- **终止 / 继续**：流程推进中输入框右侧的发送键（↑）会变成 **■ 终止**，点击即请求终止；终止后进度不丢，发送键变绿色 **⏵ 继续**，点击从断点续跑；想换方向可用对话流里的「⟲ 从此重来」回退；
- **◐ 主题**：右上角切换暗 / 亮双主题，自动记住偏好。

## 4. 执行后端与权限

检索、改码、测试设计全部走**同一条 Agent 会话**（`devflow/providers/agenthub.py`），
上下文跨阶段连续；制图走 Archify（Node/CLI 缺失时自动回退 Mermaid 文本）；
`DEVFLOW_PROVIDERS=mock` 时全部换 Mock。`DEVFLOW_AGENT=opencode|pi` 选执行体，
`AGENT_MODEL` 选模型（Web 顶栏「Agent」面板可搜可刷新）。鉴权由 Agent 本体管理
（`opencode auth login`，Pi 直接运行 `pi` 登录）。

**权限四态**（`DEVFLOW_AGENT_PERMISSION_MODE`）：`plan` 只读 / `scope` 只写需求产出目录
（`AGENT_OUTPUT_DIR/<序号>-<名称>/`）/ `build` 项目读写（默认）/ `auto` 全自动（须显式选，
结果标「未获人工确认」）。权限请求与 Agent 提问会推到 Web/CLI；超时按拒绝/取消收尾，
不会静默放行。要逐次确认写入需设 `AGENT_CONFIRM_WRITES=1` 或 Agent 本体 `permission.*=ask`。

运行中看事件流：每个阶段完成都有 Agent 事件（`✓ 本阶段由 opencode · <model> 完成`）；
事后看产物（`test_report.json` 的 `session_id`、`devflow spec` MD 报告的决策时间线）。

## 5. CLI 用法（与 Web 共享会话数据）

```bash
python3 -m devflow.cli new                    # 新会话（澄清 → 需求确认 → 制图 → 代码/用例 → 终审）
python3 -m devflow.cli new --from-doc requirements.md   # 从文档读取需求（直接读文本喂入）
python3 -m devflow.cli new --diagram archify --artifacts # 可选：ACP 调 Agent 出图 / 自动生成交付文档
python3 -m devflow.cli spec requirements.md   # 一次性自动全流程（无评审，导出 CSV + 过程 MD）
python3 -m devflow.cli resume <thread_id>     # 断点续跑
python3 -m devflow.cli list                   # 列出所有会话
python3 -m devflow.cli export <thread_id>     # 导出产物到 ./artifacts/<thread_id>/
python3 -m devflow.cli check-llm              # Agent 一轮最小调用
python3 -m devflow.cli env show|set|check     # 测试环境档案查看 / 修改 / 预检
python3 -m devflow.cli checklist list|show|distill  # 业务清单库管理 / 独立沉淀
python3 -m devflow.cli cases list|rm|import   # 跨会话用例库管理 / 导入回灌
```

会话内命令：`:export` 导出产物、`:reset` 重开、`:quit` 退出。Web 与 CLI 共用 `data/checkpoints.db`，一边创建的会话另一边可以继续。

### 5.1 spec：一次性自动全流程（无人工评审）

一条命令从需求文档直接跑到验收，全程不打断：

```bash
python3 -m devflow.cli spec requirements.docx --out ./artifacts
# 可选：--set project_root=/path/to/repo --set existing_code_accessible=true  # 代码模式预填
#       --id my-thread                                                        # 自定义会话 ID
```

行为约定（与交互模式共用同一张图，只是驱动方式不同）：

- **两道门禁自动通过**：需求确认放行，验收自动采纳全部用例；其余节点本就自动推进；
- **需求文档信息不足时由 AI 脑补**：缺口字段由 LLM 给出最佳推断值，来源标 `inferred`，报告中逐字段标注「AI 脑补的最佳选择」（LLM 全挂走 mock 兜底时另行警示）；
- **产物落盘 `./artifacts/<thread_id>/`**：`casecraft-tests-<tid>.csv`（11 列用例表）、`casecraft-spec-<tid>.md`（全过程报告）、以及 `requirement.json` / `logic_graph.*` 等结构化产物；
- **不写 checklist 库**：跳过了人工用例过滤步骤，本会话产物不会沉淀进 `.checklist`；
  若想复用这批用例，可 `devflow cases import artifacts/<tid>/casecraft-tests-<tid>.csv`
  回灌用例库，再 `devflow checklist distill --business <目录>` 独立沉淀入库；
- 会话照常落 checkpoint，事后可 `devflow resume <thread_id>` 回看与继续。

## 6. 常见问题

| 现象 | 原因与处理 |
|------|-----------|
| 页面右上角显示「Mock 兜底」 | Agent 不可用，LLM 步骤输出演示数据；先 `opencode auth login`（或 `pi` 登录），再 `check-llm` 自检 |
| 报 LLM 调用失败 / 401 | Agent 登录凭据过期；重新 `opencode auth login`（或 `pi` 登录），再 `check-llm` 定位 |
| 8000 端口被占 | 换端口启动：`--port 8100`（任意空闲端口均可） |
| 代码检索始终 0 条 / mock | 检查 `DEVFLOW_PROVIDERS` 是否被设为 `mock`；真实执行需 Agent 可用且项目根可读 |
| 想彻底重跑某会话 | 左侧会话悬停 ✕ 删除（同时清理 checkpoint），再新建 |
| 想换 Agent / 模型 | 改 `.env` 的 `DEVFLOW_AGENT` / `AGENT_MODEL`（或 Web 顶栏 Agent 面板切换）后重启/新建会话即可 |
| 依赖报错 No module named fastapi/uvicorn | `pip install -r requirements.txt`（Web 依赖已含在内） |
| Agent 用哪个模型？ | `.env` 的 `AGENT_MODEL`（`provider/model`）；留空则用 Agent 本体默认。Web 顶栏 Agent 面板可搜索切换（对新建会话生效） |
