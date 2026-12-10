# agent-hub-py

ACP-first long-session agent library. One flow thread == one agent session.

## Install

```bash
pip install agent-hub-py
```

## Use

```python
from agent_hub import open_session, turn, respond, close_session

session = open_session(
    agent="opencode",              # or "pi"
    cwd="/path/to/project",
    permission_mode="scope",       # plan | scope | build | auto
    output_root="output",
    requirement_title="登录校验补测试",
)
try:
    result = turn(session, "为本需求生成测试设计", on_event=print)
    print(result.text)
finally:
    close_session(session)
```

`turn` blocks. Inside an asyncio program use `aopen_session` / `aturn` instead.
Pending permission/question requests are exposed via the `on_interaction` callback
and answered with `respond(session, interaction_id, "allow" | "deny" | ...)`.

## Permission modes

| mode | intent | enforcement |
|---|---|---|
| `plan` | read only | agent-native (OpenCode plan agent) |
| `scope` | read uploaded docs, write output dir | agent-native where possible + client fs callbacks |
| `build` | project read/write, confirm risky ops | agent-native `ask` rules |
| `auto` | everything allowed except explicit denies | agent-native allow-all |

Enforcement differs per agent and is reported by `probe_agents()`; the library never
claims a mode is enforced when the agent cannot enforce it.

## Notes

- Credentials live in the agent itself (`opencode auth`, `~/.pi/agent/auth.json`);
  this library never stores API keys, base URLs or tokens.
- Output directories follow `<output_root>/<NNN>-<slug>/` and are allocated once per
  session.
- Transcripts are JSONL files under the session directory.

## Agent notes (verified against real CLIs)

**OpenCode (ACP, 2.5.1)**: model list comes from `session/new` `configOptions`;
apply with `set_config_option("model", …)`. `session/load` replays history.
Default build mode writes files **without** asking; per-write confirmation needs
`permission.* = "ask"` (set `AGENT_CONFIRM_WRITES=1` in DevFlow).

**Pi (1.9.0, CLI)**:
- `--model provider/model` is fuzzy-matched and can hit a same-named model from
  another provider (`ambiguous`); this library always splits it into
  `--provider P --model M`.
- `--list-models` is a fixed-width table (provider, model, context, …), not a
  `provider/model` list.
- Provider failures (401 etc.) still **exit 0** and only appear as
  `stopReason: "error"` in the JSON events; the adapter raises `PiError` instead
  of returning an empty successful turn.
- `pi auth check` returns `ready` when credentials merely *exist*; expired keys
  still report ready. Only a trial turn proves usability.
- `--mode rpc` is documented JSONL (prompt/state/set_model + events) but exposes
  no permission/approval command, so Pi stays `advisory` for permissions.
- `--exclude-tools write,edit,bash` does **not** contain writes: the agent
  delegates to a `subagent` that keeps default tools. Use `--tools <allowlist>`;
  `plan` maps to `read,glob,grep,list` (verified: writes/exec impossible).
- `scope` (write only to the output dir) is not enforceable on Pi — there is no
  path argument — so it is reported as `unsupported` and session creation fails
  instead of silently running wider.
