"""CLI 入口：交互式对话，演示全流程。

用法：
  devflow setup                           # 首次启动引导（检测 .env/服务 → 多选安装 → 配置 → 测试指引）
  devflow setup --check                   # 只打印检测报告，不交互
  devflow new                             # 新开会话（阶段一：澄清→制图）
  devflow new --full                      # 新开会话（全链路：澄清→制图→检索→生成→测试→验收）
  devflow new --from-doc requirements.docx  # 从 .docx/.txt/.md 文件读取初始需求
  devflow spec requirements.md            # 一次性自动全流程：无评审·缺口AI脑补·全按推荐，导出 CSV 用例 + 全过程 MD
  devflow resume <thread_id>              # 从已有会话断点继续
  devflow list                            # 列出所有会话
  devflow export <thread_id>              # 导出结构化产物（需求 JSON + 逻辑图 JSON/Mermaid）
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.json import JSON
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from .auto_run import export_artifacts
from .config import settings
from .doc_reader import read_doc  # noqa: F401 — 对外 re-export（历史脚本 from devflow.cli import read_doc）
from .events import events_from_stream
from .orchestrator import build_graph, build_graph_with_providers, initial_state

app = typer.Typer(help="AI-powered end-to-end dev workflow (Stage 1 MVP)")
console = Console()


# ═══════════════════════════════════════════════════════════════════
# 内部小工具
# ═══════════════════════════════════════════════════════════════════

def _config(*, thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def _parse_assignment(kv: str) -> tuple[str, Any]:
    """解析 --set 'key=value'。

    value 优先尝试 JSON 字面量（数组 / 对象 / bool / 数字 / 双引号字符串），
    解析失败则按原始字符串处理。例如：
      --set req_type=bug_fix                     → ("req_type", "bug_fix")
      --set target_modules='["src/a.py"]'        → ("target_modules", ["src/a.py"])
      --set io_constraints='{"input":"x"}'       → ("io_constraints", {...})
      --set existing_code_accessible=true        → ("existing_code_accessible", True)
      --set target_modules=[]                    → ("target_modules", [])  # 清空
    """
    if "=" not in kv:
        raise ValueError(f"--set 格式应为 key=value，got: {kv!r}")
    key, _, raw = kv.partition("=")
    key = key.strip()
    if not key:
        raise ValueError(f"--set key 不能为空: {kv!r}")
    raw = raw.strip()
    try:
        return key, json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return key, raw


def apply_assignments(requirement: dict[str, Any], assignments: list[str]) -> dict[str, Any]:
    """把 --set 列表应用到 requirement（深拷贝，不改原 dict）。

    支持点路径：io_constraints.input=xxx 只覆盖子字段；
    支持清空：target_modules=[]（JSON 空数组）。
    """
    import copy

    req = copy.deepcopy(requirement)
    for kv in assignments or []:
        key, val = _parse_assignment(kv)
        if key.startswith("io_constraints."):
            sub = key.split(".", 1)[1]
            req.setdefault("io_constraints", {})[sub] = val
        else:
            req[key] = val
    return req


def _banner(thread_id: str, stage: str) -> None:
    console.print(
        Panel.fit(
            f"[bold cyan]Thread ID:[/] {thread_id}    [bold cyan]Stage:[/] {stage}\n"
            f"[dim]输入需求开始对话；澄清阶段可回复「头脑风暴」或「拷问」切换澄清方式；"
            f"输入 :quit 退出；:export 导出产物；:reset 清会话重开[/]",
            title="devflow · AI 全流程开发工具",
            border_style="cyan",
        )
    )


def _print_stage_report(state: dict[str, Any]) -> None:
    """每轮结束后打印当前进度摘要。"""
    stage = state.get("current_stage", "?")
    missing = state.get("missing_fields") or []
    err = state.get("last_error")

    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold", width=14)
    table.add_column()
    table.add_row("Stage", f"[bold {'green' if stage=='done' else 'yellow'}]{stage}[/]")
    mode = state.get("clarify_mode") or "normal"
    if stage == "clarify" and mode != "normal":
        mode_label = "头脑风暴（一轮一问）" if mode == "brainstorm" else "拷问（一轮一问 + 推荐答案）"
        table.add_row("Clarify Mode", f"[magenta]{mode_label}[/]")
    table.add_row("Missing", f"[red]{len(missing)}[/] 项" if missing else "[green]0 项 ✓[/]")
    if err:
        table.add_row("Last Error", f"[red]{err}[/]")

    req = state.get("requirement") or {}
    from .schemas import has_project_code

    filled = sum(
        1 for v in [
            req.get("project_root"),
            req.get("project_context"),
            req.get("target_modules") if req.get("target_modules") else None,
            req.get("edge_cases") if req.get("edge_cases") else None,
            req.get("acceptance_criteria") if req.get("acceptance_criteria") else None,
            (req.get("io_constraints") or {}).get("input"),
            (req.get("io_constraints") or {}).get("output"),
        ] if v
    )
    # 仅需求模式下 project_root / target_modules 不计入应填字段
    total = 7 if has_project_code(req) else 5
    mode_tag = "" if total == 7 else "（仅需求模式）"
    table.add_row("Requirement", f"{filled}/{total} 字段已填{mode_tag}")

    graph = state.get("logic_graph")
    if graph:
        table.add_row(
            "LogicGraph",
            f"graph_id={graph['graph_id']}  nodes={len(graph['nodes'])}  edges={len(graph['edges'])}",
        )

    apply_info = state.get("code_apply")
    if apply_info is not None:
        if apply_info.get("applied"):
            table.add_row(
                "CodeApply",
                f"[green]✓ {len(apply_info.get('files') or [])} 个文件已落盘[/]"
                f"（备份 {apply_info.get('backup_dir') or '-'}）",
            )
        else:
            table.add_row("CodeApply", f"[yellow]未落盘[/] {apply_info.get('reason') or ''}")

    report = state.get("test_report")
    if report:
        run = report.get("run") or {}
        if run.get("executed"):
            failures = int(run.get("failed", 0)) + int(run.get("errors", 0))
            color = "green" if failures == 0 else "red"
            table.add_row(
                "TestRun",
                f"[{color}]{'✓' if failures == 0 else '✗'} 真实执行[/] "
                f"passed={run.get('passed', 0)} failed={run.get('failed', 0)} "
                f"errors={run.get('errors', 0)} skipped={run.get('skipped', 0)} "
                f"（{run.get('duration_sec', 0)}s）",
            )
        else:
            n_cases = len(report.get("test_cases") or [])
            table.add_row(
                "TestRun",
                f"场景设计 {n_cases} 个（{run.get('skip_reason') or '未执行'}）",
            )

    console.print(Panel(table, title="状态摘要", border_style="blue"))


# _export_artifacts 已迁至 devflow/auto_run.py（spec 导出与 :export 共用），见顶部 import。


# ═══════════════════════════════════════════════════════════════════
# CLI commands
# ═══════════════════════════════════════════════════════════════════

def _save_check_llm_report(
    reports: list[dict[str, Any]], out_dir: Path | None = None
) -> Path:
    """check-llm 完整诊断报告落盘：错误原文动辄数百字，终端表格放不下只能截断，
    完整信息（含每个 provider 的 base_url 与未截断错误）写 Markdown 供排查。
    """
    import time

    out_dir = out_dir or Path("data/diagnostics")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"check-llm-{ts}.md"
    for i in range(1, 100):  # 同秒重跑防覆盖
        if not path.exists():
            break
        path = out_dir / f"check-llm-{ts}-{i}.md"

    ok_n = sum(1 for r in reports if r["ok"])
    lines = [
        "# LLM Provider 连通性自检报告",
        "",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 结果：{ok_n}/{len(reports)} 个 provider 可用",
        "",
    ]
    for r in reports:
        status = "✓ 连通" if r["ok"] else f"✗ 失败（{r['error_code']}）"
        lines += [
            f"## {r['name']} — {r['model']}",
            "",
            f"- base_url: `{r['base_url']}`",
            f"- 状态: {status}",
            f"- 耗时: {r['elapsed_ms']} ms",
        ]
        if r.get("reply"):
            lines.append(f"- 回复: {r['reply']}")
        if r.get("error_message"):
            lines += ["", "```", r["error_message"], "```"]
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@app.command("check-llm")
def cmd_check_llm() -> None:
    """连通性自检：对配置的每个 LLM provider 发一条最小请求（约 50 token）。

    表格只展示摘要，完整诊断报告（未截断错误原文）落盘 data/diagnostics/。
    """
    import asyncio

    from .llm_client import check_llm_all

    with console.status("[cyan]正在自检 LLM provider…[/]"):
        reports = asyncio.run(check_llm_all())

    table = Table(title="LLM Provider 连通性自检")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("状态")
    table.add_column("耗时(ms)")
    table.add_column("回复 / 错误")
    for r in reports:
        status = "[green]✓ 连通[/]" if r["ok"] else f"[red]✗ {r['error_code']}[/]"
        detail = (r["reply"] or r["error_message"] or "").strip().replace("\n", " ")
        table.add_row(r["name"], r["model"], status, str(r["elapsed_ms"]), detail[:60])
    console.print(table)

    report_path = _save_check_llm_report(reports)
    failed = [r for r in reports if not r["ok"]]
    if failed:
        console.print(f"[yellow]![/] {len(failed)}/{len(reports)} 个 provider 不可用，"
                      f"可检查 LLM_PROVIDERS_JSON / LLM_API_KEY 配置")
    console.print(f"完整诊断报告已保存: [cyan]{report_path}[/]")


@app.command("check-providers")
def cmd_check_providers(
    project_root: str = typer.Option(".", "--project-root", "-p", help="检查哪个项目的 CodeGraph 索引"),
) -> None:
    """后端自检：探测 codegraph / archify / opencode 可用性（不发起真实调用）。"""
    from .config import legacy_env_warnings
    from .providers.check import check_providers_all

    for warn in legacy_env_warnings():
        console.print(f"[yellow]![/] {warn}")
    reports = check_providers_all(project_root)

    table = Table(title=f"CodeProvider 后端自检（project_root={project_root}）")
    table.add_column("后端")
    table.add_column("状态")
    table.add_column("详情")
    for r in reports:
        status = "[green]✓ 可用[/]" if r["ok"] else "[yellow]✗ 降级[/]"
        table.add_row(r["name"], status, r.get("detail", ""))
    console.print(table)

    ok_n = sum(1 for r in reports if r["ok"])
    console.print(
        f"{ok_n}/{len(reports)} 个后端可用。"
        + ("未装的后端会自动回退 Mock/Mermaid，不影响流程。" if ok_n < len(reports) else "全链路可真实执行。")
    )


@app.command("setup")
def cmd_setup(
    check: bool = typer.Option(False, "--check", help="只打印检测报告与建议，不交互"),
) -> None:
    """首次启动引导：检测 .env 与外部服务 → 多选安装（GitHub 最新版，超时转手动）
    → 按已装服务配置 .env → 输出供应商测试与启动指令。"""
    from .doctor import run_setup

    run_setup(console, check_only=check)


@app.command("new")
def cmd_new(
    thread_id: str = typer.Option(None, "--id", help="自定义 thread_id，不填则自动生成"),
    full: bool = typer.Option(False, "--full", help="全链路模式（澄清→制图→检索→生成→测试→验收）"),
    from_doc: list[str] = typer.Option(
        None, "--from-doc",
        help="需求文档（.docx/.txt/.md/.json 可多次）；接口/模型文档也可直接放这里，类型自动识别",
    ),
    api_doc: list[str] = typer.Option(
        None, "--api-doc", help="强制按接口文档处理（可多次；自动识别失手时人工纠偏用）",
    ),
    model_doc: list[str] = typer.Option(
        None, "--model-doc", help="强制按模型文档处理（可多次；自动识别失手时人工纠偏用）",
    ),
    set_fields: list[str] = typer.Option(
        None, "--set",
        help="手动强制赋值（可多次）：--set req_type=bug_fix --set target_modules='[\"src/a.py\"]'",
    ),
    set_env: list[str] = typer.Option(
        None, "--set-env",
        help="预填测试环境档案（可多次）：--set-env platform=windows --set-env encoding=gbk "
             "--set-env change_scope.base_ref=abc1234",
    ),
) -> None:
    """新开一个会话：输入需求 → 自动追问 → 生成逻辑图（--full 启用全链路）。

    文档类型自动识别：需求 / 接口 / 模型文档都从 --from-doc 递入即可（可多次、
    可混合、单份混合文档里的接口/模型附录章节也会自动挑出），无需分类提交；
    --api-doc / --model-doc 仅在自动识别失手时用于人工纠偏。大文档集自动走
    manifest 模式：只把文档目录放进会话，章节正文留磁盘，澄清阶段分章抽取。
    """
    from .config import settings

    tid = thread_id or f"t-{uuid.uuid4().hex[:8]}"
    graph = build_graph_with_providers() if full else build_graph()
    # 首次 invoke 初始化状态（必须传 initial_state 仅首次有效）
    state = initial_state()
    # --set 在进入 graph 前强制覆盖 requirement（评审稿 §9：优先级最高，不再追问这些字段）
    if set_fields:
        try:
            state["requirement"] = apply_assignments(state["requirement"], set_fields)
        except ValueError as e:
            console.print(f"[red]×[/] --set 参数解析失败: {e}")
            raise typer.Exit(code=1)
    if set_env:
        # 测试环境档案预填：进入环境门禁时按它跑预检（不再从零自动填充）
        from .testenv import apply_env_assignments, validate_profile

        try:
            state["env_profile"] = apply_env_assignments(state.get("env_profile"), set_env)
        except ValueError as e:
            console.print(f"[red]×[/] --set-env 参数解析失败: {e}")
            raise typer.Exit(code=1)
        bad = validate_profile(state["env_profile"])
        if bad:
            console.print("[yellow]![/] --set-env 有非法取值（环境门禁上会要求修正）：" + "；".join(bad))

    # 文档摄入：复用 doc_intake 唯一编排（agent 分析优先 → 失败回退本地；
    # 单一小需求文档原文直喂）。web 聊天 / spec 走同一实现，修一处三端生效。
    feed_text: str | None = None
    if from_doc or api_doc or model_doc:
        from .doc_intake import intake_corpus

        corpus_paths = (
            [str(p) for p in (from_doc or [])]
            + [str(p) for p in (api_doc or [])]
            + [str(p) for p in (model_doc or [])]
        )
        result = intake_corpus(
            corpus_paths,
            root=Path(settings.DOC_INDEX_ROOT) / tid,
            requirement=state["requirement"],
            requirement_sources=dict(state.get("requirement_sources") or {}),
            max_files=max(1, settings.DOC_DIR_MAX_FILES),
            allow_single=True,
            min_chars=settings.DOC_INDEX_MIN_CHARS,
        )
        for n in result.notices:
            if n["level"] == "warn":
                console.print(f"[yellow]![/] {n['text']}")
            elif n["text"] != result.feed_text:  # 回执已有 ✓ 行，不重复
                console.print(f"[dim]{n['text']}[/]")
        if result.error:
            console.print(f"[red]×[/] {result.error}")
            raise typer.Exit(code=1)
        state["requirement"] = result.requirement
        state["requirement_sources"] = result.requirement_sources
        if result.doc_manifest is not None:
            state["doc_manifest"] = result.doc_manifest
        if result.extract_now:
            state["doc_index_extracted"] = True
            state["doc_source_paths"] = list(result.files)
        if result.mode == "agent":
            console.print(
                f"[green]✓[/] 已由 [bold]{result.provider}[/] 读取并分析文档集: "
                f"语料约 {result.corpus_chars} 字符 / "
                f"{len(result.doc_manifest['docs'])} 份文档 / "
                f"{len(result.doc_manifest['apis'])} 接口 / "
                f"{len(result.doc_manifest['models'])} 模型"
                "（正文不进上下文）"
            )
        elif result.mode == "manifest":
            console.print(
                f"[green]✓[/] 已建立文档目录: [bold]{len(result.doc_manifest['chapters'])} 章 / "
                f"{len(result.doc_manifest['apis'])} 接口 / "
                f"{len(result.doc_manifest['models'])} 模型[/] "
                f"→ {result.doc_manifest['root']}（正文不进上下文，澄清阶段分章抽取）"
            )
        else:
            console.print(
                f"[green]✓[/] 已读取需求文档: [bold]{result.files[0]}[/]"
                f" ({len(result.feed_text)} 字符)"
            )
        feed_text = result.feed_text

    next(graph.stream(state, _config(thread_id=tid)))  # 触发 initial checkpoint

    mode_label = "全链路" if full else "阶段一"
    console.print(f"[green]✓[/] 已创建新会话 thread_id=[bold]{tid}[/]（{mode_label}）")

    # 有文档集则自动喂入首条消息（manifest 模式喂短文案，澄清阶段分章抽取）
    if feed_text:
        _feed_input_and_stream(graph, tid, feed_text)

    _interactive_loop(tid, full=full)


@app.command("resume")
def cmd_resume(
    thread_id: str,
    full: bool = typer.Option(False, "--full", help="全链路模式恢复"),
) -> None:
    """从已有会话断点继续。"""
    # 检查是否存在
    if not _thread_exists(thread_id):
        console.print(f"[red]×[/] 找不到 thread_id=[bold]{thread_id}[/]，请先 devflow new 或 list 查看")
        raise typer.Exit(code=1)
    console.print(f"[green]✓[/] 恢复会话 thread_id=[bold]{thread_id}[/]（从 Checkpoint 断点继续）")
    _interactive_loop(thread_id, full=full)


@app.command("spec")
def cmd_spec(
    doc: str = typer.Argument(..., help="需求文档路径（.docx/.txt/.md）"),
    out: Path = typer.Option(Path("./artifacts"), "--out", "-o", help="产物输出根目录"),
    thread_id: str = typer.Option(None, "--id", help="自定义 thread_id，不填则自动生成 spec-xxx"),
    api_doc: list[str] = typer.Option(
        None, "--api-doc", help="强制按接口文档处理（可多次；自动识别失手时人工纠偏用）",
    ),
    model_doc: list[str] = typer.Option(
        None, "--model-doc", help="强制按模型文档处理（可多次；自动识别失手时人工纠偏用）",
    ),
    set_fields: list[str] = typer.Option(
        None, "--set",
        help="进入 graph 前强制赋值（可多次）：--set req_type=bug_fix --set project_root=/path",
    ),
    set_env: list[str] = typer.Option(
        None, "--set-env",
        help="预填测试环境档案（可多次）：--set-env platform=windows --set-env encoding=gbk",
    ),
) -> None:
    """一次性自动全流程：读需求文档 → 无人工评审跑完全链路 → 本地导出用例 CSV + 全过程 MD。

    与交互模式共用同一张全链路图，区别在驱动方式：
      - 全部门禁自动按推荐应答（图种类/清单路由/feature 问题取推荐项，验收全采纳）；
      - 需求文档信息不足时由 AI 直接脑补（逐字段标注「AI 脑补的最佳选择」，需求来源标 inferred）；
      - 全程不写 checklist 库（没有人工用例过滤步骤）。

    文档类型自动识别（接口/模型文档可直接随需求文档一起提交）；大文档集自动走
    manifest 模式：澄清阶段分章抽取，正文不整份进上下文。

    产物（./artifacts/<tid>/）：casecraft-tests-<tid>.csv（11 列用例）、
    casecraft-spec-<tid>.md（全过程报告）、requirement.json / logic_graph.* 等结构化产物。
    """
    from .auto_run import run_spec

    try:
        result = run_spec(
            doc,
            out_dir=out,
            set_fields=set_fields,
            set_env=set_env,
            thread_id=thread_id,
            console=console,
            api_docs=api_doc,
            model_docs=model_doc,
        )
    except (FileNotFoundError, ValueError, ImportError) as e:
        console.print(f"[red]×[/] 读取文档失败: {e}")
        raise typer.Exit(code=1)

    req = (result.state.get("requirement") or {})
    filled = sum(1 for v in (
        req.get("project_context"),
        (req.get("io_constraints") or {}).get("input"),
        (req.get("io_constraints") or {}).get("output"),
        req.get("edge_cases"),
        req.get("acceptance_criteria"),
    ) if v)
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold", width=16)
    table.add_column()
    table.add_row("Thread ID", f"[bold]{result.tid}[/]（devflow resume {result.tid} --full 可回看）")
    table.add_row("结果", "[green]✓ 全流程完成（验收通过）[/]" if result.ok else f"[red]✗ {result.error}[/]")
    if req:
        table.add_row("需求字段", f"{filled}/5 项实质内容（脑补 {len(result.journal.filled_fields)} 项，均标 inferred）")
    table.add_row("产物目录", str(out / result.tid))
    console.print(Panel(table, title="devflow spec · 运行结束", border_style="green" if result.ok else "red"))
    if not result.ok:
        raise typer.Exit(code=1)


@app.command("list")
def cmd_list() -> None:
    """列出所有已持久化的会话（thread_id + 最近阶段）。"""
    rows = _list_threads()
    if not rows:
        console.print("[yellow]—[/] 还没有历史会话，使用 [bold]devflow new[/] 创建")
        return

    table = Table(title="历史会话（Checkpoint SQLite）")
    table.add_column("Thread ID")
    table.add_column("Current Stage")
    table.add_column("Project Root")
    table.add_column("LogicGraph?")
    for r in rows:
        table.add_row(
            r["thread_id"],
            r.get("stage", "—"),
            r.get("project_root", "—"),
            "✓" if r.get("has_graph") else "—",
        )
    console.print(table)


@app.command("export")
def cmd_export(
    thread_id: str,
    out: Path = typer.Option(Path("./artifacts"), "--out", "-o", help="导出目录"),
) -> None:
    """导出需求 JSON、逻辑图 JSON、逻辑图 Mermaid 到目录。"""
    if not _thread_exists(thread_id):
        console.print(f"[red]×[/] 找不到 thread_id=[bold]{thread_id}[/]")
        raise typer.Exit(code=1)
    graph = build_graph()
    state = graph.get_state(_config(thread_id=thread_id)).values or {}
    files = export_artifacts(state, out / thread_id)
    if not files:
        console.print("[yellow]—[/] 此会话暂无可导出的结构化产物")
        return
    for f in files:
        console.print(f"[green]✓[/] 导出 → [bold]{f}[/]")


# ═══════════════════════════════════════════════════════════════════
# 测试环境档案（env profile）：show / set / check
# ═══════════════════════════════════════════════════════════════════

env_app = typer.Typer(help="测试环境档案（指导测试的执行条件）：show / set / check")
app.add_typer(env_app, name="env")


@env_app.command("show")
def env_show(
    thread_id: str = typer.Option(None, "--id", help="会话 id；不传则展示档案字段说明"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON（存档 / 进 prompt 用）"),
) -> None:
    """查看测试环境档案：平台 / 部署形态 / 组件操作方式 / 数据库 / 变更范围 / 工具链 / 禁止事项 / 编码。"""
    from .testenv import ENV_FIELD_SPEC, env_fields, normalize_profile, public_profile

    if not thread_id:
        console.print("[dim]未指定 --id：以下是档案字段说明；查看某会话的档案：devflow env show --id <tid>[/]")
        for spec in ENV_FIELD_SPEC:
            console.print(f"  [cyan]{spec['key']}[/]（{spec['label']}）：{spec.get('hint', '')}")
        return
    if not _thread_exists(thread_id):
        console.print(f"[red]×[/] 找不到 thread_id=[bold]{thread_id}[/]")
        raise typer.Exit(code=1)
    vals = build_graph_with_providers().get_state(_config(thread_id=thread_id)).values or {}
    profile = normalize_profile(vals.get("env_profile"))
    if as_json:
        console.print(JSON(json.dumps(
            {"profile": public_profile(profile), "preflight": vals.get("env_preflight")},
            ensure_ascii=False, indent=2, default=str,
        )))
        return
    console.print(Panel(
        f"决策：{vals.get('env_decision') or '（未确认）'} · "
        f"已确认：{'是' if vals.get('env_confirmed') else '否'}",
        title=f"测试环境档案 · {thread_id}", border_style="cyan",
    ))
    _print_env_fields({"fields": env_fields(profile), "errors": vals.get("env_errors") or []})
    _print_preflight(vals.get("env_preflight"))


@env_app.command("set")
def env_set(
    thread_id: str = typer.Argument(..., help="会话 id"),
    sets: list[str] = typer.Option(None, "--set", "-s", help="key=value（可多次）：platform=windows"),
    adopt: list[str] = typer.Option(None, "--adopt", help="采纳常见禁止事项（可多次）：no_powershell"),
    recheck: bool = typer.Option(True, "--recheck/--no-recheck", help="改完立即重跑预检并展示"),
) -> None:
    """就地修改会话的测试环境档案。

    改动会清掉「已确认」标记并重跑预检：流程下次经过环境门禁时会按新档案重新确认。
    支持点路径（change_scope.base_ref=abc1234）与 k=v 行（databases="name=o port=3306"）。
    """
    from .nodes.env_review import env_review_payload
    from .preflight import run_preflight
    from .testenv import (
        adopt_prohibition, apply_env_assignments, env_fields, normalize_profile, validate_profile,
    )

    if not _thread_exists(thread_id):
        console.print(f"[red]×[/] 找不到 thread_id=[bold]{thread_id}[/]")
        raise typer.Exit(code=1)
    if not sets and not adopt:
        console.print("[yellow]![/] 没有要修改的内容：用 --set key=value 或 --adopt <禁止事项 id>")
        raise typer.Exit(code=1)
    graph = build_graph_with_providers()
    vals = graph.get_state(_config(thread_id=thread_id)).values or {}
    profile = normalize_profile(vals.get("env_profile"))
    try:
        profile = apply_env_assignments(profile, sets or [])
    except ValueError as e:
        console.print(f"[red]×[/] --set 解析失败: {e}")
        raise typer.Exit(code=1)
    for pid in adopt or []:
        profile = adopt_prohibition(profile, pid)
    errors = validate_profile(profile)
    report = None
    if recheck:
        report = run_preflight(profile, vals.get("requirement") or {}, with_versions=False)
    patch: dict[str, Any] = {
        "env_profile": profile, "env_confirmed": False, "env_decision": None, "env_errors": [],
        "env_preflight": report,
    }
    graph.update_state(_config(thread_id=thread_id), patch)
    payload = env_review_payload({
        "requirement": vals.get("requirement") or {}, "env_profile": profile,
        "env_preflight": report, "env_errors": [],
    })
    _print_env_fields({"fields": env_fields(profile), "errors": errors})
    if report is not None:
        _print_preflight(report)
    if errors:
        console.print("[yellow]![/] 存在非法取值（环境门禁会要求修正）：" + "；".join(errors))
        raise typer.Exit(code=1)
    console.print("[green]✓[/] 档案已更新；流程下次经过环境门禁时会按新档案重新确认")


@env_app.command("check")
def env_check(
    thread_id: str = typer.Option(None, "--id", help="按会话的档案 + 需求跑预检"),
    project_root: str = typer.Option(None, "--project-root", help="不绑定会话：按这个项目根临时组档案"),
    sets: list[str] = typer.Option(None, "--set-env", help="临时覆盖档案字段（可多次）"),
    no_versions: bool = typer.Option(False, "--no-versions", help="不逐个工具取版本号（更快）"),
) -> None:
    """测试前环境预检（不调 LLM）：工具链是否就位 / 编码是否确认 / 变更范围能否解析 / 地址是否可达。

    结论不通过（有 × 项）时退出码为 1，便于脚本在动测试前拦截。
    """
    from .preflight import run_preflight
    from .testenv import apply_env_assignments, empty_profile, seed_profile

    if not thread_id and not project_root:
        console.print("[red]×[/] 至少给 --id <会话> 或 --project-root <项目路径>")
        raise typer.Exit(code=1)
    if thread_id:
        if not _thread_exists(thread_id):
            console.print(f"[red]×[/] 找不到 thread_id=[bold]{thread_id}[/]")
            raise typer.Exit(code=1)
        vals = build_graph_with_providers().get_state(_config(thread_id=thread_id)).values or {}
        req = vals.get("requirement") or {}
        profile = vals.get("env_profile") or seed_profile(req) or empty_profile()
    else:
        req = {"project_root": project_root, "existing_code_accessible": True,
               "target_modules": [], "project_context": "env check"}
        profile = seed_profile(req) or empty_profile()
    try:
        profile = apply_env_assignments(profile, sets or [])
    except ValueError as e:
        console.print(f"[red]×[/] --set-env 解析失败: {e}")
        raise typer.Exit(code=1)
    report = run_preflight(profile, req, with_versions=not no_versions)
    console.print(
        f"[dim]自动化模式：{(report.get('mode') or {}).get('label', '—')} · "
        f"生效编码：{(report.get('encoding') or {}).get('label', '—')} · "
        f"行尾：{report.get('newline', '—')}[/]"
    )
    _print_preflight(report)
    if not report.get("ok"):
        raise typer.Exit(code=1)


# ═══════════════════════════════════════════════════════════════════
# Checklist 库管理（.checklist）
# ═══════════════════════════════════════════════════════════════════

checklist_app = typer.Typer(help="业务 Checklist 库（.checklist）管理：init / list / show")
app.add_typer(checklist_app, name="checklist")


@checklist_app.command("init")
def checklist_init(
    root: Path | None = typer.Option(
        None, "--root", help="库根目录；缺省按 DEVFLOW_CHECKLIST_ROOT → data/checklist 解析"
    ),
    no_example: bool = typer.Option(False, "--no-example", help="不生成 payment 示例业务"),
    no_general: bool = typer.Option(
        False, "--no-general", help="不生成内置通用清单（接口/前端/SQL/Shell）"
    ),
) -> None:
    """初始化 Checklist 库：README + _template 模板 + payment 示例 + 内置通用领域清单。

    已存在的业务不会被覆盖；只想要空库模板时同时加 --no-example --no-general。
    """
    from .checklist.scaffold import init_library

    target = root if root is not None else None
    written = init_library(
        target, with_example=not no_example, with_general=not no_general
    )
    console.print(f"[green]✓[/] Checklist 库已就绪 → [bold]{target or '（自动解析根）'}[/]")
    for p in written:
        console.print(f"  · {p}")


@checklist_app.command("list")
def checklist_list(
    root: Path | None = typer.Option(None, "--root", help="库根目录；缺省按默认优先级解析"),
) -> None:
    """列示库全树：业务 → 子业务（描述 / 关键词 / 条目数）。"""
    from .checklist.library import checklist_tree, resolve_root

    # --root 传的是库根本身；缺省时才按优先级自动解析
    lib_root = Path(root) if root is not None else resolve_root("")
    tree = checklist_tree(lib_root)
    if not tree:
        console.print(
            f"[yellow]—[/] 库为空（{lib_root}）。运行 [bold]devflow checklist init[/] 生成模板与示例"
        )
        return
    table = Table(title=f"Checklist 库（{lib_root}）")
    table.add_column("业务 / 子业务")
    table.add_column("名称")
    table.add_column("路由描述")
    table.add_column("条目", justify="right")
    for biz in tree:
        table.add_row(
            f"[bold]{biz['rel_dir']}[/]",
            biz["name"],
            biz["description"] or "—",
            str(biz["item_count"]) if biz["has_checklist"] else "—",
        )
        for sub in biz["children"]:
            table.add_row(
                f"  ↳ {sub['rel_dir']}",
                sub["name"],
                sub["description"] or "—",
                str(sub["item_count"]) if sub["has_checklist"] else "—",
            )
    console.print(table)


@checklist_app.command("show")
def checklist_show(
    business: str = typer.Argument(..., help="业务/子业务相对路径，如 payment 或 payment/refund"),
    root: Path | None = typer.Option(None, "--root", help="库根目录；缺省按默认优先级解析"),
) -> None:
    """查看某业务目录下的 scenario.md 与 checklist.md 原文。"""
    from .checklist.library import CHECKLIST_FILE, SCENARIO_FILE, resolve_root, validate_rel_dir

    lib_root = Path(root) if root is not None else resolve_root("")
    rel = validate_rel_dir(business)
    if rel is None:
        console.print(f"[red]×[/] 非法的业务路径: {business!r}")
        raise typer.Exit(code=1)
    d = lib_root / rel
    for fname, title in ((SCENARIO_FILE, "scenario.md（路由标签）"), (CHECKLIST_FILE, "checklist.md（检查清单）")):
        f = d / fname
        if not f.is_file():
            console.print(f"[yellow]—[/] {rel}/{fname} 不存在")
            continue
        console.print(Panel(Syntax(f.read_text(encoding="utf-8"), "markdown", theme="monokai"), title=f"{title} · {rel}"))


@checklist_app.command("rm")
def checklist_rm(
    business: str = typer.Argument(..., help="业务/子业务相对路径，如 payment 或 payment/refund"),
    root: Path | None = typer.Option(None, "--root", help="库根目录；缺省按默认优先级解析"),
    yes: bool = typer.Option(False, "--yes", help="跳过确认"),
) -> None:
    """删除业务清单目录（scenario.md + checklist.md，含其下子业务一并移除）。"""
    import shutil

    from .checklist.library import resolve_root, validate_rel_dir

    lib_root = Path(root) if root is not None else resolve_root("")
    rel = validate_rel_dir(business)
    if rel is None:
        console.print(f"[red]×[/] 非法的业务路径: {business!r}")
        raise typer.Exit(code=1)
    d = lib_root / rel
    if not d.is_dir():
        console.print(f"[yellow]—[/] 目录不存在: {d}")
        raise typer.Exit(code=1)
    if not yes:
        typer.confirm(f"确认删除 {d}？（目录整体移除，不可恢复）", abort=True)
    shutil.rmtree(d)
    console.print(f"[green]✓[/] 已删除 {rel}")
    console.print("[dim]提示：库已发布到 tc-checklist 分支的，运行 python scripts/publish_checklist.py --push 同步[/]")


@checklist_app.command("distill")
def checklist_distill(
    business: str = typer.Option(
        ..., "--business", help="目标业务目录（已有自动合并 / 新建），如 payment 或 payment/refund"
    ),
    name: str = typer.Option("", "--name", help="业务中文名（新建时）"),
    description: str = typer.Option("", "--description", help="一句话路由描述（新建时，AI 也会辅助归纳）"),
    ids: str = typer.Option("", "--ids", help="只沉淀这些用例（逗号分隔编号）；缺省 = 过滤命中的全部"),
    thread: str = typer.Option("", "--thread", help="只从某来源（会话 id / imported-*）选用例"),
    keyword: str = typer.Option("", "--keyword", help="按编号/标题/模块/预期过滤用例"),
    root: Path | None = typer.Option(None, "--root", help="checklist 库根；缺省按默认优先级解析"),
    project_root: str = typer.Option("", "--project-root", help="项目根（读 <root>/.checklist 时使用）"),
    yes: bool = typer.Option(False, "--yes", help="跳过预览确认直接入库"),
) -> None:
    """独立沉淀：从采纳用例库勾选用例 → AI 归纳为清单条目入库。

    不经「需求澄清 → 用例生成」全流程——手里有任何一批被采纳过的用例（含
    devflow cases import 导入的）都可独立沉淀入库。
    """
    import asyncio

    from .case_library import list_cases
    from .checklist.distill import distill_preview_core
    from .checklist.library import resolve_root as _resolve_lib_root
    from .checklist.library import write_checklist

    cases = list_cases(thread=thread or None, keyword=keyword or None)
    if ids.strip():
        wanted = [t.strip() for t in ids.split(",") if t.strip()]
        by_lower = {str(c.get("case_id") or "").lower(): c for c in cases}
        cases = [by_lower[t.lower()] for t in wanted if t.lower() in by_lower]
        missing = [t for t in wanted if t.lower() not in by_lower]
        if missing:
            console.print(f"[yellow]![/] 用例库中未找到: {', '.join(missing)}")
    if not cases:
        console.print("[yellow]—[/] 没有可沉淀的用例（先 devflow cases list 看看库里有什么）")
        raise typer.Exit(code=1)

    lib_root = root if root is not None else _resolve_lib_root(project_root)
    try:
        preview = asyncio.run(distill_preview_core(
            cases,
            {"rel_dir": business, "name": name, "description": description},
            project_root=project_root,
            checklist_root=root,
            source_label="cli:cases",
        ))
    except ValueError as e:
        console.print(f"[red]×[/] {e}")
        raise typer.Exit(code=1)
    except Exception as e:
        console.print(f"[red]×[/] 清单归纳失败：{e}")
        raise typer.Exit(code=1)

    console.print(Panel(
        Syntax(preview["scenario_md"], "markdown", theme="monokai"),
        title=f"scenario.md 预览 · {preview['rel_dir']}（{'合并' if preview['mode'] == 'merge' else '新建'}模式，{preview['case_count']} 条用例）",
        border_style="cyan",
    ))
    console.print(Panel(Syntax(preview["checklist_md"], "markdown", theme="monokai"), title="checklist.md 预览"))
    if preview["merge_notes"]:
        console.print(f"[dim]合并说明：{preview['merge_notes']}[/]")
    if not yes:
        typer.confirm("确认入库？", abort=True)
    write_checklist(lib_root, preview["rel_dir"], preview["scenario_md"], preview["checklist_md"])
    console.print(f"[green]✓[/] 已登记到 TC-CHECKLIST：{preview['rel_dir']}/checklist.md")
    console.print("[dim]提示：库已发布到 tc-checklist 分支的，运行 python scripts/publish_checklist.py --push 同步[/]")


# ═══════════════════════════════════════════════════════════════════
# 采纳用例库（case library）：跨会话登记 / 管理 / 删除 / 导入
# ═══════════════════════════════════════════════════════════════════

cases_app = typer.Typer(help="采纳用例库：跨会话登记/管理被采纳的测试用例")
app.add_typer(cases_app, name="cases")


@cases_app.command("list")
def cases_list(
    thread: str = typer.Option("", "--thread", help="只看某来源（会话 id / imported-*）"),
    keyword: str = typer.Option("", "--keyword", help="按编号/标题/模块/预期过滤"),
) -> None:
    """列出用例库中的登记用例（跨会话汇总）。"""
    from .case_library import iter_threads, list_cases, resolve_root

    root = resolve_root()
    threads = iter_threads(root)
    if not threads:
        console.print(
            "[yellow]—[/] 用例库为空。采纳即登记：Web 终审勾选采纳、CLI `approve 1,3-5`，"
            "或 devflow cases import 导入外部用例。"
        )
        return
    recs = list_cases(root, thread=thread or None, keyword=keyword or None)
    table = Table(title=f"采纳用例库（{root} · {len(threads)} 来源 · {sum(t['count'] for t in threads)} 条）")
    table.add_column("来源")
    table.add_column("编号")
    table.add_column("优先级")
    table.add_column("类型")
    table.add_column("标题")
    table.add_column("标记")
    table.add_column("采纳时间")
    for c in recs:
        table.add_row(
            str(c.get("thread_id") or "—"),
            str(c.get("case_id") or "—"),
            str(c.get("priority") or "P2"),
            str(c.get("case_type") or "—"),
            str(c.get("title") or "—"),
            "人工" if c.get("origin") == "manual" else "AI",
            str(c.get("adopted_at") or "—"),
        )
    console.print(table)


@cases_app.command("rm")
def cases_rm(
    case_ids: list[str] = typer.Argument(None, help="要删除的用例编号（可多个）"),
    thread: str = typer.Option("", "--thread", help="限定来源；只给 --thread 不给编号 = 注销整个来源"),
    yes: bool = typer.Option(False, "--yes", help="跳过确认"),
) -> None:
    """删除登记用例：删指定编号，或 --thread 注销整个来源（删空文件自动移除）。"""
    from .case_library import remove_cases

    ids = [c.strip() for c in (case_ids or []) if c.strip()]
    if not thread and not ids:
        console.print("[red]×[/] 用法：cases rm <编号...> [--thread 来源]，或 cases rm --thread <来源>（注销整个来源）")
        raise typer.Exit(code=1)
    scope = f"来源 {thread} 的全部用例" if (thread and not ids) else "、".join(ids or [])
    if not yes:
        typer.confirm(f"确认删除 {scope}？（不可恢复）", abort=True)
    try:
        out = remove_cases(thread=thread or None, case_ids=ids or None)
    except ValueError as e:
        console.print(f"[red]×[/] {e}")
        raise typer.Exit(code=1)
    console.print(f"[green]✓[/] 已删除 {out['removed']} 条" + (f"（注销来源：{', '.join(out['threads_removed'])}）" if out["threads_removed"] else ""))


@cases_app.command("import")
def cases_import(
    file: Path = typer.Argument(..., help="用例文件：.csv（CaseCraft 导出格式）/ .json（用例数组或 test_report）"),
    thread_label: str = typer.Option("", "--thread", help="来源标签；缺省 imported-<文件名>"),
) -> None:
    """导入外部用例文件登记入库（如 spec 模式导出的 casecraft-tests-*.csv）。"""
    from .case_library import import_cases_file

    if not file.is_file():
        console.print(f"[red]×[/] 文件不存在: {file}")
        raise typer.Exit(code=1)
    try:
        out = import_cases_file(file, thread_label=thread_label or None)
    except ValueError as e:
        console.print(f"[red]×[/] {e}")
        raise typer.Exit(code=1)
    console.print(
        f"[green]✓[/] 已登记 {out['registered']}/{out['total_in_file']} 条 → "
        f"来源 [bold]{out['thread_id']}[/]（devflow checklist distill 可独立沉淀入库）"
    )


# ═══════════════════════════════════════════════════════════════════
# 交互主循环
# ═══════════════════════════════════════════════════════════════════

def _interactive_loop(tid: str, *, full: bool = False) -> None:
    from langchain_core.messages import HumanMessage

    graph = build_graph_with_providers() if full else build_graph()
    first_round = True

    while True:
        # ── 先打印当前阶段报告 ─────────────────────────
        try:
            snap = graph.get_state(_config(thread_id=tid)).values or {}
        except Exception as e:
            snap = {}
            console.print(f"[yellow]![/] 读取 Checkpoint 失败: {e}")

        stage = snap.get("current_stage", "clarify")
        if first_round:
            _banner(tid, stage)
            first_round = False

        _print_stage_report(snap)

        # 已到 done + 有逻辑图 → 给用户展示 Mermaid 源码并提供导出
        if stage == "done" and snap.get("logic_graph"):
            console.print(
                Panel(
                    Syntax(snap["logic_graph"]["mermaid_source"], "mermaid", theme="monokai", line_numbers=True),
                    title="Mermaid 逻辑图（可复制到任何支持 Mermaid 的渲染器查看）",
                    border_style="green",
                )
            )

        # ── 检查是否在 review / graph_review 节点等待人工中断 ───────────
        try:
            state_obj = graph.get_state(_config(thread_id=tid))
            next_nodes = state_obj.next or []
        except Exception:
            next_nodes = []

        if (
            "requirement_review" in next_nodes
            or "graph_type_select" in next_nodes
            or "review" in next_nodes
            or "graph_review" in next_nodes
            or "env_review" in next_nodes
            or "checklist_route_gate" in next_nodes
        ):
            # 人工门禁中断：requirement_review=制图前确认需求；graph_type_select=选图种类；
            # graph_review=确认图↔需求对齐；review=终审验收
            from .schemas import has_project_code

            no_code = not has_project_code(snap.get("requirement"))
            if "requirement_review" in next_nodes:
                from .nodes.requirement_review import requirement_fields

                lines = ["[bold]请逐项核对需求清单（标「AI 推断」的重点看）：[/]"]
                for f in requirement_fields(
                    snap.get("requirement") or {}, snap.get("requirement_sources") or {}
                ):
                    mark = " [yellow](AI 推断)[/]" if f["inferred"] else ""
                    val = f["value"]
                    if isinstance(val, list):
                        val = "；".join(str(x) for x in val) if val else "（空）"
                    elif val is None or str(val).strip() == "":
                        val = "（空）"
                    lines.append(f"  [cyan]{f['label']}[/]{mark}: {val}")
                lines.append("")
                lines.append(
                    "[dim]回车 = 确认并按当前清单制图；reject = 驳回（本轮结束，补充需求后重来）；\n"
                    "或输入 field=value 就地修改后再确认，多条用 ; 分隔"
                    "（例：project_context=商城下单支付；io_constraints.input=提交订单请求）[/]"
                )
                gate_panel = Panel("\n".join(lines), title="需求确认（制图前门禁）", border_style="cyan")
                prompt_label = "需求确认"
            elif "graph_type_select" in next_nodes:
                from .graph_types import GRAPH_TYPES, suggest_graph_types

                candidates = suggest_graph_types(snap.get("requirement"))
                lines = ["[bold]请选择本次逻辑图的种类：[/]"]
                for i, c in enumerate(candidates, 1):
                    star = "[green]★[/]" if c["recommended"] else " "
                    reason = f"  [dim]{c['reason']}[/]" if c.get("reason") else ""
                    lines.append(f"  {star} {i}. [bold]{c['label']}[/] ({c['id']}) —— {c['desc']}{reason}")
                lines.append("  [dim]直接回车 = 流程图（默认）[/]")
                if no_code:
                    lines.append("  [dim]skip = 跳过制图，直接设计测试用例（未提供项目代码时可用）[/]")
                gate_panel = Panel("\n".join(lines), title="制图前 · 图种类选择", border_style="cyan")
                prompt_label = "图种类"
            elif "env_review" in next_nodes:
                from .testenv import gate_summary

                preflight = snap.get("env_preflight") or {}
                mode_label = ((preflight.get("mode") or {}).get("label")) or "待预检"
                lines = [
                    "[bold]自动化要动手了，先确认测试环境档案（平台 / 部署形态 / 操作方式 / 数据库 / "
                    "变更范围 / 编码 / 禁止事项）：[/]",
                    f"  自动化模式：{mode_label}",
                    f"  预检：{gate_summary(preflight)}",
                    "  [dim]确认后按该档案生成与执行测试；改档案后需重新预检[/]",
                ]
                gate_panel = Panel("\n".join(lines), title="测试环境确认（指导测试的执行条件）", border_style="cyan")
                prompt_label = "环境确认"
            elif "graph_review" in next_nodes:
                approve_hint = (
                    "直接进入端到端测试用例设计（未提供项目代码）" if no_code
                    else "进入代码检索"
                )
                gate_panel = Panel(
                    "[bold]请确认制图与需求对齐：[/]\n"
                    f"  输入 [green]approve[/] 制图通过，{approve_hint}\n"
                    "  输入 [red]reject[/] 回退重新制图",
                    title="制图评审",
                    border_style="cyan",
                )
                prompt_label = "制图确认"
            else:
                reject_hint = (
                    "回退到测试用例设计重新出用例" if no_code
                    else "回退到代码生成阶段"
                )
                gate_panel = Panel(
                    "[bold]请验收以下产物：[/]\n"
                    "  输入 [green]approve[/] 接受变更并结束流程\n"
                    f"  输入 [red]reject[/] 拒绝并{reject_hint}",
                    title="人工验收",
                    border_style="yellow",
                )
                prompt_label = "验收决定"
            console.print(gate_panel)
            _print_stage_report(snap)
            if "checklist_route_gate" in next_nodes:
                _run_checklist_route_gate(graph, tid, snap)
                continue
            if "env_review" in next_nodes:
                _run_env_gate(graph, tid, snap)
                continue
            if "requirement_review" in next_nodes:
                # 需求确认门禁：回车=确认；reject=驳回；field=value 就地修改后确认
                try:
                    raw = console.input(
                        f"[bold yellow]{prompt_label}[/] (回车=确认 / reject / field=value) > "
                    ).strip()
                except (EOFError, KeyboardInterrupt):
                    console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
                    return
                if raw and raw.lower() in (":q", ":quit", ":exit"):
                    console.print(f"[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
                    return
                if raw.lower() in ("reject", "驳回", "拒绝"):
                    _resume_from_interrupt(
                        graph, tid, {"decision": "reject"}, gate="requirement_review"
                    )
                    continue
                patch: dict[str, Any] = {}
                bad = False
                for kv in raw.split(";"):
                    kv = kv.strip()
                    if not kv:
                        continue
                    try:
                        key, val = _parse_assignment(kv)
                    except ValueError as e:
                        console.print(f"[red]×[/] {e}")
                        bad = True
                        break
                    patch[key] = val
                if bad:
                    continue
                decision: Any = {"decision": "confirm", "fields": patch} if patch else "confirm"
                _resume_from_interrupt(graph, tid, decision, gate="requirement_review")
                continue
            if "graph_type_select" in next_nodes:
                # 图种类门禁：序号 / 种类 id / 中文名均可，空 = 默认 flowchart；
                # skip = 跳过制图（仅需求模式：直接进清单路由与测试设计）
                try:
                    raw = console.input(
                        f"[bold yellow]{prompt_label}[/] "
                        f"(1-{len(candidates)} / id / skip{' 可用' if no_code else ''} / 回车=默认) > "
                    ).strip()
                except (EOFError, KeyboardInterrupt):
                    console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
                    return
                if raw and raw.lower() in (":q", ":quit", ":exit"):
                    console.print(f"[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
                    return
                if raw.lower() == "skip" and no_code:
                    _resume_from_interrupt(
                        graph, tid, {"decision": "skip"}, gate="graph_type_select"
                    )
                    continue
                if not raw:
                    decision = "flowchart"
                elif raw.isdigit() and 1 <= int(raw) <= len(candidates):
                    decision = candidates[int(raw) - 1]["id"]
                else:
                    decision = raw
                _resume_from_interrupt(graph, tid, decision, gate="graph_type_select")
                continue
            gate = "graph_review" if "graph_review" in next_nodes else "review"
            if gate == "review":
                gate_cases = [
                    c for c in ((snap.get("test_report") or {}).get("test_cases") or [])
                    if isinstance(c, dict) and c.get("case_id")
                ]
                if gate_cases:
                    case_table = Table(title="测试场景（approve 后跟序号/编号即采纳，如 approve 1,3-5）")
                    case_table.add_column("#", justify="right")
                    case_table.add_column("编号")
                    case_table.add_column("优先级")
                    case_table.add_column("类型")
                    case_table.add_column("标题")
                    for i, c in enumerate(gate_cases, start=1):
                        mark = " [green]✓[/]" if c.get("origin") == "manual" else ""
                        case_table.add_row(
                            str(i), str(c["case_id"]), str(c.get("priority") or "P2"),
                            str(c.get("case_type") or "—"), f"{c.get('title') or '—'}{mark}",
                        )
                    console.print(case_table)
            try:
                raw = console.input(
                    f"[bold yellow]{prompt_label}[/] (approve / approve <采纳清单> / reject) > "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
                return
            head, _, tail = raw.lower().partition(" ")
            tail = tail.strip()
            if head not in ("approve", "reject"):
                console.print(
                    "[yellow]![/] 请输入 approve 或 reject"
                    "（终审 approve 后可跟采纳清单：all / 序号 / TC 编号，如 approve 1,3-5）"
                )
                continue
            resume_value: Any = head
            adopted_ids: list[str] = []
            if head == "approve" and tail:
                if gate != "review":
                    console.print("[yellow]![/] 制图门禁不支持采纳清单（采纳仅终审有效），按 approve 处理")
                else:
                    adopted_ids = _parse_case_selection(tail, gate_cases)
                    if adopted_ids is None:
                        console.print(
                            "[yellow]![/] 采纳清单无法识别：用 all、场景表里的序号或 TC 编号（如 all / 1,3-5 / TC-001）"
                        )
                        continue
                    resume_value = {"decision": "approve", "adopted": adopted_ids}
            _resume_from_interrupt(graph, tid, resume_value, gate=gate)
            if adopted_ids:
                # 采纳即登记：写入持久用例库（跨会话管理 / 独立沉淀 checklist 的数据源）
                try:
                    from .case_library import register_cases

                    reg = register_cases(tid, gate_cases, adopted_ids)
                    console.print(
                        f"[green]✓[/] 已登记 {reg['registered']} 条采纳用例入用例库"
                        f"（devflow cases list 查看）"
                    )
                except Exception as e:
                    console.print(f"[yellow]![/] 用例库登记失败（不影响本次采纳）：{e}")
            elif gate == "review":
                console.print(
                    "[dim]— 未做采纳，用例未登记入用例库"
                    "（approve 后跟 all / 序号 / TC 编号即采纳并登记，如 approve 1,3-5）[/]"
                )
            continue

        # ── 读用户输入 ─────────────────────────────────
        try:
            user_input = console.input(f"\n[bold cyan]你[/] ({stage}) > ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
            return

        if not user_input:
            continue

        if user_input.lower() in (":q", ":quit", ":exit"):
            console.print(f"[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
            return

        if user_input.lower() in (":e", ":export"):
            out_dir = Path("./artifacts") / tid
            files = export_artifacts(snap, out_dir)
            if not files:
                console.print("[yellow]—[/] 暂无可导出产物")
            else:
                for f in files:
                    console.print(f"[green]✓[/] → {f}")
            continue

        if user_input.lower() in (":reset",):
            # 不删除 checkpoint，但重置内部字段到初始（通过 invoke 覆盖）
            graph.update_state(_config(thread_id=tid), initial_state())
            console.print("[yellow]![/] 已重置当前会话内容（thread_id 不变）")
            continue

        if user_input.lower() in (":state",):
            # 调试：打印完整 state（脱敏 messages 内容只显示数量）
            debug = {**snap}
            if "messages" in debug:
                debug["messages"] = [
                    {"type": getattr(m, "type", str(type(m))), "len": len(str(getattr(m, "content", "")))}
                    for m in debug["messages"]
                ]
            console.print(JSON(json.dumps(debug, ensure_ascii=False, default=str, indent=2)))
            continue

        # ── 把输入喂给 Graph，stream 到下一个暂停点 ─────
        _feed_input_and_stream(graph, tid, user_input)


def _feed_input_and_stream(graph, tid: str, user_input: str) -> None:
    """把用户输入喂给 Graph，stream 到下一个暂停点并打印输出。

    与 Web（SSE）共用 events_from_stream 事件协议：这里消费事件打印到终端。
    """
    from langchain_core.messages import HumanMessage

    input_msg = {"messages": [HumanMessage(content=user_input)]}
    try:
        with console.status("[cyan]AI 处理中…[/]"):
            for event in events_from_stream(
                graph.stream(input_msg, _config(thread_id=tid), stream_mode="updates")
            ):
                _render_event(event)
    except Exception as e:
        console.print(f"[red]×[/] 运行出错: {e}")
        import traceback
        traceback.print_exc()


def _render_event(event: dict) -> None:
    """把一个事件渲染为终端输出（gate 事件由外层循环弹面板，这里静默跳过）。"""
    etype = event.get("type")
    if etype == "gate":
        return
    if etype == "messages":
        for m in event.get("messages", []):
            console.print(
                Panel(m.get("content", ""), title="[bold]AI[/]", border_style="magenta")
            )
    elif etype == "question":
        fields = event.get("missing") or event.get("questions")
        if fields:
            console.print("[yellow]?[/] 需要补充: " + "; ".join(fields))
    elif etype == "mode_choice":
        console.print(
            Panel(
                "也可以换一种澄清方式（回复指令即可，或忽略直接回答上方问题）：\n"
                "  [green]头脑风暴[/] —— 想法还模糊时逐条探讨（每问附候选方向与推荐，可回「你来定」）\n"
                "  [magenta]拷问[/]     —— 需求已成型时逐题深挖（每问附推荐答案，回「同意」采纳）",
                title="澄清方式", border_style="magenta",
            )
        )
    elif etype == "error":
        console.print(f"[red]×[/] 节点错误: {event.get('error')}")
    elif etype == "provider":
        if event.get("status") == "skip":
            ctx = event.get("ctx") or ""
            console.print(
                f"[yellow]↯[/] 供应商 [bold]{event.get('provider')}[/] {ctx}失败"
                f"（{event.get('code')}）→ 切换下一个"
            )
        else:
            console.print(
                f"[green]✓[/] 本阶段由 [bold]{event.get('provider')}[/] · "
                f"{event.get('model')} 完成"
            )
    elif etype == "artifact":
        kind = event.get("kind")
        payload = event.get("payload") or {}
        if kind == "logic_graph":
            console.print(
                f"[green]✓[/] 已生成逻辑图 graph_id={payload.get('graph_id')} "
                f"(nodes={len(payload.get('nodes', []))}, edges={len(payload.get('edges', []))})"
            )
        elif kind == "code_context":
            console.print(f"[cyan]ℹ[/] 代码检索到 {len(payload)} 条结果")
        elif kind == "code_changes":
            console.print(f"[cyan]ℹ[/] 代码变更 {len(payload)} 个文件")
        elif kind == "test_report":
            run = payload.get("run") or {}
            console.print(
                f"[cyan]ℹ[/] 测试: passed={run.get('passed', 0)} "
                f"failed={run.get('failed', 0)} coverage={run.get('coverage_pct', 0)}%"
            )
        elif kind == "test_scripts":
            if payload.get("generated"):
                console.print(
                    f"[green]✓[/] 自动化脚本已生成：{len(payload.get('files') or [])} 个文件 → "
                    f"[bold]{payload.get('dir')}[/]（run_tests.bat / run_tests.sh）"
                )
            elif payload.get("reason"):
                console.print(f"[dim]— 自动化脚本未生成：{payload['reason']}[/]")


def _env_field_value_text(field: dict[str, Any]) -> str:
    """档案字段 → 终端单行展示（多行 kv 只显示首行 + 条数）。"""
    val = field.get("value")
    if isinstance(val, list):
        return "；".join(str(x) for x in val) if val else "（空）"
    text = "" if val is None else str(val)
    if not text.strip():
        return "（空）"
    lines = text.splitlines()
    if len(lines) > 1:
        return lines[0] + f" …（{len(lines)} 行）"
    return text


def _print_env_fields(payload: dict[str, Any]) -> None:
    lines: list[str] = []
    for f in payload.get("fields") or []:
        mark = " [yellow](自动探测)[/]" if f.get("auto") else ""
        lines.append(f"  [cyan]{f['label']}[/]{mark}: {_env_field_value_text(f)}")
    errors = payload.get("errors") or []
    if errors:
        lines.append("[red]✗ 上次修改有误（改对后确认）：[/] " + "；".join(errors))
    console.print(Panel("\n".join(lines), title="测试环境档案", border_style="cyan"))


def _print_preflight(report: dict[str, Any] | None) -> None:
    """预检报告 → 终端表（状态 / 检查项 / 详情）。"""
    report = report or {}
    checks = report.get("checks") or []
    if not checks:
        console.print("[dim]（未执行环境预检）[/]")
        return
    icons = {"ok": "[green]✓[/]", "warn": "[yellow]![/]", "fail": "[red]×[/]",
             "skip": "[dim]—[/]", "unknown": "[magenta]?[/]"}
    table = Table(title=report.get("summary") or "环境预检")
    table.add_column("", width=3)
    table.add_column("检查项", width=22)
    table.add_column("详情")
    for c in checks:
        detail = str(c.get("detail") or "")
        if c.get("hint"):
            detail += f"\n[dim]↳ {c['hint']}[/]"
        table.add_row(icons.get(c.get("status"), "?"), str(c.get("label") or c.get("id")), detail)
    console.print(table)


def _run_env_gate(graph, tid: str, snap: dict) -> None:
    """环境确认门禁（CLI）：档案 + 预检报告 → 确认 / 重新预检 / 跳过，可就地改档案。

    交互：
      回车       确认当前档案（进代码检索 / 测试设计）
      skip       不确认、不提供环境信息，知悉风险继续
      recheck    按当前档案重新跑一遍预检
      help       查看字段说明
      field=value 就地修改后确认（多条用 ; 分隔，如 platform=windows;encoding=gbk）
    """
    from .nodes.env_review import env_review_payload
    from .testenv import ENV_FIELD_SPEC

    payload = env_review_payload({
        "requirement": snap.get("requirement") or {},
        "env_profile": snap.get("env_profile"),
        "env_preflight": snap.get("env_preflight"),
        "env_errors": snap.get("env_errors") or [],
    })
    auto = payload.get("automation") or {}
    console.print(Panel(
        "[bold]自动化要动手了：先确认测试环境档案。[/]\n"
        f"  自动化模式：{auto.get('label', '—')}——{auto.get('reason', '')}\n"
        f"  预检：{payload.get('summary', '')}",
        title="测试环境确认（指导测试的执行条件）", border_style="cyan",
    ))
    _print_env_fields(payload)
    _print_preflight(payload.get("preflight"))
    suggestions = (payload.get("suggestions") or [])[:4]
    if suggestions:
        console.print("[dim]可采纳的常见禁止事项（env set --adopt <id> 或门禁上 field=prohibitions=...）：[/]")
        for sug in suggestions:
            console.print(f"  [dim]· {sug['id']}：{sug['text']}[/]")
    try:
        raw = console.input(
            "[bold yellow]环境确认[/] (回车=确认 / skip / recheck / field=value / help) > "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
        return
    if raw.lower() in (":q", ":quit", ":exit"):
        console.print(f"[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
        return
    if raw.lower() in ("help", "?", "h"):
        for spec in ENV_FIELD_SPEC:
            console.print(f"  [cyan]{spec['key']}[/]（{spec['label']}）：{spec.get('hint', '')}")
        console.print("  [dim]示例：platform=windows; encoding=gbk; "
                      "databases=name=order_test kind=mysql host=10.0.0.5 port=3306; "
                      "change_scope.base_ref=abc1234[/]")
        return  # 下一轮循环重新弹门禁
    if raw.lower() == "skip":
        _resume_from_interrupt(graph, tid, {"decision": "skip"}, gate="env_review")
        return
    if raw.lower() == "recheck":
        _resume_from_interrupt(graph, tid, {"decision": "recheck"}, gate="env_review")
        return
    patch: dict[str, Any] = {}
    if raw:
        for chunk in raw.split(";"):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                key, val = _parse_assignment(chunk)
            except ValueError as e:
                console.print(f"[red]×[/] {e}")
                return  # 重新进入门禁，不提交半截修改
            patch[key] = val
    resume: Any = {"decision": "confirm", "fields": patch} if patch else "confirm"
    _resume_from_interrupt(graph, tid, resume, gate="env_review")


def _run_checklist_route_gate(graph, tid: str, snap: dict) -> None:
    """清单路由确认门禁（CLI）：展示候选树，回车=加载 AI 预选，序号子集或 skip。

    空库 / 无匹配也必弹（status=no_match/empty_library）：提示初始化或去 Web 端
    上传清单文档，回车即跳过注入继续生成。
    """
    route = snap.get("checklist_route") or {}
    candidates = route.get("candidates") or []
    if not candidates:
        biz_n = int(route.get("business_count") or 0)
        status = route.get("status") or "empty_library"
        where = "清单库为空" if status == "empty_library" else f"清单库有 {biz_n} 个业务，但与当前需求无匹配"
        lines = [
            f"[bold]{where}。[/]",
            f"[dim]库根：{route.get('root', '')}[/]",
            "",
            "可先运行 [bold]devflow checklist init[/] 初始化示例库，或在 Web 端上传清单文档入库；",
            "本轮将按常规流程设计用例（不注入业务清单）。",
        ]
        console.print(Panel("\n".join(lines), title="业务清单路由", border_style="yellow"))
        try:
            console.input("[bold yellow]清单路由[/] (回车=跳过继续) > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
            return
        _resume_from_interrupt(graph, tid, {"decision": "skip"}, gate="checklist_route")
        return
    lines = ["[bold]已按需求匹配到业务清单，请确认：[/]"]
    flat: dict[str, str] = {}
    for i, biz in enumerate(candidates, 1):
        star = "[green]★[/]" if biz.get("suggested") else " "
        reason = f"  [dim]{biz.get('reason', '')}[/]" if biz.get("reason") else ""
        lines.append(f"  {star} {i}. [bold]{biz['rel_dir']}[/] · {biz.get('name', '')}{reason}")
        flat[str(i)] = biz["rel_dir"]
        for j, sub in enumerate(biz.get("children") or [], 1):
            star = "[green]★[/]" if sub.get("suggested") else " "
            lines.append(f"      {star} {i}.{j} {sub['rel_dir']} · {sub.get('name', '')}")
            flat[f"{i}.{j}"] = sub["rel_dir"]
    lines.append("  [dim]回车=加载★预选项；输入序号组合（如 1,1.1）加载子集；skip=不注入清单[/]")
    console.print(Panel("\n".join(lines), title="业务清单路由确认", border_style="cyan"))
    try:
        raw = console.input("[bold yellow]清单确认[/] (回车=预选 / 序号 / skip) > ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]已退出（下次可用 devflow resume 继续）[/]")
        return
    if raw in (":q", ":quit", ":exit"):
        console.print(f"[dim]已退出（下次可用 devflow resume {tid} 继续）[/]")
        return
    if raw == "skip":
        _resume_from_interrupt(graph, tid, {"decision": "skip"}, gate="checklist_route")
        return
    if not raw:
        selected = [rel for rel in flat.values()]
    else:
        selected = [flat[tok] for tok in raw.replace("，", ",").split(",") if tok.strip() in flat]
        if not selected:
            console.print("[yellow]![/] 未识别到有效序号，本轮按 skip 处理")
            _resume_from_interrupt(graph, tid, {"decision": "skip"}, gate="checklist_route")
            return
    _resume_from_interrupt(
        graph, tid, {"decision": "confirm", "selected": selected}, gate="checklist_route"
    )


def _parse_case_selection(sel: str, cases: list[dict[str, Any]]) -> list[str] | None:
    """解析终审采纳清单：all / 逗号分隔的场景表序号（1 起，支持 a-b 区间）/ TC 编号。

    返回去重保序的 case_id 列表；有任一 token 无法识别返回 None（调用方重新提示）。
    编号匹配大小写不敏感（tc-001 等价 TC-001）。
    """
    sel = (sel or "").strip().lower()
    ids = [str(c.get("case_id") or "").strip() for c in (cases or [])]
    id_map = {i.lower(): i for i in ids if i}
    if not id_map:
        return None
    if sel == "all":
        return [i for i in ids if i]
    picked: list[str] = []
    for token in (t.strip() for t in sel.split(",")):
        if not token:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo < 1 or hi > len(ids) or lo > hi:
                return None
            picked.extend(ids[i - 1] for i in range(lo, hi + 1) if ids[i - 1])
        elif token.isdigit():
            idx = int(token)
            if idx < 1 or idx > len(ids) or not ids[idx - 1]:
                return None
            picked.append(ids[idx - 1])
        elif token in id_map:
            picked.append(id_map[token])
        else:
            return None
    seen: set[str] = set()
    return [p for p in picked if not (p in seen or seen.add(p))]


def _resume_from_interrupt(graph, tid: str, decision: str | dict, *, gate: str = "review") -> None:
    """从门禁中断恢复：传 approve/reject（或清单路由的 {decision, selected} dict）给 graph。

    gate 区分是制图门（graph_review）还是终审（review），用于把恢复后的首个
    stage 事件翻译成模式感知的提示（代码模式 / 仅需求模式走不同分支）。
    首个 stage 事件 = 门节点返回值（search/graph/done/code/test），其余 stage 是
    下游节点推进标记，忽略；artifact/question/error 照常渲染。
    """
    from langgraph.types import Command

    label = decision if isinstance(decision, str) else str(decision.get("decision", "?"))
    try:
        with console.status(f"[cyan]恢复流程（{label}）…[/]"):
            gate_seen = False
            for event in events_from_stream(
                graph.stream(Command(resume=decision), _config(thread_id=tid), stream_mode="updates")
            ):
                if event.get("type") == "stage":
                    if gate_seen:
                        continue
                    gate_seen = True
                    stage = event.get("stage")
                    if stage == "done":
                        console.print("[green]✓[/] 验收通过，流程完成！")
                    elif stage == "graph" and gate == "requirement_review":
                        console.print("[green]✓[/] 需求已确认，接下来选择图种类")
                    elif stage == "clarify" and gate == "requirement_review":
                        console.print("[yellow]![/] 需求未确认，本轮结束；请补充需求后继续")
                    elif stage == "graph" and gate == "graph_type_select":
                        if isinstance(decision, dict) and str(decision.get("decision") or "").lower() == "skip":
                            console.print("[green]✓[/] 已跳过制图，直接进入测试用例设计")
                        else:
                            console.print(f"[green]✓[/] 图种类已选定（{decision}），开始制图")
                    elif stage == "code":
                        console.print("[yellow]![/] 验收被拒绝，回退到代码生成阶段")
                    elif stage == "test" and gate == "review":
                        console.print("[yellow]![/] 验收被拒绝，回退到测试用例设计")
                    elif stage == "test" and gate == "graph_review":
                        console.print("[green]✓[/] 制图已确认，进入端到端测试用例设计（仅需求模式）")
                    elif stage in ("search", "test") and gate == "env_review":
                        console.print("[green]✓[/] 测试环境已确认，按档案指导测试生成与执行")
                    elif stage == "search":
                        console.print("[green]✓[/] 制图已确认，进入代码检索阶段")
                    elif stage == "graph":
                        console.print("[yellow]![/] 制图被驳回，重新制图")
                else:
                    _render_event(event)
    except Exception as e:
        console.print(f"[red]×[/] 恢复出错: {e}")
        import traceback
        traceback.print_exc()


# ═══════════════════════════════════════════════════════════════════
# SQLite 辅助：直接查 checkpoint 表做 list / exists
# ═══════════════════════════════════════════════════════════════════

def _connect_checkpoint():
    db = settings.CHECKPOINT_SQLITE_PATH
    if not db.exists():
        return None
    return sqlite3.connect(str(db))


def _thread_exists(tid: str) -> bool:
    conn = _connect_checkpoint()
    if not conn:
        return False
    try:
        cur = conn.execute(
            "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (tid,)
        )
        return cur.fetchone() is not None
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def _list_threads() -> list[dict[str, Any]]:
    """列出所有会话及关键字段。

    langgraph 1.x checkpoint 列/序列化（msgpack）与旧 pickle 格式不同，
    不再直接解 blob，改用 graph.get_state 逐会话读取（依赖官方 API，稳）。
    """
    conn = _connect_checkpoint()
    if not conn:
        return []
    try:
        try:
            threads = [r[0] for r in conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()]
        except sqlite3.OperationalError as e:
            console.print(f"[yellow]![/] checkpoints 表结构不对: {e}")
            return []
    finally:
        conn.close()

    graph = build_graph_with_providers()
    result: list[dict[str, Any]] = []
    for tid in threads:
        entry = {"thread_id": tid, "stage": "?", "project_root": "", "has_graph": False}
        try:
            vals = graph.get_state(_config(thread_id=tid)).values or {}
            req = vals.get("requirement") or {}
            entry["stage"] = vals.get("current_stage", "?")
            entry["project_root"] = req.get("project_root", "") or ""
            entry["has_graph"] = bool(vals.get("logic_graph"))
        except Exception:
            pass
        result.append(entry)
    return result


if __name__ == "__main__":
    app()
