"""Unified diff 解析与落盘应用（执行闭环第一步：把 code_gen 产出的变更真正写进目标项目）。

职责边界：
  1. parse_unified_diff  — 把 Provider 产出的 unified diff 文本解析为 FilePatch 列表
  2. patch_from_content  — 用「整文件内容」直接构造 FilePatch（content_after 快捷路径）
  3. apply_patches       — all-or-nothing 落盘：先全量预检渲染，再备份原文件、写入新内容；
                           任一写入失败自动回滚本次已写的全部文件
  4. rollback            — 按备份目录里的 manifest.json 恢复到应用前状态

设计约束：
  - 纯标准库，不依赖 git / 第三方 diff 库（离线可测）
  - 只碰 project_root 内的相对路径；拒绝绝对路径与 `..` 越界（防 LLM 幻觉路径写穿）
  - diff 行内容按不带行尾的文本处理；落盘时保留原文件的行尾风格（CRLF 文件仍是 CRLF，
    上下文行逐行保留原行尾），文件末行有无换行也随原文件（除非 diff 明确标记）
  - 编码防错乱：已有文件按探测到的原编码写回（GBK 老文件不会被转成 UTF-8），
    decode→encode 不能逐字节还原的文件拒绝改写；新内容含目标编码表示不了的字符时
    整批拒绝（绝不静默替换）；新建文件用 default_encoding / default_newline（调用方
    按测试环境档案传入，缺省 UTF-8 + LF）
  - 「\\ No newline at end of file」标记区分新旧两侧：跟在 + / 上下文行后 = 新文件
    末行无换行；只跟在 - 行后 = 仅旧文件无换行，新文件有
  - 备份目录固定为 project_root/.devflow_backup/<时间戳>，pytest 默认不收集点目录

Hunk 匹配策略：优先按 @@ 头的行号精确落位；上下文对不上时在整文件内找与
「上下文+删除行」序列完全一致的最近位置（容 LLM 行号漂移）；找不到 → 该文件预检失败。
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import encoding as textenc


class DiffApplyError(Exception):
    """diff 解析或落盘失败。files 里带每个文件的成功/失败明细。"""

    def __init__(self, message: str, files: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.files = files or []


# ═══════════════════════════════════════════════════════════════════
# 数据结构
# ═══════════════════════════════════════════════════════════════════

@dataclass
class Hunk:
    """一个 @@ 块。lines 保留原始 tag（" "=上下文 / "-"=删除 / "+"=新增）。"""

    old_start: int              # @@ 头的旧行号（原值，-0 也保留；纯新增的落位依赖它）
    old_count: int = 1          # @@ 头的旧侧行数；0 = 纯新增
    lines: list[tuple[str, str]] = field(default_factory=list)
    # 「\ No newline at end of file」标记跟在哪一侧的行后面
    new_no_eof_newline: bool = False   # 新文件末行无换行（标记跟在 + 或上下文行后）
    old_no_eof_newline: bool = False   # 旧文件末行无换行（跟在 - 行后）

    @property
    def old_lines(self) -> list[str]:
        """上下文 + 删除行：用于在旧文件中定位。"""
        return [text for tag, text in self.lines if tag in (" ", "-")]

    @property
    def new_lines(self) -> list[str]:
        """上下文 + 新增行：hunk 应用后的样子。"""
        return [text for tag, text in self.lines if tag in (" ", "+")]


@dataclass
class FilePatch:
    path: str
    is_new: bool = False        # --- 侧为 /dev/null
    is_delete: bool = False     # +++ 侧为 /dev/null
    is_full: bool = False       # 整文件内容直写（content_after 路径，免 hunk 匹配）
    full_content: str = ""
    hunks: list[Hunk] = field(default_factory=list)
    no_eof_newline: bool = False      # 新文件末行无换行
    old_no_eof_newline: bool = False  # 旧文件末行无换行


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _clean_path(raw: str) -> str | None:
    """清洗 diff 头里的路径；/dev/null 返回 None；拒绝绝对路径与 .. 越界。"""
    p = raw.strip()
    if p.startswith('"') and p.endswith('"'):
        p = p[1:-1]
    p = p.split("\t")[0]  # 去掉 git 风格时间后缀
    if p == "/dev/null":
        return None
    if p.startswith(("a/", "b/")):
        p = p[2:]
    if p.startswith("/") or ".." in Path(p).parts:
        raise DiffApplyError(f"diff 中出现不安全的路径: {raw!r}")
    return p


# ═══════════════════════════════════════════════════════════════════
# 解析
# ═══════════════════════════════════════════════════════════════════

def parse_unified_diff(diff_text: str) -> list[FilePatch]:
    """解析 unified diff（单/多文件，容 git 头杂项）。解析不出任何 patch → DiffApplyError。"""
    if not diff_text or not diff_text.strip():
        raise DiffApplyError("diff 内容为空")

    patches: list[FilePatch] = []
    cur: FilePatch | None = None
    hunk: Hunk | None = None
    saw_old_path = False

    def close_patch() -> None:
        nonlocal cur, hunk
        if hunk is not None and cur is not None:
            cur.hunks.append(hunk)
            if hunk.new_no_eof_newline:
                cur.no_eof_newline = True
            if hunk.old_no_eof_newline:
                cur.old_no_eof_newline = True
        hunk = None
        if cur is not None and cur.path:
            patches.append(cur)
        cur = None

    for raw_line in diff_text.splitlines():
        line = raw_line.rstrip("\r")

        if line.startswith("--- "):
            close_patch()
            path = _clean_path(line[4:])
            cur = FilePatch(path=path or "")
            saw_old_path = path is not None
            if path:
                cur.path = path
            continue
        if line.startswith("+++ "):
            path = _clean_path(line[4:])
            if cur is None:
                cur = FilePatch(path=path or "")
            if path is None:
                cur.is_delete = True
            elif not saw_old_path:
                cur.is_new = True
                cur.path = path
            elif cur.path:
                cur.path = path
            continue
        if line.startswith("@@ "):
            m = _HUNK_RE.match(line)
            if m is None:
                continue
            if hunk is not None and cur is not None:
                cur.hunks.append(hunk)
                if hunk.new_no_eof_newline:
                    cur.no_eof_newline = True
                if hunk.old_no_eof_newline:
                    cur.old_no_eof_newline = True
            hunk = Hunk(
                old_start=int(m.group(1)),
                old_count=int(m.group(2)) if m.group(2) is not None else 1,
            )
            continue
        if hunk is not None and cur is not None:
            if line.startswith("\\"):
                # 标记归属看它前一行：+ / 上下文 → 新文件无末行换行；
                # 仅 - → 旧文件无换行（新文件这侧有，不能照搬）
                prev_tag = hunk.lines[-1][0] if hunk.lines else ""
                if prev_tag in ("+", " "):
                    hunk.new_no_eof_newline = True
                if prev_tag in ("-", " "):
                    hunk.old_no_eof_newline = True
                continue
            if line.startswith("+"):
                hunk.lines.append(("+", line[1:]))
            elif line.startswith("-"):
                hunk.lines.append(("-", line[1:]))
            elif line.startswith(" ") or line == "":
                hunk.lines.append((" ", line[1:] if line.startswith(" ") else ""))
            continue
        # 其余（diff --git / index / new file mode ...）忽略

    close_patch()
    if not patches:
        raise DiffApplyError("diff 中没有可识别的文件补丁")
    for p in patches:
        if not p.path:
            raise DiffApplyError("diff 缺少目标文件路径")
        if not p.is_full and not p.hunks:
            raise DiffApplyError(f"文件 {p.path} 的补丁没有 hunk")
    return patches


def patch_from_content(path: str, content: str) -> FilePatch:
    """用整文件内容构造直写补丁（Provider 返回 content_after 时免 diff 匹配）。"""
    if path.startswith("/") or ".." in Path(path).parts:
        raise DiffApplyError(f"不安全的文件路径: {path!r}")
    return FilePatch(path=path, is_full=True, full_content=content)


# ═══════════════════════════════════════════════════════════════════
# 定位 + 渲染
# ═══════════════════════════════════════════════════════════════════

def _match_at(old_lines: list[str], start: int, expected: list[str]) -> bool:
    if start < 0 or start + len(expected) > len(old_lines):
        return False
    return all(
        old_lines[start + i].rstrip("\r\n") == exp
        for i, exp in enumerate(expected)
    )


def _locate(old_lines: list[str], hunk: Hunk) -> int:
    """返回 hunk.old_lines 在 old_lines 中的 0 基下标；找不到抛 DiffApplyError。"""
    if not hunk.old_lines:
        # 纯新增 hunk：旧侧长度为 0 时 -N,0 表示「插在旧第 N 行之后」（-0,0 = 最前）；
        # 越界则贴到文件头/尾
        at = hunk.old_start if hunk.old_count == 0 else hunk.old_start - 1
        return min(max(at, 0), len(old_lines))
    target = max(hunk.old_start - 1, 0)
    if _match_at(old_lines, target, hunk.old_lines):
        return target
    best: int | None = None
    best_dist: int | None = None
    for i in range(len(old_lines) - len(hunk.old_lines) + 1):
        if _match_at(old_lines, i, hunk.old_lines):
            d = abs(i - target)
            if best_dist is None or d < best_dist:
                best, best_dist = i, d
    if best is None:
        raise DiffApplyError(
            f"@@ -{hunk.old_start} 的上下文在文件中匹配不上（文件内容与 diff 不一致）"
        )
    return best


def _eol_of(newline: str) -> str:
    return "\r\n" if newline == textenc.NEWLINE_CRLF else "\n"


def _render(old_lines: list[str], patch: FilePatch, *, eol: str) -> str:
    """把 patch 的 hunks 重放到 old_lines 上，返回新文件全文。

    old_lines 的每行自带原行尾（\r\n / \n / 无）：
      - 没被 hunk 碰到的行、上下文行 → 原行尾原样保留（CRLF 文件改完还是 CRLF）
      - 新增行 → 用 eol（该文件占多数的行尾风格）
    末行换行遵循 diff 语义：新增行自带换行，diff 标记「新文件无末行换行」时去掉；
    没被任何 hunk 碰到的原末行保持原样（不擅自补换行）。
    """
    out: list[str] = []
    pos = 0

    def _add(line: str) -> None:
        # 上一行若没有行尾（原文件末行无换行，其后纯新增），先补行尾，避免拼到同一行
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += eol
        out.append(line)

    for hunk in patch.hunks:
        at = _locate(old_lines, hunk)
        out.extend(old_lines[pos:at])
        pos = at
        oi = 0
        for tag, text in hunk.lines:
            if tag == " ":
                _add(old_lines[at + oi])
                oi += 1
            elif tag == "-":
                oi += 1
            else:
                _add(text + eol)
        pos = at + oi
    out.extend(old_lines[pos:])
    if not out:
        return ""
    text = "".join(out)
    if patch.no_eof_newline and text.endswith(("\n", "\r")):
        text = text[:-2] if text.endswith("\r\n") else text[:-1]
    return text


@dataclass
class _Rendered:
    """预检产物：落盘字节 + 实际用的编码/行尾（回执展示用）。data=None 表示删除。"""

    data: bytes | None
    encoding: str
    newline: str


def _resolve_default_encoding(default_encoding: str | None) -> str:
    """档案声明的默认编码必须认识：写错的编码名静默落回 UTF-8 就是中文错乱。"""
    if default_encoding is None:
        return textenc.UTF8
    resolved = textenc.normalize_encoding_name(default_encoding)
    if resolved is None:
        raise DiffApplyError(f"未知的默认编码名: {default_encoding!r}")
    return resolved


def _encode(text: str, encoding: str) -> bytes:
    try:
        return textenc.encode_text(text, encoding)
    except textenc.EncodingError as e:
        raise DiffApplyError(str(e)) from e


def _detect_newline_bytes(data: bytes) -> str:
    crlf = data.count(b"\r\n")
    return textenc.NEWLINE_CRLF if crlf > data.count(b"\n") - crlf else textenc.NEWLINE_LF


def _render_new_content(
    root: Path,
    patch: FilePatch,
    *,
    default_encoding: str = textenc.UTF8,
    default_newline: str = textenc.NEWLINE_LF,
) -> _Rendered:
    """渲染单个文件补丁的落盘字节；读不到 / 上下文不匹配 / 编码不安全 → DiffApplyError。

    编码与行尾口径：
      - 改已有文件（diff 重放）：沿用该文件探测到的编码，新增行用它的多数行尾风格；
        文件必须能无损读出（往返稳定），否则拒绝改写
      - 整文件直写已有文件：沿用原文件的编码与行尾，旧内容不参与（不需要解码）
      - 新建文件（diff 头 /dev/null，或整文件直写但文件尚不存在）：default_encoding /
        default_newline（测试环境档案给的项目口径）
      - 纯 ASCII 的老文件被写入非 ASCII 内容时按项目默认编码（它自己没有倾向）
    """
    if patch.is_delete:
        return _Rendered(None, "", "")
    eol = _eol_of(default_newline)
    dest = root / patch.path
    exists = dest.is_file()
    if patch.is_new or (patch.is_full and not exists):
        # pi 新建文件走 content_after 直写（is_full 无 is_new 标记）：同样是新建
        text = _render([], patch, eol=eol) if patch.is_new else patch.full_content
        data = _encode(textenc.convert_newlines(text, default_newline), default_encoding)
        return _Rendered(data, default_encoding, default_newline)
    if not exists:
        raise DiffApplyError(
            f"目标文件不存在: {patch.path}（新建文件的 diff 头应为 --- /dev/null）"
        )
    raw = dest.read_bytes()
    info = textenc.detect_bytes_encoding(raw)
    if patch.is_full:
        if info.encoding == textenc.BINARY:
            raise DiffApplyError(
                f"{patch.path}: 目标文件是 UTF-16 / 二进制文件，不支持整文件直写"
            )
        enc = default_encoding if info.encoding in (textenc.ASCII, textenc.UNKNOWN) else info.encoding
        newline = _detect_newline_bytes(raw)
        data = _encode(textenc.convert_newlines(patch.full_content, newline), enc)
        return _Rendered(data, enc, newline)
    # diff 重放：旧文件必须能无损读出（编码可判定且往返稳定），否则改写必然错乱
    try:
        text, info, _ = textenc.read_text_detected(dest)
    except textenc.EncodingError as e:
        raise DiffApplyError(f"{patch.path}: {e}") from e
    enc = default_encoding if info.encoding == textenc.ASCII else info.encoding
    newline = textenc.dominant_newline(text)
    data = _encode(
        _render(textenc.split_lines_keepends(text), patch, eol=_eol_of(newline)), enc
    )
    return _Rendered(data, enc, newline)


def _action_of(patch: FilePatch) -> str:
    if patch.is_new:
        return "create"
    if patch.is_delete:
        return "delete"
    return "update"


# ═══════════════════════════════════════════════════════════════════
# 应用 + 回滚
# ═══════════════════════════════════════════════════════════════════

def apply_patches(
    project_root: str | Path,
    patches: list[FilePatch],
    *,
    backup: bool = True,
    backup_dir: str | Path | None = None,
    default_encoding: str | None = None,
    default_newline: str | None = None,
) -> dict[str, Any]:
    """all-or-nothing 落盘。返回 {applied, files: [{path, action, ok, error, encoding, newline}], backup_dir}。

    流程：预检（全量渲染成最终字节，含编码可表示性）→ 逐文件备份 + 写入 → 任一步失败回滚本次全部写入。
    default_encoding / default_newline 只决定**新建文件**的口径（已有文件一律沿用自身
    编码与行尾）；缺省 UTF-8 + LF，调用方按测试环境档案传入。
    """
    root = Path(project_root)
    if not patches:
        raise DiffApplyError("没有可应用的补丁")

    enc_default = _resolve_default_encoding(default_encoding)
    nl_default = (
        default_newline if default_newline in (textenc.NEWLINE_LF, textenc.NEWLINE_CRLF)
        else textenc.NEWLINE_LF
    )

    # ── 1. 预检：所有文件都能渲染出可落盘的字节才动盘 ──
    rendered: list[tuple[FilePatch, _Rendered]] = []
    failures: list[dict[str, Any]] = []
    for p in patches:
        try:
            rendered.append(
                (p, _render_new_content(
                    root, p, default_encoding=enc_default, default_newline=nl_default,
                ))
            )
        except DiffApplyError as e:
            failures.append(
                {"path": p.path, "action": _action_of(p), "ok": False, "error": str(e)}
            )
    if failures:
        raise DiffApplyError(
            "; ".join(f"{f['path']}: {f['error']}" for f in failures), files=failures
        )

    # ── 2. 备份 + 写入 ──
    bdir: Path | None = None
    if backup:
        bdir = (
            Path(backup_dir)
            if backup_dir is not None
            else root / ".devflow_backup" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        )
    manifest: list[dict[str, Any]] = []
    try:
        for p, out in rendered:
            dest = root / p.path
            existed = dest.is_file()
            if bdir is not None and existed:
                bdest = bdir / p.path
                bdest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, bdest)
            if out.data is None:
                dest.unlink()
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(out.data)  # 已是最终字节：无换行翻译、无编码转换
            manifest.append({"path": p.path, "existed": existed})
    except Exception as e:
        _restore(root, manifest, bdir)
        raise DiffApplyError(f"落盘失败（已回滚）: {e}") from e

    if bdir is not None:
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return {
        "applied": True,
        "files": [
            {
                "path": p.path, "action": _action_of(p), "ok": True, "error": None,
                # 实际落盘口径：GBK 老文件仍是 GBK、CRLF 仍是 CRLF，一眼可核
                "encoding": out.encoding or None,
                "newline": out.newline or None,
            }
            for p, out in rendered
        ],
        "backup_dir": str(bdir) if bdir is not None else None,
    }


def _restore(root: Path, manifest: list[dict[str, Any]], bdir: Path | None) -> None:
    """按 manifest 恢复：existed 的从备份拷回，新建的删除。"""
    for item in manifest:
        f = root / item["path"]
        try:
            if item["existed"]:
                b = (bdir / item["path"]) if bdir is not None else None
                if b is not None and b.is_file():
                    f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(b, f)
            else:
                f.unlink(missing_ok=True)
        except OSError:
            pass  # 回滚尽力而为；失败细节已在抛出的异常链里


def rollback(project_root: str | Path, backup_dir: str | Path) -> dict[str, Any]:
    """把整个备份目录回滚到目标项目。返回 {restored, missing}。"""
    root = Path(project_root)
    bdir = Path(backup_dir)
    mpath = bdir / "manifest.json"
    if not mpath.is_file():
        raise DiffApplyError(f"备份目录缺少 manifest.json: {bdir}")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    _restore(root, manifest, bdir)
    return {"restored": len(manifest), "backup_dir": str(bdir)}


def apply_diff(
    project_root: str | Path,
    diff_text: str,
    *,
    backup: bool = True,
    backup_dir: str | Path | None = None,
) -> dict[str, Any]:
    """解析 + 应用一条 unified diff 文本。解析/预检/写入失败统一抛 DiffApplyError。"""
    patches = parse_unified_diff(diff_text)
    return apply_patches(project_root, patches, backup=backup, backup_dir=backup_dir)
