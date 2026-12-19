---
name: dual-agent-dev
description: >-
  Coordinate an Orchestrator and the local OpenAI Codex CLI through a serial
  six-step engineering workflow. Use when the user asks for Codex-assisted
  design or spec review, supervised milestone implementation, independent
  verification, or targeted rework through codex-bridge.
---

# Dual-Agent Development

The **Orchestrator** is the user's single point of contact. It owns design and
scope alignment, milestone sequencing, verification, and sign-off. The **Codex
Worker** uses the official local Codex CLI through the five `codex-bridge` MCP
tools to review plans, implement bounded changes, and diagnose or fix defects.

Any non-Codex coding agent that can use MCP and load Agent Skills can
orchestrate this workflow. **Antigravity App and `agy` CLI are most recommended.**
Claude Code, Cursor, Windsurf, OpenCode, Cline, Roo Code, and other MCP + Agent
Skills hosts are supported. See [orchestrator adapters](references/orchestrator-adapters.md)
for independent QA on each host.

## Working rules

- Work serially in one workspace by default. Parallel write milestones across
  worktrees require an explicit user request. The non-mutating Step 5 tracks
  may run concurrently.
- Calibrate reviews and fixes to the one-sentence Project Positioning. Require
  evidence of material problems and favor the smallest sufficient fix.
- Check `git status --short` before dispatching write work. For any uncommitted,
  staged, or untracked baseline, set `worktree=false` and
  `forbid_git_write=true`. A new worktree starts from committed content. Keep
  writes within `allowed_paths` and review the staged and unstaged diffs plus
  the in-scope untracked files. Retain the same restrictions on follow-ups.
  Enable `worktree=true` only with a clean committed baseline when the user
  wants isolated branching.
- Keep sandbox and approval policies in effect for every role and tool call.

## Tools and defaults

Use the configured review and implementation defaults. Without model overrides,
the local Codex config selects the model. Set `model` or `reasoning_effort` per
call when justified, such as using a stronger review model or higher effort to
diagnose a stalled fix. Follow the user's language or the language of the input
unless an explicit language setting applies.

| Tool | Use |
| --- | --- |
| `codex_review_plan` | Read-only evidence review. Use default `schema="plan_review"` for structured triage and `notes_markdown` for trade-offs. Use `schema="none"` for open-ended discussion. |
| `codex_run_task`, `codex_resume_task` | Use `schema="impl_report"` for milestone and fix reports. Keep status and verification in structured fields, with trade-offs in `notes_markdown`. Use read-only `codex_run_task` with `schema="none"` for fresh exploratory reviews. |
| `codex_fork_task` | Use `read_only=true, schema="none"` to compare a disputed Step 2 design choice or diagnose a difficult Step 4/6 failure using the prior session's context. Record the new `session_id` and apply any fix through `codex_resume_task` on the implementation session. Use resume directly for routine linear fixes. |
| `codex_code_review` | Optional read-only, free-form Step 5 Track B backend. Pass the review scope and focused review instructions. |

## Progress, Waiting & Session Inspection

- Report concise progress to the user at Step transitions (Steps 1–6) and
  between Step 4 milestones. Skip repetitive waiting and heartbeat updates
  during normal runs. Communicate freely when unexpected errors, blockers,
  ambiguities, or decisions arise.
- Use synchronous calls (`background=false`, the default) for short runs or
  when the MCP host resets its timeout on `notifications/progress`. For
  multi-minute reviews or implementation milestones on other hosts, use
  `background=true`. Run the returned `wait_argv` or `wait_command`, including
  `--data-dir`, once as a background shell task and let the host notify you
  when it exits. On Windows, use `wait_command` in PowerShell and format
  `wait_argv` for Git Bash (for example, Claude Code's `Bash(run_in_background=True)`)
  or `cmd.exe` when using either shell. Never use `schedule()`, shell `sleep`, or repeated
  `heartbeat.json` reads to wait. See the [host waiting instructions](references/orchestrator-adapters.md#waiting-for-background-codex-runs).
- If a synchronous call times out while `heartbeat.json` shows `running`,
  start one waiter for the existing run with `codex-bridge wait <run_id>` and
  the server's `--data-dir`. If the ID is unavailable, use `--cwd <path>` to
  match a single run. Use `background=true` for subsequent long calls on that
  host.
- After `wait` exits, always read `audit_log_path`. Inspect the full `report`
  or `review_output`, including `verdict`, `status`, `findings`, and
  `commands_run` where applicable. Exit `0` alone establishes neither
  `verdict="approve"` nor `status="completed"`. A missing or unreadable audit
  log fails checkpoint QA. Record the `session_id` for each review or milestone
  when available. Use the audit log or local Codex session traces when the user
  asks for details or when diagnosing a failure.

## Step 1 — Align design, spec, and positioning

Agree with the user on scope, interfaces, and verifiable acceptance criteria.
Capture requirements in `SPEC.md` and the approach in `DESIGN.md` or `plan.md`.
Record a one-sentence **Project Positioning** such as “This is an internal CLI
for local developer workflows.” Use it to scope all subsequent reviews.

## Step 2 — Review the plan and fact-check findings

Call `codex_review_plan` with `doc_paths`, a `focus` covering upstream callers,
schemas, protocols, installed SDK/API signatures, boundary states, legacy
regressions, and consistency between documents. Include the Project Positioning,
relevant paths, Git baseline, and exact runtime or virtual environment in
`extra_instructions`.

The Orchestrator must independently check **every finding** against the
repository and evaluate trade-offs in `notes_markdown`. Filter false positives,
already resolved issues, style nitpicks, and proposals outside the project's
positioning. Present confirmed P0 blockers and P1 issues to the user in a
concise triage table with evidence and fix options.

## Step 3 — Revise the spec and slice milestones

Resolve confirmed findings with the user, using a selective read-only fork if
a disputed design choice needs a second pass. Update the spec and design as the
source of truth. Plan 3–5 cohesive, independently verifiable serial milestones.

## Step 4 — Implement and check each milestone

Call `codex_run_task` for one milestone at a time. Supply the milestone label,
relevant spec and design sections, strict `allowed_paths`, exact
`verification_commands`, acceptance criteria, and the Git baseline flags.
Record the returned `session_id`. Check the diff and test results at each
checkpoint before dispatching the next milestone.

## Step 5 — Verify from three independent perspectives

Run all three perspectives against the same milestone baseline. All verification
is non-mutating to the repository. Use the
[host adapters and scratch fallbacks](references/orchestrator-adapters.md).

1. **Orchestrator Auditor.** Review `git status --short`, full staged and
   unstaged diffs, and in-scope untracked files. Check path boundaries, skipped
   or weakened assertions, mocks that hide real behavior, and debug artifacts.
   Rerun mandatory tests, compile checks, and isolation checks. Record actual
   exit codes independently of the worker's report.
2. **Track A — Behavioral Blind Verifier.** Start with a clean context and pass
   only the design or plan, runnable CLI/API entry points, and Project
   Positioning. Keep implementation details and development chat out of the
   input. Require 5–10 focused cases covering typical inputs, multi-step flows,
   boundaries, and graceful failures or fallbacks. Execute the cases against
   the real entry points and record expected and observed behavior. Keep every
   created file in a scratch directory outside the repository.
3. **Track B — Spec + Diff Adversarial Challenger.** Start with only the spec,
   exact diff, in-scope new file paths, and Project Positioning. Use a fresh
   read-only context. Look for realistically triggerable destructive edge
   cases, state gaps, contract violations, leaks, and regressions. Require a
   file and line, concrete trigger, and minimal fix for each material finding.
   Exclude style nitpicks and speculative hardening beyond the stated scope.

The Orchestrator independently checks each reported defect and triages the
combined evidence before deciding on sign-off or rework.

## Step 6 — Rework and sign off

Send confirmed P0/P1 issues to `codex_resume_task` on the affected milestone's
session. Include the file and line, exact repro or failing case, expected and
observed behavior, and invariants to preserve. If the cause is unclear, use a
read-only fork for diagnosis. Rerun Step 5 verification after each fix.

Allow at most **two rework rounds per issue cluster**. If the second round
fails, or the cause exposes a spec/design contradiction, stop retrying and
escalate to the user with the cause and options.

When all three perspectives pass with zero confirmed P0/P1 defects, summarize
the result, verification evidence from the Orchestrator audit and both Step 5
tracks, key `session_id` values, and any applicable manual checks.
