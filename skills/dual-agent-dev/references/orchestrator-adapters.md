# Independent verification adapters

Use the input boundaries in Step 5 of [the skill](../SKILL.md) for each check.
Before launching verifiers, record the frozen baseline snapshot
(`git status --short`, staged and unstaged diffs, and in-scope untracked file
paths and content hashes). Start a fresh context for each verifier, enforce a
strict no-repo-edit rule, and redirect test caches, build outputs, and
scratch/repro files outside the repository (or run commands that cannot avoid
local writes against a temporary copy). After all in-flight checks finish or
are cancelled, the Orchestrator confirms the full baseline snapshot—including
untracked file hashes—is unchanged (halting sign-off without auto-resetting if
anything changed) and triages all reported findings.

| Host | White-Box Audit (Mandatory) | Black-Box Check (On-Demand) |
| --- | --- | --- |
| **Antigravity (App & `agy` CLI) — Most Recommended** | `invoke_subagent(TypeName="self")` with a strict no-repo-edit rule and scratch-only writes (runs deterministic checks, plan-vs-diff review, and scratch repros). Use `research` only for the read-only split fallback. | `invoke_subagent(TypeName="self")` with a strict no-repo-edit rule, scratch-only writes, and blind inputs (plan/interfaces and runnable entry points only). |
| **Claude Code** | Use `Agent` with `subagent_type="general-purpose"` and an explicit no-repo-edit rule (runs deterministic checks, plan-vs-diff review, and scratch repros). Use `Explore` only for the read-only split fallback. | Use `Agent` with `subagent_type="general-purpose"`. Explicitly forbid creating, editing, or deleting repo files, including generated artifacts, and pass only blind inputs. Because `general-purpose` loads `CLAUDE.md` (including `@path` imports) and Git status by default, use an isolated session or the scratch fallback when project context exposes implementation details, and disclose any isolation limit in the report. |
| **Cursor** | Use a native subagent or fresh chat with the agreed plan document(s), exact diff, verification commands, and a no-repo-edit rule. Use `codex_code_review` with the read-only split fallback when no independent execution-capable chat is available. | Use a native subagent or fresh chat with only the agreed plan/interfaces, runnable entry points, and scratch execution instructions. |
| **Windsurf / OpenCode / Cline / Roo Code / other MCP + Agent Skills hosts** | Start a native execution-capable subagent with a no-repo-edit rule when available. Otherwise use the read-only split fallback below. | Start a native subagent when available. Otherwise use the isolated scratch script below. |

## Fallbacks for read-only reviewers or hosts without subagents

- **White-Box Audit (read-only split fallback).** The Orchestrator runs the
  deterministic checks locally (inspecting `git status --short`, path
  boundaries, debug artifacts, test integrity, and independently rerunning
  mandatory tests and compile checks with recorded exit codes). Once green,
  delegate the clean-room plan-vs-diff review to a read-only subagent
  (`research` or `Explore`), a fresh `codex_code_review` call, or a fresh
  `codex_run_task(read_only=true, schema="none")` call. Supply the relevant
  scope, agreed plan document(s), exact diff, paths of in-scope additions, and
  Project Positioning (explicitly naming new files if `--uncommitted` misses
  them). Require evidence and a minimal fix for each material finding, keeping
  the implementation session out of the review to preserve context isolation.
- **Black-Box Check (when triggered without a separate or fully blind subagent).**
  Write a small scratch script from the agreed plan/interfaces and public entry
  points. Record expected results before running it. Point its working
  directory, fixtures, and runtime output at a temporary directory outside the
  repository, then invoke the real entry points and capture inputs, outputs,
  and exit codes. Review discrepancies against the plan. Disclose in the report
  when the Orchestrator ran the scratch batch or when host auto-injected
  project context limited blind isolation.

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
