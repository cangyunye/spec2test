"""测试环境档案（env profile）：需求解读之后、指导测试之前必须具备的执行条件。

需求回答「改什么」，环境档案回答「在哪测、怎么连、怎么操作、动哪些代码、什么不能做」。
没有它，自动化只能在「本机 + pytest + UTF-8」这一种形态上盲跑——Windows 上的 Tomcat、
GBK 编码的老脚本、禁用 PowerShell 的测试机，每一种都会让盲跑出事。

档案分七块（对应 ENV_FIELD_SPEC，门禁卡片 / CLI --set-env / 指导注入共用同一份口径）：
  平台与连接   platform / access / host          测试环境是什么、怎么到达
  部署形态     deploy_form / service_type        Windows 桌面 / Web 服务 / Linux 后台；
                                                脚本拉起 / Tomcat / systemd …→ 决定自动化模式
  组件与操作   components[]                      被测程序是什么、怎么启停、日志在哪
  数据库       databases[]                       测试库的类型 / 地址 / 字符集
  变更范围     change_scope                      Git 仓库 / 分支 / commit 范围 / 路径
  工具链       toolchain                         测试前必须就位的工具
  约束         prohibitions / banned_tools / encoding
                                                禁止事项、禁止调用的工具、文件编码

几个关键设计：
  - 档案是「用户事实」，探测结果不写回档案：encoding=auto 表示「等预检确认」；
    生效口径由 effective_* 在使用时按 (档案, 预检探测) 现算，门禁上改了字段立刻生效。
  - 自动化模式由档案推导（derive_automation_mode），并如实说明当前执行器能不能做：
    做不到的（远程执行 / 桌面 UI）不假装能跑，test_run 会带原因跳过而不是误判。
  - 禁止事项里 banned_tools 是硬约束：devflow 启动任何子进程前都会过 guard_command。
"""
from __future__ import annotations

import copy
import hashlib
import json
import platform as _platform
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from .encoding import (
    GB18030,
    GBK,
    NEWLINE_CRLF,
    NEWLINE_LF,
    UTF8,
    UTF8_SIG,
    CP936,
    encoding_label,
    is_gbk_family,
    normalize_encoding_name,
)

# ═══════════════════════════════════════════════════════════════════
# 取值域与中文标签
# ═══════════════════════════════════════════════════════════════════

PLATFORMS: tuple[str, ...] = ("windows", "linux", "macos", "unknown")
ACCESS_MODES: tuple[str, ...] = ("local", "ssh", "rdp", "k8s", "docker", "other")
DEPLOY_FORMS: tuple[str, ...] = (
    "desktop_app", "web_service", "background_service", "script", "cli", "library",
    "mobile_app", "other",
)
SERVICE_TYPES: tuple[str, ...] = (
    "script", "tomcat", "jar", "systemd", "windows_service", "iis", "nginx", "docker",
    "k8s", "node_pm2", "manual", "other",
)
# encoding=auto：等预检按项目文件探测确认
ENCODING_AUTO = "auto"
ENCODING_CHOICES: tuple[str, ...] = (
    ENCODING_AUTO, UTF8, UTF8_SIG, GBK, CP936, GB18030, "ascii",
)

PLATFORM_LABELS: dict[str, str] = {
    "windows": "Windows", "linux": "Linux", "macos": "macOS", "unknown": "未确认",
}
ACCESS_LABELS: dict[str, str] = {
    "local": "本机（devflow 与被测系统同一台机器）",
    "ssh": "SSH 远程",
    "rdp": "远程桌面（RDP）",
    "k8s": "Kubernetes",
    "docker": "Docker 容器",
    "other": "其他",
}
DEPLOY_FORM_LABELS: dict[str, str] = {
    "desktop_app": "桌面应用", "web_service": "Web 服务",
    "background_service": "后台服务（常驻进程）", "script": "脚本", "cli": "命令行程序",
    "library": "库 / SDK", "mobile_app": "移动应用", "other": "其他",
}
SERVICE_TYPE_LABELS: dict[str, str] = {
    "script": "脚本拉起", "tomcat": "Tomcat", "jar": "Java Jar（java -jar）",
    "systemd": "systemd 服务", "windows_service": "Windows 服务", "iis": "IIS",
    "nginx": "Nginx 站点", "docker": "Docker 容器", "k8s": "K8s 工作负载",
    "node_pm2": "Node.js（pm2）", "manual": "人工操作", "other": "其他",
}
_LABEL_TABLES: dict[str, dict[str, str]] = {
    "platform": PLATFORM_LABELS, "access": ACCESS_LABELS,
    "deploy_form": DEPLOY_FORM_LABELS, "service_type": SERVICE_TYPE_LABELS,
}


def choice_label(kind: str, value: str | None) -> str:
    table = _LABEL_TABLES.get(kind, {})
    v = str(value or "").strip()
    if not v:
        return "未确认"
    return table.get(v, v)


def local_platform_id() -> str:
    """devflow 所在机器的平台 id（windows / linux / macos / unknown）。"""
    return {
        "Windows": "windows", "Linux": "linux", "Darwin": "macos",
    }.get(_platform.system(), "unknown")


# 常见禁止事项（按平台给建议，门禁上一键采纳；不替用户做主）
COMMON_PROHIBITIONS: dict[str, list[dict[str, Any]]] = {
    "windows": [
        {"id": "no_powershell", "banned_tools": ["powershell", "pwsh"],
         "text": "禁止使用 PowerShell / pwsh（执行策略与交互易卡死），需要脚本用 .bat/.cmd 或 Python"},
        {"id": "no_interactive", "banned_tools": [],
         "text": "禁止拉起交互式命令（等待输入会卡死自动化），子进程必须无交互、带超时"},
        {"id": "no_system_change", "banned_tools": ["regedit", "reg"],
         "text": "禁止修改系统级配置（注册表 / hosts / 系统环境变量）"},
    ],
    "linux": [
        {"id": "no_interactive", "banned_tools": [],
         "text": "禁止拉起交互式命令（等待输入会卡死自动化），子进程必须无交互、带超时"},
        {"id": "no_shared_restart", "banned_tools": [],
         "text": "禁止重启共享环境上的服务 / 容器（影响他人；确需重启先人工确认）"},
        {"id": "no_root_write", "banned_tools": [],
         "text": "禁止在系统目录写文件，测试产物一律放项目或临时目录"},
    ],
    "macos": [
        {"id": "no_interactive", "banned_tools": [],
         "text": "禁止拉起交互式命令（等待输入会卡死自动化），子进程必须无交互、带超时"},
        {"id": "no_shared_restart", "banned_tools": [],
         "text": "禁止重启共享环境上的服务 / 容器（影响他人；确需重启先人工确认）"},
    ],
    "_common": [
        {"id": "no_prod_data", "banned_tools": [],
         "text": "禁止连接生产库 / 生产地址：测试数据只进测试库，清理按 id 只删自建数据"},
        {"id": "no_push", "banned_tools": [],
         "text": "禁止 git commit / push 到远端（只改工作区）"},
    ],
}


def suggested_prohibitions(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """当前档案还没采纳的常见禁止事项建议（平台专属 + 通用）。"""
    have = {str(p).strip() for p in (profile.get("prohibitions") or [])}
    out: list[dict[str, Any]] = []
    for target in (profile.get("platform") or local_platform_id(), "_common"):
        for item in COMMON_PROHIBITIONS.get(str(target), []):
            if item["text"] not in have:
                out.append(dict(item))
    return out


def adopt_prohibition(profile: dict[str, Any], prohibition_id: str) -> dict[str, Any]:
    """采纳一条常见禁止事项：条文进 prohibitions，工具名并入 banned_tools（深拷贝）。"""
    out = copy.deepcopy(profile)
    for group in COMMON_PROHIBITIONS.values():
        for item in group:
            if item["id"] != prohibition_id:
                continue
            lines = [str(x) for x in (out.get("prohibitions") or [])]
            if item["text"] not in lines:
                lines.append(item["text"])
            out["prohibitions"] = lines
            out["banned_tools"] = sorted(
                set(_normalize_banned(out.get("banned_tools")) + item["banned_tools"])
            )
            break
    return normalize_profile(out)


# ═══════════════════════════════════════════════════════════════════
# 档案结构
# ═══════════════════════════════════════════════════════════════════

# 自动填充标记：档案里哪些点路径是机器探测/推断的（门禁上标「自动探测」，用户改过即移除）
AUTO_KEY = "_auto"

ENV_PROFILE_EMPTY: dict[str, Any] = {
    "platform": "",
    "access": "",
    "host": "",
    "deploy_form": "",
    "service_type": "",
    "components": [],
    "databases": [],
    "change_scope": {},
    "toolchain": [],
    "prohibitions": [],
    "banned_tools": [],
    "encoding": "",
    "python_exe": "",
    "env_vars": {},
    "notes": "",
}

# 门禁 / CLI 的字段展示规格：(点路径, 中文标签, 控件类型, 提示)
# kind：str 单行 / text 多行 / list 每行一项 / kvlist 每行一组 k=v / kv 每行 KEY=VALUE /
#       select 单选（options：[(值, 中文)]）
ENV_FIELD_SPEC: list[dict[str, Any]] = [
    {"key": "platform", "label": "目标平台", "kind": "select",
     "options": [(v, PLATFORM_LABELS[v]) for v in PLATFORMS],
     "hint": "测试环境所在的操作系统；Windows 中文环境默认代码页是 GBK（936）"},
    {"key": "access", "label": "连接方式", "kind": "select",
     "options": [(v, ACCESS_LABELS[v]) for v in ACCESS_MODES],
     "hint": "自动化怎么到达测试环境；非本机时 devflow 只能产出可带过去的脚本，不能代跑"},
    {"key": "host", "label": "环境地址", "kind": "str",
     "hint": "测试机 / 服务地址，如 192.168.1.20、http://test.example.com"},
    {"key": "deploy_form", "label": "部署形态", "kind": "select",
     "options": [(v, DEPLOY_FORM_LABELS[v]) for v in DEPLOY_FORMS],
     "hint": "决定自动化生成模式：桌面 / Web 服务 / 后台常驻 / 脚本 / 库"},
    {"key": "service_type", "label": "服务类型", "kind": "select",
     "options": [(v, SERVICE_TYPE_LABELS[v]) for v in SERVICE_TYPES],
     "hint": "脚本拉起 / Tomcat / systemd / Windows 服务 / 容器 …"},
    {"key": "components", "label": "组件与操作方式", "kind": "kvlist",
     "hint": "每行一个组件：name=订单服务 kind=service deploy_dir=D:/tomcat/webapps/order "
             "start=... stop=... restart=... log=D:/tomcat/logs/catalina.log port=8080 "
             'base_url="http://192.168.1.20:8080/order"（值含空格用引号）'},
    {"key": "databases", "label": "数据库", "kind": "kvlist",
     "hint": "每行一个：name=order_test kind=mysql host=192.168.1.20 port=3306 charset=gbk"
             "（不要在这里写密码）"},
    {"key": "change_scope.repo", "label": "Git 仓库", "kind": "str",
     "hint": "本次升级代码所在仓库；留空 = 项目根目录"},
    {"key": "change_scope.branch", "label": "分支", "kind": "str", "hint": "如 release/2.3"},
    {"key": "change_scope.base_ref", "label": "基线（commit / tag / 分支）", "kind": "str",
     "hint": "本次升级从这个提交之后开始改；填了才能精确圈出「本次涉及的代码」"},
    {"key": "change_scope.head_ref", "label": "目标（默认 HEAD）", "kind": "str"},
    {"key": "change_scope.paths", "label": "限定路径", "kind": "list",
     "hint": "只看这些目录 / 文件（每行一项）；留空 = 整个仓库"},
    {"key": "toolchain", "label": "必需工具", "kind": "list",
     "hint": "每行一个命令名：python / node / bash / go / rg / fd / jq / curl / mysql / psql …"
             "（预检逐个确认是否就位）"},
    {"key": "prohibitions", "label": "禁止事项", "kind": "list",
     "hint": "测试期间不能做的事，每行一条——会作为硬约束写进用例设计与代码修改的指令"},
    {"key": "banned_tools", "label": "禁止调用的工具", "kind": "list",
     "hint": "命令名，如 powershell、pwsh；devflow 启动子进程前会拦截"},
    {"key": "encoding", "label": "文件编码", "kind": "select",
     "options": [(v, "自动探测" if v == ENCODING_AUTO else encoding_label(v))
                 for v in ENCODING_CHOICES],
     "hint": "项目脚本 / 配置的编码；GBK 环境必须确认——落盘按原编码写回，新文件按它写"},
    {"key": "python_exe", "label": "测试执行解释器", "kind": "str",
     "hint": "跑 pytest 用的 Python（目标项目虚拟环境里的那个）；留空 = devflow 所用的 Python"},
    {"key": "env_vars", "label": "执行环境变量", "kind": "kv",
     "hint": "每行 KEY=VALUE，测试进程启动时注入"},
    {"key": "notes", "label": "备注", "kind": "text",
     "hint": "账号、特殊操作、注意事项等（不要写密码）"},
]

_FIELD_BY_KEY: dict[str, dict[str, Any]] = {f["key"]: f for f in ENV_FIELD_SPEC}


def field_spec(dotted: str) -> dict[str, Any] | None:
    """点路径 → 字段规格；带下标的路径（databases.0.port）归到所属容器字段。"""
    spec = _FIELD_BY_KEY.get(dotted)
    if spec is not None:
        return spec
    head = dotted.split(".", 1)[0]
    return _FIELD_BY_KEY.get(head) if head != dotted else None


def empty_profile() -> dict[str, Any]:
    return copy.deepcopy(ENV_PROFILE_EMPTY)


def env_fields(profile: dict[str, Any] | None) -> list[dict[str, Any]]:
    """档案 → 门禁卡片 / CLI 的字段列表（值统一成可编辑的文本形态）。

    kvlist / kv 类字段的值是 format_kv_lines / format_env_lines 的文本形态，
    回传时由 coerce_assignment 解析回结构；自动填充的字段标 auto，提示用户核对。
    """
    prof = normalize_profile(profile)
    auto = set(prof.get(AUTO_KEY) or [])
    out: list[dict[str, Any]] = []
    for spec in ENV_FIELD_SPEC:
        raw = get_path(prof, spec["key"])
        kind = spec["kind"]
        if kind == "kvlist":
            value: Any = format_kv_lines(raw or [])
        elif kind == "kv":
            value = format_env_lines(raw or {})
        elif kind == "list":
            value = list(raw or [])
        else:
            value = str(raw or "")
        item: dict[str, Any] = {
            "key": spec["key"], "label": spec["label"], "kind": kind, "value": value,
            "hint": spec.get("hint", ""), "auto": spec["key"] in auto,
        }
        if kind == "select":
            item["options"] = [{"value": v, "label": lbl} for v, lbl in spec["options"]]
        out.append(item)
    return out


def profile_is_empty(profile: dict[str, Any] | None) -> bool:
    """档案是否有实质内容（自动填充标记不算）。"""
    if not profile:
        return True
    for key, val in profile.items():
        if key == AUTO_KEY:
            continue
        if isinstance(val, str) and val.strip():
            return False
        if isinstance(val, (list, dict)) and val:
            return False
    return True


def public_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    """去掉内部标记的档案副本（进 prompt / 导出 / 回执用）。"""
    return {k: copy.deepcopy(v) for k, v in (profile or {}).items() if k != AUTO_KEY}


# ── 点路径读写 ──────────────────────────────────────────────

def get_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in str(dotted).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def set_path(obj: Any, dotted: str, value: Any) -> None:
    """就地写入点路径（自动建 dict / list 容器；list 下标越界时先补占位）。"""
    parts = str(dotted).split(".")
    cur: Any = obj
    for i, part in enumerate(parts[:-1]):
        nxt_is_list = parts[i + 1].isdigit()
        if isinstance(cur, dict):
            nxt = cur.get(part)
            if nxt_is_list and not isinstance(nxt, list):
                nxt = [] if not isinstance(nxt, dict) else (
                    [v for v in nxt.values()] if nxt else []
                )
                cur[part] = nxt
            elif not nxt_is_list and not isinstance(nxt, dict):
                nxt = {}
                cur[part] = nxt
            cur = nxt
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            while len(cur) <= idx:
                cur.append([] if nxt_is_list else {})
            if not isinstance(cur[idx], (dict, list)):
                cur[idx] = [] if nxt_is_list else {}
            cur = cur[idx]
        else:  # pragma: no cover - 上一步已保证容器类型
            return
    leaf = parts[-1]
    if isinstance(cur, list) and leaf.isdigit():
        while len(cur) <= int(leaf):
            cur.append(None)
        cur[int(leaf)] = value
    elif isinstance(cur, dict):
        cur[leaf] = value


# ── k=v 行解析（组件 / 数据库 / 环境变量的文本编辑形态）──────

_KV_TOKEN = re.compile(r"""([\w.\-\u4e00-\u9fff]+)=("[^"]*"|'[^']*'|[^\s"']*)""")


def _unquote(v: str) -> str:
    r"""去掉包值的引号。

    引号内一律按字面取、不处理反斜杠转义——这是 Windows 路径的天下，
    D:\tomcat\logs 里的每个反斜杠都是路径本身。值里要含引号就换另一种引号包。
    """
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse_kv_lines(text: str, *, int_keys: Sequence[str] = ("port",)) -> list[dict[str, Any]]:
    r"""多行「k=v k=v」→ 对象数组；没有 k=v 的行整体当作 name。

    值含空格用引号包：log="D:\Program Files\tomcat\logs"（引号内反斜杠是字面量）。
    """
    items: list[dict[str, Any]] = []
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("-•*·").strip()
        if not line:
            continue
        pairs = _KV_TOKEN.findall(line)
        if not pairs:
            items.append({"name": line})
            continue
        item: dict[str, Any] = {}
        for key, raw_val in pairs:
            val = _unquote(raw_val)
            if key in int_keys and val.isdigit():
                val = int(val)
            item[key] = val
        items.append(item)
    return items


def format_kv_lines(items: Iterable[dict[str, Any]]) -> str:
    """对象数组 → 多行「k=v k=v」（与 parse_kv_lines 互逆）。

    含空白或以引号开头的值用引号包：优先双引号，值里已有双引号改单引号。
    """
    lines: list[str] = []
    for item in items or []:
        parts: list[str] = []
        for key, val in (item or {}).items():
            sv = "" if val is None else str(val)
            if sv == "":
                continue
            needs_quote = bool(re.search(r"\s", sv)) or sv[0] in "\"'"
            if not needs_quote:
                parts.append(f"{key}={sv}")
            elif '"' not in sv:
                parts.append(f'{key}="{sv}"')
            elif "'" not in sv:
                parts.append(f"{key}='{sv}'")
            else:  # 两种引号都有：丢掉双引号（极端情况，宁可丢引号也不丢其余内容）
                parts.append(f'{key}="{sv.replace(chr(34), "")}"')
        lines.append(" ".join(parts))
    return "\n".join(lines)


def parse_env_lines(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip():
            out[key.strip()] = _unquote(val.strip())
    return out


def format_env_lines(env: dict[str, str] | None) -> str:
    return "\n".join(f"{k}={v}" for k, v in (env or {}).items())


# ═══════════════════════════════════════════════════════════════════
# 归一 / 校验 / 赋值
# ═══════════════════════════════════════════════════════════════════

_LIST_KEYS = ("components", "databases", "toolchain", "prohibitions", "banned_tools")
_CHOICE_KEYS: dict[str, tuple[str, ...]] = {
    "platform": PLATFORMS, "access": ACCESS_MODES, "deploy_form": DEPLOY_FORMS,
    "service_type": SERVICE_TYPES, "encoding": ENCODING_CHOICES,
}
# 禁止工具的等价写法：powershell.exe / C:\...\pwsh.EXE 都归一成命令名
_TOOL_STRIP = (".exe", ".cmd", ".bat", ".com", ".ps1")


def _tool_name(raw: Any) -> str:
    name = str(raw or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in _TOOL_STRIP:
        if name.endswith(ext):
            name = name[: -len(ext)]
            break
    return name


def _normalize_banned(raw: Iterable[Any] | None) -> list[str]:
    return [n for n in (_tool_name(x) for x in (raw or [])) if n]


def normalize_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    """任意输入 → 结构完整的档案：缺的补空、字符串去空白、列表/字典保证类型。"""
    out = empty_profile()
    for key, val in (raw or {}).items():
        if key == AUTO_KEY:
            out[AUTO_KEY] = [str(x) for x in (val or [])]
            continue
        if key not in ENV_PROFILE_EMPTY:
            continue  # 未知键丢弃：档案结构只认 ENV_PROFILE_EMPTY
        if key == "change_scope":
            scope = dict(val) if isinstance(val, dict) else {}
            paths = [str(p).strip() for p in (scope.get("paths") or []) if str(p).strip()]
            out["change_scope"] = {
                **{k: str(scope.get(k) or "").strip()
                   for k in ("repo", "branch", "base_ref", "head_ref")},
                "paths": paths,
            }
            if not any(out["change_scope"].values()):
                out["change_scope"] = {}
            continue
        if key == "env_vars":
            env = val if isinstance(val, dict) else {}
            out["env_vars"] = {str(k): ("" if v is None else str(v)) for k, v in env.items()}
            continue
        if key in _LIST_KEYS:
            if not isinstance(val, (list, tuple)):
                val = [val]
            if key in ("components", "databases"):
                out[key] = [dict(v) for v in val if isinstance(v, dict)]
            else:
                out[key] = [str(v).strip() for v in val if str(v).strip()]
            continue
        out[key] = str(val or "").strip()
    if out.get("encoding"):
        enc = normalize_encoding_name(out["encoding"])
        out["encoding"] = (
            ENCODING_AUTO if out["encoding"].lower() == ENCODING_AUTO else (enc or out["encoding"])
        )
    out["banned_tools"] = sorted(set(_normalize_banned(out["banned_tools"])))
    if not out.get(AUTO_KEY):
        out.pop(AUTO_KEY, None)
    return out


def validate_profile(profile: dict[str, Any] | None) -> list[str]:
    """档案里的非法取值（中文提示；空 = 合法）。只校验形态，不做存在性检查（那是预检的事）。"""
    errors: list[str] = []
    prof = profile or {}
    for key, choices in _CHOICE_KEYS.items():
        val = str(prof.get(key) or "").strip()
        if val and val not in choices:
            errors.append(f"{key}: 取值应为 {' / '.join(choices)} 之一，现为 {val!r}")
    for section in ("components", "databases"):
        for i, item in enumerate(prof.get(section) or []):
            if not isinstance(item, dict):
                errors.append(f"{section}[{i}]: 应为 key=value 形式的对象")
                continue
            port = item.get("port")
            if port not in (None, "") and not (isinstance(port, int) and 0 < port < 65536):
                errors.append(f"{section}[{i}].port: 应为 1~65535 的整数，现为 {port!r}")
            if section == "databases" and item.get("charset"):
                if normalize_encoding_name(str(item["charset"])) is None:
                    errors.append(
                        f"databases[{i}].charset: 未知的字符集名 {item['charset']!r}"
                    )
    return errors


def coerce_assignment(dotted: str, raw: Any) -> Any:
    """把 CLI / 聊天里的裸值按字段类型转换：list 按行切、kvlist / kv 解析、select 归一。"""
    spec = field_spec(dotted)
    kind = (spec or {}).get("kind", "str")
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    if kind == "list":
        if not text:
            return []
        if text.startswith("["):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass
        return [ln.strip() for ln in re.split(r"[\n;]", text) if ln.strip()]
    if kind == "kvlist":
        return parse_kv_lines(text) if not text.startswith("[") else json.loads(text)
    if kind == "kv":
        return parse_env_lines(text) if not text.startswith("{") else json.loads(text)
    if kind == "select":
        if (dotted in ("platform", "access", "deploy_form", "service_type")
                and text and text not in _CHOICE_KEYS[dotted]):
            # 允许写中文标签（如「桌面应用」）
            for value, label in (spec or {}).get("options", []):
                if text == label:
                    return value
    if kind == "int":
        return int(text)
    return raw


def apply_env_fields(profile: dict[str, Any] | None, fields: dict[str, Any]) -> dict[str, Any]:
    """把点路径赋值合并进档案（深拷贝）：用户亲手改的字段移出自动填充标记。"""
    out = normalize_profile(profile)
    for dotted, raw in (fields or {}).items():
        key = str(dotted).strip()
        if not key or key == AUTO_KEY:
            continue
        try:
            value = coerce_assignment(key, raw)
        except (ValueError, json.JSONDecodeError):
            value = raw
        set_path(out, key, value)
        out[AUTO_KEY] = [p for p in (out.get(AUTO_KEY) or []) if p != key]
    return normalize_profile(out)


def apply_env_assignments(profile: dict[str, Any] | None, assignments: Iterable[str]) -> dict[str, Any]:
    """CLI --set-env 'key=value' 列表（值优先按 JSON 字面量解析，失败按原文）。"""
    fields: dict[str, Any] = {}
    for kv in assignments or []:
        if "=" not in kv:
            raise ValueError(f"--set-env 格式应为 key=value，got: {kv!r}")
        key, _, raw = kv.partition("=")
        key = key.strip()
        if not key:
            raise ValueError(f"--set-env key 不能为空: {kv!r}")
        try:
            fields[key] = json.loads(raw.strip())
        except (json.JSONDecodeError, ValueError):
            fields[key] = raw.strip()
    return apply_env_fields(profile, fields)


def profile_fingerprint(profile: dict[str, Any] | None, requirement: dict[str, Any] | None = None) -> str:
    """档案 + 项目根的指纹（预检结果缓存键）。

    按归一后的档案算：自动填充的种子档案与补齐空字段的归一档案必须得到同一个指纹，
    否则缓存永远对不上；内部标记不参与。
    """
    payload = json.dumps(
        [public_profile(normalize_profile(profile)), str((requirement or {}).get("project_root") or "")],
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


# ═══════════════════════════════════════════════════════════════════
# 自动填充（种子）：能确定的先填，标「自动探测」等门禁确认
# ═══════════════════════════════════════════════════════════════════


def detect_stack(root: str | Path | None) -> list[str]:
    """按特征文件识别项目技术栈（只读顶层与常见位置；给部署形态/服务类型做建议）。"""
    if not root or not Path(root).is_dir():
        return []
    base = Path(root)

    def has(rel: str) -> bool:
        return (base / rel).exists()

    stack: list[str] = []
    if has("pom.xml") or has("build.gradle") or has("build.gradle.kts"):
        stack.append("java")
    if has("src/main/webapp/WEB-INF") or has("WebContent/WEB-INF") or has("WEB-INF/web.xml"):
        stack.append("webapp")
    if has("Dockerfile") or has("docker-compose.yml") or has("compose.yaml"):
        stack.append("docker")
    if has("pyproject.toml") or has("requirements.txt") or has("setup.py") or has("setup.cfg"):
        stack.append("python")
    if has("package.json"):
        stack.append("node")
    if has("go.mod"):
        stack.append("go")
    if any(base.glob("*.sln")) or any(base.glob("*.csproj")):
        stack.append("dotnet")
    if has("CMakeLists.txt") or has("Makefile"):
        stack.append("c-cpp")
    return stack


def seed_profile(requirement: dict[str, Any] | None) -> dict[str, Any] | None:
    """代码模式下按已知信息自动填充档案；仅需求模式没有可执行对象，返回 None。

    只填「机器能确定」的：平台与连接（= devflow 所在机器，测试默认在本机跑）、
    仓库（= project_root）、技术栈能明确对应的部署形态。其余留给门禁上的人。
    """
    from .schemas import has_project_code

    req = requirement or {}
    if not has_project_code(req):
        return None
    prof = empty_profile()
    auto: list[str] = []
    prof["platform"] = local_platform_id()
    prof["access"] = "local"
    auto += ["platform", "access"]
    root = str(req.get("project_root") or "").strip()
    if root:
        prof["change_scope"] = {"repo": root}
        auto.append("change_scope.repo")
        stack = detect_stack(root)
        if "webapp" in stack:
            prof["deploy_form"], prof["service_type"] = "web_service", "tomcat"
        elif "java" in stack:
            prof["deploy_form"], prof["service_type"] = "background_service", "jar"
        elif "docker" in stack:
            prof["service_type"] = "docker"
        if prof["deploy_form"] or prof["service_type"]:
            auto += [k for k in ("deploy_form", "service_type") if prof[k]]
    prof[AUTO_KEY] = auto
    return prof


# ═══════════════════════════════════════════════════════════════════
# 自动化模式：部署形态 → 测试怎么生成、怎么执行
# ═══════════════════════════════════════════════════════════════════

MODE_MANUAL = "manual_cases"
MODE_LOCAL_PYTEST = "local_pytest"
MODE_SCRIPT = "script_run"
MODE_SERVICE_API = "service_api"
MODE_REMOTE = "remote_exec"
MODE_DESKTOP_UI = "desktop_ui"

AUTOMATION_MODES: dict[str, dict[str, str]] = {
    MODE_MANUAL: {
        "label": "人工执行用例",
        "summary": "未提供项目代码：产出端到端测试用例，由人在测试环境执行",
        "design": "未提供项目代码：产出人工执行的端到端用例；前置条件与步骤必须引用下方真实环境信息"
                  "（地址、库名、服务名、操作方式），不要写「某环境」「某数据库」。",
    },
    MODE_LOCAL_PYTEST: {
        "label": "本机 pytest",
        "summary": "被测对象是可导入的库 / Python 模块：devflow 在项目根目录本机跑 pytest",
        "design": "被测对象是可直接导入的代码：测试用 pytest 写在项目 tests/ 下，由 devflow 在"
                  "项目根目录本机执行；用例可直接 import 被测模块，断言以返回值 / 状态为主。",
    },
    MODE_SCRIPT: {
        "label": "脚本运行",
        "summary": "被测对象是脚本 / 命令行程序：用例以子进程运行并断言退出码与输出",
        "design": "被测对象是脚本 / 命令行程序：用例以子进程方式运行（传入参、设环境变量），"
                  "断言退出码、标准输出与落盘结果；子进程必须无交互并带超时。",
    },
    MODE_SERVICE_API: {
        "label": "服务接口测试",
        "summary": "被测对象是运行中的服务：按接口（HTTP）层面设计，源码改动需重新部署才生效",
        "design": "被测对象是运行中的服务：用例以接口调用为主（pytest + requests/httpx），"
                  "验证点 = 响应内容 + 数据库 / 日志的落账结果；不要假设能直接 import 服务内部函数。"
                  "源码改动要重新部署 / 重启服务后才生效，用例的前置条件必须写明所需的服务版本。",
    },
    MODE_REMOTE: {
        "label": "远程环境（本机不能代跑）",
        "summary": "测试要在目标环境执行：只产出可带过去执行的用例与脚本，不自动执行",
        "design": "测试需要在目标环境执行，devflow 不能在本机代跑：用例与脚本要写成能拿到目标机"
                  "直接执行的形态（目标机路径、无交互、注意目标机编码），执行结果由人回填。",
    },
    MODE_DESKTOP_UI: {
        "label": "界面自动化（仅产出用例）",
        "summary": "被测对象是桌面 / 移动应用：本轮只产出人工可执行的用例，不自动执行",
        "design": "被测对象是桌面 / 移动应用：UI 自动化需要专门框架，本轮只产出人工可执行的用例，"
                  "步骤写清入口、控件路径与可观察的预期结果。",
    },
}

# 服务类型里「明确是部署运行的服务」的那些
_DEPLOYED_SERVICE_TYPES = frozenset(
    ("tomcat", "jar", "systemd", "windows_service", "iis", "nginx", "docker", "k8s", "node_pm2")
)


def is_remote(profile: dict[str, Any] | None) -> bool:
    """测试环境是否不在 devflow 所在机器上。"""
    prof = profile or {}
    access = str(prof.get("access") or "").strip()
    if access and access != "local":
        return True
    target = str(prof.get("platform") or "").strip()
    return bool(target) and target != "unknown" and target != local_platform_id()


def derive_automation_mode(
    profile: dict[str, Any] | None, *, has_code: bool, stack: Sequence[str] = (),
) -> str:
    """部署形态 + 服务类型 + 技术栈 → 自动化模式（测试怎么生成、怎么执行）。"""
    if not has_code:
        return MODE_MANUAL
    prof = profile or {}
    if is_remote(prof):
        return MODE_REMOTE
    deploy = str(prof.get("deploy_form") or "").strip()
    stype = str(prof.get("service_type") or "").strip()
    if deploy in ("script", "cli") or stype == "script":
        return MODE_SCRIPT
    python_project = "python" in stack
    if stype in _DEPLOYED_SERVICE_TYPES or (deploy == "web_service" and not python_project):
        return MODE_SERVICE_API
    if deploy in ("desktop_app", "mobile_app"):
        return MODE_DESKTOP_UI
    return MODE_LOCAL_PYTEST


def service_endpoints(profile: dict[str, Any] | None) -> list[str]:
    """组件里声明的服务访问地址（base_url / health_url）。"""
    out: list[str] = []
    for comp in (profile or {}).get("components") or []:
        for key in ("base_url", "health_url"):
            url = str((comp or {}).get(key) or "").strip()
            if url and url not in out:
                out.append(url)
    return out


def mode_executability(mode: str, profile: dict[str, Any] | None) -> tuple[bool, str]:
    """当前执行器能否在该环境下自动执行测试；不能时给出如实的原因。"""
    if mode == MODE_LOCAL_PYTEST:
        return True, "本机 pytest 执行"
    if mode == MODE_SCRIPT:
        return True, "本机以子进程运行脚本"
    if mode == MODE_SERVICE_API:
        if service_endpoints(profile):
            return True, "本机对运行中的服务发接口请求（pytest）"
        return False, "未提供服务访问地址（components 的 base_url / health_url），无法从本机调用"
    if mode == MODE_REMOTE:
        return False, "测试需要在目标环境执行，当前执行器只能在 devflow 所在机器运行"
    if mode == MODE_DESKTOP_UI:
        return False, "界面自动化需要专门的 UI 框架，当前只产出用例不自动执行"
    return False, "未提供项目代码，测试用例由人工执行"


def redeploy_note(profile: dict[str, Any] | None) -> str | None:
    """服务型部署：源码改动怎么作用到运行中的服务（没写就提示风险）。"""
    comps = [c for c in ((profile or {}).get("components") or []) if str((c or {}).get("restart") or "").strip()]
    if comps:
        return "；".join(
            f"{c.get('name') or '服务'}：{str(c['restart']).strip()}" for c in comps
        )
    return None


# ═══════════════════════════════════════════════════════════════════
# 生效口径：编码 / 换行（使用时现算，门禁上改字段立刻生效）
# ═══════════════════════════════════════════════════════════════════


def effective_encoding(
    profile: dict[str, Any] | None, detected: dict[str, Any] | None
) -> tuple[str, str]:
    """新建文件该用的编码 → (编码名, 依据 declared / detected / default)。

    档案显式声明（非 auto）优先；否则用预检探测到的项目编码；探测不出（无文本文件 /
    编码混杂）落回 UTF-8。已有文件不受这里影响——落盘一律沿用文件自身编码。
    """
    declared = str((profile or {}).get("encoding") or "").strip()
    if declared and declared != ENCODING_AUTO:
        return normalize_encoding_name(declared) or UTF8, "declared"
    found = str(((detected or {}).get("project") or {}).get("encoding") or "")
    if found in (UTF8, UTF8_SIG, GBK, CP936, GB18030):
        return found, "detected"
    return UTF8, "default"


def effective_newline(
    profile: dict[str, Any] | None, detected: dict[str, Any] | None
) -> tuple[str, str]:
    """新建文件该用的行尾 → (lf / crlf, 依据)：目标平台是 Windows 或项目以 CRLF 为主时用 CRLF。"""
    target = str((profile or {}).get("platform") or "").strip()
    if target == "windows":
        return NEWLINE_CRLF, "platform"
    found = str(((detected or {}).get("project") or {}).get("newline") or "")
    if found == NEWLINE_CRLF:
        return NEWLINE_CRLF, "detected"
    return NEWLINE_LF, "default"


def banned_tools(profile: dict[str, Any] | None) -> list[str]:
    return list(_normalize_banned((profile or {}).get("banned_tools")))


def guard_command(argv: Sequence[str] | None, profile: dict[str, Any] | None) -> str | None:
    """devflow 要启动一条命令前过这里：命中禁止工具返回该工具名，否则 None。

    只看 argv[0]（规范化为命令名，忽略大小写与 .exe 等后缀）。devflow 自身全部用
    create_subprocess_exec 直接起进程、不经 shell，这里是唯一的集中拦截点。
    """
    if not argv:
        return None
    name = _tool_name(str(argv[0]))
    return name if name and name in banned_tools(profile) else None


# ═══════════════════════════════════════════════════════════════════
# 指导文本：注入测试设计 / 代码修改 / 用例派发的 prompt
# ═══════════════════════════════════════════════════════════════════


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_env_guidance(
    profile: dict[str, Any] | None,
    *,
    preflight: dict[str, Any] | None = None,
    has_code: bool = True,
    mode: str | None = None,
) -> str:
    """档案 + 预检 → 给模型的「测试环境档案」段；没有任何环境信息时返回空串。

    这是「指导测试」的载体：模型拿到的不是泛泛的「注意环境」，而是平台、服务、
    操作方式、数据库、变更文件、编码口径、禁止事项这些可执行的事实。
    """
    prof = public_profile(profile)
    detected = (preflight or {}).get("detected") or {}
    if profile_is_empty(prof) and not detected.get("scope") and not (preflight or {}).get("mode"):
        return ""
    mode_id = mode or derive_automation_mode(
        profile, has_code=has_code, stack=detected.get("stack") or (),
    )
    spec = AUTOMATION_MODES.get(mode_id, AUTOMATION_MODES[MODE_LOCAL_PYTEST])
    executable, why = mode_executability(mode_id, profile)
    lines: list[str] = ["【测试环境档案（指导测试的执行条件，必须遵守）】"]

    # 1. 平台与连接
    platform_txt = choice_label("platform", prof.get("platform"))
    access = str(prof.get("access") or "").strip()
    conn = f"{platform_txt} · {choice_label('access', access)}" if access else platform_txt
    if str(prof.get("host") or "").strip():
        conn += f" · {prof['host'].strip()}"
    lines.append(f"- 平台与连接：{conn}")

    # 2. 部署形态 → 自动化模式
    form = str(prof.get("deploy_form") or "").strip()
    stype = str(prof.get("service_type") or "").strip()
    if form or stype:
        lines.append(
            "- 部署形态："
            + " · ".join(x for x in (
                choice_label("deploy_form", form) if form else "",
                choice_label("service_type", stype) if stype else "",
            ) if x)
        )
    lines.append(
        f"- 自动化模式：{spec['label']}——{spec['summary']}"
        + ("" if executable else f"（{why}：不自动执行，只产出用例）")
    )
    lines.append(f"- 测试设计要求：{spec['design']}")

    # 3. 组件与操作方式
    comps = [c for c in (prof.get("components") or []) if isinstance(c, dict)]
    if comps:
        lines.append("- 被测组件与操作方式：")
        for c in comps:
            facts = "；".join(
                f"{k}={v}" for k, v in c.items() if v not in (None, "") and k != "name"
            )
            lines.append(f"  · {c.get('name') or '组件'}" + (f"：{facts}" if facts else ""))
    if mode_id == MODE_SERVICE_API:
        note = redeploy_note(prof)
        lines.append(
            "  改动生效方式：" + (note + "（源码改完必须做完这一步再测）" if note else
                               "未提供服务的更新 / 重启方式——落盘的源码改动不会自动作用于运行中的服务")
        )

    # 4. 数据库
    dbs = [d for d in (prof.get("databases") or []) if isinstance(d, dict)]
    if dbs:
        lines.append("- 数据库（测试库）：")
        for d in dbs:
            facts = "；".join(
                f"{k}={v}" for k, v in d.items() if v not in (None, "") and k != "name"
            )
            lines.append(f"  · {d.get('name') or '库'}" + (f"：{facts}" if facts else ""))

    # 5. 变更范围
    scope = prof.get("change_scope") or {}
    detected_scope = detected.get("scope") or {}
    scope_parts = [
        f"{k}={scope[k]}" for k in ("repo", "branch", "base_ref", "head_ref")
        if str(scope.get(k) or "").strip()
    ]
    if scope.get("paths"):
        scope_parts.append("paths=" + "、".join(str(p) for p in scope["paths"]))
    if detected_scope.get("head"):
        scope_parts.append(f"HEAD={detected_scope['head']}")
    files = [str(f) for f in (detected_scope.get("changed_files") or [])]
    if scope_parts:
        lines.append(f"- 变更范围（本次升级涉及的代码）：{'；'.join(scope_parts)}")
    if files:
        shown = "、".join(_clip(f, 120) for f in files[:30])
        more = f"（共 {len(files)} 个，仅列前 30）" if len(files) > 30 else ""
        lines.append(f"  涉及文件：{shown}{more}")
    elif detected_scope.get("note"):
        lines.append(f"- 变更范围：{detected_scope['note']}")

    # 6. 编码
    enc, source = effective_encoding(profile, detected)
    nl, _ = effective_newline(profile, detected)
    enc_label = encoding_label(enc)
    src_label = {"declared": "档案声明", "detected": "按项目文件探测", "default": "默认"}.get(source, source)
    rule = (
        f"读写文件必须保持 {enc_label}、禁止另存为别的编码"
        if is_gbk_family(enc)
        else f"读写文件保持 {enc_label}"
    )
    if is_gbk_family(enc):
        rule += "；命令行 / 日志输出按 GBK 解码，不要当 UTF-8 读"
    eol_txt = "CRLF" if nl == NEWLINE_CRLF else "LF"
    lines.append(
        f"- 编码：{enc_label}（{src_label}）——{rule}；行尾 {eol_txt}。"
        "内容里出现该编码表示不了的字符时不要硬写，改用可表示的写法"
    )

    # 7. 禁止事项（硬约束）
    prohibitions = [str(p).strip() for p in (prof.get("prohibitions") or []) if str(p).strip()]
    banned = banned_tools(prof)
    if prohibitions or banned:
        lines.append("- 禁止事项（硬约束，不得违反）：")
        lines += [f"  · {_clip(p, 300)}" for p in prohibitions]
        if banned:
            lines.append(f"  · 禁止调用工具：{', '.join(banned)}")

    # 8. 工具链
    tools = [str(t).strip() for t in (prof.get("toolchain") or []) if str(t).strip()]
    if tools:
        missing = [
            str(c.get("id", "").rsplit(".", 1)[-1]) for c in ((preflight or {}).get("checks") or [])
            if str(c.get("id", "")).startswith("tool.") and c.get("status") in ("fail", "warn")
        ]
        line = f"- 测试所需工具：{'、'.join(tools)}"
        if missing:
            line += f"（预检未就位：{'、'.join(missing)}——用到前先确认，缺失不得假装已执行）"
        lines.append(line)

    # 9. 执行环境变量 / 备注
    env_vars = prof.get("env_vars") or {}
    if env_vars:
        lines.append("- 执行环境变量：" + "；".join(f"{k}={v}" for k, v in env_vars.items()))
    notes = str(prof.get("notes") or "").strip()
    if notes:
        lines.append(f"- 备注：{_clip(notes, 800)}")
    lines.append(
        "- 用例的前置条件与步骤必须引用上面的真实环境信息（地址 / 库名 / 服务名 / 操作方式 / 编码），"
        "不要用「某环境」「适当处理」这类占位说法。"
    )
    return "\n".join(lines)


def gate_summary(preflight: dict[str, Any] | None) -> str:
    """预检结论一句话（门禁卡片 / 通知 / 日志共用）。"""
    if not preflight or not preflight.get("ran"):
        return "未执行环境预检"
    counts = preflight.get("counts") or {}
    fails, warns = int(counts.get("fail", 0)), int(counts.get("warn", 0))
    if fails:
        return f"环境预检：{fails} 项未通过、{warns} 项警告，请处理后重新预检，或知悉风险继续"
    if warns:
        return f"环境预检：{warns} 项警告（无阻断项），请确认后继续"
    return "环境预检通过：工具、编码、变更范围均已确认"


__all__ = [
    "AUTO_KEY", "AUTOMATION_MODES", "ACCESS_MODES", "COMMON_PROHIBITIONS", "DEPLOY_FORMS",
    "ENCODING_AUTO", "ENV_FIELD_SPEC", "ENV_PROFILE_EMPTY", "MODE_DESKTOP_UI", "MODE_LOCAL_PYTEST",
    "MODE_MANUAL", "MODE_REMOTE", "MODE_SCRIPT", "MODE_SERVICE_API", "PLATFORMS", "PLATFORM_LABELS",
    "SERVICE_TYPES", "adopt_prohibition", "apply_env_assignments", "apply_env_fields",
    "banned_tools", "choice_label", "coerce_assignment", "derive_automation_mode",
    "detect_stack", "effective_encoding", "effective_newline", "empty_profile",
    "env_fields", "field_spec", "format_env_lines", "format_kv_lines", "gate_summary", "get_path",
    "guard_command", "is_remote", "local_platform_id", "mode_executability", "normalize_profile",
    "parse_env_lines", "parse_kv_lines", "profile_fingerprint", "profile_is_empty",
    "public_profile", "redeploy_note", "render_env_guidance", "seed_profile",
    "suggested_prohibitions", "validate_profile",
]
