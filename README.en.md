[简体中文](README.md)

<img src="assets/logo.svg" alt="Codex Bridge logo" width="96">

# Codex Bridge

Use the official local OpenAI Codex CLI from your coding agent through a stdio
Model Context Protocol (MCP) bridge. The bundled `dual-agent-dev` skill gives an
Orchestrator and a Codex Worker a portable six-step workflow for planning,
implementation, independent QA, and sign-off.

Codex Bridge runs on **macOS, Windows, and Linux** with Python 3.9+ and zero
third-party Python runtime dependencies. Codex handles its own sign-in, sandbox,
and approval policies.

## Supported Orchestrators

Any non-Codex coding agent that supports MCP and Agent Skills can run the full
workflow as the Orchestrator.

| Host | Integration |
| --- | --- |
| **Antigravity (App & `agy` CLI) — most recommended** | The native plugin bundles the bridge and skill. Step 5 uses the built-in `self` subagent (with a no-repo-edit rule) for White-Box Audit and on-demand Black-Box Check, with read-only `research` available for split fallback. |
| Claude Code | Native plugin or `codex-bridge setup --agent claude-code`. Step 5 can use `general-purpose` (with a no-repo-edit rule) for White-Box Audit and on-demand Black-Box Check, with read-only `Explore` available for split fallback. |
| Cursor | `codex-bridge setup --agent cursor`. Use a subagent or a fresh chat for independent verification. |
| Windsurf | `codex-bridge setup --agent windsurf`. User scope configures MCP and installs the skill. Project scope installs the skill and prints MCP setup instructions. |
| OpenCode, Cline, Roo Code, and other MCP + Agent Skills hosts | `codex-bridge setup --agent generic` installs the skill and prints standard MCP JSON and OpenCode configuration. |

Hosts without subagents can still use the workflow via a local deterministic
gate paired with an independent read-only Codex review, plus an isolated
scratch script when Black-Box Check is triggered.
[Orchestrator adapters](skills/dual-agent-dev/references/orchestrator-adapters.md)

## Prerequisites

- On macOS or Windows, install the official OpenAI Codex CLI with
  `npm install -g @openai/codex` or use a native installer or binary for your OS.
  Run `codex` and complete sign-in before using the bridge. Linux can also use
  the npm package or official binary.
  [Official Codex installation](https://github.com/openai/codex#getting-started)
- Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (recommended)
  or use Python 3.9+ with `pipx` or `pip`. Keep the launcher on the MCP host's
  `PATH` when using a command name in its configuration.

## Installation

Install from GitHub. This release is not yet published to PyPI.

### Option 1 — Universal setup CLI (recommended on macOS and Windows)

With uv, run these commands in Terminal, Bash, or PowerShell.

```sh
uv tool install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge doctor
codex-bridge setup
```

For one-shot setup with uv, run the following.

```sh
uvx --from git+https://github.com/Darren-Zho/codex-bridge codex-bridge setup
```

Without uv, choose either `pipx` or `pip`, then run setup.

```sh
pipx install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge setup
```

```sh
pip install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge setup
```

Setup prompts for your host in an interactive terminal. In scripts, pass
`--agent` explicitly. Use `--scope project` for the current repository, add
`--project-dir` to target a different repository, or preview with `--dry-run`.
The default scope is `user`. The installer merges MCP entries and backs up
existing JSON files before replacing them.

### Option 2 — Native plugin or skill installation

**Antigravity App & `agy` CLI.** Put `uv` on `PATH` and install the bundle from
your terminal. Alternatively, use `codex-bridge setup --agent antigravity`.
[Antigravity plugin installation](https://antigravity.google/docs/skills/#managing-skills-with-plugins)

```sh
agy plugin install https://github.com/Darren-Zho/codex-bridge
```

**Claude Code.** Put `uv` on `PATH` for the native plugin launcher. Run these
commands inside Claude Code. You can use `/plugin install codex-bridge@codex-bridge`
to select this marketplace explicitly, or use
`codex-bridge setup --agent claude-code` from your terminal.
[Claude Code plugin installation](https://code.claude.com/docs/en/plugins/install)

```text
/plugin marketplace add Darren-Zho/codex-bridge
/plugin install codex-bridge
```

**Skill-only installation.** For an Agent Skills host, install the skill with
`npx` and configure MCP separately using Option 3.
[Agent Skills installer](https://github.com/vercel-labs/skills)

```sh
npx skills add Darren-Zho/codex-bridge
```

### Option 3 — Manual MCP JSON

Merge this entry into the host's MCP configuration. With a local installation,
you can use `"command": "codex-bridge-mcp"` and `"args": []` instead. The
`codex-bridge mcp` subcommand starts the same server.

```json
{
  "mcpServers": {
    "codex-bridge": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/Darren-Zho/codex-bridge", "codex-bridge-mcp"]
    }
  }
}
```

Reload or restart your host after configuring it. To start the full workflow,
ask the agent to use `dual-agent-dev` and review a design or specification in
your repository.

## MCP tools

All five tools take a `cwd` pointing to an existing project directory. The
server supports newline-delimited JSON and `Content-Length` framing over stdio.

| Tool | Use and defaults |
| --- | --- |
| `codex_review_plan` | Review `doc_paths` in read-only mode. Defaults to the structured `plan_review` schema. Use `schema="none"` for free-form review. |
| `codex_run_task` | Start a milestone with `task`, optionally supplying `allowed_paths` and `verification_commands`. Defaults to workspace-write and the `impl_report` schema. Set `read_only=true` for analysis or `schema="none"` for free-form output. Record the returned `session_id`. |
| `codex_resume_task` | Continue a `session_id` with a follow-up `prompt`. The default `impl_report` selects workspace-write, `plan_review` selects read-only, and `none` inherits the saved session policy. |
| `codex_fork_task` | Branch from a `session_id` with a new `prompt`. Defaults to `read_only=true` and `schema="none"`. The fork records its `parent_session_id`. |
| `codex_code_review` | Use read-only `codex review` for `uncommitted` changes (default), a `base` branch, or a `commit`. If you supply a `prompt`, the bridge sends it through stdin with a textual scope hint. |

### Progress and background runs

Calls are synchronous by default (`background=false`). When the client sends
`params._meta.progressToken`, the bridge emits MCP `notifications/progress`
from significant `codex exec --json` events and periodic idle updates. Hosts
that reset their timeout on progress can keep long synchronous calls open. If
progress delivery fails on disconnect, the bridge stops sending notifications
for that call and continues consuming Codex output, updating the heartbeat,
and writing the final audit record.

All five tools accept optional `background` and `run_id` arguments. A caller
can supply a `run_id` to correlate a call with its later result. With
`background=true`, the bridge validates the arguments and records the run as
`running` before returning its `run_id`, `wait_argv`, and `wait_command`. Both
wait forms include `--data-dir` with the server's resolved data directory.

For long runs on hosts with hard MCP timeouts, run the returned command once
as a background shell task and use its completion notification. The local
`codex-bridge wait` uses zero model tokens and emits only a final JSON summary.
For native plugin installs without a global bridge CLI, the returned command
can invoke `python server/codex_mcp_server.py wait`. Use the returned arguments
and paths as supplied.
[Host waiting instructions](skills/dual-agent-dev/references/orchestrator-adapters.md#waiting-for-background-codex-runs)

## Six-step dual-agent workflow

1. **Align plan and positioning.** Collaborate with the user on a concrete,
   unambiguous plan and persist it as plan document(s) without requiring fixed
   filenames (for example, `DESIGN.md` and `SPEC.md` or a plan-mode artifact).
   Define the project's purpose, target users, and use cases, then restate
   scope, external interfaces, and acceptance criteria for user confirmation
   before Step 2.
2. **Review the plan.** Ask Codex to review it in read-only mode. The
   Orchestrator verifies findings against repository evidence and presents
   confirmed P0/P1 issues to the user.
3. **Revise the plan and slice milestones.** Resolve confirmed findings with
   the user, update the plan document(s), and divide the work into small,
   independently verifiable milestones.
4. **Implement one milestone at a time.** Give Codex the allowed paths and
   verification commands. Run a lightweight Orchestrator checkpoint on
   boundaries, diff sanity, and test results before moving on. With uncommitted
   changes, use `worktree=false` and `forbid_git_write=true`.
5. **Run independent verification.** Run non-mutating checks against a frozen
   baseline: a mandatory **White-Box Audit** (verifying boundaries and test
   exit codes, then challenging plan vs. diff with targeted repros) and an
   on-demand **Black-Box Check** (blind runtime verification against public
   entry points outside the repository). The Orchestrator confirms the repo
   stays untouched and triages reported defects.
6. **Rework and sign off.** Resume the implementation session for confirmed
   P0/P1 issues and rerun Step 5 after each fix. Escalate unresolved issues
   after two rework rounds per issue cluster.

[Full workflow](skills/dual-agent-dev/SKILL.md)

## Configuration and environment variables

Set these variables in the MCP server's environment, such as the server entry's
`env` object. The bridge uses the review and implementation settings according
to the tool and mode. Each tool accepts per-call `model` and `reasoning_effort`
overrides.

| Variable | Behavior |
| --- | --- |
| `CODEX_REVIEW_MODEL` | Review model for plan review, code review, read-only forks, and `plan_review` resumes. Defaults to empty. |
| `CODEX_IMPL_MODEL` | Implementation model for task runs, write-mode forks, and resumes with `impl_report` or `none`. Defaults to empty. |
| `CODEX_REVIEW_REASONING_EFFORT`, `CODEX_IMPL_REASONING_EFFORT` | Role-specific effort. Accepts `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent` (subject to model support), or an empty string to omit the override. When unset, uses the shared default. |
| `CODEX_DEFAULT_REASONING_EFFORT` | Shared effort default. Defaults to `high` and accepts the same values. |
| `CODEX_LANGUAGE` | `auto` (default) follows the input language in bridge-generated instructions. Use `en` for English or `zh` for Chinese. Invalid values fall back to `auto`. |
| `CODEX_DISABLE_NOTIFY` | Defaults to `1` and passes `-c notify=[]` to Codex. Set `0` to omit this override. |
| `CODEX_EXTRA_CONFIG` | Extra Codex `-c key=value` overrides. Separate entries with newlines or semicolons. Use valid, non-empty entries and dotted keys where needed. Avoid trailing separators. |
| `CODEX_BRIDGE_DATA_DIR`, `PLUGIN_DATA`, `CLAUDE_PLUGIN_DATA` | Telemetry directory, in that precedence order. Blank values and unexpanded templates are skipped. Fallback is `~/.codex-bridge`. |
| `CODEX_BIN` | Explicit path to the official Codex executable. When unset, the bridge searches absolute `PATH` entries and known install locations. |

Both model defaults are empty so the bridge omits its model override and Codex
inherits the model selection from local configuration, typically
`~/.codex/config.toml`. For example, set distinct models with the setup CLI.
Choose model IDs available in your Codex installation.

```sh
codex-bridge setup --agent cursor --review-model gpt-5.4 --impl-model gpt-5.3-codex
```

This writes `CODEX_REVIEW_MODEL=gpt-5.4` and
`CODEX_IMPL_MODEL=gpt-5.3-codex` into the MCP entry's environment.

## Observability

Run `codex-bridge status` to see active and recent runs. Use the same telemetry
directory settings as your MCP server, especially when a plugin provides its
own data directory. Tools return the exact paths when the corresponding files
are written.

| File relative to the data directory | Tool result field | Contents |
| --- | --- | --- |
| `logs/heartbeat.json` | `heartbeat_path` | Active and recent run states, liveness, and last activity. |
| `logs/<stamp>_<tool>_<pid>.json` | `audit_log_path` | Redacted per-run audit record with the engineering result. |

If a synchronous call times out and the heartbeat shows `running`, use
`codex-bridge wait <run_id> --data-dir <path>` once for the existing run before
retrying. If the run ID is unknown, `wait --cwd <path>` matches a single active
or recently finished run. Supply the run ID if there are multiple matches.

After `wait` exits, read `audit_log_path` from its JSON summary for the full
`report` or `review_output`. Check `verdict`, `status`, `findings`, and
`commands_run` where applicable. Exit `0` alone does not establish engineering
success, and a missing or unreadable audit record cannot pass verification.
Record `session_id` when available so you can inspect the audit record or the
matching local Codex session on demand.

## Security and compliance

- The bridge delegates to the official local Codex CLI and leaves authentication
  to it. The bridge never reads Codex credential files or extracts tokens.
- Codex sandbox and approval policies stay in effect. The bridge never adds
  sandbox or hook-trust bypass flags. It validates session IDs and delimits
  positional IDs on resume and fork.
- Executable discovery searches absolute `PATH` directories. Project working
  directories must exist and cannot be filesystem roots or protected system
  directories.
- The bridge redacts common credential patterns and sensitive structured fields
  in audit logs, heartbeats, and returned stderr tails.
- `allowed_paths` and `forbid_git_write` instruct the worker. Codex enforces the
  sandbox, and the Orchestrator verifies the resulting diff and Git state.

## Troubleshooting

- **macOS.** Run `codex-bridge doctor` to see the resolved Codex path, command,
  version, and data directory. If a GUI host gets a different `PATH` than your
  terminal, set `CODEX_BIN` to the absolute executable path in its MCP
  environment.
- **Windows.** Run `codex-bridge doctor` from PowerShell or Bash. A native
  `codex.exe` launches directly. For a recognized npm `.cmd` shim, the bridge
  prefers a sibling `codex.exe` when present or invokes `node.exe` with the npm
  JavaScript entry point. If the shim fails, make sure `node.exe` is on an
  absolute `PATH` entry or point `CODEX_BIN` at a native `codex.exe`. Custom
  batch wrappers that cannot be resolved safely are rejected.
- **Codex is found but requests fail.** Open `codex` directly and verify you
  are signed in. The doctor's version check verifies the launch, while Codex
  handles authentication during actual use.

## License

[MIT](LICENSE)
