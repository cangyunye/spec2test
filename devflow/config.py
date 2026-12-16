"""全局配置：从 .env / 环境变量读取。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()


class Settings:
    def __init__(self) -> None:
        # ── LLM（统一走 ACP Agent 会话，见 llm_agent.py）────────
        # Agent 不可用时是否用 Mock 演示数据兜底（离线演示 / 单测）
        self.LLM_USE_MOCK_FALLBACK: bool = os.getenv(
            "LLM_USE_MOCK_FALLBACK", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # SPEC 5.5 每日 token 预算，0 = 不限（按字符估算；Agent 不回传精确用量）
        self.LLM_TOKEN_BUDGET_DAILY: int = int(os.getenv("LLM_TOKEN_BUDGET_DAILY", "0"))

        # ── LLM 单轮超时（秒；0 = 不限时）─────────────────────
        # 制图 / 测试设计等大 JSON 生成天然慢，超时即失败（随后按 mock 兜底策略处理）
        self.LLM_DEADLINE_TOTAL_SEC: float = float(
            os.getenv("LLM_DEADLINE_TOTAL_SEC", "180")
        )

        # ── 需求澄清（SPEC 阶段一）────────────────────────
        # 澄清循环硬上限（达到后仍有缺失 → 终止并记死信）
        self.CLARIFY_MAX_ROUNDS: int = int(os.getenv("CLARIFY_MAX_ROUNDS", "6"))
        # 对话式澄清（头脑风暴 / 拷问）一轮只问一个问题，消耗轮数更快，上限单独放宽
        self.CLARIFY_DIALOG_MAX_ROUNDS: int = int(os.getenv("CLARIFY_DIALOG_MAX_ROUNDS", "12"))

        # ── Checkpoint ────────────────────────────────────
        self.CHECKPOINT_SQLITE_PATH: Path = Path(
            os.getenv("CHECKPOINT_SQLITE_PATH", "./data/checkpoints.db")
        )

        # ── Agent 会话（agent_hub：ACP 优先，一条线程一条会话）──
        # DEVFLOW_AGENT: opencode | pi（其余为占位，探测可用但不可用）
        self.AGENT_NAME: str = os.getenv("DEVFLOW_AGENT", "opencode")
        # 会话级权限模式：plan | scope | build | auto；默认 build（不静默全自动）
        self.AGENT_PERMISSION_MODE: str = os.getenv("DEVFLOW_AGENT_PERMISSION_MODE", "build")
        # 模型（空 = 沿用 Agent 本体默认；opencode 用 provider/model 形式）
        # 注意：不继承已删除的 OPENCODE_MODEL（旧 run 通道变量），避免残留值把会话建挂
        self.AGENT_MODEL: str = os.getenv("AGENT_MODEL", "")
        # 需求输出目录根：<root>/<序号>-<需求名>/，scope 模式唯一可写根
        self.AGENT_OUTPUT_DIR: str = os.getenv("AGENT_OUTPUT_DIR", "output")
        # 轮次超时（秒）：Agent 自主读码/改码/跑测试，给足
        self.AGENT_TURN_TIMEOUT_SEC: int = int(os.getenv("AGENT_TURN_TIMEOUT_SEC", "900"))
        # 交互（权限/提问）等待答复超时（秒）：超时按拒绝/取消，不静默放行
        self.AGENT_INTERACTION_TIMEOUT_SEC: int = int(
            os.getenv("AGENT_INTERACTION_TIMEOUT_SEC", "120")
        )
        # 全局同时进行中的 ACP 轮次上限（跨任务并发池；任务/会话彼此独立，这是防本机过载的闸门）
        self.AGENT_MAX_CONCURRENCY: int = int(os.getenv("AGENT_MAX_CONCURRENCY", "4"))
        # build 模式下写入/执行是否逐次弹确认（默认关闭：等价 Agent 本体默认，避免刷屏）
        self.AGENT_CONFIRM_WRITES: bool = os.getenv(
            "AGENT_CONFIRM_WRITES", "0"
        ).strip().lower() not in ("0", "false", "no", "off")

        # ── 测试设计 feature 化（可选流程，默认单次整单）──
        # feature | single：single 保持一次性整单设计（模型可靠时的默认）；
        # feature 走「拆分 → 逐 feature 生成 → 单元评审 → 合并」，供精细控制
        # 会话上下文 / 按功能点派发子代理时选用
        self.TEST_DESIGN_MAX_FEATURES: int = int(os.getenv("TEST_DESIGN_MAX_FEATURES", "8"))
        self.TEST_DESIGN_CONCURRENCY: int = int(os.getenv("TEST_DESIGN_CONCURRENCY", "3"))
        # 每 feature 校验不过时的最大回炉轮数
        self.TEST_DESIGN_REVIEW_ROUNDS: int = int(os.getenv("TEST_DESIGN_REVIEW_ROUNDS", "2"))
        # 技能执行器（可选）：默认关闭；开启后逐 feature 派发时显式传 SKILL.md
        # 绝对路径并要求执行器先完整读取
        self.TEST_DESIGN_USE_SKILLS: bool = os.getenv(
            "TEST_DESIGN_USE_SKILLS", "0"
        ).strip().lower() not in ("0", "false", "no", "off")
        self.TEST_DESIGN_SKILL_DIR: Path = Path(
            os.getenv("TEST_DESIGN_SKILL_DIR", str(Path(__file__).resolve().parent.parent / ".agents" / "skills"))
        )

        # ── Archify 渲染 ────────────────────────────────
        # archify CLI 子进程单次渲染超时：生成交互式 HTML 较耗时；0 = 不限时
        self.ARCHIFY_TIMEOUT_SEC: int = int(os.getenv("ARCHIFY_TIMEOUT_SEC", "60"))

        # ── 执行闭环（diff 落盘 + 真实测试执行）────────────
        self.APPLY_CODE_ENABLED: bool = os.getenv(
            "APPLY_CODE_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # ── 测试环境档案（env profile）+ 环境预检 ─────────────
        # 关闭 = 回到旧行为：不预检、不弹环境门禁（排查问题 / 过渡期用）
        self.ENV_REVIEW_ENABLED: bool = os.getenv(
            "ENV_REVIEW_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # 预检是否逐个工具取版本号（多起若干子进程，约零点几秒）
        self.ENV_PREFLIGHT_VERSIONS: bool = os.getenv(
            "ENV_PREFLIGHT_VERSIONS", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # 就地改写型 agent（pi）跑完后的编码守卫：GBK 等非 UTF-8 文件被转码的按原编码写回，
        # 中文被替换成 U+FFFD 等不可恢复的还原改写前内容。排查问题时可关
        self.ENCODING_GUARD_ENABLED: bool = os.getenv(
            "ENCODING_GUARD_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        self.TEST_RUN_ENABLED: bool = os.getenv(
            "TEST_RUN_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # 单轮 pytest 超时（秒），超时按「未执行」处理而不是误判失败
        self.TEST_RUN_TIMEOUT_SEC: int = int(os.getenv("TEST_RUN_TIMEOUT_SEC", "300"))
        # 测试连续失败时自动回 code_gen 修复的最大轮数；超出后带失败报告进人工验收
        self.TEST_RUN_MAX_FIX_ROUNDS: int = int(os.getenv("TEST_RUN_MAX_FIX_ROUNDS", "2"))
        # 用例设计完成后按测试环境生成可执行 pytest 套件（本机执行 / 远程打包交付）。
        # 生成失败如实记录并退回「跑项目现有测试」，不会伪造脚本
        self.TEST_SCRIPT_GEN_ENABLED: bool = os.getenv(
            "TEST_SCRIPT_GEN_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # 限定 pytest 收集范围（逗号分隔相对路径）；留空 = 整个项目
        self.TEST_RUN_PATHS: list[str] = [
            s.strip() for s in os.getenv("TEST_RUN_PATHS", "").split(",") if s.strip()
        ]

        # ── 交付文档产物（SUMMARY / SPEC / CASES / TASKS）──────
        # 产物根目录：<root>/<thread_id>/{SUMMARY,SPEC,CASES,TASKS}.md
        self.ARTIFACTS_DIR: Path = Path(os.getenv("ARTIFACTS_DIR", "./artifacts"))
        # 是否在阶段推进时自动同步文档（关掉后显式导出仍可生成）
        self.ARTIFACTS_AUTO: bool = os.getenv(
            "DEVFLOW_ARTIFACTS_AUTO", "1"
        ).strip().lower() not in ("0", "false", "no", "off")
        # 可选图示：off | mermaid（默认）| archify（ACP Agent 调制图技能，失败降级）
        self.DIAGRAM_MODE: str = os.getenv("DEVFLOW_DIAGRAM_MODE", "mermaid").strip().lower()
        # Archify 可选图示单次超时（秒）；失败/超时不阻断主流程
        self.DIAGRAM_TIMEOUT_SEC: float = float(os.getenv("DEVFLOW_DIAGRAM_TIMEOUT_SEC", "180"))
        # handoff 注入每份文档的最大字符数（防上下文爆炸）
        self.HANDOFF_MAX_CHARS: int = int(os.getenv("DEVFLOW_HANDOFF_MAX_CHARS", "8000"))

        # ── 记忆策略 ──────────────────────────────────────
        # 保留最近 N 轮对话
        self.HOT_MEMORY_LAST_N: int = int(os.getenv("HOT_MEMORY_LAST_N", "5"))


settings = Settings()


def legacy_env_warnings() -> list[str]:
    """已删除配置项的迁移提示（HTTP 通道移除）。"""
    gone = [
        k for k in (
            "OPENCODE_BASE_URL", "OPENCODE_API_TOKEN", "OPENCODE_BIN", "OPENCODE_AGENT",
            "OPENCODE_MODEL", "OPENCODE_RUN_TIMEOUT_SEC", "OPENCODE_EXTRA_ARGS",
            "PI_BIN", "PI_PROVIDER", "PI_MODEL", "PI_TIMEOUT_SEC", "PI_EXTRA_ARGS",
            "CODE_SEARCH_PROVIDER", "CODE_EDIT_PROVIDER", "TEST_GEN_PROVIDER",
            "CODE_GRAPH_RENDER_PROVIDER", "DOC_INDEX_ROOT", "DOC_ANALYZE_PROVIDER",
            "TEST_DESIGN_MODE",
        ) if os.getenv(k)
    ]
    if not gone:
        return []
    return [
        f"{' / '.join(gone)} 已不再使用：执行层只有一套 ACP Agent（DEVFLOW_AGENT），"
        "旧的多供应商开关与文档目录层已移除，可直接从 .env 删掉这些项。"
    ]

# 确保 SQLite 目录存在
settings.CHECKPOINT_SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
