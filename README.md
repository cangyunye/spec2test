# CaseCraft · 需求到测试全链路 AI 工具

输入一段需求，CaseCraft 通过 LLM 完成需求澄清、可机读逻辑图生成、代码检索 / 生成、测试场景设计；在需求确认、制图评审与人工验收三处门禁由人把关——**模型从描述里推断（脑补）出的需求字段，必须经用户确认才能进入制图**，最终交付可导出的测试场景与产物汇总。

> 设计文档（架构 / 阶段可行性 / 协议）：见 [SPEC.md](SPEC.md) · 上手教程：见 [QUICKSTART.md](QUICKSTART.md)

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

- **全链路编排**：需求澄清 → 逻辑制图 → 制图评审 → 代码检索 → 代码生成 → 测试设计 → 人工验收，LangGraph 状态机驱动，SQLite checkpoint 断点续跑
- **对话式澄清双模式**：需求有缺口时，首轮追问下方弹出选择卡——「头脑风暴」一轮一问探索目的 / 约束 / 成功标准（附候选方向与推荐），「拷问」逐题施压验证（附推荐答案，回「同意」直接采纳），也可直接输入补充；需求清晰时反馈确认、无需再发散
- **双模式分支**：提供项目代码走完整链路（检索 / 生成 / 真实测试执行）；**不提供代码则走「仅需求模式」**——评审逻辑图后直接基于需求 + 逻辑图生成端到端测试用例；图只是设计参考，画不准时可在图种类门禁**一键「跳过制图」**——需求确认后直接进清单路由与用例设计（仅需求模式开放；代码模式下游消费图结构，不提供跳过）
- **系统化用例设计方法论**：融入 doc-based / functional testcase-generator 方法——正向 / 反向 / 边界值 / 等价类 / 状态流转 / 场景法六类设计策略，P0-P2 优先级，输出前质量自检；用例带标识与所属模块，导出为「概述 → 分模块用例 → 自检」的总-分结构文档
- **业务 Checklist 库（.checklist）**：测试设计前按需求路由本地业务清单库，**清单门禁每单必弹**——skill 式渐进披露，只读各 `scenario.md` 的路由标签匹配，确认后加载对应 `checklist.md` 注入用例设计并逐条核对覆盖；空库/无匹配时可直接上传 wiki/验收清单文档由 AI 按规范归纳入库；用例生成后逐条「采纳」即评审通过，采纳后 AI 归纳（或手写）沉淀新清单登记入库，库越用越厚，形成「导入/沉淀 → 路由 → 更准的生成」闭环
- **大文档集目录层（doc manifest）**：需求文档非常大、拆成多章节，另有接口专用 / 模型专用文档时，自动转「目录先行」模式——**文档类型自动识别，无需分类提交**：多份文档混合一次递入即可（JSON 精确判 OpenAPI/Schema，Markdown 按端点/字段密度启发，模糊回退需求），单一混合文档里的接口/模型附录章节也会自动挑出（不污染需求抽取，仍可按 id 引用；自动识别失手可用 --api-doc/--model-doc 人工纠偏）。摄入切成带稳定 ID 的章节/接口/模型目录，**只有目录进会话状态，章节正文留磁盘按需切片**：澄清阶段分章抽取需求字段（条目带章节出处对齐引用；接口/模型章节**按需求内容关联度挑选**后作为受限上下文参与抽取——入参/响应约束从这里来且契约优先于叙述，条目本身不进验收标准），feature 拆分按目录视图标注 doc_refs（章节/接口/模型），逐功能点派发时把 doc_refs 解析为「引用 + 原文切片」注入 handoff（接口报文与模型字段逐字给到子代理，附 manifest 路径可继续回查）。三入口共用同一套摄入编排（`devflow/doc_intake.py`，agent 优先 → 预算/失败回退本地，修一处三端生效）。CLI：`devflow new --from-doc 需求.md --from-doc openapi.json --from-doc models.md`（单一小需求文档原文直喂）；Web：`POST /api/doc/index`（kinds 可选，缺省自动识别）建目录后经 `doc_manifest` 建会话，或**对话框贴路径 + 点「载入文档集」**（前端检测到消息疑似含路径时弹确认 chip——载不载由用户显式点选，服务端不再猜测聊天意图；确认后 `POST /api/sessions/{tid}/doc/intake` 解析路径并摄入，支持 POSIX 与 Windows 盘符路径、含空格/中文/引号的路径——token 切分失败时按文件系统「最长存在前缀」扫描兜底；目录一层展开白名单文档；载入回执与跳过清单走通知渠道（state.notices + SSE），**不进对话流**，LLM 只见真实对话；残余正文按普通消息发送，纯路径消息零占位直接起抽取轮）。**文档分析器可切换**：`DOC_ANALYZE_PROVIDER=auto|local|opencode|pi`——auto（默认）在本机装了 opencode/pi 时由 agent 直接读取语料并梳理关键要素（需求字段 + 接口/模型目录摘要，失败自动回退本地解析），local 走服务端确定性摄入 + 分章抽取；注意 agent 与服务同一文件系统，跨机器路径同样读不到；文档抽取字段在需求确认门禁标「文档抽取」强制核对（与 AI 推断同待遇——是模型对文档的提炼，不是原文照抄）
- **测试环境档案 + 环境预检（指导测试的前提）**：制图评审后、代码检索/测试设计前先立「测试环境档案」——平台与连接方式、部署形态（Windows 桌面 / Web 服务 / Linux 后台；脚本拉起 / Tomcat / systemd …→ 决定自动化模式）、被测组件与操作方式、数据库、变更范围（Git 仓库 / 分支 / commit 范围）、工具链、禁止事项、文件编码。确定性预检逐个确认工具是否就位（Python/pytest、Node、bash、go、rg、fd、jq、mysql、psql…）、中文环境编码（UTF-8 / GBK / CP936 / GB18030，含往返稳定性）、变更范围能否解析、组件与数据库是否可达。档案与预检结论作为「测试环境档案」段注入测试设计与代码修改指令；本机做不了的模式（远程 / 桌面 UI）如实标注、不假装执行。CLI：`devflow env show / set / check`（`env check` 不通过退出码 1，可在动测试前拦截）
- **用例 → 可执行自动化脚本（按测试环境）**：用例设计完成后，按自动化模式把用例翻译成可执行 pytest 套件（本机 / 脚本 / 服务接口），并生成平台运行器（Windows `run_tests.bat`、Linux `run_tests.sh`）与 README；落在 `<项目>/.devflow_tests/`（Web 测试卡可下载脚本包 zip）。**配置确认才执行**：本机模式真实跑生成的套件；远程 / 界面模式只交付脚本不执行；跳过环境确认则只交付用例与脚本。生成失败如实记录并退回项目现有测试，绝不伪造脚本
- **中文环境编码安全（GBK 防错乱）**：落盘按原文件编码与行尾写回（GBK 老脚本不会被转成 UTF-8、CRLF 不会被改成 LF），解码→编码不能逐字节还原的文件拒绝改写，新内容含目标编码表示不了的字符整批拒绝；pytest 输出按子进程实际编码解码（中文 Windows 代码页 936）；agent 就地改写后的编码守卫把被转码的文件按原编码写回、中文被替换成 U+FFFD 的还原并剔除
- **三门禁人工把关**：① **需求确认**（制图前）：把需求字段摊开给用户核对，每个字段标注来源（用户原话 / AI 推断），只有存在 AI 推断字段时才打断——可就地修改字段值后确认，或驳回继续补充需求；② **逻辑图评审**；③ **最终验收**。后两处**驳回必须带修改意见**，意见回传给制图 / 代码生成节点做针对性修正；清单路由、feature 拆分确认与**测试环境确认（env_review）**还各有一道环节门禁（环境门禁代码模式必弹，可就地改档案并重新预检）
- **Web Shell（推荐）**：黑白双主题界面，聊天式单入口、LLM 逐字流式输出、节点级耗时进度、逻辑图缩放 / 平移 / 节点检查器、测试场景表筛选与 CSV / Markdown 导出
- **运行中终止与断点继续**：流程推进时输入框的发送键就地变「■ 终止」，点击在当前节点边界协作停下（LLM 生成近乎即时；真实测试执行等长节点等到节点收尾），断点落在最后一次节点完成的 checkpoint——输入框变「⏵ 继续」可从断点续跑，刷新页面后仍恢复该状态；终止后也可用「从此重来」回退换方向
- **CLI 孪生客户端**：同一套图与事件协议，`devflow setup / new / spec / resume / list / export / env / checklist / cases / check-providers / check-llm`（`new --set-env` 预填档案）
- **spec 一次性自动全流程**：`devflow spec requirements.docx` 一条命令跑完「澄清→制图→检索→生成→测试→验收」——全部门禁自动按推荐通过，需求缺口由 AI 直接脑补（逐字段标注「AI 脑补的最佳选择」，来源标 inferred），本地导出用例 CSV 与全过程 MD 报告；因跳过人工用例过滤，**不写入 checklist 库**
- **永不卡死的演示模式**：未配置 API Key 时自动 Mock 兜底，全流程可跑通（输出为演示数据）
- **可插拔 Provider（执行器可替换）**：检索 / 制图 / 代码生成 / 测试生成各能力独立选择
  codegraph / opencode / pi / llm / mock 后端；外部 Agent 只承担执行，可随时替换（见下节定位说明）

## 定位：DevFlow 只做编排，执行交给可替换的 Agent

DevFlow 自身只负责**编排**——需求澄清、逻辑图生成、三门禁评审、全局状态权威（Single Source
of Truth）、断点续跑与产物交付。真正「读代码、改代码、跑测试」这类专业活，交给外部编码
Agent（OpenCode / Pi 等）执行。这样设计有三个明确意图：

1. **接入专业能力，不自研重造**：外部 Agent 是专业 skill 与「代码检索 → 修改 → lint / 测试
   修复」轮询的载体——它们在目标项目里自主检索与多轮修复，**循环到产出一个可接受的产物**，
   再以结构化结果交回 DevFlow。DevFlow 不做代码生成，只负责派发任务与验收结果。
2. **随时可替换、可迭代**：Provider 抽象把「能力」和「实现」分开，四个能力各自独立选后端。
   换 Agent（如 OpenCode → Pi）、换版本、换模型都只改 `.env`，编排、门禁、checkpoint
   与前端全部不动；接入新 Agent 也只需实现同一套 Provider 接口。
3. **可横向对比不同 Agent 的效果**：同一份需求可以换后端各跑一遍，在相同的门禁流程与产物
   结构下对比实际产出（用例质量、改动幅度、lint / 测试通过率），为选型提供依据。

不接任何外部 Agent 也能跑：默认主路径是 LLM 直连 + 本地 pytest 真实执行，未配置时自动 Mock
降级，这是演示与 CI 的基线。

## 快速开始

```bash
pip install -r requirements.txt
python3 -m devflow.cli setup                          # 首次启动引导：检测 → 装服务 → 配 .env
python3 -m uvicorn web.server:app --port 8100
# 打开 http://127.0.0.1:8100，输入框直接描述需求回车即可
```

`setup` 向导会检测 `.env` 与外部服务（OpenCode / Pi / CodeGraph / Archify），多选引导安装缺失项
——CodeGraph 从 GitHub Releases 下载（SHA256 校验），Pi 走 `npm install -g
@mariozechner/pi-coding-agent`（装完先交互运行一次 `pi` 完成模型登录）——网络超时 / 失败
自动降级为手动指引并跳过；按已装服务写好 `.env`，最后输出供应商测试与启动指令。配置真实 LLM：`cp .env.example .env` 后填入 DeepSeek /
SiliconFlow 等 OpenAI 兼容服务的 Key（不配置则 Mock 演示模式）。完整步骤与 CLI 用法见
**[QUICKSTART.md](QUICKSTART.md)**。

## 业务 Checklist 库（.checklist）

测试设计前，CaseCraft 会按需求路由本地业务清单库（每单必弹确认门禁，空库/无匹配时支持
直接上传清单文档入库）；确认后把检查清单注入用例设计，用例逐条采纳即评审通过，
评审通过后可把用例（AI 归纳或手写）沉淀回库。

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

- **路由（每单必弹）**：进入测试设计前，`checklist_route` 节点按需求匹配业务/子业务并弹出确认门禁——
  有候选展示 AI 预选勾选树（可取消勾选）；空库 / 无匹配同样必弹，提供
  「上传清单文档入库」「查看清单库」「跳过」入口，清单环节永远可见；
  已路由（用例回炉重生成）放行不重复弹。确认后清单内容注入用例设计 prompt，
  要求逐条核对覆盖并在用例卡片标注来源。
- **导入**：清单来源不限于本服务沉淀——在路由门禁上传 wiki 页面 / 验收清单 / 用例文档
  （.md / .txt / .docx ≤5MB），AI 按 8 分节规范归纳为 scenario.md + checklist.md，
  预览确认后入库（frontmatter `sources` 记 `import:<文件名>`），并可当场勾选注入本单。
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
  清单路由门禁的空库 / 无匹配卡同样提供「☰ 从用例库沉淀清单」入口。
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
  checklist 分节条目，轻量 markdown 渲染），不打断当前会话；清单路由门禁可点「👁 预览」
  先看清单内容再确认注入，沉淀 / 导入 / 手写入库后的提示可一键「查看」定位新业务；
  也可直接访问 `/library` 独立文档页，展示库全树（只读），支持切换 `project_root` / 库根、
  关键词检索与 P0–P2 筛选。

## 上下文窗口与语料预算（调参）

两条文档处理链的上下文归属不同，按模型窗口选：

| 链路 | 上下文由谁控制 | 适合 |
| --- | --- | --- |
| `DOC_ANALYZE_PROVIDER=local`（默认回退） | devflow：切章 → 按批并发子任务 → 确定性合并 | 任意模型，尤其小窗口本地模型——上下文重排 + 多子任务 |
| `DOC_ANALYZE_PROVIDER=opencode/pi` | agent CLI 的模型：一个任务读完整个语料 | 大窗口模型（128k+）；小窗口会静默截断，勿用 |

**provider 显式声明窗口**（未知/自定义模型按此值生效，小模型可低于 128k 下限）：

```json
LLM_PROVIDERS_JSON='[
  {"name":"local-32k","base_url":"http://127.0.0.1:8000/v1","model":"my-32k","context_window":32768},
  {"name":"ds","base_url":"https://api.deepseek.com/v1","api_key":"…","model":"deepseek-flash","context_window":158000}
]'
```

**local 分章抽取的参数预设**（按模型窗口二选一）：

- 大窗口（128k+）：`DOC_EXTRACT_BATCH_CHARS=100000`、`DOC_EXTRACT_MAX_CHAPTER_CHARS=20000`
  （默认 12k/6k 太保守，长章节尾部会被截断）
- 小窗口（16k~32k）：保持默认 `12k/6k`，`DOC_EXTRACT_CONCURRENCY=2~3`

**agent 整语料模式的预算保护**：`DOC_ANALYZE_MAX_CORPUS_CHARS`（默认 120000，按估算字符数）
——超出自动回落 local 分章抽取并在回执注明，避免小窗口模型在 agent 内部静默截断；
32k 本地模型经 agent 分析时建议调到 `20000~30000`。

## 测试环境档案与预检（指导测试）

把需求翻成用例不是终点：**解读需求**之后，还得知道「在哪测、怎么操作、动哪些代码、什么不能做」，
测试才真正可执行。制图评审通过后、代码检索 / 测试设计之前，流程先立一份**测试环境档案**并做
**确定性预检**，由人在环境门禁上确认（代码模式必弹；仅需求模式只有带环境信息才弹）。

**档案内容**（机器能确定的先自动填充并标「自动探测」，其余在门禁上补）：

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
范围 / 改动文件）→ 组件与数据库 TCP/HTTP 可达性 → 禁止事项冲突。任一项未通过不阻断流程，结论在
门禁上摊开；远程目标机的编码与工具如实标「未检查」，不冒充已确认。

**指导测试**：档案渲染为「测试环境档案」段，注入 LLM 直连 / opencode / pi 三条测试设计链路（含逐
功能点派发）与代码修改指令；自动化模式决定用例层级与断言方式（本机 pytest / 脚本运行 / 服务接口
测试 / 远程 / 界面），组件的启停与日志、库表、变更文件、编码口径、禁止事项都写进前置条件与步骤。
`test_run` 按模式决定跑不跑：本机做不了的模式带原因跳过，不误判失败。

**用例 → 可执行脚本（test_script）**：用例设计完成后、执行之前，按自动化模式把用例翻译成
可执行 pytest 套件——本机 pytest（可 import 被测模块）/ 脚本运行（subprocess 断言退出码与输出）/
服务接口（httpx 调 BASE_URL，默认取档案里的服务地址）；套件落在 `<项目>/.devflow_tests/`（含
conftest、双平台运行器、README），远程环境同样生成但不在本机执行，随导出以脚本包交付（Web
测试卡「下载脚本包」）。**执行口径**：环境确认 → 跑生成的套件；用户在门禁上跳过环境确认 →
只交付用例与脚本、不执行；生成脚本出现收集/导入错误时直接带报告进人工验收（不把脚本问题当
业务问题回修代码）。生成失败（模型不可用/输出不合规/语法错）如实记录并退回「跑项目现有测试」，
绝不伪造脚本。

**CLI**：

```bash
devflow new --full --set project_root=D:/work/order --set-env platform=windows --set-env encoding=gbk
devflow env show --id <tid>            # 看档案与最近一次预检
devflow env set <tid> -s change_scope.base_ref=abc1234 -s toolchain=python --adopt no_powershell
devflow env check --project-root D:/work/order   # 训练/部署前预检；不通过退出码 1
```

**Web**：新会话「⚙ 运行配置」里的「测试环境」区可预填 平台 / 连接方式 / 部署形态 / 文件编码 /
数据库 / 禁止事项（可选，填了在输入框上方显示 chips）；制图评审后弹出「测试环境确认」门禁卡
（预检报告 + 字段可编辑 + 重新预检 + 确认 / 跳过），用例跑完出「自动化测试脚本」卡，可「↓ 下载
脚本包」（zip：pytest 套件 + 运行器 + README）。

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
│         → graph_type_select → graph_generate                │
│         → graph_review(门禁2·制图评审)                       │
│         → env_check → env_review(测试环境确认·预检)            │
│         → code_search → graph_render → code_gen             │
│         → checklist_route(清单路由确认) → test_gen           │
│         → test_script(按环境生成脚本) → test_run              │
│         → review(门禁3·人工验收) → END                       │
├────────────────────────────────────────────────────────────┤
│  Providers：LLM(OpenAI 兼容/Mock) · CodeGraph · OpenCode    │
│  Checkpoint：SQLite（data/checkpoints.db，断点恢复/会话管理） │
└────────────────────────────────────────────────────────────┘
```

## 目录结构

```
devflow/            核心包：编排 / 节点 / 事件 / LLM 客户端 / Provider / Schema
  testenv.py        测试环境档案（模型 / 自动填充 / 自动化模式 / 禁止事项 / 指导文本）
  preflight.py      环境预检（工具链 / 编码 / 变更范围 / 可达性）
  encoding.py       编码探测与保真读写（GBK / CP936 / GB18030 / 往返稳定性）
  nodes/            LangGraph 节点（澄清、需求确认、制图、三门禁、检索、生成、清单路由、测试）
  providers/        可插拔后端（mock / opencode / codegraph / archify）
  checklist/        业务清单库（.checklist）：扫描路由 / 沉淀归纳 / 脚手架
web/                Web Shell：FastAPI 服务 + 静态前端（原生 JS，无框架）
tests/              pytest 单测（live 用例需 LLM_LIVE_TESTS=1 才执行，默认跳过）
SPEC.md             需求与架构设计文档（评审稿）
QUICKSTART.md       5 分钟上手指南（推荐从这里开始）
data/               SQLite checkpoint（会话数据）+ checklist 全局库
```

## 开发

```bash
python3 -m pytest tests/ -q          # 全量单测
python3 -m devflow.cli check-providers   # 各后端可用性自检
```

## 已知限制

- 仓库历史中出现的测试 Key 已吊销，不可使用；请配置自己的 Key
- 检索 / 改码 / 测试设计走**同一 Agent 会话**（ACP），需要本机装好 `opencode`（`opencode auth login`）
  或 `pi`；默认 `CODE_*_PROVIDER=agent`，离线可切 `mock` / `codegraph`
- **破坏性变更**：自定义 HTTP 通道与 `OPENCODE_BASE_URL` / `OPENCODE_API_TOKEN` 已删除，
  残留配置被忽略；旧线程的 `opencode_sessions` 不再使用，恢复时按交接规则新建会话
  （旧 Agent 上下文不迁移，需求与已有产物仍在 state 里）
- 会话列表不含墙钟时间（checkpoint 未存时间戳），按最近活动排序
- 远程环境与桌面 UI 自动化：只产出可拿到目标环境执行的用例与脚本，不在本机代跑（test_run 带原因跳过）；环境预检在 devflow 所在机器上跑，远程目标机的编码与工具需人工确认（门禁标「未检查」）
- 自动化脚本由模型按用例生成，断言质量取决于模型与被测系统可观测性；无法自动化的用例以 `pytest.skip` 标注原因，不会伪装通过
