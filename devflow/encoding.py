"""文本编码探测与保真读写（中文测试环境防错乱底座）。

中文测试环境（尤其简体中文 Windows）的历史项目大量使用 GBK / CP936 / GB18030：
一律按 UTF-8 读写会出两类事故——
  读：UTF-8 解码失败 → 要么整体报错改不了文件，要么 errors="replace" 把中文
      全部替换成 U+FFFD，回写后原文件的中文被永久破坏；
  写：新建文件带中文被写成 UTF-8 落进 GBK 项目，程序按 GBK 读即乱码；
      CRLF 文件被改成 LF（.bat 在 LF 下会执行异常）。

本模块的保证：
  1. detect_bytes_encoding —— 按字节判定编码：UTF-8 / UTF-8 BOM / GBK / GB18030 /
     CP936。CP936 单独识别：Python 的 gbk、gb18030 编解码器都不认单字节 0x80
     （Windows 代码页 936 的 €），只按「UTF-8 失败再试 GBK」会把真实的老文件
     误判成未知编码。
  2. 往返稳定性 —— decode→encode 必须逐字节还原原文件，否则判为 unstable：
     读已经失真，回写必然改动没碰过的内容，调用方必须拒绝落盘。
  3. write_text_exact —— 二进制落盘：不做换行翻译、不偷偷换编码；目标编码表示
     不了的字符直接报错（EncodingError），绝不静默替换。

纯标准库，离线可测。
"""
from __future__ import annotations

import codecs
import locale
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path

UTF8 = "utf-8"
UTF8_SIG = "utf-8-sig"
ASCII = "ascii"
GBK = "gbk"
GB18030 = "gb18030"
CP936 = "cp936"
UNKNOWN = "unknown"
BINARY = "binary"

# 全部可识别的文本编码
TEXT_ENCODINGS: tuple[str, ...] = (UTF8, UTF8_SIG, ASCII, GBK, GB18030, CP936)

NEWLINE_LF = "lf"
NEWLINE_CRLF = "crlf"
NEWLINE_CR = "cr"
NEWLINE_MIXED = "mixed"
NEWLINE_NONE = "none"

_EOL_TEXT = {NEWLINE_LF: "\n", NEWLINE_CRLF: "\r\n"}

# 用户写法 → 规范名（其余交给 codecs.lookup）
_ALIASES: dict[str, str] = {
    "utf8": UTF8, "utf-8": UTF8, "u8": UTF8, "utf8-sig": UTF8_SIG,
    "utf-8-sig": UTF8_SIG, "utf-8-bom": UTF8_SIG, "bom": UTF8_SIG, "with-bom": UTF8_SIG,
    "ascii": ASCII,
    "gbk": GBK, "cp936": CP936, "gb2312": GBK, "gb-2312": GBK, "gb-2312-80": GBK,
    "chinese": GBK, "ansi": GBK,
    "gb18030": GB18030, "gb-18030": GB18030,
}

# 编码的展示名（报告与门禁用）
ENCODING_LABELS: dict[str, str] = {
    UTF8: "UTF-8",
    UTF8_SIG: "UTF-8（带 BOM）",
    ASCII: "ASCII（纯英文）",
    GBK: "GBK",
    CP936: "GBK（CP936，含单字节 €）",
    GB18030: "GB18030",
    UNKNOWN: "无法判定",
    BINARY: "二进制",
}

_UTF8_BOM = b"\xef\xbb\xbf"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")

# CP936 逐字节切分：单字节 € ｜ GBK 双字节（首 81–FE、尾 40–FE）｜ ASCII。
# 顺序扫描保证「首字节一定带走自己的尾字节」——0x80 只有在首字节位置才是 €
_CP936_TOKEN = re.compile(rb"[\x80]|[\x81-\xfe][\x40-\xfe]|[\x00-\x7f]")
_EURO = "\u20ac"

_LINE_SPLIT = re.compile(r"(?<=\n)|(?<=\r)(?!\n)")


class EncodingError(ValueError):
    """编码无法安全判定 / 内容无法用目标编码表示。message 是面向用户的中文说明。"""


@dataclass(frozen=True)
class EncInfo:
    """一份字节内容的编码判定。

    encoding:  规范编码名，或 unknown / binary
    stable:    decode→encode 能否逐字节还原（False = 读出来已经失真，禁止回写）
    non_ascii: 是否含非 ASCII 字节（纯 ASCII 文件在任何编码下字节都一样）
    """

    encoding: str
    stable: bool
    non_ascii: bool

    @property
    def label(self) -> str:
        return ENCODING_LABELS.get(self.encoding, self.encoding)

    @property
    def writable(self) -> bool:
        """能否按原编码安全改写。"""
        return self.stable and self.encoding not in (UNKNOWN, BINARY)


# ═══════════════════════════════════════════════════════════════════
# 编码名归一
# ═══════════════════════════════════════════════════════════════════


def normalize_encoding_name(name: str | None) -> str | None:
    """用户写法 → 规范编码名；不认识的返回 None。

    常见别名走 _ALIASES，其余交给 codecs.lookup（big5 / shift_jis / latin-1 …
    原样支持）。注意 cp936 归一为独立编码名：它是「GBK + 单字节 €」。
    """
    raw = (name or "").strip().lower().replace("_", "-")
    if not raw:
        return None
    if raw in _ALIASES:
        return _ALIASES[raw]
    try:
        canonical = codecs.lookup(raw).name
    except (LookupError, ValueError):
        return None
    return _ALIASES.get(canonical, canonical)


def is_gbk_family(encoding: str | None) -> bool:
    """GBK 系（中文 Windows 本地编码）：gbk / cp936 / gb18030。"""
    return normalize_encoding_name(encoding) in (GBK, CP936, GB18030)


def encoding_label(encoding: str | None) -> str:
    enc = normalize_encoding_name(encoding) or str(encoding or UNKNOWN)
    return ENCODING_LABELS.get(enc, enc)


# ═══════════════════════════════════════════════════════════════════
# 编解码
# ═══════════════════════════════════════════════════════════════════


def _has_lone_cp936_euro(data: bytes) -> bool:
    """data 里是否存在「首字节位置」的 0x80（即 CP936 的 €）。

    作为双字节尾字节的 0x80（如 丂 = 81 80）是普通 GBK 字符，不算。
    """
    if b"\x80" not in data:
        return False
    tokens = _CP936_TOKEN.findall(data)
    return b"".join(tokens) == data and b"\x80" in tokens


def _cp936_decode(data: bytes) -> str:
    tokens = _CP936_TOKEN.findall(data)
    if b"".join(tokens) != data:
        raise UnicodeDecodeError("cp936", data, 0, 1, "存在不属于 GBK 的字节序列")
    out: list[str] = []
    run = bytearray()
    for tok in tokens:
        if tok == b"\x80":
            if run:
                out.append(bytes(run).decode(GB18030))
                run.clear()
            out.append(_EURO)
        else:
            run += tok
    if run:
        out.append(bytes(run).decode(GB18030))
    return "".join(out)


def _cp936_encode(text: str) -> bytes:
    return b"\x80".join(part.encode(GB18030) for part in text.split(_EURO))


def _encode_raw(text: str, enc: str) -> bytes:
    if enc == CP936:
        return _cp936_encode(text)
    return text.encode(enc)


def decode_bytes(data: bytes, encoding: str) -> str:
    """按编码严格解码（cp936 走自定义实现）。失败抛 UnicodeDecodeError。"""
    if encoding == CP936:
        return _cp936_decode(data)
    return data.decode(encoding)


def encode_text(text: str, encoding: str | None) -> bytes:
    """按编码严格编码；表示不了的字符抛 EncodingError（中文说明，含样例字符）。

    绝不静默替换：替换 = 中文错乱。
    """
    enc = normalize_encoding_name(encoding) or UTF8
    try:
        return _encode_raw(text, enc)
    except UnicodeEncodeError as e:
        bad: list[str] = []
        for ch in text:
            try:
                _encode_raw(ch, enc)
            except UnicodeEncodeError:
                if ch not in bad:
                    bad.append(ch)
                if len(bad) >= 3:
                    break
        sample = "、".join(f"「{c}」U+{ord(c):04X}" for c in bad) or (
            f"「{e.object[e.start]}」" if e.start < len(e.object) else ""
        )
        raise EncodingError(
            f"内容含 {ENCODING_LABELS.get(enc, enc)} 无法表示的字符（{sample}），"
            f"按原编码写入会中文错乱；请改用该编码能表示的字符"
        ) from e


def can_encode(text: str, encoding: str | None) -> bool:
    try:
        encode_text(text, encoding)
        return True
    except EncodingError:
        return False


# ═══════════════════════════════════════════════════════════════════
# 编码判定
# ═══════════════════════════════════════════════════════════════════


def _round_trips(data: bytes, encoding: str) -> bool:
    try:
        return _encode_raw(decode_bytes(data, encoding), encoding) == data
    except UnicodeDecodeError:
        return False


def detect_bytes_encoding(data: bytes) -> EncInfo:
    """按字节判定编码，并校验往返稳定性。"""
    if not data:
        return EncInfo(ASCII, True, False)
    if data.startswith(_UTF8_BOM):
        return EncInfo(UTF8_SIG, _round_trips(data, UTF8_SIG), True)
    if data.startswith(_UTF16_BOMS) or data.startswith(_UTF32_BOMS):
        # UTF-16/32 文本不支持改写（行尾 / BOM / 代理对语义不同），如实报告
        return EncInfo(BINARY, False, True)
    if b"\x00" in data[:8192]:
        return EncInfo(BINARY, False, True)
    if not any(b >= 0x80 for b in data):
        return EncInfo(ASCII, True, False)
    if _round_trips(data, UTF8):
        return EncInfo(UTF8, True, True)
    if _has_lone_cp936_euro(data) and _round_trips(data, CP936):
        # 含首字节位置的 0x80：Python 的 gbk / gb18030 都不认，只有 CP936 能还原
        return EncInfo(CP936, True, True)
    if _round_trips(data, GBK):
        return EncInfo(GBK, True, True)
    if _round_trips(data, GB18030):
        return EncInfo(GB18030, True, True)
    return EncInfo(UNKNOWN, False, True)


def detect_file_encoding(path: str | Path) -> EncInfo:
    """判定一个文件的编码（整文件读入；读不到返回 unknown）。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return EncInfo(UNKNOWN, False, False)
    return detect_bytes_encoding(data)


# ═══════════════════════════════════════════════════════════════════
# 改写前后对比：编码 / 行尾回归判定
# ═══════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class EncodingRegression:
    """一份文件被改写前后的编码变化判定。

    fatal:  不可恢复（中文已被替换成 U+FFFD / 变成不可判定），只能还原改写前字节
    issues: 可修复的问题——reencoded（整文件被转成另一族编码）/ bom_lost（丢了 BOM）/
            newlines_changed（CRLF↔LF 被统一改写）
    """

    fatal: bool
    issues: tuple[str, ...]
    before: str
    after: str
    after_text: str | None      # 改写后的文本（不可判定时 None）
    before_newline: str | None  # 改写前占多数的行尾（无换行时 None）


def _dominant_newline_bytes(data: bytes) -> str | None:
    crlf = data.count(b"\r\n")
    lone = data.count(b"\n") - crlf
    if not crlf and not lone:
        return None
    return NEWLINE_CRLF if crlf > lone else NEWLINE_LF


def _encoding_family(info: EncInfo) -> str | None:
    """编码倾向：gbk 系 / utf8 系；纯 ASCII 与不可判定的没有倾向。"""
    if info.encoding in (ASCII, UNKNOWN, BINARY):
        return None
    return "gbk" if is_gbk_family(info.encoding) else "utf8"


def encoding_regression(before: bytes, after: bytes) -> EncodingRegression | None:
    """对比文件改写前后的字节，判定编码/行尾是否被改坏；没变化返回 None。

    场景：编码 agent 的读写工具默认按 UTF-8 处理文件，在 GBK 项目里改一个带中文的
    脚本——要么原中文被替换成 U+FFFD（读的时候就已经丢了，不可恢复），要么整文件
    被重新编码成 UTF-8（文本还在，按原编码写回即可修复）。
    """
    b = detect_bytes_encoding(before)
    a = detect_bytes_encoding(after)
    after_text: str | None = None
    if a.writable:
        try:
            after_text = decode_bytes(after, a.encoding)
        except UnicodeDecodeError:
            after_text = None
    before_text = ""
    if b.writable:
        try:
            before_text = decode_bytes(before, b.encoding)
        except UnicodeDecodeError:
            before_text = ""
    if after_text is not None and "\ufffd" in after_text and "\ufffd" not in before_text:
        return EncodingRegression(True, (), b.encoding, a.encoding, after_text, None)
    if b.writable and not a.writable:
        # 从可判定的文本变成了不可判定（写入了乱字节）
        return EncodingRegression(True, (), b.encoding, a.encoding, None, None)
    issues: list[str] = []
    fb, fa = _encoding_family(b), _encoding_family(a)
    if fb and fa and fb != fa:
        issues.append("reencoded")
    elif b.encoding == UTF8_SIG and a.encoding == UTF8:
        issues.append("bom_lost")
    bn, an = _dominant_newline_bytes(before), _dominant_newline_bytes(after)
    if bn and an and bn != an and after_text is not None:
        issues.append("newlines_changed")
    if not issues:
        return None
    return EncodingRegression(False, tuple(issues), b.encoding, a.encoding, after_text, bn)


# ═══════════════════════════════════════════════════════════════════
# 行尾
# ═══════════════════════════════════════════════════════════════════


def detect_newline(text: str) -> str:
    """行尾风格：lf / crlf / cr / mixed / none（无换行）。"""
    crlf = text.count("\r\n")
    kinds = {
        kind
        for kind, n in (
            (NEWLINE_CRLF, crlf),
            (NEWLINE_LF, text.count("\n") - crlf),
            (NEWLINE_CR, text.count("\r") - crlf),
        )
        if n
    }
    if not kinds:
        return NEWLINE_NONE
    return kinds.pop() if len(kinds) == 1 else NEWLINE_MIXED


def dominant_newline(text: str) -> str:
    """新增行该用的行尾：文件里占多数的换行风格（无换行按 lf）。"""
    crlf = text.count("\r\n")
    return NEWLINE_CRLF if crlf > text.count("\n") - crlf else NEWLINE_LF


def split_lines_keepends(text: str) -> list[str]:
    """按 \\n / \\r\\n / \\r 切行并保留行尾（末尾空串丢弃）。

    不用 str.splitlines()：它还会在 \\f、\\u2028 等处切行，会把一行拆碎。
    """
    if not text:
        return []
    return [ln for ln in _LINE_SPLIT.split(text) if ln != ""]


def strip_one_eol(line: str) -> str:
    """去掉行尾的一个换行（\\r\\n 算一个）。"""
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\n", "\r")):
        return line[:-1]
    return line


def convert_newlines(text: str, newline: str | None) -> str:
    """把 \\n 统一成目标行尾（已有的 \\r\\n 先归一，避免二次转换）。"""
    eol = _EOL_TEXT.get(newline or "")
    if not eol or eol == "\n":
        return text
    return text.replace("\r\n", "\n").replace("\n", eol)


# ═══════════════════════════════════════════════════════════════════
# 读写
# ═══════════════════════════════════════════════════════════════════


def read_text_detected(path: str | Path) -> tuple[str, EncInfo, str]:
    """按探测到的编码读文本；返回 (文本, 编码判定, 行尾风格)。

    文本保留原始行尾（不做换行翻译）。编码不可判定或往返不稳定 → EncodingError：
    读出来已经失真，回写会破坏没碰过的内容，调用方必须放弃改写。
    """
    data = Path(path).read_bytes()
    info = detect_bytes_encoding(data)
    if info.encoding in (UNKNOWN, BINARY):
        raise EncodingError(
            f"文件 {Path(path).name} 的编码无法安全判定（非 UTF-8 / GBK 系文本），"
            "为防止中文错乱拒绝改写"
        )
    if not info.stable:
        raise EncodingError(
            f"文件 {Path(path).name} 的编码往返不稳定（含非标准字节序列），"
            "读出再写回会改动未修改的内容，为防止中文错乱拒绝改写"
        )
    text = decode_bytes(data, info.encoding)
    return text, info, detect_newline(text)


def write_text_exact(path: str | Path, text: str, encoding: str | None, *,
                     newline: str | None = None) -> None:
    """按指定编码与行尾落盘（二进制写，不做任何换行翻译）。

    encoding=None → UTF-8；newline=None → 不转换（文本里的行尾原样写）。
    目标编码表示不了的字符抛 EncodingError，文件不会被写入。
    """
    data = encode_text(convert_newlines(text, newline), encoding)
    Path(path).write_bytes(data)


def decode_best_effort(data: bytes, hint: str | None = None) -> str:
    """给「不知道编码的字节输出」用的尽力解码：UTF-8 → GB18030 → 替换字符。

    用于 git / 测试进程的输出：先按 UTF-8 严格解，失败再按 GB18030 严格解，
    都不行才替换——中文 Windows 上 git 的本地化报错是 GBK，直接 replace 会得到乱码。
    """
    if not data:
        return ""
    tried: list[str] = []
    hinted = normalize_encoding_name(hint)
    if hinted and hinted != CP936:
        tried.append(hinted)
    for enc in tried + [UTF8, GB18030]:
        try:
            return decode_bytes(data, enc)
        except UnicodeDecodeError:
            continue
    return data.decode(UTF8, errors="replace")


# ═══════════════════════════════════════════════════════════════════
# 运行机编码信息 / 控制台防崩
# ═══════════════════════════════════════════════════════════════════


def windows_code_pages() -> tuple[int, int] | None:
    """Windows 的 ANSI / OEM 代码页（ctypes 直取，不起 PowerShell / cmd）。"""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        return int(kernel32.GetACP()), int(kernel32.GetOEMCP())
    except Exception:  # noqa: BLE001 - 探测失败如实返回未知
        return None


def host_encoding_info() -> dict[str, object]:
    """devflow 所在机器的编码信息（预检报告展示 + 判断「本机能否代表目标环境」）。"""
    cps = windows_code_pages()
    preferred = locale.getpreferredencoding(False)
    return {
        "system": platform.system(),
        "preferred_encoding": normalize_encoding_name(preferred) or preferred,
        "stdout_encoding": getattr(sys.stdout, "encoding", None) or "",
        "ansi_code_page": cps[0] if cps else None,
        "oem_code_page": cps[1] if cps else None,
    }


def make_stdio_safe() -> None:
    """让 stdout/stderr 遇到无法编码的字符时降级而不是崩溃。

    中文 Windows 上输出被重定向（> log.txt）时 stdout 是代码页 936、errors=strict，
    打印 ✓ ⚠ 这类 GBK 外字符会直接 UnicodeEncodeError 把 CLI 打崩。控制台直连时
    Python 自身走 UTF-8（PEP 528）不受影响。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if getattr(stream, "errors", None) == "strict":
                reconfigure(errors="backslashreplace")
        except (ValueError, OSError):  # 流不支持重配置（已被包装等）
            pass
