"""code_apply 单元测试：unified diff 解析、预检、落盘、备份回滚。"""
from __future__ import annotations

from pathlib import Path

import pytest

from devflow.code_apply import (
    DiffApplyError,
    apply_diff,
    apply_patches,
    parse_unified_diff,
    patch_from_content,
    rollback,
)


# ═══════════════════════════════════════════════════════════════════
# 解析
# ═══════════════════════════════════════════════════════════════════

class TestParse:
    def test_simple_modify(self):
        diff = (
            "--- a/src/calc.py\n"
            "+++ b/src/calc.py\n"
            "@@ -1,3 +1,4 @@\n"
            " def add(a, b):\n"
            "-    return a + b\n"
            "+    total = a + b\n"
            "+    return total\n"
            " \n"
        )
        patches = parse_unified_diff(diff)
        assert len(patches) == 1
        p = patches[0]
        assert p.path == "src/calc.py"
        assert not p.is_new and not p.is_delete
        assert len(p.hunks) == 1
        assert p.hunks[0].old_start == 1
        assert p.hunks[0].old_lines == ["def add(a, b):", "    return a + b", ""]
        assert p.hunks[0].new_lines == [
            "def add(a, b):", "    total = a + b", "    return total", "",
        ]

    def test_new_file(self):
        diff = (
            "--- /dev/null\n"
            "+++ b/tests/test_new.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+def test_ok():\n"
            "+    assert True\n"
        )
        p = parse_unified_diff(diff)[0]
        assert p.is_new and p.path == "tests/test_new.py"

    def test_delete_file(self):
        diff = (
            "--- a/legacy.py\n"
            "+++ /dev/null\n"
            "@@ -1,2 +0,0 @@\n"
            "-old = True\n"
            "-\n"
        )
        p = parse_unified_diff(diff)[0]
        assert p.is_delete and p.path == "legacy.py"

    def test_multi_file(self):
        diff = (
            "diff --git a/a.py b/a.py\n"
            "index 111..222 100644\n"
            "--- a/a.py\n"
            "+++ b/a.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-x = 1\n"
            "+x = 2\n"
            "diff --git a/b.py b/b.py\n"
            "--- a/b.py\n"
            "+++ b/b.py\n"
            "@@ -1,1 +1,2 @@\n"
            " y = 1\n"
            "+z = 2\n"
        )
        patches = parse_unified_diff(diff)
        assert [p.path for p in patches] == ["a.py", "b.py"]

    def test_no_prefix_paths(self):
        diff = (
            "--- src/main.py\n"
            "+++ src/main.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-a = 1\n"
            "+a = 2\n"
        )
        assert parse_unified_diff(diff)[0].path == "src/main.py"

    def test_empty_diff_raises(self):
        with pytest.raises(DiffApplyError):
            parse_unified_diff("")
        with pytest.raises(DiffApplyError):
            parse_unified_diff("这不是 diff")

    def test_unsafe_path_rejected(self):
        for bad in ("/etc/passwd", "../../etc/passwd"):
            diff = f"--- {bad}\n+++ {bad}\n@@ -1,1 +1,1 @@\n-a\n+b\n"
            with pytest.raises(DiffApplyError):
                parse_unified_diff(diff)


# ═══════════════════════════════════════════════════════════════════
# 应用
# ═══════════════════════════════════════════════════════════════════

class TestApply:
    def test_modify_existing(self, tmp_path):
        f = tmp_path / "calc.py"
        f.write_text("def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
        diff = (
            "--- a/calc.py\n"
            "+++ b/calc.py\n"
            "@@ -1,2 +1,3 @@\n"
            " def add(a, b):\n"
            "-    return a + b\n"
            "+    if a == 0:\n"
            "+        return b\n"
            "+    return a + b\n"
        )
        rep = apply_diff(tmp_path, diff, backup=False)
        assert rep["applied"] and rep["files"][0]["ok"]
        assert rep["files"][0]["action"] == "update"
        text = f.read_text(encoding="utf-8")
        assert text.startswith("def add(a, b):\n    if a == 0:\n        return b\n    return a + b\n")
        assert "def sub" in text  # 后文不动

    def test_fuzzy_line_drift(self, tmp_path):
        """@@ 行号漂移时按上下文就近匹配。"""
        f = tmp_path / "m.py"
        f.write_text("x = 1\nx = 2\nx = 3\nold()\n", encoding="utf-8")
        diff = (
            "--- a/m.py\n"
            "+++ b/m.py\n"
            "@@ -99,1 +99,1 @@\n"  # 错误行号
            "-old()\n"
            "+new()\n"
        )
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "x = 1\nx = 2\nx = 3\nnew()\n"

    def test_create_and_delete(self, tmp_path):
        old = tmp_path / "legacy.py"
        old.write_text("gone = True\n", encoding="utf-8")
        diff = (
            "--- /dev/null\n"
            "+++ b/pkg/new.py\n"
            "@@ -0,0 +1,1 @@\n"
            "+VALUE = 42\n"
            "--- a/legacy.py\n"
            "+++ /dev/null\n"
            "@@ -1,1 +0,0 @@\n"
            "-gone = True\n"
        )
        rep = apply_diff(tmp_path, diff, backup=False)
        assert [f["action"] for f in rep["files"]] == ["create", "delete"]
        assert (tmp_path / "pkg/new.py").read_text(encoding="utf-8") == "VALUE = 42\n"
        assert not old.exists()

    def test_no_eof_newline_preserved(self, tmp_path):
        f = tmp_path / "n.py"
        f.write_text("a = 1", encoding="utf-8")  # 无行尾换行
        diff = (
            "--- a/n.py\n"
            "+++ b/n.py\n"
            "@@ -1 +1 @@\n"
            "-a = 1\n"
            "+a = 2\n"
            "\\ No newline at end of file\n"
        )
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "a = 2"

    def test_content_after_full_write(self, tmp_path):
        (tmp_path / "f.py").write_text("old\n", encoding="utf-8")
        patches = [patch_from_content("f.py", "brand new content\n")]
        rep = apply_patches(tmp_path, patches, backup=False)
        assert rep["applied"]
        assert (tmp_path / "f.py").read_text(encoding="utf-8") == "brand new content\n"

    def test_context_mismatch_all_or_nothing(self, tmp_path):
        """预检失败 → 一个文件都不能被改动。"""
        (tmp_path / "good.py").write_text("keep = 1\n", encoding="utf-8")
        (tmp_path / "bad.py").write_text("real = 1\n", encoding="utf-8")
        diff = (
            "--- a/good.py\n"
            "+++ b/good.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-keep = 1\n"
            "-keep = 2\n"
            "--- a/bad.py\n"
            "+++ b/bad.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-wrong = 999\n"
            "+fixed = 1\n"
        )
        with pytest.raises(DiffApplyError) as ei:
            apply_diff(tmp_path, diff, backup=False)
        assert "bad.py" in str(ei.value)
        assert (tmp_path / "good.py").read_text(encoding="utf-8") == "keep = 1\n"
        assert (tmp_path / "bad.py").read_text(encoding="utf-8") == "real = 1\n"

    def test_missing_target_file(self, tmp_path):
        diff = (
            "--- a/ghost.py\n"
            "+++ b/ghost.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-x\n"
            "+y\n"
        )
        with pytest.raises(DiffApplyError, match="目标文件不存在"):
            apply_diff(tmp_path, diff, backup=False)


# ═══════════════════════════════════════════════════════════════════
# 备份 + 回滚
# ═══════════════════════════════════════════════════════════════════

class TestBackupRollback:
    def test_backup_and_rollback(self, tmp_path):
        f = tmp_path / "calc.py"
        f.write_text("v = 1\n", encoding="utf-8")
        diff = (
            "--- a/calc.py\n"
            "+++ b/calc.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-v = 1\n"
            "+v = 2\n"
        )
        rep = apply_diff(tmp_path, diff)
        assert f.read_text(encoding="utf-8") == "v = 2\n"
        bdir = rep["backup_dir"]
        assert bdir and Path(bdir).is_dir()
        assert (Path(bdir) / "manifest.json").is_file()
        assert (Path(bdir) / "calc.py").read_text(encoding="utf-8") == "v = 1\n"

        rollback(tmp_path, bdir)
        assert f.read_text(encoding="utf-8") == "v = 1\n"

    def test_rollback_removes_created_file(self, tmp_path):
        diff = (
            "--- /dev/null\n"
            "+++ b/created.py\n"
            "@@ -0,0 +1,1 @@\n"
            "+fresh = True\n"
        )
        rep = apply_diff(tmp_path, diff)
        assert (tmp_path / "created.py").is_file()
        rollback(tmp_path, rep["backup_dir"])
        assert not (tmp_path / "created.py").exists()


# ═══════════════════════════════════════════════════════════════════
# 编码与行尾保真（中文环境防错乱）
# ═══════════════════════════════════════════════════════════════════

def _diff(path: str, old: str, new: str, *, marker: str = "") -> str:
    """单行替换 diff：- old / + new（可选末行无换行标记）。"""
    return f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n{marker}"


class TestEncodingSafety:
    def test_gbk_file_patched_stays_gbk(self, tmp_path):
        """GBK 老文件打补丁：中文上下文能匹配，写回仍是 GBK（旧实现直接报「不是 UTF-8」）。"""
        f = tmp_path / "cfg.ini"
        f.write_bytes("名称=旧值\r\n备注=中文\r\n".encode("gbk"))
        diff = _diff("cfg.ini", "名称=旧值", "名称=新值")
        rep = apply_diff(tmp_path, diff, backup=False)
        assert rep["files"][0]["encoding"] == "gbk"
        assert rep["files"][0]["newline"] == "crlf"
        assert f.read_bytes() == "名称=新值\r\n备注=中文\r\n".encode("gbk")

    def test_new_file_uses_project_default_encoding(self, tmp_path):
        """新建文件按项目口径写：GBK 项目里的新脚本带中文不会被写成 UTF-8。"""
        patches = [patch_from_content("run.bat", "@echo off\r\necho 你好\r\n")]
        rep = apply_patches(tmp_path, patches, backup=False,
                            default_encoding="gbk", default_newline="crlf")
        assert rep["files"][0]["encoding"] == "gbk"
        assert (tmp_path / "run.bat").read_bytes() == "@echo off\r\necho 你好\r\n".encode("gbk")

    def test_new_file_defaults_utf8_lf(self, tmp_path):
        patches = [patch_from_content("x.py", "s = '中文'\n")]
        rep = apply_patches(tmp_path, patches, backup=False)
        assert (rep["files"][0]["encoding"], rep["files"][0]["newline"]) == ("utf-8", "lf")
        assert (tmp_path / "x.py").read_bytes() == "s = '中文'\n".encode("utf-8")

    def test_unencodable_new_content_rejected_before_any_write(self, tmp_path):
        """新内容含 GBK 表示不了的字符：整批拒绝，一个文件都不动（绝不静默替换）。"""
        good = tmp_path / "good.py"
        good.write_text("v = 1\n", encoding="utf-8")
        patches = [
            patch_from_content("good.py", "v = 2\n"),
            patch_from_content("bad.py", "提示：😀\n"),
        ]
        with pytest.raises(DiffApplyError, match="中文错乱") as ei:
            apply_patches(tmp_path, patches, backup=False, default_encoding="gbk")
        assert "bad.py" in str(ei.value) and "U+1F600" in str(ei.value)
        assert good.read_text(encoding="utf-8") == "v = 1\n"
        assert not (tmp_path / "bad.py").exists()

    def test_unknown_default_encoding_rejected(self, tmp_path):
        with pytest.raises(DiffApplyError, match="未知的默认编码名"):
            apply_patches(tmp_path, [patch_from_content("a.py", "x\n")], default_encoding="gbk-99")

    def test_undecodable_file_refused(self, tmp_path):
        f = tmp_path / "legacy.dat"
        f.write_bytes(b"\x81\x30\x81\xff x")
        with pytest.raises(DiffApplyError, match="拒绝改写"):
            apply_diff(tmp_path, _diff("legacy.dat", "x", "y"), backup=False)
        assert f.read_bytes() == b"\x81\x30\x81\xff x"

    def test_round_trip_unstable_file_refused(self, tmp_path, monkeypatch):
        """读出再写回不能逐字节还原的文件：拒绝改写（否则没碰过的内容会被改坏）。"""
        from devflow import encoding as textenc

        f = tmp_path / "odd.py"
        f.write_bytes("中文".encode("gbk"))
        real = textenc.detect_bytes_encoding
        monkeypatch.setattr(
            textenc, "detect_bytes_encoding",
            lambda data: textenc.EncInfo(textenc.GBK, False, True) if data.startswith(b"\xd6") else real(data),
        )
        with pytest.raises(DiffApplyError, match="往返不稳定"):
            apply_diff(tmp_path, _diff("odd.py", "中文", "英文"), backup=False)
        assert f.read_bytes() == "中文".encode("gbk")

    def test_crlf_preserved_and_mixed_endlines_kept_per_line(self, tmp_path):
        """CRLF 文件改完仍是 CRLF；混杂行尾的文件，没碰到的行各保留自己的行尾。"""
        f = tmp_path / "s.bat"
        f.write_bytes(b"@echo off\r\nrem a\nrem b\r\n")
        diff = "--- a/s.bat\n+++ b/s.bat\n@@ -1 +1 @@\n-@echo off\n+@echo on\n"
        rep = apply_diff(tmp_path, diff, backup=False)
        assert rep["files"][0]["newline"] == "crlf"
        assert f.read_bytes() == b"@echo on\r\nrem a\nrem b\r\n"

    def test_full_overwrite_keeps_existing_encoding_and_newline(self, tmp_path):
        """整文件直写（pi content_after 路径）：沿用原文件的 GBK + CRLF。"""
        f = tmp_path / "msg.txt"
        f.write_bytes("旧内容\r\n".encode("gbk"))
        rep = apply_patches(tmp_path, [patch_from_content("msg.txt", "新内容\n")], backup=False)
        assert (rep["files"][0]["encoding"], rep["files"][0]["newline"]) == ("gbk", "crlf")
        assert f.read_bytes() == "新内容\r\n".encode("gbk")

    def test_full_overwrite_of_utf16_refused(self, tmp_path):
        f = tmp_path / "u.txt"
        f.write_bytes("中文".encode("utf-16"))
        with pytest.raises(DiffApplyError, match="UTF-16"):
            apply_patches(tmp_path, [patch_from_content("u.txt", "x\n")], backup=False)
        assert f.read_bytes() == "中文".encode("utf-16")

    def test_ascii_file_gets_project_default_for_non_ascii(self, tmp_path):
        """纯 ASCII 老文件被写入中文：按项目默认编码（GBK 项目不会冒出 UTF-8）。"""
        f = tmp_path / "a.py"
        f.write_bytes(b"x = 1\n")
        patches = parse_unified_diff(_diff("a.py", "x = 1", "x = 1  # 注释"))
        rep = apply_patches(tmp_path, patches, backup=False, default_encoding="gbk")
        assert rep["files"][0]["encoding"] == "gbk"
        assert f.read_bytes() == "x = 1  # 注释\n".encode("gbk")


class TestEofNewlineMarker:
    def test_marker_on_added_line_only(self, tmp_path):
        f = tmp_path / "n.py"
        f.write_text("a = 1\n", encoding="utf-8")
        diff = _diff("n.py", "a = 1", "a = 2", marker="\\ No newline at end of file\n")
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "a = 2"

    def test_marker_only_on_removed_line_means_new_side_has_newline(self, tmp_path):
        """旧文件无末行换行、新文件有：标记只跟在 - 行后，不能把新文件的换行也去掉。"""
        f = tmp_path / "n.py"
        f.write_text("a = 1", encoding="utf-8")
        diff = (
            "--- a/n.py\n+++ b/n.py\n@@ -1 +1 @@\n-a = 1\n"
            "\\ No newline at end of file\n+a = 2\n"
        )
        p = parse_unified_diff(diff)[0]
        assert p.old_no_eof_newline and not p.no_eof_newline
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "a = 2\n"

    def test_replaced_last_line_without_marker_gets_newline(self, tmp_path):
        """diff 语义：末行被替换且没带标记 = 新文件末行有换行。"""
        f = tmp_path / "n.py"
        f.write_text("a = 1", encoding="utf-8")
        apply_diff(tmp_path, _diff("n.py", "a = 1", "a = 2"), backup=False)
        assert f.read_text(encoding="utf-8") == "a = 2\n"

    def test_untouched_last_line_without_newline_kept(self, tmp_path):
        """原文件末行无换行、hunk 只改前面的行：末行原样保留（不擅自补换行）。"""
        f = tmp_path / "n.py"
        f.write_text("a = 1\nb = 2", encoding="utf-8")
        apply_diff(tmp_path, _diff("n.py", "a = 1", "a = 9"), backup=False)
        assert f.read_text(encoding="utf-8") == "a = 9\nb = 2"

    def test_pure_insert_at_end_of_file_without_newline(self, tmp_path):
        """在无末行换行的文件末尾纯新增：先补行尾再接新行，不能拼到同一行。"""
        f = tmp_path / "n.py"
        f.write_text("a = 1", encoding="utf-8")
        diff = "--- a/n.py\n+++ b/n.py\n@@ -1,0 +1,1 @@\n+b = 2\n"
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "a = 1\nb = 2\n"

    def test_trailing_blank_lines_not_stripped_by_marker(self, tmp_path):
        f = tmp_path / "n.py"
        f.write_text("a = 1\n\n", encoding="utf-8")
        diff = "--- a/n.py\n+++ b/n.py\n@@ -1,2 +1,2 @@\n a = 1\n-\n+ \n\\ No newline at end of file\n"
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "a = 1\n "

    def test_pure_insert_position(self, tmp_path):
        """@@ -0,0 = 插在最前；@@ -2,0 = 插在第 2 行之后（旧实现会错前一行）。"""
        f = tmp_path / "n.py"
        f.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        diff = (
            "--- a/n.py\n+++ b/n.py\n@@ -0,0 +1 @@\n+top\n"
            "@@ -2,0 +4 @@\n+mid\n"
        )
        apply_diff(tmp_path, diff, backup=False)
        assert f.read_text(encoding="utf-8") == "top\na = 1\nb = 2\nmid\nc = 3\n"

    def test_full_content_can_create_new_file(self, tmp_path):
        """整文件直写但文件尚不存在（pi 新建文件的 content_after 路径）= 新建。"""
        rep = apply_patches(tmp_path, [patch_from_content("pkg/new.py", "x = 1\n")], backup=False)
        assert rep["files"][0]["action"] == "update"
        assert (tmp_path / "pkg" / "new.py").read_text(encoding="utf-8") == "x = 1\n"
