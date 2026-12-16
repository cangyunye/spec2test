"""LLM 调用封装：统一走 ACP Agent 会话（见 llm_agent）+ SPEC 5 弹性治理。

一次调用 = 在只读 Agent 会话里追加一轮。供应商兜底链、直连 HTTP、模型池全部删除：
模型由 Agent 本体（opencode / pi 的登录凭据与 AGENT_MODEL）决定。
Agent 不可用时按 LLM_USE_MOCK_FALLBACK 走 Mock 兜底（离线演示 / 单测）。

"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Type

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel

from . import llm_agent
from .config import settings
from .errors import (
    LlmOutputFormatError,
    LlmTokenBudgetError,
    DevFlowError,
)
from .resilience import (
    DEFAULT_TOKEN_BUDGET,
    TokenBudget,
    dead_letter_record,
)

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════
# 1. 模型模型池 + mock
# ═══════════════════════════════════════════════════════════════════

# Mock 兜底用的完整演示需求：保证「无 Key 演示模式」下澄清校验可通过、
# 全链路能跑通到门禁与测试场景（残缺模板会在 clarify_validate 处死循环）。
_MOCK_DEMO_REQUIREMENT: dict[str, Any] = {
    "req_type": "component_iteration",
    "project_root": ".",
    "project_context": "Mock 演示项目：桌面 GUI 计算器应用（tkinter），含加减乘除与错误提示",
    "target_modules": ["calculator/calc.py"],
    "existing_code_accessible": True,
    "io_constraints": {"input": "按钮点击与表达式输入", "output": "运算结果或错误提示"},
    "edge_cases": ["除零", "连续运算", "负数", "小数"],
    "acceptance_criteria": ["四则运算结果正确", "除零给出错误提示", "GUI 可启动"],
    # 演示需求整体是编造的：如实标注为「AI 推断」，让制图前的需求确认门禁照常触发
    "inferred_fields": [
        "project_context",
        "target_modules",
        "io_constraints.input",
        "io_constraints.output",
        "edge_cases",
        "acceptance_criteria",
    ],
}

# Mock 兜底用的测试设计模板（response_type=test_design）：按系统化设计策略
# 产出 正向/边界值/反向 三类演示用例，保证无 Key 演示模式下用例表有完整结构。
_MOCK_DEMO_SCRIPT = """\"\"\"Mock 演示：devflow 生成的自动化测试脚本（真实模型会按用例写断言）。\"\"\"
import pytest


def test_tc_001():
    # 正向路径（演示数据）：真实模型会按用例步骤与预期生成断言
    assert True


def test_tc_002():
    pytest.skip("mock 演示：边界/异常场景需接入真实模型后生成")
"""


_MOCK_DEMO_TEST_DESIGN: dict[str, Any] = {
    "overview": "Mock 演示：围绕需求要点设计端到端测试场景（功能优先，正向/反向/边界结合）。",
    "scenarios": [
        {
            "tier": "functional", "priority": "P0",
            "title": "用户按主流程完成一次核心操作，结果符合验收标准",
            "case_type": "正向", "target": "核心流程",
            "precondition": "应用已启动，环境就绪",
            "steps": "1. 打开应用\n2. 按主流程执行一次核心操作",
            "expected": "输出与验收标准一致，界面/状态正确更新",
            "rationale": "核心 happy path",
        },
        {
            "tier": "functional", "priority": "P1",
            "title": "边界输入（0 / 空 / 超长）被正确处理",
            "case_type": "边界值", "target": "输入边界",
            "steps": "分别输入 0、空值、超长文本并提交",
            "expected": "给出明确提示，不崩溃、不产生脏数据",
            "rationale": "边界值策略",
        },
        {
            "tier": "security", "priority": "P0",
            "title": "非法/越权输入被拒绝且无副作用",
            "case_type": "反向", "target": "异常与权限",
            "steps": "输入非法字符或执行越权操作",
            "expected": "操作被拒绝并提示，状态不变",
            "rationale": "反向校验",
        },
    ],
    "self_check": [
        "核心功能均有正向用例",
        "边界值与反向场景已覆盖",
        "用例类型与优先级已标注",
    ],
    "summary": "Mock 演示：3 条场景（正向/边界值/反向）",
}


# Mock 兜底用的各图种类模板（response_type=logic_graph）：保证无 Key 演示模式下
# sequence / state / er / journey 四种制图也有合法结构化产物（flowchart 沿用下方内联模板）。
_MOCK_DEMO_SEQUENCE: dict[str, Any] = {
    "participants": [
        {"alias": "USER", "label": "操作用户", "kind": "actor", "is_modified": False},
        {"alias": "APP", "label": "Mock 演示服务", "kind": "service", "is_modified": True},
        {"alias": "EXT", "label": "外部依赖", "kind": "external", "is_modified": False},
    ],
    "messages": [
        {"msg_id": "m1", "from_participant": "USER", "to_participant": "APP",
         "label": "发起请求", "kind": "sync", "is_modified": False},
        {"msg_id": "m2", "from_participant": "APP", "to_participant": "EXT",
         "label": "调用外部能力", "kind": "sync", "is_modified": True},
        {"msg_id": "m3", "from_participant": "EXT", "to_participant": "APP",
         "label": "返回结果", "kind": "return", "is_modified": False},
        {"msg_id": "m4", "from_participant": "APP", "to_participant": "USER",
         "label": "给出响应", "kind": "return", "is_modified": False},
    ],
    "mermaid_source": (
        "sequenceDiagram\n"
        "  actor USER as 操作用户\n"
        "  participant APP as Mock 演示服务\n"
        "  participant EXT as 外部依赖\n"
        "  USER->>APP: 发起请求\n"
        "  APP->>EXT: 调用外部能力\n"
        "  EXT-->>APP: 返回结果\n"
        "  APP-->>USER: 给出响应"
    ),
}

_MOCK_DEMO_STATE: dict[str, Any] = {
    "states": [
        {"state_id": "s_start", "label": "初始", "kind": "initial", "is_modified": False},
        {"state_id": "s_proc", "label": "处理中", "kind": "normal", "is_modified": True},
        {"state_id": "s_done", "label": "完成", "kind": "final", "is_modified": False},
    ],
    "transitions": [
        {"trans_id": "t1", "from_state": "s_start", "to_state": "s_proc",
         "event": "提交", "is_modified": False},
        {"trans_id": "t2", "from_state": "s_proc", "to_state": "s_done",
         "event": "校验通过", "is_modified": True},
    ],
    "mermaid_source": (
        "stateDiagram-v2\n"
        "  [*] --> s_start\n"
        "  s_start --> s_proc: 提交\n"
        "  s_proc : 处理中\n"
        "  s_proc --> s_done: 校验通过\n"
        "  s_done --> [*]"
    ),
}

_MOCK_DEMO_ER: dict[str, Any] = {
    "entities": [
        {"e_id": "n-user", "table": "USER", "is_modified": False, "attributes": [
            {"name": "user_id", "type": "int", "is_pk": True},
            {"name": "name", "type": "string", "is_pk": False},
        ]},
        {"e_id": "n-order", "table": "ORDER", "is_modified": True, "attributes": [
            {"name": "order_id", "type": "int", "is_pk": True},
        ]},
    ],
    "relations": [
        {"rel_id": "r1", "from_entity": "n-user", "to_entity": "n-order",
         "cardinality": "one_to_many", "label": "places", "is_modified": True},
    ],
    "mermaid_source": (
        "erDiagram\n"
        "  USER ||--o{ ORDER : places\n"
        "  USER {\n"
        "    int user_id PK\n"
        "    string name\n"
        "  }\n"
        "  ORDER {\n"
        "    int order_id PK\n"
        "  }"
    ),
}

_MOCK_DEMO_JOURNEY: dict[str, Any] = {
    "sections": [
        {"section_id": "sec1", "label": "开始使用", "is_modified": False},
        {"section_id": "sec2", "label": "核心操作", "is_modified": True},
    ],
    "tasks": [
        {"task_id": "j1", "label": "打开应用", "score": 7, "actors": ["用户"],
         "section_id": "sec1", "is_modified": False},
        {"task_id": "j2", "label": "执行核心操作", "score": 5,
         "actors": ["用户", "Mock 演示服务"], "section_id": "sec2", "is_modified": True},
        {"task_id": "j3", "label": "获得结果", "score": 8, "actors": ["用户"],
         "section_id": "sec2", "is_modified": False},
    ],
    "mermaid_source": (
        "journey\n"
        "  title Mock 演示用户旅程\n"
        "  section 开始使用\n"
        "    打开应用: 7: 用户\n"
        "  section 核心操作\n"
        "    执行核心操作: 5: 用户, Mock 演示服务\n"
        "    获得结果: 8: 用户"
    ),
}

# 制图提示词里的种类特征串 → mock 模板（检测顺序：先种类后通用，避免被通用分支截胡）
_MOCK_GRAPH_BY_MARKER: list[tuple[str, dict[str, Any]]] = [
    ("sequenceDiagram", _MOCK_DEMO_SEQUENCE),
    ("stateDiagram-v2", _MOCK_DEMO_STATE),
    ("erDiagram", _MOCK_DEMO_ER),
    # journey 的声明头本身就是小写单词，直接用首行声明做特征串
    ("journey", _MOCK_DEMO_JOURNEY),
]


def _mock_graph_payload(prompt_text: str) -> dict[str, Any] | None:
    """按提示词特征返回对应图种类的 mock 结构化数据；非制图请求返回 None。"""
    for marker, payload in _MOCK_GRAPH_BY_MARKER:
        if marker in prompt_text:
            return json.loads(json.dumps(payload, ensure_ascii=False))
    return None


class _MockLLM:
    """SPEC 5.3 最后兜底：不依赖任何外部服务，始终返回模板 JSON / 文本。"""

    async def ainvoke(self, messages: list[BaseMessage], **_: Any) -> BaseMessage:
        # 依据 prompt 猜需求：要求 extract requirement 时给空模板，graph 给模板
        joined = "\n".join(str(getattr(m, "content", "")) for m in messages)
        # 需求抽取按身份串精确识别（提示词里出现「制图」等词时不至于被制图分支抢答）
        if "严谨的需求分析师" in joined:
            return AIMessage(content=json.dumps(_MOCK_DEMO_REQUIREMENT, ensure_ascii=False))
        # spec 缺口脑补（auto_run._FILL_SYSTEM_PROMPT）：返回需求形状演示数据，
        # 由调用方取与缺失字段相交的键（fill_mock 标记「非真实推断」）
        if "资深需求分析师" in joined:
            return AIMessage(content=json.dumps(_MOCK_DEMO_REQUIREMENT, ensure_ascii=False))
        graph_payload = _mock_graph_payload(joined)
        if graph_payload is not None:
            return AIMessage(content=json.dumps(
                {"graph_id": "mock-graph", **graph_payload}, ensure_ascii=False))
        if "测试架构师" in joined:
            return AIMessage(content=json.dumps(_MOCK_DEMO_TEST_DESIGN, ensure_ascii=False))
        if "会话名称" in joined:
            return AIMessage(content="桌面计算器科学计算")
        if "requirement" in joined.lower() and "json" in joined.lower():
            return AIMessage(content=json.dumps(_MOCK_DEMO_REQUIREMENT, ensure_ascii=False))
        if any(kw in joined.lower() for kw in ("logic", "graph", "逻辑图", "制图", "mermaid")):
            return AIMessage(content=json.dumps({
                "graph_id": "mock-graph",
                "nodes": [
                    {"node_id": "n-1", "label": "Input", "node_type": "io",
                     "code_ref": None, "is_modified": False},
                    {"node_id": "n-2", "label": "Process", "node_type": "module",
                     "code_ref": None, "is_modified": True},
                ],
                "edges": [
                    {"edge_id": "e-1", "from_node": "n-1", "to_node": "n-2",
                     "edge_type": "call", "condition": None, "is_modified": False},
                ],
                "mermaid_source": "flowchart TD\n  n-1([Input]) --> n-2[Process]",
            }, ensure_ascii=False))
        # clarify_build_question / 其它：提示人工介入
        return AIMessage(content="(mock fallback) 当前 LLM 不可用，请人工补充需求。")

    def with_structured_output(self, _schema: Any, **_: Any) -> "_MockStructured":
        return _MockStructured()


class _MockStructured:
    async def ainvoke(self, messages: list[BaseMessage], **_: Any) -> Any:
        joined = "\n".join(str(getattr(m, "content", "")) for m in messages)
        joined_lower = joined.lower()

        class _ReqMocker:
            def model_dump(self, mode: str = "python") -> dict[str, Any]:
                return dict(_MOCK_DEMO_REQUIREMENT)

        class _GraphMocker:
            def __init__(self, payload: dict[str, Any]) -> None:
                self._payload = payload

            def model_dump(self, mode: str = "python") -> dict[str, Any]:
                return json.loads(json.dumps(self._payload, ensure_ascii=False))

        class _TestDesignMocker:
            def model_dump(self, mode: str = "python") -> dict[str, Any]:
                return json.loads(json.dumps(_MOCK_DEMO_TEST_DESIGN, ensure_ascii=False))

        class _ScriptMocker:
            def model_dump(self, mode: str = "python") -> dict[str, Any]:
                return {
                    "files": [{"path": "test_generated.py", "content": _MOCK_DEMO_SCRIPT}],
                    "notes": ["mock 演示脚本：真实模型会按用例生成断言"],
                }

        # 先按「任务提示词的固定身份串」精确分派：需求抽取是默认档，但它和制图共享
        # 环境词（如提示词里出现「制图」二字），按关键词猜会被抢答，必须显式识别。
        if "严谨的需求分析师" in joined:
            return _ReqMocker()
        # 中英文关键词都匹配（test_design 提示词含"测试架构师"，须先于制图分支判断）
        if "测试架构师" in joined:
            return _TestDesignMocker()
        # 用例 → 自动化脚本（test_script 节点）：身份串是「测试自动化工程师」，
        # 必须先于下面的「logic/graph」关键词判断（提示词里含「项目根」等词不会误命中）
        if "测试自动化工程师" in joined:
            return _ScriptMocker()
        # 按图种类分派（种类特征串检查须先于通用制图关键词）
        typed = _mock_graph_payload(joined)
        if typed is not None:
            return _GraphMocker(typed)
        if any(kw in joined_lower for kw in ("logic", "graph", "逻辑图", "制图", "mermaid")):
            return _GraphMocker({
                "nodes": [
                    {"node_id": "n-1", "label": "Input", "node_type": "io",
                     "code_ref": None, "is_modified": False},
                    {"node_id": "n-2", "label": "Process", "node_type": "module",
                     "code_ref": None, "is_modified": True},
                ],
                "edges": [
                    {"edge_id": "e-1", "from_node": "n-1", "to_node": "n-2",
                     "edge_type": "call", "condition": None, "is_modified": False},
                ],
                "mermaid_source": "graph TD\n  n-1(Input) --> n-2(Process)",
            })
        return _ReqMocker()


_model_cache: dict[str, Any] = {}


def _use_mock_fallback() -> bool:
    return bool(settings.LLM_USE_MOCK_FALLBACK)


def _emit_stream_event(payload: dict[str, Any]) -> None:
    """在 LangGraph 运行时内发自定义事件（Web 流消费，LLM 步骤由谁完成可见化）。

    CLI / 单测等无 runtime 上下文时 get_stream_writer 会抛 RuntimeError，静默跳过。
    """
    try:
        from langgraph.config import get_stream_writer

        get_stream_writer()(payload)
    except Exception:
        pass


def _get_model(spec: str):
    """仅保留 Mock（Agent 不可用时的演示兜底）；真调用走 llm_agent.complete。"""
    if spec != "mock":
        raise ValueError(f"_get_model 只支持 'mock'（got: {spec!r}）")
    _model_cache.setdefault("mock", _MockLLM())
    return _model_cache["mock"]


def _log_mock_fallback(response_type: str, last_err: DevFlowError | None) -> None:
    """Mock 兜底日志：附带 Agent 失败的错误码与摘要，方便定位为什么走到 mock。"""
    if last_err is not None:
        logger.warning(
            "[llm] Agent 调用失败，走 Mock 兜底（response_type=%s）。最后错误 [%s] %s",
            response_type, last_err.code, last_err.message[:300],
        )
    else:
        logger.warning("[llm] Mock 兜底模式（response_type=%s）", response_type)


def _extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出提取 JSON object（prompt_json 档专用）。

    JsonOutputParser 已能处理裸 JSON / ```json 围栏 / 尾部散文；这里补它不认的
    散文前后包裹（「好的，结果如下：{...} 以上。」）——扫描首个 '{' 做括号配对
    （跳过字符串字面量内的括号）。裸标量（数字开头的纯文本等）归一为
    LlmOutputFormatError，绝不把非 dict 透传给调用方。
    """
    try:
        payload = JsonOutputParser().parse(text)
    except Exception:
        payload = None
    if isinstance(payload, dict):
        return payload

    start = text.find("{")
    if start != -1:
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        cand = json.loads(text[start:i + 1])
                    except Exception:
                        break  # 括号配对成功但内容不是合法 JSON → 放弃扫描
                    if isinstance(cand, dict):
                        return cand
                    break

    type_desc = type(payload).__name__ if payload is not None else "不可解析文本"
    raise LlmOutputFormatError(
        f"prompt_json 解析失败（期望 JSON object，实际 {type_desc}）: {text[:80]}",
        validation_errors=[f"expected object, got {type_desc}"],
        extra={"raw_tail": text[-200:]},
    )


def _is_hollow(payload: Any) -> bool:
    """结构化结果是否为「空心对象」：所有字段（含嵌套）都没填出内容。

    空串/纯空白、空容器、None 视为空；数字与布尔（含 0 / False）视为有值。
    schema 全字段可选时（如 RequirementExtract），网关在 function_calling 下只回
    tool_call(arguments={}) 时，langchain 会用默认值造出一个「合法但全空」的对象，
    既不报错也不返回 None，只能靠这里识别出来走退化链（json_mode / prompt_json）。
    """
    def _empty(v: Any) -> bool:
        if v is None:
            return True
        if isinstance(v, str):
            return not v.strip()
        if isinstance(v, (list, tuple, set)):
            return all(_empty(x) for x in v)
        if isinstance(v, dict):
            return all(_empty(x) for x in v.values())
        return False

    if hasattr(payload, "model_dump"):
        payload = payload.model_dump()
    if not isinstance(payload, dict):
        return False
    return all(_empty(v) for v in payload.values())


def _token_budget() -> TokenBudget:
    if DEFAULT_TOKEN_BUDGET.daily_tokens != settings.LLM_TOKEN_BUDGET_DAILY:
        DEFAULT_TOKEN_BUDGET.daily_tokens = settings.LLM_TOKEN_BUDGET_DAILY
    return DEFAULT_TOKEN_BUDGET


# ═══════════════════════════════════════════════════════════════════
# 2. 对外：invoke_json / invoke_text（async）
# ═══════════════════════════════════════════════════════════════════

def _estimate_tokens(chars: int) -> int:
    # 粗略估算：GPT 中文/英文混合 1 token ≈ 3.5 chars
    return max(1, int(chars / 3.5))


def _render_prompt(
    system_prompt: str,
    user_prompt: str,
    chat_history: list[BaseMessage] | None,
) -> str:
    """把 system + 历史 + 当前问题渲染成一轮 Agent 提示词（保留对话角色语义）。"""
    parts = [f"# 系统指令\n{system_prompt}"]
    history = [m for m in (chat_history or []) if not isinstance(m, SystemMessage)]
    if history:
        turns = []
        for m in history:
            role = "用户" if isinstance(m, HumanMessage) else "助手"
            turns.append(f"{role}：{m.content}")
        parts.append("# 对话历史\n" + "\n".join(turns))
    parts.append(f"# 当前任务\n{user_prompt}")
    return "\n\n".join(parts)


def _json_constraint(
    response_model: Type[BaseModel] | None,
    json_schema: dict[str, Any] | None,
) -> str:
    schema: dict[str, Any] | None = json_schema
    if schema is None and response_model is not None:
        schema = response_model.model_json_schema()
    head = (
        "\n\n# 输出约束\n只输出一个 JSON 对象（不要 Markdown 围栏、不要解释文字），"
        "字段名与下方 schema 完全一致。"
    )
    if schema is not None:
        return head + "\n```json\n" + json.dumps(schema, ensure_ascii=False, indent=2) + "\n```"
    return head


def _parse_json(
    text: str,
    response_model: Type[BaseModel] | None,
    json_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """解析 + schema 校验；不合规一律转 LlmOutputFormatError（可重试）。"""
    from pydantic import ValidationError

    payload = _extract_json_object(text)
    if (
        json_schema is not None
        and json_schema.get("type") == "object"
        and not isinstance(payload, dict)
    ):
        raise LlmOutputFormatError(
            f"要求输出 JSON object，实际 {type(payload).__name__}",
            validation_errors=[f"expected object, got {type(payload).__name__}"],
            extra={"raw_tail": text[-200:]},
        )
    if response_model is None:
        return payload
    try:
        obj = response_model.model_validate(payload)
    except ValidationError as e:
        raise LlmOutputFormatError(
            f"输出不符合 {response_model.__name__} schema: {e}",
            validation_errors=[err["msg"] for err in e.errors()],
            extra={"raw_tail": text[-200:]},
        ) from e
    if not getattr(response_model, "allow_hollow_result", False) and _is_hollow(obj):
        raise LlmOutputFormatError(
            f"{response_model.__name__} 输出全空（模型没填任何字段）",
            validation_errors=["hollow result"],
            extra={"raw_tail": text[-200:]},
        )
    return obj.model_dump(mode="json")


async def _agent_json(
    prompt: str,
    response_model: Type[BaseModel] | None,
    json_schema: dict[str, Any] | None,
    max_retries: int,
) -> dict[str, Any]:
    """Agent 会话里要一份 JSON；格式不合规就带着错误示例重试，重试耗尽后抛。"""
    base = prompt + _json_constraint(response_model, json_schema)
    last: DevFlowError | None = None
    for attempt in range(max_retries + 1):
        text = await asyncio.to_thread(llm_agent.complete, base)
        try:
            return _parse_json(text, response_model, json_schema)
        except LlmOutputFormatError as e:
            last = e
            base = (
                prompt + _json_constraint(response_model, json_schema)
                + "\n\n# 上一次输出不合规（请修正）\n"
                + f"错误: {e.message}\n"
                + f"你输出的末尾: {(e.extra or {}).get('raw_tail', '')}\n"
                + "请严格按 schema 重新输出合法 JSON，不要加额外说明。"
            )
    assert last is not None
    raise last


def _emit_used() -> None:
    _emit_stream_event({
        "type": "provider_used",
        "provider": settings.AGENT_NAME,
        "model": settings.AGENT_MODEL or "默认模型",
    })


async def _mock_json(
    messages: list[BaseMessage],
    response_model: Type[BaseModel] | None,
    json_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """Mock 兜底：沿用按提示词身份串分派的演示模板，再走同一套 schema 校验。"""
    obj = await _MockStructured().ainvoke(messages)
    payload = obj.model_dump() if hasattr(obj, "model_dump") else dict(obj)  # type: ignore[arg-type]
    if response_model is None:
        return payload
    return response_model.model_validate(payload).model_dump(mode="json")


async def invoke_json(
    system_prompt: str,
    user_prompt: str,
    response_model: Type[BaseModel] | None = None,
    json_schema: dict[str, Any] | None = None,
    *,
    chat_history: list[BaseMessage] | None = None,
    max_retries: int = 2,
    shrink_attempts: int = 3,
    response_type: str = "general",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """JSON 结构化调用：Agent 会话里要一份 JSON，失败按需 Mock 兜底。

    参数:
        response_type: 传给 dead_letter 的标识，区分 requirement_extract / logic_graph / build_question
        meta: 可选出参 dict。走 mock 兜底时写入 meta["mock"]=True，调用方据此识别
              「成功」结果其实是编造数据（Agent 不可用才会走到 mock）。
        shrink_attempts: 保留参数位（上下文压缩由 Agent 本体负责）。
    """
    del shrink_attempts  # Agent 会话自己管上下文，不再手动压缩
    budget = _token_budget()
    if budget.is_hard_limited():
        raise LlmTokenBudgetError(
            f"今日 LLM token 用量已达上限（used={budget.consumed_today()}，limit={budget.daily_tokens}）"
        )

    messages: list[BaseMessage] = [SystemMessage(content=system_prompt)]
    if chat_history:
        messages.extend(m for m in chat_history if not isinstance(m, SystemMessage))
    messages.append(HumanMessage(content=user_prompt))
    prompt = _render_prompt(system_prompt, user_prompt, chat_history)

    try:
        payload = await _agent_json(prompt, response_model, json_schema, max_retries)
        _account(prompt, payload, budget)
        _emit_used()
        return payload
    except DevFlowError as e:
        if not _use_mock_fallback():
            dead_letter_record(e, state_snapshot={"response_type": response_type})
            raise
        _log_mock_fallback(response_type, e)
        if meta is not None:
            meta["mock"] = True
        return await _mock_json(messages, response_model, json_schema)


async def invoke_text(
    system_prompt: str,
    user_prompt: str,
    *,
    chat_history: list[BaseMessage] | None = None,
    max_retries: int = 2,
    meta: dict[str, Any] | None = None,
) -> str:
    """普通文本调用（澄清追问 / 会话起名等），与 invoke_json 同一通道。

    meta 含义同 invoke_json：mock 兜底时写入 meta["mock"]=True。
    """
    del max_retries  # Agent 调用不做客户端重试，失败即按 mock 兜底策略处理
    budget = _token_budget()
    if budget.is_hard_limited():
        raise LlmTokenBudgetError(
            f"今日 LLM token 用量已达上限（used={budget.consumed_today()}，limit={budget.daily_tokens}）"
        )
    messages: list[BaseMessage] = [SystemMessage(content=system_prompt)]
    if chat_history:
        messages.extend(m for m in chat_history if not isinstance(m, SystemMessage))
    messages.append(HumanMessage(content=user_prompt))
    prompt = _render_prompt(system_prompt, user_prompt, chat_history)

    try:
        text = await asyncio.to_thread(llm_agent.complete, prompt)
        _account(prompt, text, budget)
        _emit_used()
        return text
    except DevFlowError as e:
        if not _use_mock_fallback():
            dead_letter_record(e, state_snapshot={"response_type": "text"})
            raise
        _log_mock_fallback("text", e)
        if meta is not None:
            meta["mock"] = True
        resp = await _get_model("mock").ainvoke(messages)
        return str(resp.content)


def _account(prompt: str, output: Any, budget: TokenBudget) -> None:
    chars = len(prompt)
    try:
        chars += len(json.dumps(output, ensure_ascii=False))
    except Exception:
        chars += len(str(output))
    budget.consume(_estimate_tokens(chars))


def reset_model_cache() -> None:
    """测试隔离：清空 Mock 实例、Agent LLM 会话与 token 预算状态。"""
    _model_cache.clear()
    llm_agent.reset()


# ═══════════════════════════════════════════════════════════════════
# 连通性自检（Agent 一次最小轮次）
# ═══════════════════════════════════════════════════════════════════

async def check_llm_all() -> list[dict[str, Any]]:
    """对当前 Agent 做一次最小调用，返回诊断报告（不抛异常）。"""
    import time

    name = settings.AGENT_NAME
    model = settings.AGENT_MODEL or "默认模型"
    start = time.monotonic()
    try:
        reply = await asyncio.wait_for(
            asyncio.to_thread(llm_agent.complete, "ping: 请只回复 ok", timeout=60.0),
            timeout=90.0,
        )
        elapsed = time.monotonic() - start
        return [{
            "name": name,
            "model": model,
            "ok": True,
            "elapsed_ms": int(elapsed * 1000),
            "reply": str(reply)[:50],
            "error_code": None,
            "error_message": None,
        }]
    except Exception as e:  # noqa: BLE001 - 自检必须吞掉全部错误转成报告
        from .errors import wrap_exception

        elapsed = time.monotonic() - start
        err = wrap_exception(e, context=f"check-llm[{name}]")
        return [{
            "name": name,
            "model": model,
            "ok": False,
            "elapsed_ms": int(elapsed * 1000),
            "reply": None,
            "error_code": err.code,
            "error_message": err.message,
        }]
