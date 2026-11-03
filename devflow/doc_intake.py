"""文档语料摄入编排：web 聊天 / CLI new / auto_run spec 三入口共用的唯一实现。

一条链路三层（本模块是中间层）：
  1. 路径收集——web 从消息文本解析候选（extract_doc_candidates + 磁盘扫描兜底），
     CLI / auto_run 用显式 --from-doc 参数；调用方各自拿到「已确认的路径列表」
  2. 本模块 intake_corpus：目录展开 → agent/local 决策与回退 → 需求合并 +
     逐字段来源标记 + 目录构建 → 结构化结果（含用户通知与首条消息文案）
  3. 调用方落地——web 写 checkpoint，通知走 state.notices / 事件总线（不进对话）；
     CLI / auto_run 写初始 state + 控制台打印，回执短文案作首条消息喂图

此前 web 与 CLI/auto_run 各自编排一遍（agent 预算检查、失败回退、io_constraints
逐子字段来源标记全是复制粘贴），生产修复要「同步全链路」；现在修这里一处即可。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import settings
from .doc_agent import (
    agent_feed_notice,
    analyze_docs,
    catalog_from_agent,
    error_note,
    exceeds_agent_budget,
    patch_from_agent,
    resolve_analyze_provider,
)
from .doc_index import (
    build_doc_index,
    classify_docs,
    concat_chapter_slices,
    doc_feed_notice,
    expand_doc_inputs,
    ingest_docs,
)
from .nodes.clarify import _merge_requirement
from .state import SOURCE_DOC

logger = logging.getLogger(__name__)


@dataclass
class IntakeResult:
    """一次摄入的完整结果；调用方按 mode 与自身渠道落地。"""

    mode: str = "none"               # agent / manifest / single / none（none = 有 error）
    provider: str = "local"          # 实际生效的分析器（两条本地路恒为 local）
    files: list[str] = field(default_factory=list)    # 展开后实际摄入的语料文件
    expanded: list[str] = field(default_factory=list) # 目录展开描述
    skipped: list[str] = field(default_factory=list)  # 未找到 / 不可读的候选
    corpus_chars: int = 0            # agent 模式的语料估算体积
    requirement: dict[str, Any] = field(default_factory=dict)          # 合并后的完整需求（仅 agent 模式有增量）
    requirement_sources: dict[str, Any] = field(default_factory=dict)  # 同上（SOURCE_DOC 标记）
    doc_manifest: dict[str, Any] | None = None        # agent catalog 或本地 manifest；single/none 为 None
    extract_now: bool = False        # agent 已预填需求：澄清无须再分章抽取（doc_index_extracted=True）
    feed_text: str = ""              # CLI/auto_run 首条消息：回执短文案或单文档原文
    doc_text: str = ""               # spec 模式缺口脑补语料：agent patch JSON / 章节切片 / 单文档原文
    notices: list[dict[str, str]] = field(default_factory=list)  # {level: info|warn, text}
    error: str = ""                  # 非空 = 没有任何文档被摄入


def _mark_doc_sources(sources: dict[str, Any], patch: dict[str, Any]) -> None:
    """agent 预填字段统一标 SOURCE_DOC（io_constraints 按 sub 拆点路径）。"""
    for key, val in patch.items():
        if key == "io_constraints":
            for sub in ("input", "output"):
                if str(val.get(sub) or "").strip():
                    sources[f"io_constraints.{sub}"] = SOURCE_DOC
        elif val:
            sources[key] = SOURCE_DOC


def intake_corpus(
    paths: list[str],
    *,
    root: str | Path,
    requirement: dict[str, Any] | None = None,
    requirement_sources: dict[str, Any] | None = None,
    max_files: int = 20,
    allow_single: bool = False,
    min_chars: int = 0,
) -> IntakeResult:
    """路径列表 → 摄入文档集（agent 优先、local 回退），返回结构化结果。

    - agent 模式（DOC_ANALYZE_PROVIDER=opencode/pi 或 auto 探测到 CLI）：语料交
      本机 agent CLI 读取分析；超预算（exceeds_agent_budget）或调用失败自动回落
      local 并以 warn 通知注明——静默丢信息比明确降级糟糕
    - local manifest 模式：内容嗅探分拣建目录，章节正文留磁盘，澄清阶段分章抽取
    - single 模式（仅 allow_single，CLI/auto_run）：小额单需求文档原文直喂，
      零目录开销；web 恒走 manifest（残余正文与分章抽取各司其职）

    root：manifest 落盘目录（惯例 DOC_INDEX_ROOT/<tid>）；requirement(_sources)：
    合并基线（web 传会话现值，CLI/auto_run 传初始/已 --set 的值）。
    """
    files, expanded, skipped = expand_doc_inputs(list(paths), max_files=max(1, max_files))
    # token 切分的半截候选（带空格路径被空格拆碎的产物）若只是某条真实路径的
    # 前缀——扫描兜底已还原完整路径——不再当「未找到」上报（纯噪音）
    real_dirs = [p for p in paths if Path(p).is_dir()]
    skipped = [
        p for p in skipped
        if not any(p != rd and rd.startswith(p) for rd in real_dirs)
    ]
    res = IntakeResult(
        files=files,
        expanded=expanded,
        skipped=skipped,
        requirement=dict(requirement or {}),
        requirement_sources=dict(requirement_sources or {}),
    )

    # 展开 / 跳过 / 跨系统提示（warn 级；CLI 打 yellow，web 渲染 notice）
    if expanded:
        res.notices.append({"level": "info", "text": "已展开目录：" + "、".join(expanded[:3])})
    if skipped:
        res.notices.append({
            "level": "warn",
            "text": f"{len(skipped)} 个路径未找到已忽略：" + "、".join(skipped[:5]),
        })
    win_like = [
        p for p in skipped
        if re.match(r"^[A-Za-z]:[\\/]", p) or p.startswith("\\\\")
    ]
    win_hint = ""
    if win_like and os.name != "nt":
        win_hint = (
            "检测到 Windows 盘符路径（" + "、".join(win_like[:3]) + "），但当前服务运行在"
            "非 Windows 系统，读不到该路径——请上传文档，或改用本机可读的路径。"
        )
        res.notices.append({"level": "warn", "text": win_hint})
    if not files:
        head = (
            "路径都不存在或不可读：" + "、".join(skipped[:5]) + "。"
            if skipped
            else "没有可读的文档（路径不存在或目录内无白名单文档）。"
        )
        res.error = (
            head + "请检查路径（需为服务端可读）；路径含空格时请用引号包裹完整路径，"
            "或直接上传文档。" + (f"\n{win_hint}" if win_hint else "")
        )
        return res

    # agent 模式：opencode/pi 直接读取语料并梳理关键要素（服务端不自读原文）
    provider = resolve_analyze_provider()
    if provider != "local":
        over, est = exceeds_agent_budget(files, settings.DOC_ANALYZE_MAX_CORPUS_CHARS)
        if over:
            res.notices.append({"level": "warn", "text": (
                f"语料约 {est} 字符，超出 agent 分析预算"
                f"（{settings.DOC_ANALYZE_MAX_CORPUS_CHARS}），已改用分章抽取"
            )})
        else:
            try:
                payload = asyncio.run(analyze_docs(files, provider=provider))
            except Exception as e:  # noqa: BLE001 — agent 失败回退本地，不阻断载入
                logger.warning("doc agent(%s) 分析失败，回退本地解析: %s", provider, e)
                res.notices.append({"level": "warn", "text": error_note(e)})
            else:
                patch = patch_from_agent(payload)
                res.doc_manifest = catalog_from_agent(payload, files, provider)
                res.requirement = _merge_requirement(res.requirement, patch)
                _mark_doc_sources(res.requirement_sources, patch)
                res.mode = "agent"
                res.provider = provider
                res.corpus_chars = est
                res.extract_now = True
                res.feed_text = agent_feed_notice(res.doc_manifest, provider, corpus_chars=est)
                res.doc_text = json.dumps(patch, ensure_ascii=False)
                res.notices.append({"level": "info", "text": res.feed_text})
                return res

    # local：确定性摄入
    try:
        if allow_single:
            manifest, texts = ingest_docs(files, [], [], root=root, threshold=min_chars)
        else:
            reqs, apis, models = classify_docs(files)
            manifest = build_doc_index(reqs, apis, models, root=root)
            texts = None
    except (FileNotFoundError, ValueError, ImportError) as e:
        res.error = f"文档摄入失败（{e}），可检查文件格式后重试。"
        return res
    if manifest is not None:
        res.doc_manifest = manifest
        res.mode = "manifest"
        res.feed_text = doc_feed_notice(manifest)
        res.doc_text = concat_chapter_slices(
            manifest, per_chapter_chars=2000, total_chars=20000
        )
        res.notices.append({"level": "info", "text": res.feed_text})
        return res
    # single：单文档原文直喂（allow_single 且语料低于阈值）
    res.mode = "single"
    res.feed_text = texts[0]
    res.doc_text = texts[0]
    res.notices.append({
        "level": "info",
        "text": f"已读取需求文档：{files[0]}（{len(texts[0])} 字符）",
    })
    return res
