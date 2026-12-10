# Changelog

## 0.1.0

First public release. Distribution name `agent-hub-py`, import name `agent_hub`, MIT.

- One flow thread == one agent session: `open_session` / `resume_session` / `turn` /
  `respond` / `close_session`, plus async equivalents and a process-level `SessionHost`.
- ACP adapter for OpenCode: `session/new` + `session/load`, model and mode config
  options, permission requests, fs/terminal callbacks, cancel and cleanup.
- Pi adapter (CLI): `--print --mode json --session-id`, `--list-models` parsing,
  provider-qualified model arguments, provider errors surfaced as `PiError`.
- Four project-level permission modes (`plan` / `scope` / `build` / `auto`) compiled
  into each agent's native controls, with an honest enforcement level per adapter.
- Interaction broker for permission requests and agent questions, with deny/cancel
  on timeout; JSONL transcripts.
- Output directories `<output_root>/<NNN>-<slug>/` allocated once per session.
- Handoff context helper for rebuilding a session when resuming fails.

Known limits: no cross-agent failover or circuit breakers in v1; Pi permissions are
advisory except `plan` (tool allowlist); `scope` is unsupported on Pi.
