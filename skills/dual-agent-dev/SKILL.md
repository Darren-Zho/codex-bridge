---
name: dual-agent-dev
description: Act as the Orchestrator in a serial six-step engineering workflow with the local OpenAI Codex CLI as the Codex Worker. Use when the user asks for Codex-assisted plan, design, or spec review, supervised milestone implementation, independent verification, or targeted rework through codex-bridge.
---

# Dual-Agent Development

As the **Orchestrator**, you are the **User**'s single point of contact. Align the plan and scope with the User, sequence milestones, triage verification findings, and give final sign-off. Use the `codex-bridge` MCP tools to invoke the local Codex CLI as the **Codex Worker** for plan reviews, bounded implementation, and defect diagnosis or repair. In Step 5, coordinate clean-room **Independent Verifiers** (a White-Box Auditor and, when triggered, a Black-Box Behavioral Verifier) isolated from the implementation session.

## Working rules

- Work serially in one workspace by default. Parallel write milestones across worktrees require an explicit user request. Non-mutating Step 5 verification checks may run concurrently.
- Scope reviews and fixes according to the Project Positioning defined in Step 1. Require evidence of material problems and favor the smallest sufficient fix.
- Check `git status --short` before dispatching write work. For any uncommitted, staged, or untracked baseline, set `worktree=false` and `forbid_git_write=true`. A new worktree starts from committed content. The Codex Worker may write only within `allowed_paths`. The Orchestrator reviews staged and unstaged diffs and in-scope untracked files. Retain these restrictions on follow-ups. Enable `worktree=true` only with a clean committed baseline when the user wants isolated branching.
- Keep sandbox and approval policies in effect for every role and tool call.

## Tools and defaults

Use the configured review and implementation defaults. Without model overrides, the local Codex config selects the model. Set `model` or `reasoning_effort` per call when justified, such as using a stronger review model or higher effort to diagnose a stalled fix. Follow the user's language or the language of the input unless an explicit language setting applies.

| Tool | Use |
| --- | --- |
| `codex_review_plan` | Request a read-only review. Use the default `schema="plan_review"` for the Codex Worker's structured findings and trade-offs in `notes_markdown`. Use `schema="none"` for open-ended discussion. |
| `codex_run_task`, `codex_resume_task` | Use `schema="impl_report"` for milestone and fix reports. Ask the Codex Worker to report status and verification in structured fields and trade-offs in `notes_markdown`. Use read-only `codex_run_task` with `schema="none"` for fresh exploratory reviews. |
| `codex_fork_task` | Use `read_only=true, schema="none"` to compare a disputed Step 2 design choice or diagnose a difficult Step 4/6 failure using the prior session's context. Record the new `session_id` and apply any fix through `codex_resume_task` on the implementation session. Use resume directly for routine linear fixes. |
| `codex_code_review` | Optional read-only, free-form fallback for Step 5 White-Box Audit's plan-vs-diff review. Pass the review scope and focused review instructions. |

## Progress, Waiting & Session Inspection

- Report concise progress to the user at Step transitions (Steps 1–6) and between Step 4 milestones. Skip repetitive waiting and heartbeat updates during normal runs. Communicate freely when unexpected errors, blockers, ambiguities, or decisions arise.
- Use synchronous calls (`background=false`, the default) for short runs or when the MCP host resets its timeout on `notifications/progress`. For multi-minute reviews or implementation milestones on other hosts, use `background=true`. Run the returned `wait_argv` or `wait_command`, including `--data-dir`, once as a background shell task. Wait for the host to report that the task has exited. On Windows, use `wait_command` in PowerShell and format `wait_argv` for Git Bash (for example, Claude Code's `Bash(run_in_background=True)`) or `cmd.exe` when using either shell. Never use `schedule()`, shell `sleep`, or repeated `heartbeat.json` reads to wait. See the [host waiting instructions](references/orchestrator-adapters.md#waiting-for-background-codex-runs).
- If a synchronous call times out while `heartbeat.json` shows `running`, start one waiter for the existing run with `codex-bridge wait <run_id>` and the server's `--data-dir`. If the ID is unavailable, use `--cwd <path>` to match a single run. Use `background=true` for subsequent long calls on that host.
- After `wait` exits, always read `audit_log_path`. Inspect the full `report` or `review_output`, including `verdict`, `status`, `findings`, and `commands_run` where applicable. Exit `0` alone establishes neither `verdict="approve"` nor `status="completed"`. A missing or unreadable audit log fails checkpoint QA. Record the `session_id` for each review or milestone when available. Use the audit log or local Codex session traces when the user asks for details or when diagnosing a failure.

## Step 1 — Align plan, interfaces, and positioning

**Actors:** User, Orchestrator

Work with the User to craft a concrete, unambiguous plan and persist it as one or more local plan documents readable by the Codex Worker (for example, `DESIGN.md` and `SPEC.md`, or a plan artifact generated in plan mode); do not require fixed filenames. Define **Project Positioning**—the project's purpose, target users, and use cases—as the scope boundary for subsequent reviews and fixes.

Before entering Step 2, concisely restate the agreed plan and goals (covering scope, external interfaces, and verifiable acceptance criteria) and confirm alignment with the User.

## Step 2 — Request a plan review and fact-check findings

**Actors:** Orchestrator, Codex Worker (read-only), User (triage)

Call `codex_review_plan` with `doc_paths` pointing to the agreed plan document(s) and a `focus` covering upstream callers, schemas, protocols, installed SDK/API signatures, boundary states, legacy regressions, and consistency across plan documents. Include the Project Positioning, relevant paths, Git baseline, and exact runtime or virtual environment in `extra_instructions`.

Independently check **every finding** from the Codex Worker against the repository and evaluate trade-offs in `notes_markdown`. Filter false positives, already resolved issues, style nitpicks, and proposals outside the project's positioning. Present confirmed P0 blockers and P1 issues to the User in a concise triage table with evidence and fix options.

## Step 3 — Revise the plan and slice milestones

**Actors:** User, Orchestrator, Codex Worker (optional read-only fork)

Resolve confirmed findings with the User, using a selective read-only fork if a disputed design choice needs a second pass. Update the agreed plan document(s) as the source of truth. Plan 3–5 cohesive, independently verifiable serial milestones (or fewer for small changes).

## Step 4 — Assign and check each milestone

**Actors:** Orchestrator, Codex Worker

Use `codex_run_task` to assign one milestone at a time to the Codex Worker. Supply the milestone label, relevant sections of the plan document(s), strict `allowed_paths`, exact `verification_commands`, acceptance criteria, and the Git baseline flags. Record the returned `session_id`.

The Codex Worker implements the changes, runs the required checks, and reports changed files, commands, and exit codes. Before dispatching the next milestone, the Orchestrator runs a lightweight checkpoint on path boundaries, diff sanity, and milestone test results.

## Step 5 — Run independent verification

**Actors:** Orchestrator (triage), Independent Auditor (White-Box), Behavioral Verifier (Black-Box, on-demand)

Before launching verification, record a frozen baseline snapshot: `git status --short`, staged and unstaged diffs, and the paths and content hashes of in-scope untracked files. Verify this baseline (the completed implementation, or per milestone when verified independently) without modifying the repository; redirect test caches, build artifacts, and repro files outside the repository (or run commands that cannot avoid local writes against a temporary copy). Keep verifiers isolated from the implementation session, development chat, and each other. Both checks may run concurrently. See [host adapters and scratch fallbacks](references/orchestrator-adapters.md).

1. **White-Box Audit (Mandatory).** Give a fresh, execution-capable subagent (with a strict no-repo-edit rule and scratch-only writes outside the repository) the agreed plan document(s), Project Positioning, `allowed_paths`, mandatory verification commands, exact staged and unstaged diffs, and in-scope new file paths. Run in two phases:
   - *Deterministic checks (fast-fail):* inspect `git status --short`, verify path boundaries, check for debug artifacts, skipped tests, weakened assertions, or mocks hiding real behavior, and independently run mandatory tests, compile/type checks, and isolation checks, recording actual exit codes. If these fail, stop the remaining White-Box review and report immediately to the Orchestrator.
   - *Adversarial plan-vs-diff review:* challenge contract violations, realistically triggerable edge cases, state gaps, leaks, and regressions, using targeted read-only commands or scratch repros when helpful to confirm findings. Require a file and line, concrete trigger, and minimal fix for each material P0/P1 finding; exclude style nitpicks and speculative hardening beyond Project Positioning.
   - *Read-only / no-subagent fallback:* when no execution-capable independent subagent is available, the Orchestrator runs the deterministic checks locally and delegates the clean-room plan-vs-diff review to a read-only reviewer.
2. **Black-Box Check (On-Demand).** Apply this precedence: (a) User override wins—always run if the User requests it and skip if the User waives it; (b) otherwise trigger when changes affect runnable external entry points (CLI commands, API/MCP/RPC endpoints, public SDK flows, UI flows, or multi-step runtime integrations) or runtime external contracts not fully proven end-to-end by White-Box Audit; (c) skip—recording a one-line rationale in the Step 6 sign-off report—only when the User did not request it and the change does not alter runtime behavior or external contracts (for example, doc/skill-only edits, non-behavioral config/schema cleanup, or pure internal refactors). When triggered, give a fresh verifier only the agreed plan/interfaces, runnable entry points, and Project Positioning (no diff, implementation code, or development chat), and check whether host auto-injected context (such as `CLAUDE.md` imports or repo rules) exposes implementation details; if full blind isolation is unavailable, use an isolated session or scratch fallback and disclose the limitation in the report. Run focused cases (typically 5–10, scaled to scope) covering typical inputs, multi-step flows, boundaries, and graceful failures against the real entry points, keeping all new files in a scratch directory outside the repository.

Before any Step 6 write or sign-off, wait for or cancel all in-flight verification checks, then compare the frozen baseline snapshot (`git status --short`, staged and unstaged diffs, and in-scope untracked file paths and content hashes). If the baseline changed, halt sign-off and report the discrepancy to the User—never auto-reset user changes. Independently fact-check every reported failure or defect against the repository and Project Positioning, distinguishing environment blockers from confirmed P0/P1 defects before deciding on sign-off or Step 6 rework.

## Step 6 — Rework and sign off

**Actors:** Orchestrator, Codex Worker, User (escalation & sign-off)

Use `codex_resume_task` in the affected milestone's implementation session to assign confirmed P0/P1 fixes to the Codex Worker. Include the file and line, exact repro or failing case, expected and observed behavior, and invariants to preserve. If the cause is unclear, use a read-only fork for diagnosis. Rerun Step 5 verification after each fix.

Allow at most **two rework rounds per issue cluster**. If the second round fails, or the cause exposes a plan contradiction, stop retrying and escalate to the User with the cause and options.

The Orchestrator signs off when all applicable Step 5 checks pass and no confirmed P0/P1 defects remain. Report the result to the User with White-Box Audit evidence, Black-Box Check evidence (or skip rationale), key `session_id` values, and any applicable manual checks.
