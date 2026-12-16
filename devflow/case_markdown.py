"""Markdown 用例解析：人 / AI 编辑过的 CASES.md 或测试用例表格导回结构化用例。

支持两种确定性形态（不调 LLM）：
  1. 导出 CASES.md 的分节块：
       ## 模块：refund
       ### TC-001 · 标题
       - 优先级：P0 ｜ 类型：正向 ｜ 层级：functional ｜ 来源：人工 ｜ 回归：是
       - 前置条件：...
       - 输入 / 步骤：
         1. ...
       - 预期结果：...
       - 数据要求：...
       - 设计依据：...
  2. Markdown 表格（前端导出 MD / 汇总报告里的用例表）：表头含 标识/标题 等列。

字段标签兼容中英文与常见别名；AI 编辑时只要保留 `### <编号> · <标题>` 与
`- 字段：值` 结构即可。无法识别的自由文本不在这里猜——调用方（Web 导入端点）可
再走 AI 提取（case_extract.extract_cases）。
"""
from __future__ import annotations

import re
from typing import Any

_FIELD_ALIASES: dict[str, set[str]] = {
    "case_id": {"case_id", "id", "编号", "标识", "caseid", "用例编号"},
    "title": {"title", "标题", "用例标题", "名称"},
    "tier": {"tier", "层级", "层"},
    "priority": {"priority", "优先级", "级别"},
    "case_type": {"case_type", "type", "类型", "用例类型"},
    "target": {"target", "模块", "所属模块", "module"},
    "precondition": {"precondition", "前置", "前置条件", "preconditions"},
    "steps": {"steps", "步骤", "输入 / 步骤", "输入/步骤", "输入步骤", "操作步骤", "输入"},
    "expected": {"expected", "预期", "预期结果", "结果", "期望结果"},
    "data_requirement": {"data_requirement", "数据要求", "测试数据"},
    "rationale": {"rationale", "依据", "设计依据", "说明"},
    "origin": {"origin", "来源", "source"},
    "regression": {"回归", "regression"},
}
_TIER_MAP = {"功能": "functional", "性能": "performance", "安全": "security"}


def _norm_label(raw: str) -> str:
    s = str(raw or "").strip().strip("*` ")
    s = s.replace("：", ":").split(":")[0].strip()
    return re.sub(r"\s+", " ", s).lower()


def _label_to_key(raw: str) -> str | None:
    n = _norm_label(raw)
    for key, aliases in _FIELD_ALIASES.items():
        if n in {a.lower() for a in aliases}:
            return key
    # 去掉空格再匹配一次（`输入 / 步骤`）
    compact = n.replace(" ", "")
    for key, aliases in _FIELD_ALIASES.items():
        if compact in {a.replace(" ", "").lower() for a in aliases}:
            return key
    return None


def _clean_val(val: str) -> str:
    s = str(val or "").strip().strip("*` ")
    return "" if s in ("—", "–", "-") else s


def _split_meta(line: str) -> list[tuple[str, str]]:
    """把 `优先级：P0 ｜ 类型：正向 ｜ ...` 拆成 (key, value) 列表。"""
    out: list[tuple[str, str]] = []
    body = re.sub(r"^\s*[-*]\s*", "", line).strip()
    for part in re.split(r"[｜|]", body):
        part = part.strip().strip("*` ")
        if not part or (":" not in part and "：" not in part):
            continue
        label, val = re.split(r"[:：]", part, maxsplit=1)
        key = _label_to_key(label)
        if key:
            out.append((key, _clean_val(val)))
    return out


def _heading_case(text: str) -> tuple[str, str]:
    """`TC-001 · 标题` / `TC-001 - 标题` / `标题` → (case_id, title)。"""
    t = text.strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)\s*[·•—–-]\s*(.+)$", t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)\s*[:：]\s*(.+)$", t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)$", t)
    if m:
        return m.group(1).strip(), ""
    return "", t


def _parse_structured(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    cases: list[dict[str, Any]] = []
    module = ""
    cur: dict[str, Any] | None = None
    field_key: str | None = None

    _BODY_FIELDS = ("priority", "case_type", "tier", "precondition", "steps",
                    "expected", "data_requirement", "rationale", "origin")

    def flush() -> None:
        nonlocal cur, field_key
        if cur is not None:
            out = {k: v for k, v in cur.items() if k != "_cont"}
            has_body = any(str(out.get(k) or "").strip() for k in _BODY_FIELDS)
            if has_body and (str(out.get("title") or "").strip() or str(out.get("steps") or "").strip()):
                cases.append(out)
            cur = None
        field_key = None

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("## ") and not stripped.startswith("### "):
            title = stripped[3:].strip()
            m = re.match(r"^(?:模块|module)\s*[:：]\s*(.+)$", title, re.I)
            module = m.group(1).strip() if m else ""
            continue
        if stripped.startswith("### "):
            flush()
            cid, title = _heading_case(stripped[4:].strip())
            cur = {"case_id": cid, "title": title}
            if module:
                cur["target"] = module
            field_key = None
            continue
        if cur is None:
            continue

        # 字段 bullet：`- 优先级：P0 ｜ 类型：正向 ｜ ...` / `- 前置条件：...`
        if re.match(r"^\s*[-*]\s+", line):
            # 若当前在 steps 列表里，以 `-` 开头的缩进行可能是步骤条目（保持步骤文本）
            indent = len(line) - len(line.lstrip(" "))
            is_meta = bool(_split_meta(line))
            label_part = re.sub(r"^\s*[-*]\s+", "", line).strip()
            if field_key == "steps" and indent >= 2 and not is_meta:
                cur["steps"] = (str(cur.get("steps") or "") + "\n" + label_part).strip()
                continue
            field_key = None
            if is_meta:
                meta = [(k, _clean_val(v)) for k, v in _split_meta(line)]
                for key, val in meta:
                    if key == "regression":
                        continue
                    cur[key] = val
                # 值在下一行开始的多行字段（如 `- 输入 / 步骤：` 空值）
                for key, val in meta:
                    if key not in ("regression",) and not val:
                        field_key = key
                continue
            # 带冒号的单个字段（步骤文字里可能有 ":"，仅当首段 label 可识别）
            if ":" in label_part or "：" in label_part:
                label, val = re.split(r"[:：]", label_part, maxsplit=1)
                key = _label_to_key(label)
                if key and key != "regression":
                    val = _clean_val(val)
                    cur[key] = val
                    field_key = key if not val else None
            continue

        # 非 bullet：多行字段续行（如行首缩进的 `1. ...`）
        if field_key and stripped:
            prev = str(cur.get(field_key) or "").rstrip()
            joiner = "\n" if field_key == "steps" else " "
            cur[field_key] = (prev + joiner + stripped).strip() if prev else stripped
        elif not stripped:
            if field_key and field_key != "steps":
                field_key = None
    flush()
    return cases


_ESCAPE_PIPE_RE = re.compile(r"\\\|")


def _split_table_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells: list[str] = []
    buf = ""
    i = 0
    while i < len(body):
        if body[i] == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            buf += "|"
            i += 2
            continue
        if body[i] == "|":
            cells.append(buf.strip())
            buf = ""
            i += 1
            continue
        buf += body[i]
        i += 1
    cells.append(buf.strip())
    return cells


def _parse_tables(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    cases: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        if not lines[i].lstrip().startswith("|"):
            i += 1
            continue
        block: list[str] = []
        while i < len(lines) and lines[i].lstrip().startswith("|"):
            block.append(lines[i])
            i += 1
        if len(block) < 3:
            continue
        headers = _split_table_row(block[0])
        keys = [_label_to_key(h) for h in headers]
        if not any(k in ("case_id", "title") for k in keys):
            continue
        if not all(re.fullmatch(r":?-+:?", c.strip()) for c in _split_table_row(block[1])):
            continue
        for row in block[2:]:
            cells = _split_table_row(row)
            if not cells or all(not c.strip() for c in cells):
                continue
            item: dict[str, str] = {}
            for idx, key in enumerate(keys):
                if not key or key == "regression" or idx >= len(cells):
                    continue
                val = cells[idx].strip()
                if val in ("—", "-", "–"):
                    val = ""
                if val:
                    item[key] = val
            if item.get("title") or item.get("steps"):
                cases.append(item)
    return cases


def cases_from_markdown(text: str) -> list[dict[str, Any]]:
    """Markdown → 结构化用例列表（分节块优先，其次 Markdown 表格）。"""
    t = str(text or "")
    if not t.strip():
        return []
    structured = _parse_structured(t)
    if structured:
        return structured
    return _parse_tables(t)


__all__ = ["cases_from_markdown"]
