"""Pi adapter contract tests against a fake `pi` executable.

Real pi 1.9.0 is exercised in the live smoke test; these lock the parsing and
argument rules that the live run exposed (ambiguous model, error-as-exit-0).
"""
from __future__ import annotations

import json
import os
import stat
import textwrap

import pytest

import agent_hub
from agent_hub.adapters.pi import parse_events, parse_model_table
from agent_hub.interactions import InteractionBroker

MODEL_TABLE = """provider     model                       context  max-out  thinking  images
deepseek     deepseek-flash              1M       384K     yes       yes
opencode-go  deepseek-v4.1-flash         1M       384K     yes       yes
"""


def _event(kind: str, **extra) -> str:
    return json.dumps({"type": kind, **extra}, ensure_ascii=False)


def _assistant(text: str, *, stop: str = "end_turn", error: str | None = None) -> dict:
    msg = {"role": "assistant", "content": [{"type": "text", "text": text}], "stopReason": stop}
    if error:
        msg["errorMessage"] = error
    return msg


# -- parsing ----------------------------------------------------------
def test_parse_events_takes_last_assistant_turn():
    raw = "\n".join([
        _event("session", id="s1"),
        _event("message_end", message={"role": "user", "content": "hi"}),
        _event("message_end", message=_assistant("第一段")),
        _event("turn_end", message=_assistant("最终答复"), toolResults=[]),
        _event("agent_end", messages=[_assistant("最终答复")]),
        _event("agent_settled", aborted=False),
    ])
    text, stop, error, events = parse_events(raw)
    assert text == "最终答复" and stop == "end_turn" and error is None
    assert events == []


def test_parse_events_multi_part_content():
    msg = {"role": "assistant", "content": [
        {"type": "text", "text": "ab"},
        {"type": "tool_use", "name": "read"},
        {"type": "text", "text": "cd"},
    ], "stopReason": "end_turn"}
    text, *_ = parse_events(_event("turn_end", message=msg))
    assert text == "abcd"


def test_parse_events_surfaces_provider_error():
    """pi 对 401 仍 exit 0：只能靠 stopReason=error 判定失败。"""
    raw = _event("turn_end", message=_assistant("", stop="error", error="401: api_key_expired"), toolResults=[])
    text, stop, error, _ = parse_events(raw)
    assert stop == "error" and "api_key_expired" in (error or "")


def test_parse_events_tolerates_plain_text():
    text, stop, _, _ = parse_events("就是一段普通文本")
    assert text == "就是一段普通文本" and stop == "end_turn"


def test_parse_model_table_columns():
    models = parse_model_table(MODEL_TABLE)
    assert [m.id for m in models] == ["deepseek/deepseek-flash", "opencode-go/deepseek-v4.1-flash"]
    assert models[0].description and "384K" in models[0].description


# -- argv contract ----------------------------------------------------
class _FakePi:
    """Records argv and replays a canned JSONL script."""

    def __init__(self, path, script: str) -> None:
        self.argv_log = path.parent / "argv.log"
        path.write_text(
            textwrap.dedent(f"""\
                #!/bin/sh
                echo "$@" >> "{self.argv_log}"
                cat <<'JSONL'
                {script}
                JSONL
                """),
            encoding="utf-8",
        )
        path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def _state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_STATE_DIR", str(tmp_path / "state"))
    return tmp_path


def _session(tmp_path, script: str):
    from agent_hub.adapters.pi import PiAdapter

    binary = tmp_path / "pi"
    _FakePi(binary, script)
    adapter = PiAdapter(str(binary))
    return adapter, binary


def _run(coro):
    import asyncio

    return asyncio.run(coro)


def test_model_argument_split_avoids_ambiguity(tmp_path, _state_dir):
    adapter, binary = _session(
        tmp_path,
        _event("turn_end", message=_assistant("ok"), toolResults=[]),
    )
    ref = agent_hub.open_session(
        "pi", str(tmp_path), adapter=adapter, model="deepseek/deepseek-flash"
    )
    try:
        agent_hub.turn(ref, "hi")
    finally:
        agent_hub.close_session(ref)
    argv = (tmp_path / "argv.log").read_text().splitlines()[0]
    assert "--provider deepseek --model deepseek-flash" in argv
    assert "--provider deepseek/deepseek-flash" not in argv


def test_error_stop_reason_raises(tmp_path, _state_dir):
    adapter, _ = _session(
        tmp_path,
        _event("turn_end", message=_assistant("", stop="error", error="401 invalid key"), toolResults=[]),
    )
    ref = agent_hub.open_session("pi", str(tmp_path), adapter=adapter)
    try:
        from agent_hub.adapters.pi import PiError

        with pytest.raises(PiError) as ei:
            agent_hub.turn(ref, "hi")
        assert "401" in str(ei.value)
    finally:
        agent_hub.close_session(ref)


def test_session_id_is_reused_across_turns(tmp_path, _state_dir):
    adapter, _ = _session(
        tmp_path,
        _event("turn_end", message=_assistant("ok"), toolResults=[]),
    )
    ref = agent_hub.open_session("pi", str(tmp_path), adapter=adapter)
    try:
        agent_hub.turn(ref, "one")
        agent_hub.turn(ref, "two")
        resumed = agent_hub.resume_session(ref, adapter=adapter)
        agent_hub.turn(resumed, "three")
    finally:
        agent_hub.close_session(ref)
    argv = (tmp_path / "argv.log").read_text().splitlines()
    session_ids = {line.split("--session-id ")[1].split()[0] for line in argv}
    assert session_ids == {ref.session_id}


def test_plan_mode_uses_read_only_allowlist():
    """实测：--exclude-tools 拦不住 subagent 派发，必须用 --tools 白名单。"""
    from agent_hub.permissions import PermissionPolicy, compile_mode_table
    from agent_hub.models import Enforcement

    plan = PermissionPolicy(mode="plan", project_root="/tmp")
    assert plan.pi_tools() == ["--tools", "read,glob,grep,list"]

    scope = PermissionPolicy(mode="scope", project_root="/tmp", write_roots=["/tmp/out"])
    args = scope.pi_tools()
    assert args[0] == "--tools"
    assert "bash" not in args[1] and "subagent" not in args[1]

    build = PermissionPolicy(mode="build", project_root="/tmp")
    assert build.pi_tools() == []

    table = compile_mode_table("pi")
    assert table["plan"] is Enforcement.ENFORCED
    assert table["scope"] is Enforcement.UNSUPPORTED


def test_list_models_cached_until_refresh(tmp_path):
    """模型表只在首次与 refresh 时探测，避免每次开菜单都拉起 pi。"""
    binary = tmp_path / "pi"
    counter = tmp_path / "count"
    binary.write_text(
        "#!/bin/sh\n"
        f'echo x >> "{counter}"\n'
        "cat <<'T'\n" + MODEL_TABLE + "T\n",
        encoding="utf-8",
    )
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    from agent_hub.adapters.pi import PiAdapter

    adapter = PiAdapter(str(binary))

    first = _run(adapter.list_models())
    second = _run(adapter.list_models())
    assert [m.id for m in first] == [m.id for m in second]
    assert len(counter.read_text().splitlines()) == 1

    _run(adapter.list_models(refresh=True))
    assert len(counter.read_text().splitlines()) == 2
