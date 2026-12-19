# Independent verification adapters

Use the input boundaries in Step 5 of [the skill](../SKILL.md) for each track.
Start a fresh context for each verifier and keep verification writes in scratch
space outside the repository. The Orchestrator always performs the Auditor role.

| Host | Track A — Behavioral Blind Verifier | Track B — Spec + Diff Adversarial Challenger |
| --- | --- | --- |
| **Antigravity (App & `agy` CLI) — Most Recommended** | `invoke_subagent(TypeName="self")` with a strict no-repo-edit rule and permission to run scratch tests. | `invoke_subagent(TypeName="research")` for read-only review. Use `self` with the no-repo-edit rule if a scratch repro requires execution. |
| **Claude Code** | Use `Agent` with `subagent_type="general-purpose"`. Explicitly forbid creating, editing, or deleting repo files, including generated artifacts. | Use `Agent` with `subagent_type="Explore"` for read-only review. |
| **Cursor** | Use a native subagent or fresh chat with `@DESIGN.md` (or the plan) and scratch execution instructions. | Use a native subagent or fresh chat with `@SPEC.md` and the exact diff. Use `codex_code_review` when no independent chat is available. |
| **Windsurf / OpenCode / Cline / Roo Code / other MCP + Agent Skills hosts** | Start a native subagent when available. Otherwise use the isolated scratch script below. | Start a native read-only subagent when available. Otherwise use `codex_code_review` or `codex_run_task(read_only=true, schema="none")`. |

## When the host has no subagents or fresh chat

- **Track A.** Write a small scratch script from the design and public entry
  points. Record expected results before running it. Point its working directory,
  fixtures, and runtime output at a temporary directory, then invoke the real
  entry points and capture inputs, outputs, and exit codes. Review discrepancies
  against the design. Report that the Orchestrator ran the scratch batch if a
  separate agent context was unavailable.
- **Track B.** Make a fresh `codex_code_review` call with the relevant scope,
  the spec, exact diff, paths of in-scope additions, and Project Positioning in
  `prompt`. If `--uncommitted` misses new files or cannot address the contract,
  make a fresh `codex_run_task(read_only=true, schema="none")` call with the same
  packet and explicitly name the new files to inspect. Require evidence and a
  minimal fix for each material finding. Keep the implementation session out of
  this review to preserve context isolation.

## Waiting for background Codex runs

Launch the returned `wait_command` once in the shell, or pass `wait_argv`
directly to a process launcher. Keep the supplied `--data-dir` and use the
host's completion notification or blocking terminal result. Avoid timer
polling loops.

On Windows, use `wait_command` in PowerShell and format `wait_argv` for Git Bash
(for example, Claude Code's `Bash(run_in_background=True)`) or `cmd.exe` when using either shell.

| Host | How to wait |
| --- | --- |
| **Antigravity (App & `agy` CLI)** | Run `wait_command` with `run_command(..., WaitMsBeforeAsync=500, NotificationTimeoutSeconds=900)` and end the turn to receive the completion notification. |
| **Claude Code** | Run `wait_command` with `Bash(run_in_background=True)` and wait for the completion notification. |
| **Cursor / Windsurf / OpenCode / Generic** | Run `wait_command` in a background terminal task that reports completion, or use a blocking terminal command. |

After the waiter exits, open the `audit_log_path` from its JSON output and
inspect the result before signing off.
