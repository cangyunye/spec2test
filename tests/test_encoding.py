"""encoding 单元测试：编码判定（含 CP936 单字节 €）、往返稳定性、保行尾读写。"""
from __future__ import annotations

import codecs

import pytest

from devflow import encoding as enc


# ═══════════════════════════════════════════════════════════════════
# 编码名归一
# ═══════════════════════════════════════════════════════════════════

class TestNormalize:
    @pytest.mark.parametrize("raw, expected", [
        ("UTF-8", "utf-8"), ("utf8", "utf-8"), ("Utf_8_Sig", "utf-8-sig"),
        ("GBK", "gbk"), ("gb2312", "gbk"), ("cp936", "cp936"),
        ("GB18030", "gb18030"), ("ansi", "gbk"),
        ("big5", "big5"), ("shift_jis", "shift_jis"), ("latin-1", "iso8859-1"),
    ])
    def test_aliases(self, raw, expected):
        assert enc.normalize_encoding_name(raw) == expected

    def test_unknown_and_empty(self):
        assert enc.normalize_encoding_name("") is None
        assert enc.normalize_encoding_name(None) is None
        assert enc.normalize_encoding_name("no-such-charset") is None

    def test_gbk_family(self):
        for name in ("gbk", "cp936", "gb18030", "GB2312", "ansi"):
            assert enc.is_gbk_family(name), name
        for name in ("utf-8", "utf-8-sig", "big5", None):
            assert not enc.is_gbk_family(name), name


# ═══════════════════════════════════════════════════════════════════
# 编码判定
# ═══════════════════════════════════════════════════════════════════

class TestDetect:
    def test_empty_and_ascii(self):
        assert enc.detect_bytes_encoding(b"").encoding == enc.ASCII
        info = enc.detect_bytes_encoding(b"def add(a, b):\n    return a + b\n")
        assert (info.encoding, info.stable, info.non_ascii) == (enc.ASCII, True, False)
        assert info.writable

    def test_utf8_chinese(self):
        info = enc.detect_bytes_encoding("# 中文注释\nprint('你好')\n".encode("utf-8"))
        assert (info.encoding, info.stable, info.non_ascii) == (enc.UTF8, True, True)
        assert info.label == "UTF-8"

    def test_utf8_bom(self):
        data = codecs.BOM_UTF8 + "配置=值\n".encode("utf-8")
        info = enc.detect_bytes_encoding(data)
        assert info.encoding == enc.UTF8_SIG and info.stable
        # 解码剥 BOM、编码补回 BOM，逐字节还原
        assert enc.encode_text(enc.decode_bytes(data, enc.UTF8_SIG), enc.UTF8_SIG) == data

    def test_gbk_chinese(self):
        data = "echo 你好，世界\r\nrem 中文注释\r\n".encode("gbk")
        info = enc.detect_bytes_encoding(data)
        assert (info.encoding, info.stable) == (enc.GBK, True)
        assert enc.decode_bytes(data, info.encoding).startswith("echo 你好")

    def test_gbk_trail_byte_0x80_is_not_euro(self):
        """0x80 作为双字节尾字节（丂 = 81 80）是普通 GBK 字符，不判成 CP936。"""
        data = b"\x81\x80"
        assert enc.detect_bytes_encoding(data).encoding == enc.GBK
        assert enc.decode_bytes(data, enc.GBK) == data.decode("gbk")
        assert not enc._has_lone_cp936_euro(data)

    def test_cp936_lone_euro_byte(self):
        """Python 的 gbk / gb18030 都不认单字节 0x80（代码页 936 的 €）。"""
        data = "价格=100".encode("gbk") + b"\x80\r\n"
        with pytest.raises(UnicodeEncodeError):
            "€".encode("gbk")  # Python 的 gbk 连编码都不支持 €
        with pytest.raises(UnicodeDecodeError):
            data.decode("gbk")
        with pytest.raises(UnicodeDecodeError):
            data.decode("gb18030")
        info = enc.detect_bytes_encoding(data)
        assert (info.encoding, info.stable) == (enc.CP936, True)
        assert enc.decode_bytes(data, enc.CP936) == "价格=100€\r\n"
        assert enc.encode_text("价格=100€", enc.CP936) == data[:-2]
        assert "CP936" in info.label

    def test_gb18030_four_byte(self):
        data = "表情😀结束".encode("gb18030")
        assert len(data) == 12  # 表情(2×2) + 😀(四字节序列) + 结束(2×2)
        with pytest.raises(UnicodeDecodeError):
            data.decode("gbk")
        info = enc.detect_bytes_encoding(data)
        assert (info.encoding, info.stable) == (enc.GB18030, True)

    def test_utf16_bom_and_binary(self):
        assert enc.detect_bytes_encoding("中文".encode("utf-16")).encoding == enc.BINARY
        assert enc.detect_bytes_encoding(b"PK\x03\x04\x00\x00abcd").encoding == enc.BINARY
        assert not enc.detect_bytes_encoding(b"\x00\x01").writable

    def test_unknown_bytes(self):
        assert enc.detect_bytes_encoding(b"\x00\x01\x02").encoding == enc.BINARY  # NUL 在前 8K 内
        # 81 30 81：GB18030 四字节序列缺一个字节，GBK 也不认 → unknown，不可改写
        for bad in (b"\x81\x30\x81", b"\xff", b"\x81\x7f"):
            info = enc.detect_bytes_encoding(bad)
            assert info.encoding == enc.UNKNOWN, bad
            assert not info.writable
            assert info.non_ascii

    def test_detect_file_missing(self):
        assert enc.detect_file_encoding("/no/such/file.txt").encoding == enc.UNKNOWN


# ═══════════════════════════════════════════════════════════════════
# 编码：表示不了就报错
# ═══════════════════════════════════════════════════════════════════

class TestEncode:
    def test_gbk_cannot_represent_emoji_raises(self):
        with pytest.raises(enc.EncodingError) as ei:
            enc.encode_text("提示：😀", enc.GBK)
        msg = str(ei.value)
        assert "GBK" in msg and "U+1F600" in msg and "中文错乱" in msg
        # 失败时不能有半截输出：encode_text 是纯函数，调用方拿不到 bytes
        assert not isinstance(ei.value.__cause__, type(None))

    def test_gbk_encodes_chinese(self):
        assert enc.encode_text("中文", enc.GBK) == b"\xd6\xd0\xce\xc4"

    def test_can_encode(self):
        assert enc.can_encode("中文", "gbk")
        assert not enc.can_encode("中文😀", "gbk")
        assert enc.can_encode("中文😀", "utf-8")
        assert enc.can_encode("€", "cp936")

    def test_default_is_utf8(self):
        assert enc.encode_text("中文", None) == "中文".encode("utf-8")

    def test_ascii_raises_on_chinese(self):
        with pytest.raises(enc.EncodingError):
            enc.encode_text("中文", enc.ASCII)


# ═══════════════════════════════════════════════════════════════════
# 行尾
# ═══════════════════════════════════════════════════════════════════

class TestNewline:
    def test_detect(self):
        assert enc.detect_newline("a\nb\n") == enc.NEWLINE_LF
        assert enc.detect_newline("a\r\nb\r\n") == enc.NEWLINE_CRLF
        assert enc.detect_newline("a\r\nb\n") == enc.NEWLINE_MIXED
        assert enc.detect_newline("a\rb\r") == enc.NEWLINE_CR
        assert enc.detect_newline("no newline") == enc.NEWLINE_NONE
        assert enc.detect_newline("") == enc.NEWLINE_NONE

    def test_dominant(self):
        assert enc.dominant_newline("a\r\nb\r\nc\n") == enc.NEWLINE_CRLF
        assert enc.dominant_newline("a\r\nb\nc\n") == enc.NEWLINE_LF
        assert enc.dominant_newline("") == enc.NEWLINE_LF

    def test_split_keepends(self):
        assert enc.split_lines_keepends("a\r\nb\n") == ["a\r\n", "b\n"]
        assert enc.split_lines_keepends("a\rb") == ["a\r", "b"]
        assert enc.split_lines_keepends("a") == ["a"]
        assert enc.split_lines_keepends("") == []
        # 不在 \f / \u2028 处切行（str.splitlines 会切）
        assert enc.split_lines_keepends("a\fb\n") == ["a\fb\n"]

    def test_strip_one_eol(self):
        assert enc.strip_one_eol("a\r\n") == "a"
        assert enc.strip_one_eol("a\n") == "a"
        assert enc.strip_one_eol("a\n\n") == "a\n"  # 只去一个
        assert enc.strip_one_eol("a") == "a"

    def test_convert(self):
        assert enc.convert_newlines("a\r\nb\nc", enc.NEWLINE_CRLF) == "a\r\nb\r\nc"
        assert enc.convert_newlines("a\r\nb\nc", enc.NEWLINE_LF) == "a\r\nb\nc"
        assert enc.convert_newlines("a\nb", None) == "a\nb"


# ═══════════════════════════════════════════════════════════════════
# 读写
# ═══════════════════════════════════════════════════════════════════

class TestReadWrite:
    def test_gbk_crlf_round_trip_is_byte_exact(self, tmp_path):
        """GBK + CRLF 文件：读出来原样写回，字节完全一致（不被转成 UTF-8 / LF）。"""
        data = "echo 你好\r\nrem 中文注释\r\n".encode("gbk")
        f = tmp_path / "run.bat"
        f.write_bytes(data)
        text, info, nl = enc.read_text_detected(f)
        assert (info.encoding, nl) == (enc.GBK, enc.NEWLINE_CRLF)
        assert text == "echo 你好\r\nrem 中文注释\r\n"
        enc.write_text_exact(f, text + "rem 新增行\n", info.encoding)
        assert f.read_bytes() == data + "rem 新增行\n".encode("gbk")

    def test_write_converts_newline_for_full_content(self, tmp_path):
        f = tmp_path / "a.bat"
        enc.write_text_exact(f, "@echo off\r\necho 你好\n", enc.GBK, newline=enc.NEWLINE_CRLF)
        assert f.read_bytes() == "@echo off\r\necho 你好\r\n".encode("gbk")

    def test_write_unencodable_leaves_file_untouched(self, tmp_path):
        f = tmp_path / "a.py"
        f.write_bytes("x = 1\n".encode("gbk"))
        with pytest.raises(enc.EncodingError):
            enc.write_text_exact(f, "x = 1  # 😀\n", enc.GBK)
        assert f.read_bytes() == "x = 1\n".encode("gbk")

    def test_read_undecodable_raises(self, tmp_path):
        f = tmp_path / "bin.dat"
        f.write_bytes(b"\x00\x01\x02\xff")
        with pytest.raises(enc.EncodingError, match="无法安全判定"):
            enc.read_text_detected(f)

    def test_read_unstable_raises(self, tmp_path, monkeypatch):
        f = tmp_path / "x.py"
        f.write_bytes("中文".encode("gbk"))
        monkeypatch.setattr(enc, "detect_bytes_encoding",
                            lambda data: enc.EncInfo(enc.GBK, False, True))
        with pytest.raises(enc.EncodingError, match="往返不稳定"):
            enc.read_text_detected(f)


# ═══════════════════════════════════════════════════════════════════
# 尽力解码 / 运行机信息
# ═══════════════════════════════════════════════════════════════════

class TestMisc:
    def test_decode_best_effort(self):
        assert enc.decode_best_effort("中文".encode("utf-8")) == "中文"
        # 中文 Windows 上 git 的本地化报错是 GBK：严格 UTF-8 解不开，按 GB18030 才对
        gbk = "致命错误：不是一个 git 仓库".encode("gbk")
        assert enc.decode_best_effort(gbk) == "致命错误：不是一个 git 仓库"
        assert "\ufffd" not in enc.decode_best_effort(gbk)
        assert enc.decode_best_effort(b"", "gbk") == ""
        # 真正谁都不认的字节才替换
        assert "\ufffd" in enc.decode_best_effort(b"\xff")
        assert enc.decode_best_effort(b"\xff") == "\ufffd"

    def test_decode_best_effort_hint(self):
        big5 = "繁體中文".encode("big5")
        assert enc.decode_best_effort(big5, hint="big5") == "繁體中文"

    def test_host_encoding_info(self):
        info = enc.host_encoding_info()
        assert set(info) == {"system", "preferred_encoding", "stdout_encoding",
                             "ansi_code_page", "oem_code_page"}
        assert info["system"]

    def test_windows_code_pages_non_windows(self, monkeypatch):
        monkeypatch.setattr(enc.platform, "system", lambda: "Darwin")
        assert enc.windows_code_pages() is None

    def test_make_stdio_safe(self, monkeypatch):
        class _Stream:
            def __init__(self, errors):
                self.errors = errors
                self.calls = []

            def reconfigure(self, **kw):
                self.calls.append(kw)

        strict, lenient, plain = _Stream("strict"), _Stream("backslashreplace"), object()
        monkeypatch.setattr(enc.sys, "stdout", strict)
        monkeypatch.setattr(enc.sys, "stderr", lenient)
        enc.make_stdio_safe()
        assert strict.calls == [{"errors": "backslashreplace"}]
        assert lenient.calls == []  # 本来就不严格，不动
        monkeypatch.setattr(enc.sys, "stdout", plain)
        enc.make_stdio_safe()  # 无 reconfigure 的流（pytest 捕获等）安全跳过


# ═══════════════════════════════════════════════════════════════════
# 改写前后对比（agent 就地改写的编码守卫依据）
# ═══════════════════════════════════════════════════════════════════

class TestEncodingRegression:
    def test_unchanged_is_none(self):
        data = "中文\r\n".encode("gbk")
        assert enc.encoding_regression(data, data) is None
        # 只改内容、编码与行尾不变
        assert enc.encoding_regression(data, "另一个中文\r\n".encode("gbk")) is None

    def test_reencoded_gbk_to_utf8_is_repairable(self):
        reg = enc.encoding_regression("中文".encode("gbk"), "中文新".encode("utf-8"))
        assert reg is not None and not reg.fatal
        assert reg.issues == ("reencoded",)
        assert (reg.before, reg.after) == ("gbk", "utf-8") and reg.after_text == "中文新"

    def test_replacement_char_is_fatal(self):
        # agent 用 utf-8+replace 读 GBK 再写回：中文已变成 U+FFFD，不可恢复
        broken = "中文".encode("gbk").decode("utf-8", errors="replace").encode("utf-8")
        reg = enc.encoding_regression("中文".encode("gbk"), broken)
        assert reg is not None and reg.fatal
        # 原文本来就有的替换字符不算
        src = "a\ufffd".encode("utf-8")
        assert enc.encoding_regression(src, src + "b".encode("utf-8")) is None

    def test_undecodable_after_is_fatal(self):
        reg = enc.encoding_regression("中文".encode("gbk"), b"\x81\x30\x81")
        assert reg is not None and reg.fatal

    def test_newlines_changed(self):
        reg = enc.encoding_regression("a\r\nb\r\n".encode(), b"a\nb\n")
        assert reg is not None and reg.issues == ("newlines_changed",)
        assert reg.before_newline == "crlf" and reg.after_text == "a\nb\n"

    def test_bom_lost(self):
        reg = enc.encoding_regression(
            codecs.BOM_UTF8 + "中文".encode("utf-8"), "中文".encode("utf-8")
        )
        assert reg is not None and reg.issues == ("bom_lost",)

    def test_ascii_baseline_has_no_preference(self):
        # 纯 ASCII 文件被写入中文：不算编码回归（它自己没有倾向）
        assert enc.encoding_regression(b"x = 1\n", "x = 1  # 中文\n".encode("gbk")) is None
