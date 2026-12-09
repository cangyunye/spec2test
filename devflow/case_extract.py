"""用例模板提取：用户自己写的测试用例（任意格式文本）→ 结构化用例表格。

与 case_library.import_cases_file 的区别：导入吃的是已结构化的 CSV/JSON（CaseCraft
导出格式），本模块吃的是用户手写的自由格式用例——Excel 复制出来的段落、Word 里
的用例文档、聊天记录里的需求+用例混合体。一次 LLM 调用整段解析（一次性生成表格，
不做分章循环），用户在表格上勾选后再登记入用例库（collection）。

设计约定：
  - 只整理不创作：用户没写的字段留空，绝不编造场景——模板集合的价值在忠实还原
    用户的用例习惯，AI 补写的新用例请走正常需求澄清→用例设计流程；
  - 空结果是合法语义（输入里没有用例），声明 allow_hollow_result 防止 invoke_json
    把空壳当解析失败反复重试（同 RouteMatch 的处理）；
  - mock 兜底编造的用例不能当用户的解析结果：meta["mock"]=True 时返回未成功，
    调用方（Web 端点）转明确错误提示。
"""
from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, Field

from .llm_client import invoke_json

# 与用例库 / 用例设计规范同构的 10 字段（tier 用英文枚举，入库时统一）
CASE_FIELDS: tuple[str, ...] = (
    "case_id", "tier", "priority", "case_type", "title", "target",
    "precondition", "steps", "expected", "data_requirement", "rationale",
)


class ExtractedCase(BaseModel):
    """单条结构化用例（字段全可缺省：用户没写的留空，由校验层兜底）。"""

    case_id: str = Field(default="", description="用户文档里已有的用例编号；没有就留空")
    tier: str = Field(default="functional", description="functional/performance/security")
    priority: str = Field(default="P1", description="P0/P1/P2")
    case_type: str = Field(default="正向", description="正向/反向/边界值/等价类/状态流转/场景法/安全/性能")
    title: str = Field(default="", description="用例标题：谁在什么条件下做什么、预期什么结果")
    target: str = Field(default="", description="所属模块/功能")
    precondition: str = Field(default="", description="前置条件")
    steps: str = Field(default="", description="操作步骤，1. 2. 3. 编号")
    expected: str = Field(default="", description="预期结果")
    data_requirement: str = Field(default="", description="测试数据要求")
    rationale: str = Field(default="", description="设计依据（用户原文给出的动机/对应需求点）")


class CaseExtractOutput(BaseModel):
    """整段解析输出：cases 为空 = 输入里没有可识别的测试用例（合法，不重试）。"""

    allow_hollow_result: ClassVar[bool] = True

    cases: list[ExtractedCase] = Field(default_factory=list)


CASE_EXTRACT_SYSTEM_PROMPT = f"""你是测试用例整理专家。用户会粘贴自己写的测试用例（格式不限：
Excel 复制的表格、Word 用例文档、markdown 列表、聊天记录等），把它们逐条整理为结构化
用例，返回 JSON：{{"cases":[{{...}}]}}，每条用例字段：
{"case_id/tier/priority/case_type/title/target/precondition/steps/expected/data_requirement/rationale"}

规则：
- 忠实整理，不创作：只提取输入中真实存在的用例，不补写新场景、不推断额外分支；
  用户没提的字段留空字符串，不要编造；
- 保留用户原话的措辞与编号：文档里已有的用例编号写进 case_id（没有就留空）；
- steps 用「1. … 2. …」编号祈使句；expected 写可验收的结果；
- 枚举字段按内容归类：tier ∈ functional/performance/security；
  priority ∈ P0（资损/主流程/安全）/P1（重要分支与边界）/P2（次要与体验）；
  case_type ∈ 正向/反向/边界值/等价类/状态流转/场景法/安全/性能；
- 输入中混着的需求说明、操作指引、与用例无关的内容直接跳过；
- 一条用例 = 一组完整的「操作步骤 + 预期结果」，同一前提下的多个断言合为一条，
  不要把一行断言拆成多条空壳用例。"""


def _clean_case(raw: Any) -> dict[str, str] | None:
    """LLM 单条输出 → 干净的用例 dict；无标题且无步骤的丢弃（空壳无模板价值）。"""
    if isinstance(raw, BaseModel):  # model_validate 后是 ExtractedCase 实例
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return None
    case = {k: str(raw.get(k) or "").strip() for k in CASE_FIELDS}
    if not case["title"] and not case["steps"]:
        return None
    if not case["title"]:
        case["title"] = (case["steps"].splitlines() or [""])[0].strip()[:60]
    tier = case["tier"].lower()
    case["tier"] = tier if tier in ("functional", "performance", "security") else "functional"
    if case["priority"] not in ("P0", "P1", "P2"):
        case["priority"] = "P1"
    return case


async def extract_cases(text: str) -> tuple[list[dict[str, str]], bool]:
    """一次性整段解析：用户用例文本 → 结构化用例列表。

    返回 (cases, ok)；ok=False 表示 mock 兜底或 LLM 失败——编造数据不能当用户的
    解析结果，调用方应转明确错误而不是展示空表。LLM 结构化失败向上抛（Web 端
    由端点统一转 5xx 提示）。
    """
    meta: dict[str, Any] = {}
    raw = await invoke_json(
        CASE_EXTRACT_SYSTEM_PROMPT,
        f"【用户提供的测试用例原文】\n{text}",
        response_model=CaseExtractOutput,
        response_type="case_extract",
        meta=meta,
    )
    if meta.get("mock"):
        return [], False
    out = CaseExtractOutput.model_validate(raw)
    cases = [c for c in (_clean_case(item) for item in out.cases) if c is not None]
    return cases, True


__all__ = [
    "CASE_EXTRACT_SYSTEM_PROMPT",
    "CASE_FIELDS",
    "CaseExtractOutput",
    "ExtractedCase",
    "extract_cases",
]
