"""交付文档产物：SUMMARY / SPEC / CASES / TASKS 四份人读 Markdown。

设计（每个会话一个目录，默认 `artifacts/<tid>/`）：

  SUMMARY.md  老板摘要：进度、关键决策、风险、测试结论、产物索引
  SPEC.md     语言无关的设计方案：约束 / 契约 / 流程 / 边界 / 验收标准（handoff 核心）
  CASES.md    测试用例：按模块分组，可直接拆成功能单元验证；带回归标记
  TASKS.md    计划与任务 checklist：模块 → 任务 → 验证方式 → 勾选状态

同步规则（方案 A：人改过的文档优先）：
  - 确定性渲染（同一 state 输出稳定），不额外调 LLM。
  - 目录下隐藏的 `.docs-sync.json` 记录上次自动写入的哈希；磁盘内容与其不符
    （= 人改过）或文件原先就存在但不在记录里 → 保留人改内容，不覆盖。
  - 下一阶段由 handoff 读取磁盘文档正文作为输入（`handoff_context`），state 兜底。
  - `artifacts_auto=False` 时自动同步跳过；显式导出（force=True）仍可生成文档。

图示（可选、非阻塞）：
  `diagram_mode` = off | mermaid | archify。archify 通过 ACP 调 Agent 使用制图技能，
  失败 / 超时只记备注并降级到 Mermaid 或跳过，绝不影响主流程。
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Callable

from .config import settings

logger = logging.getLogger(__name__)

DOC_FILENAMES = ("SUMMARY.md", "SPEC.md", "CASES.md", "TASKS.md")
DIAGRAM_MODES = ("off", "mermaid", "archify")
_SYNC_FILE = ".docs-sync.json"

_STAGE_LABELS = {
    "clarify": "需求澄清",
    "graph": "逻辑制图",
    "search": "代码检索",
    "code": "代码生成",
    "test": "测试设计",
    "review": "待人工验收",
    "done": "已完成",
}


# ═══════════════════════════════════════════════════════════════════
# 路径 / 配置
# ═══════════════════════════════════════════════════════════════════

def normalize_diagram_mode(value: Any) -> str:
    v = str(value or "").strip().lower()
    return v if v in DIAGRAM_MODES else "mermaid"


def artifacts_dir_for(tid: str, state: dict[str, Any] | None = None) -> Path:
    """会话产物目录：state.artifact_dir 优先（spec 自定义 out_dir 时），否则默认根/<tid>。"""
    explicit = str((state or {}).get("artifact_dir") or "").strip()
    if explicit:
        return Path(explicit)
    return Path(settings.ARTIFACTS_DIR) / str(tid)


def docs_auto_enabled(state: dict[str, Any] | None) -> bool:
    val = (state or {}).get("artifacts_auto")
    return bool(settings.ARTIFACTS_AUTO if val is None else val)


def diagram_mode(state: dict[str, Any] | None) -> str:
    raw = (state or {}).get("diagram_mode")
    return normalize_diagram_mode(settings.DIAGRAM_MODE if raw in (None, "") else raw)


# ═══════════════════════════════════════════════════════════════════
# 小工具：渲染字段
# ═══════════════════════════════════════════════════════════════════

def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "；".join(str(x) for x in v if str(x).strip())
    if isinstance(v, dict):
        return "；".join(f"{k}={val}" for k, val in v.items() if str(val).strip())
    return str(v).strip()


def _cell(v: Any) -> str:
    return _s(v).replace("|", "\\|").replace("\n", " ")


def _clip(text: Any, limit: int) -> str:
    t = str(text or "")
    return t if len(t) <= limit else t[:limit].rstrip() + "\n…（已截断）"


def _title(state: dict[str, Any], tid: str = "") -> str:
    req = state.get("requirement") or {}
    title = str(state.get("session_title") or req.get("project_context") or "").strip()
    first = title.splitlines()[0] if title else ""
    return _clip(first or tid or "未命名需求", 60)


def _has_code(state: dict[str, Any]) -> bool:
    req = state.get("requirement") or {}
    return bool(req.get("existing_code_accessible") or str(req.get("project_root") or "").strip())


def _case_field(c: dict[str, Any], key: str, fallback: str | None = None) -> Any:
    val = c.get(key)
    if val in (None, ""):
        return c.get(fallback) if fallback else val
    return val


def _cases(state: dict[str, Any]) -> list[dict[str, Any]]:
    report = state.get("test_report") or {}
    return [c for c in (report.get("test_cases") or []) if isinstance(c, dict)]


def _case_id(c: dict[str, Any]) -> str:
    return str(_case_field(c, "case_id", "test_symbol") or "")


def _case_title(c: dict[str, Any]) -> str:
    return str(c.get("title") or _case_id(c) or "未命名用例")


def _is_regression_case(c: dict[str, Any]) -> bool:
    prio = str(c.get("priority") or "").upper()
    return prio == "P0" or c.get("origin") == "manual"


def _case_module(c: dict[str, Any]) -> str:
    return str(c.get("target") or c.get("feature_name") or "通用")


def _indent_lines(text: Any, prefix: str = "  ") -> list[str]:
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    return [prefix + ln for ln in lines] or [prefix + "—"]


# ═══════════════════════════════════════════════════════════════════
# SUMMARY.md（老板摘要）
# ═══════════════════════════════════════════════════════════════════

def _progress_items(state: dict[str, Any]) -> list[tuple[bool, str, str]]:
    req = state.get("requirement") or {}
    report = state.get("test_report") or {}
    run = report.get("run") or {}
    scripts = state.get("test_scripts") or {}
    cases = _cases(state)
    has_code = _has_code(state)
    confirmed = bool(state.get("requirement_confirmed"))
    has_graph = bool(state.get("logic_graph"))
    has_env = bool(state.get("env_profile") or state.get("env_preflight"))
    has_changes = bool(state.get("code_changes"))
    applied = bool((state.get("code_apply") or {}).get("applied"))
    executed = bool(run.get("executed"))
    done = state.get("current_stage") == "done"
    items: list[tuple[bool, str, str]] = [
        (confirmed, "需求澄清与确认", "需求字段已确认" if confirmed else "待澄清 / 待需求确认"),
        (has_graph, "逻辑设计（逻辑图）", "已生成逻辑图" if has_graph else "待生成"),
        (has_env, "测试环境预检", "已生成环境档案并预检" if has_env else "待预检"),
    ]
    if has_code:
        items.append((has_changes, "代码检索与修改", "已产出代码变更" if has_changes else "待执行"))
        items.append((applied, "代码落盘", "已写入项目" if applied else "待落盘 / 未应用"))
    items.append((bool(cases), "测试用例设计", f"共 {len(cases)} 条" if cases else "待生成"))
    if has_code:
        items.append((bool(scripts.get("generated")), "自动化测试脚本",
                      "已生成 pytest 套件" if scripts.get("generated") else "未生成"))
    if executed:
        failed = int(run.get("failed", 0)) + int(run.get("errors", 0))
        items.append((failed == 0, "测试执行",
                      f"passed={run.get('passed', 0)} failed={run.get('failed', 0)}"))
    else:
        items.append((False, "测试执行", run.get("skip_reason") or "未执行"))
    items.append((done, "人工验收", "已通过" if done else "待人工验收"))
    return items


def _risk_points(state: dict[str, Any]) -> list[str]:
    req = state.get("requirement") or {}
    report = state.get("test_report") or {}
    run = report.get("run") or {}
    points: list[str] = []
    sources = state.get("requirement_sources") or {}
    inferred = [k for k, v in sources.items() if v in ("inferred", "mock", "doc")]
    if inferred:
        points.append("需求字段含 AI 推断 / 文档抽取，需核对：" + "、".join(inferred[:8]))
    fb = str(state.get("review_feedback") or "").strip()
    if fb:
        points.append("最近一次驳回意见：" + _clip(fb, 160).replace("\n", " "))
    env_pre = state.get("env_preflight") or {}
    if env_pre.get("ran"):
        bad = [c for c in (env_pre.get("checks") or []) if c.get("status") == "fail"]
        warn = [c for c in (env_pre.get("checks") or []) if c.get("status") == "warn"]
        def _chk(c: dict[str, Any]) -> str:
            label = str(c.get("label") or c.get("id") or "")
            detail = str(c.get("detail") or "").strip()
            return f"{label}（{_clip(detail, 60).replace(chr(10), ' ')}）" if detail else label

        if bad:
            points.append("环境预检未通过：" + "；".join(_chk(c) for c in bad[:5]))
        if warn:
            points.append("环境预检警告：" + "；".join(_chk(c) for c in warn[:5]))
    if run.get("executed"):
        failed = int(run.get("failed", 0)) + int(run.get("errors", 0))
        if failed:
            points.append(f"测试执行存在 {failed} 条失败 / 错误")
    else:
        reason = str(run.get("skip_reason") or "").strip()
        if reason:
            points.append("测试未执行：" + _clip(reason, 160).replace("\n", " "))
    for item in (report.get("self_check") or [])[:5]:
        points.append("质量自检：" + str(item))
    tf = str(state.get("test_failure") or "").strip()
    if tf:
        points.append("最近一次测试失败摘要：" + _clip(tf.splitlines()[0], 160))
    if not points:
        points.append("暂无阻塞风险")
    return points


def render_summary(tid: str, state: dict[str, Any], diagram: dict[str, Any] | None = None) -> str:
    req = state.get("requirement") or {}
    report = state.get("test_report") or {}
    run = report.get("run") or {}
    cases = _cases(state)
    stage = str(state.get("current_stage") or "clarify")
    lines: list[str] = [
        f"# 交付摘要 · {_title(state, tid)}",
        "",
        f"- 会话：`{tid}`",
        f"- 当前阶段：{_STAGE_LABELS.get(stage, stage)}（`{stage}`）",
        f"- 实现模式：{'代码模式（检索 / 改码 / 真实执行）' if _has_code(state) else '仅需求模式（用例即交付物）'}",
        f"- 生成依据：需求类型 `{req.get('req_type') or '—'}` · 用例 {len(cases)} 条",
    ]
    ctx = str(req.get("project_context") or "").strip()
    if ctx:
        lines.append(f"- 需求背景：{_clip(ctx, 240).replace(chr(10), ' ')}")
    lines += [
        "",
        "## 进度总览",
        "",
    ]
    for ok, label, detail in _progress_items(state):
        lines.append(f"- [{'x' if ok else ' '}] **{label}** — {detail}")
    lines += ["", "## 关键决策与风险", ""]
    lines += [f"- {p}" for p in _risk_points(state)]
    lines += [
        "",
        "## 测试结论",
        "",
        f"- 用例总数：{len(cases)}（P0 {sum(1 for c in cases if str(c.get('priority') or '').upper() == 'P0')} 条）",
    ]
    if run.get("executed"):
        lines.append(
            f"- 真实执行：passed={run.get('passed', 0)} failed={run.get('failed', 0)} "
            f"errors={run.get('errors', 0)} skipped={run.get('skipped', 0)}"
            + (f" · 耗时 {run.get('duration_sec', 0)}s" if run.get("duration_sec") else "")
        )
    elif run:
        lines.append(f"- 未执行：{run.get('skip_reason') or '—'}")
    else:
        lines.append("- 尚未执行测试")
    adopted = state.get("adopted_cases")
    if adopted is not None:
        lines.append(f"- 人工采纳用例：{len(adopted)} 条")
    lines += ["", "## 回归关注点", ""]
    reg_cases = [c for c in cases if _is_regression_case(c)]
    if reg_cases:
        lines += [f"- {_case_id(c) or '—'} {c.get('priority') or '—'} · {_case_title(c)}" for c in reg_cases[:10]]
    if req.get("edge_cases"):
        lines.append("- 需求边界场景：" + "；".join(str(x) for x in req["edge_cases"][:8]))
    if run.get("failures"):
        for f in run["failures"][:5]:
            lines.append(f"- 失败测试：{f.get('id') or f.get('name') or f} {str(f.get('message') or '')[:120]}")
    if not reg_cases and not req.get("edge_cases") and not run.get("failures"):
        lines.append("- 暂无")
    lines += ["", "## 产物索引", ""]
    lines += [
        "- [SPEC.md](SPEC.md) — 语言无关设计方案（实现 handoff 核心）",
        "- [CASES.md](CASES.md) — 测试用例（可直接转功能单元验证）",
        "- [TASKS.md](TASKS.md) — 计划与任务 checklist（可勾选、可回灌续跑）",
    ]
    if diagram and diagram.get("status") == "ok" and diagram.get("path"):
        lines.append(f"- [{diagram['path']}]({diagram['path']}) — 设计图示（Archify）")
    elif diagram_mode(state) == "mermaid" and (state.get("logic_graph") or {}).get("mermaid_source"):
        lines.append("- 图示：Mermaid 源码见 SPEC.md「设计图示」")
    scripts = state.get("test_scripts") or {}
    if scripts.get("dir"):
        lines.append(f"- 自动化脚本目录：`{scripts.get('dir')}`")
    if state.get("checklist_context"):
        names = [c.get("rel_dir") or c.get("name") or "" for c in (state["checklist_context"].get("checklists") or [])]
        lines.append("- 已加载业务检查清单：" + ("、".join(n for n in names if n) or "—"))
    lines.append("")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════
# SPEC.md（语言无关设计方案）
# ═══════════════════════════════════════════════════════════════════

def _spec_body_without_diagram(tid: str, state: dict[str, Any]) -> str:
    req = state.get("requirement") or {}
    graph = state.get("logic_graph") or {}
    io = req.get("io_constraints") or {}
    changes = state.get("code_changes") or []
    env_profile = state.get("env_profile") or {}
    report = state.get("test_report") or {}

    lines: list[str] = [
        f"# 设计方案（SPEC） · {_title(state, tid)}",
        "",
        "> 本文件是**语言无关**的设计契约：任何语言的开发者 / Agent 拿到本文件与验收标准，"
        "即可继续实现、补测试或做回归。实现语言与技术栈不在本文约束内。",
        "",
        "## 1. 背景与目标",
        "",
        f"- 需求类型：`{req.get('req_type') or '—'}`",
        f"- 实现模式：{'代码模式（接入既有项目）' if _has_code(state) else '仅需求模式（从零实现或仅交付用例）'}",
    ]
    ctx = str(req.get("project_context") or "").strip()
    lines += [f"- 背景：{ctx}" if ctx else "- 背景：待补充"]
    targets = [str(x) for x in (req.get("target_modules") or []) if str(x).strip()]
    lines += [
        "- 目标模块：" + ("、".join(f"`{t}`" for t in targets) if targets else "—"),
        "",
        "## 2. 约束与参考",
        "",
        f"- 需求根目录 / 项目根：`{req.get('project_root') or '—'}`",
        f"- 已有代码可访问：{'是' if req.get('existing_code_accessible') else '否'}",
    ]
    refs = [str(x) for x in (req.get("reference_files") or []) if str(x).strip()]
    if refs:
        lines.append("- 参考文件：")
        lines += [f"  - `{r}`" for r in refs]
    if env_profile:
        bits = [
            f"平台 {env_profile.get('platform')}" if env_profile.get("platform") else "",
            f"连接 {env_profile.get('access')}" if env_profile.get("access") else "",
            f"部署 {env_profile.get('deploy_form')}" if env_profile.get("deploy_form") else "",
            f"服务类型 {env_profile.get('service_type')}" if env_profile.get("service_type") else "",
            f"编码 {env_profile.get('encoding')}" if env_profile.get("encoding") else "",
        ]
        bits = [b for b in bits if b]
        if bits:
            lines.append("- 运行环境约束：" + " · ".join(bits))
        for p in (env_profile.get("prohibitions") or [])[:8]:
            lines.append(f"  - 禁止事项：{p}")
    lines += ["", "## 3. 输入输出契约", ""]
    if isinstance(io, dict) and io:
        any_io = False
        for key in ("input", "output"):
            val = _s(io.get(key))
            if val:
                any_io = True
                lines.append(f"- 输入：" if key == "input" else "- 输出：")
                lines.extend(_indent_lines(val))
        for key, val in io.items():
            if key in ("input", "output") or val in (None, "", [], {}):
                continue
            any_io = True
            lines.append(f"- {key}：{_s(val)}")
        if not any_io:
            lines.append("- 待补充")
    else:
        lines.append("- 待补充")

    lines += ["", "## 4. 流程与结构设计", ""]
    if graph:
        lines += [f"- 图类型：`{graph.get('graph_type') or 'flowchart'}` · graph_id：`{graph.get('graph_id') or '—'}`", ""]
        nodes = graph.get("nodes") or []
        edges = graph.get("edges") or []
        if nodes:
            lines += [
                "### 4.1 节点",
                "",
                "| 节点 | 名称 | 类型 | 本次变更 | 代码位置 |",
                "|---|---|---|---|---|",
            ]
            for n in nodes:
                ref = n.get("code_ref")
                if isinstance(ref, dict):
                    loc = str(ref.get("file_path") or "")
                    if ref.get("symbol"):
                        loc += f" :: {ref.get('symbol')}"
                else:
                    loc = _s(ref) if ref else "—"
                lines.append(
                    f"| `{_cell(n.get('node_id'))}` | {_cell(n.get('label'))} | "
                    f"{_cell(n.get('node_type'))} | {'是' if n.get('is_modified') else '否'} | "
                    f"{_cell(loc or '—')} |"
                )
            lines.append("")
        if edges:
            lines += [
                "### 4.2 关系 / 流转",
                "",
                "| 边 | 从 | 到 | 类型 | 条件 | 本次变更 |",
                "|---|---|---|---|---|---|",
            ]
            for e in edges:
                lines.append(
                    f"| `{_cell(e.get('edge_id'))}` | `{_cell(e.get('from_node'))}` | "
                    f"`{_cell(e.get('to_node'))}` | {_cell(e.get('edge_type'))} | "
                    f"{_cell(e.get('condition') or '—')} | {'是' if e.get('is_modified') else '否'} |"
                )
            lines.append("")
    else:
        lines += ["- 尚未生成逻辑图；按输入输出契约与验收标准实现。", ""]

    lines += ["## 5. 边界与错误处理", ""]
    edges_cases = [str(x) for x in (req.get("edge_cases") or []) if str(x).strip()]
    lines += [f"- {c}" for c in edges_cases] if edges_cases else ["- 待补充"]

    lines += ["", "## 6. 验收标准", ""]
    acs = [str(x) for x in (req.get("acceptance_criteria") or []) if str(x).strip()]
    lines += [f"- [ ] {a}" for a in acs] if acs else ["- [ ] 待补充"]

    # 实现落点（仅代码模式有变更时给出，供任意语言实现参照）
    if changes:
        lines += ["", "## 7. 实现落点（本次已修改文件）", "",
                  "| 文件 | 动作 | Lint | 测试 |", "|---|---|---|---|"]
        for ch in changes:
            test = "✓" if ch.get("test_passed") is True else ("✗" if ch.get("test_passed") is False else "—")
            lines.append(
                f"| `{_cell(ch.get('file_path') or '—')}` | {_cell(ch.get('action') or '—')} | "
                f"{'✓' if ch.get('lint_passed') else '✗'} | {test} |"
            )
        lines.append("")
    feats = report.get("features") or state.get("features") or []
    if feats:
        lines += ["", "## 8. 功能点拆分", ""]
        for f in feats:
            if isinstance(f, dict):
                lines.append(f"- **{f.get('feature_id') or '—'} {f.get('name') or ''}**：{_s(f.get('description'))}")
        lines.append("")
    lines.append("")
    return "\n".join(lines)


def render_spec(tid: str, state: dict[str, Any], diagram: dict[str, Any] | None = None) -> str:
    body = _spec_body_without_diagram(tid, state)
    info = diagram or {"mode": diagram_mode(state)}
    mode = info.get("mode", "mermaid")
    lines: list[str] = ["## 设计图示", ""]
    path = str(info.get("path") or "").strip()
    if mode == "archify" and info.get("status") == "ok" and path:
        lines += [f"![设计图]({path})", "", f"- 由 Archify（ACP Agent）生成：`{path}`", ""]
    elif mode == "archify" and info.get("error"):
        lines += [
            f"- Archify 生成未完成，已降级（不影响流程）：{_clip(info.get('error'), 200)}",
            "",
        ]
    elif mode == "off":
        lines += ["- 本会话已关闭图示（diagram_mode=off）。", ""]
    else:
        lines += ["- 图示模式：Mermaid（纯文本内嵌，无需外部渲染）。", ""]
    src = str((state.get("logic_graph") or {}).get("mermaid_source") or "").strip()
    if src and mode != "off":
        lines += ["```mermaid", src, "```", ""]
    # 插在「流程与结构设计」之前
    marker = "## 4. 流程与结构设计"
    if marker in body:
        idx = body.index(marker)
        return body[:idx] + "\n".join(lines) + "\n" + body[idx:]
    return body + "\n" + "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════
# CASES.md（测试用例）
# ═══════════════════════════════════════════════════════════════════

def render_cases(tid: str, state: dict[str, Any]) -> str:
    report = state.get("test_report") or {}
    cases = _cases(state)
    lines: list[str] = [
        f"# 测试用例（CASES） · {_title(state, tid)}",
        "",
        "> 每条用例均可直接转成功能单元测试 / 接口测试；标「回归：是」的为核心回归必跑。",
        "",
    ]
    if report.get("overview"):
        lines += [str(report["overview"]).strip(), ""]
    lines += [
        f"- 用例总数：{len(cases)}",
        f"- 优先级口径：P0 核心路径与关键校验 · P1 边界与重要异常 · P2 次要异常与体验",
        "- 类型口径：正向 / 反向 / 边界值 / 等价类 / 状态流转 / 场景法 / 性能 / 安全",
        "",
    ]
    checks = report.get("self_check") or []
    if checks:
        lines += ["## 质量自检", ""] + [f"- {s}" for s in checks] + [""]
    if not cases:
        lines += ["## 用例列表", "", "（尚未生成测试用例）", ""]
        return "\n".join(lines)

    groups: dict[str, list[dict[str, Any]]] = {}
    for c in cases:
        groups.setdefault(_case_module(c), []).append(c)
    for module, items in groups.items():
        lines += [f"## 模块：{module}", ""]
        for c in items:
            cid = _case_id(c) or "—"
            lines += [f"### {cid} · {_case_title(c)}", ""]
            meta = [
                f"优先级：{c.get('priority') or '—'}",
                f"类型：{c.get('case_type') or '—'}",
                f"层级：{c.get('tier') or '—'}",
                f"来源：{'人工' if c.get('origin') == 'manual' else 'AI'}",
                f"回归：{'是' if _is_regression_case(c) else '否'}",
            ]
            lines += ["- " + " ｜ ".join(meta)]
            lines.append(f"- 前置条件：{_s(c.get('precondition')) or '—'}")
            lines.append("- 输入 / 步骤：")
            lines.extend(_indent_lines(_s(c.get("steps")), "  "))
            lines.append(f"- 预期结果：{_s(c.get('expected')) or '—'}")
            lines.append(f"- 数据要求：{_s(c.get('data_requirement')) or '—'}")
            lines.append(f"- 设计依据：{_s(c.get('rationale')) or '—'}")
            lines.append("")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════
# TASKS.md（计划 + 任务 checklist）
# ═══════════════════════════════════════════════════════════════════

def render_tasks(tid: str, state: dict[str, Any]) -> str:
    req = state.get("requirement") or {}
    report = state.get("test_report") or {}
    run = report.get("run") or {}
    cases = _cases(state)
    changes = state.get("code_changes") or []
    scripts = state.get("test_scripts") or {}
    has_code = _has_code(state)
    stage = str(state.get("current_stage") or "clarify")
    run_ok = bool(run.get("executed")) and int(run.get("failed", 0)) == 0 and int(run.get("errors", 0)) == 0

    lines: list[str] = [
        f"# 计划与任务清单（TASKS） · {_title(state, tid)}",
        "",
        "> 本清单是阶段 handoff：可勾选 / 编辑后回灌给下一轮；状态由当前会话产物自动生成。",
        "",
        f"- 当前阶段：{_STAGE_LABELS.get(stage, stage)}（`{stage}`）",
        "",
        "## 1. 设计与准备",
        "",
    ]
    n = 0

    def task(done: bool, title: str, *, verify: str, note: str = "") -> None:
        nonlocal n
        n += 1
        lines.append(f"- [{'x' if done else ' '}] **T{n} {title}**")
        lines.append(f"  - 验收 / 验证：{verify}")
        if note:
            lines.append(f"  - 说明：{note}")

    task(bool(state.get("requirement_confirmed")), "需求澄清与确认",
         verify="需求字段核对完毕并通过 requirement_review 门禁",
         note="推断字段来源见 SUMMARY.md")
    task(bool(state.get("logic_graph")), "确认设计方案（SPEC.md）",
         verify="逻辑图与验收标准一致，可直接作为任意语言实现的 handoff")
    task(bool(state.get("env_profile") or state.get("env_preflight")), "确定环境档案与预检",
         verify="平台 / 部署形态 / 编码 / 约束已落 state（devflow env show 可查）")
    if state.get("checklist_context"):
        names = [c.get("rel_dir") or c.get("name") or "" for c in (state["checklist_context"].get("checklists") or [])]
        task(True, "加载业务检查清单", verify="清单条目已注入测试设计逐条核对",
             note="、".join(n for n in names if n) or "—")

    lines += ["", "## 2. 实现任务", ""]
    if not has_code:
        task(bool(cases), "按 SPEC.md 产出端到端用例（仅需求模式）",
             verify="CASES.md 每条用例可验收", note="未提供项目代码，无代码变更任务")
    elif changes:
        for ch in changes:
            file_path = str(ch.get("file_path") or "—")
            action = str(ch.get("action") or "update")
            done = bool(ch.get("lint_passed")) and ch.get("test_passed") is not False
            task(done, f"修改 `{file_path}`（{action}）",
                 verify="lint 通过且对应测试通过；对照 SPEC.md 验收标准",
                 note="lint ✓" if ch.get("lint_passed") else "lint ✗")
    else:
        task(False, "按 SPEC.md 实现目标模块",
             verify="对照 SPEC.md 验收标准逐条实现，完成后补充变更记录",
             note="目标模块：" + ("、".join(str(x) for x in (req.get("target_modules") or [])) or "—"))

    lines += ["", "## 3. 验证与交付", ""]
    if cases:
        by_mod: dict[str, list[str]] = {}
        for c in cases:
            by_mod.setdefault(_case_module(c), []).append(_case_id(c) or "—")
        for mod, ids in by_mod.items():
            task(run_ok, f"验证 `{mod}` 功能（{len(ids)} 条用例）",
                 verify=f"对照 CASES.md 逐条执行：{('、'.join(ids[:8])) + (' 等' if len(ids) > 8 else '')}",
                 note=f"passed={run.get('passed', 0)} failed={run.get('failed', 0)}" if run.get("executed")
                 else (run.get("skip_reason") or "尚未执行"))
    else:
        task(False, "编写功能单元测试与回归用例（CASES.md）",
             verify="覆盖验收标准与边界场景，可从 CASES.md 逐条转成测试函数")
    if scripts.get("generated"):
        runner = "run_tests.bat（Windows）/ run_tests.sh（Linux/macOS）"
        task(True, "生成自动化测试脚本", verify=f"执行 {runner}；脚本目录见 test_scripts",
             note=str(scripts.get("dir") or ""))
    task(run_ok, "执行测试并确认通过",
         verify="全部用例通过且无 error；失败时回到实现任务修复",
         note=(f"passed={run.get('passed', 0)} failed={run.get('failed', 0)} "
               f"errors={run.get('errors', 0)}") if run.get("executed")
         else (run.get("skip_reason") or "尚未执行"))
    task(stage == "done", "人工验收（review 门禁）",
         verify="确认产物达到验收标准并采纳用例",
         note=(f"已采纳 {len(state.get('adopted_cases') or [])} 条"
               if state.get("adopted_cases") is not None else "待验收"))
    lines.append("")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════
# 可选图示：Archify（ACP Agent，非阻塞）
# ═══════════════════════════════════════════════════════════════════

def _run_archify_acp(state: dict[str, Any], spec_text: str, out_dir: Path, timeout: float) -> str:
    """默认实现：开一条一次性 ACP 会话，让 Agent 用 Archify 类技能产出图文件。

    返回生成文件的相对路径（相对 out_dir）。任何异常由调用方兜底降级。
    测试通过 `diagram_runner` 注入替身，不会真起 Agent。
    """
    from agent_hub import get_host

    out_dir.mkdir(parents=True, exist_ok=True)
    existing = {p.name for p in out_dir.iterdir() if p.is_file()}
    host = get_host()
    ref = host.open_session(
        settings.AGENT_NAME,
        str(out_dir),
        permission_mode="auto",
        mode="build",
        model=settings.AGENT_MODEL or None,
        output_root=str(out_dir),
        read_roots=[str(out_dir)],
        confirm_writes=False,
        timeout=timeout,
    )
    try:
        graph = state.get("logic_graph") or {}
        mermaid = str(graph.get("mermaid_source") or "").strip()
        prompt = (
            "请使用 archify 制图技能（技能不可用时直接用可用的图渲染方式）为下面的设计方案生成一张清晰的"
            "架构 / 业务流程图，并保存为当前目录下的 `design-diagram.html` 或 `design-diagram.svg`。"
            "只创建该图文件，不要修改其他文件；完成后只回复生成的文件名。\n\n"
            "### 设计方案摘要\n" + _clip(spec_text, 5000)
            + ("\n\n### 逻辑图 Mermaid\n" + _clip(mermaid, 2000) if mermaid else "")
        )
        result = host.turn(ref, prompt, timeout=timeout)
        produced = [
            p for p in sorted(out_dir.iterdir())
            if p.is_file() and p.name not in existing
            and p.suffix.lower() in (".html", ".svg", ".png", ".jpg", ".jpeg", ".webp")
        ]
        if not produced:
            preferred = next((out_dir / n for n in ("design-diagram.html", "design-diagram.svg")
                              if (out_dir / n).is_file()), None)
            if preferred is None:
                raise RuntimeError(f"Agent 未产出图文件：{_clip(result.text, 160)}")
            produced = [preferred]
        return produced[0].relative_to(out_dir).as_posix()
    finally:
        try:
            host.close_session(ref)
        except Exception:  # noqa: BLE001 - 关闭幂等
            pass


def _diagram_fingerprint(state: dict[str, Any]) -> str:
    payload = {
        "requirement": state.get("requirement") or {},
        "logic_graph": state.get("logic_graph") or {},
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def maybe_prepare_diagram(
    tid: str,
    state: dict[str, Any],
    docs_dir: Path,
    manifest: dict[str, Any],
    *,
    diagram_runner: Callable[[dict[str, Any], str, Path, float], str] | None = None,
) -> dict[str, Any]:
    """按 diagram_mode 决定产物图示；archify 失败自动降级 Mermaid，不抛异常。"""
    mode = diagram_mode(state)
    if mode == "off":
        return {"mode": "off", "status": "disabled"}
    if mode == "mermaid":
        return {"mode": "mermaid", "status": "ok"}
    fp = _diagram_fingerprint(state)
    cached = manifest.get("diagram") or {}
    if cached.get("mode") == "archify" and cached.get("fingerprint") == fp:
        return cached
    # 只在设计基本成型后尝试一次，避免澄清每轮都起 Agent
    if not (state.get("logic_graph") or state.get("requirement_confirmed")):
        return {"mode": "archify", "status": "pending", "fingerprint": ""}
    diagrams_dir = docs_dir / "diagrams"
    timeout = float(getattr(settings, "DIAGRAM_TIMEOUT_SEC", 180) or 180)
    spec_text = _spec_body_without_diagram(tid, state)
    runner = diagram_runner or _run_archify_acp
    try:
        rel = runner(state, spec_text, diagrams_dir, timeout)
        rel = str(rel or "").strip()
        cand = docs_dir / rel if rel else None
        if cand is not None and not cand.is_file():
            alt = diagrams_dir / rel
            if alt.is_file():
                rel = alt.relative_to(docs_dir).as_posix()
                cand = alt
        if cand is None or not cand.is_file():
            raise RuntimeError(f"图文件不存在：{rel or '(空)'}")
        return {"mode": "archify", "status": "ok", "path": rel, "fingerprint": fp}
    except Exception as e:  # noqa: BLE001 - 可选图示失败绝不影响主流程
        logger.warning("Archify 图示生成失败，降级 Mermaid：%s", e)
        return {
            "mode": "archify",
            "status": "fallback",
            "fallback": "mermaid",
            "error": str(e)[:300],
            "fingerprint": fp,
        }


# ═══════════════════════════════════════════════════════════════════
# 同步（含人工编辑保护）
# ═══════════════════════════════════════════════════════════════════

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_manifest(docs_dir: Path) -> dict[str, Any]:
    path = docs_dir / _SYNC_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 损坏当空清单，不阻断
        return {}


def _save_manifest(docs_dir: Path, data: dict[str, Any]) -> None:
    try:
        (docs_dir / _SYNC_FILE).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        logger.warning("写文档同步清单失败", exc_info=True)


def render_docs(
    tid: str, state: dict[str, Any], diagram: dict[str, Any] | None = None
) -> dict[str, str]:
    return {
        "SUMMARY.md": render_summary(tid, state, diagram),
        "SPEC.md": render_spec(tid, state, diagram),
        "CASES.md": render_cases(tid, state),
        "TASKS.md": render_tasks(tid, state),
    }


def sync_artifacts(
    tid: str,
    state: dict[str, Any],
    *,
    docs_dir: Path | str | None = None,
    force: bool = False,
    diagram_runner: Callable[[dict[str, Any], str, Path, float], str] | None = None,
) -> dict[str, Any]:
    """把 state 同步成四份文档。

    - 自动同步受 `artifacts_auto`（会话覆盖 > 全局 settings）控制；`force=True` 时
      仅跳过该开关（仍遵守「人改过的文档不覆盖」）。
    - 返回 {dir, written, edited, diagram, skipped}。
    """
    out = {"dir": "", "written": [], "edited": [], "diagram": {}, "skipped": False}
    if not force and not docs_auto_enabled(state):
        out["skipped"] = True
        return out
    docs_dir = Path(docs_dir) if docs_dir else artifacts_dir_for(tid, state)
    out["dir"] = str(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(docs_dir)
    written = dict(manifest.get("written") or {})

    diagram = maybe_prepare_diagram(tid, state, docs_dir, manifest, diagram_runner=diagram_runner)
    out["diagram"] = diagram
    if diagram:
        manifest["diagram"] = diagram

    rendered = render_docs(tid, state, diagram)
    for filename in DOC_FILENAMES:
        content = rendered[filename]
        path = docs_dir / filename
        prev = written.get(filename)
        if path.exists():
            disk = path.read_text(encoding="utf-8", errors="replace")
            # 磁盘内容与上次自动写入不一致（或文件原先就存在且无记录）→ 视为人工编辑，保留
            if prev is None or _sha(disk) != prev:
                out["edited"].append(filename)
                continue
            if disk == content:
                continue
        path.write_text(content, encoding="utf-8")
        written[filename] = _sha(content)
        out["written"].append(filename)

    manifest["written"] = written
    _save_manifest(docs_dir, manifest)
    return out


def handoff_context(
    state: dict[str, Any],
    names: tuple[str, ...] = ("SPEC.md",),
    *,
    limit: int | None = None,
) -> str:
    """读取会话目录下的人读文档正文，作为下一阶段 Agent 的 handoff 输入。

    文档缺失 / 未设置 artifact_dir 时返回空串（调用方按 state 兜底）。
    """
    explicit = str((state or {}).get("artifact_dir") or "").strip()
    if not explicit:
        return ""
    docs_dir = Path(explicit)
    budget = int(limit or getattr(settings, "HANDOFF_MAX_CHARS", 8000) or 8000)
    blocks: list[str] = []
    for name in names:
        path = docs_dir / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        blocks.append(
            f"### 交付文档 handoff：{name}（人可能已编辑，以此为准；state 仅供参考）\n"
            + _clip(text, budget)
        )
    return "\n\n".join(blocks)


def docs_bundle_zip(tid: str, state: dict[str, Any], docs_dir: Path | str | None = None) -> bytes | None:
    """四份文档 + diagrams 打 zip（供 Web 下载；不存在返回 None）。"""
    import io
    import zipfile

    target = Path(docs_dir) if docs_dir else artifacts_dir_for(tid, state)
    if not target.is_dir():
        return None
    files = [target / name for name in DOC_FILENAMES if (target / name).is_file()]
    if not files:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, arcname=f.name)
        ddir = target / "diagrams"
        if ddir.is_dir():
            for f in sorted(ddir.rglob("*")):
                if f.is_file():
                    zf.write(f, arcname="diagrams/" + f.relative_to(ddir).as_posix())
    return buf.getvalue()


__all__ = [
    "DIAGRAM_MODES",
    "DOC_FILENAMES",
    "artifacts_dir_for",
    "diagram_mode",
    "docs_auto_enabled",
    "docs_bundle_zip",
    "handoff_context",
    "normalize_diagram_mode",
    "render_cases",
    "render_docs",
    "render_spec",
    "render_summary",
    "render_tasks",
    "sync_artifacts",
]
