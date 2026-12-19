# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## 1.2.0 - 2026-12-19

Initial public open-source release.

### Added

- Portable six-step `dual-agent-dev` workflow for non-Codex orchestrators, with
  independent verification adapters for Antigravity, Claude Code, Cursor,
  Windsurf, and other MCP and Agent Skills hosts.
- Python 3.9+ package with zero third-party runtime dependencies and support
  for macOS, Windows, and Linux.
- Multi-host `codex-bridge` CLI for setup, uninstall, environment diagnostics,
  telemetry status, and stdio MCP.
- MCP `notifications/progress` for synchronous calls with a client progress
  token. Progress delivery is best effort if the client disconnects.
- Optional `background=true` and `run_id` on all five MCP tools. Use the
  returned command to run `codex-bridge wait` once for the result.
- Native Antigravity and Claude Code plugin configurations and bundled
  installation assets.
- English and Simplified Chinese documentation and a cross-platform CI matrix.

### Changed

- Resolve the telemetry directory at runtime and return heartbeat and audit
  paths in tool results when the files are written. Serialize heartbeat
  updates with a cross-process file lock.
- Use language-neutral output schemas, configurable response language, and
  locally configured Codex models by default.
- Support Windows native Codex executables and npm shims, and clean up process
  trees after timeouts on Windows and POSIX.

### Removed

- Per-repository Markdown run summaries. Use the heartbeat for liveness and
  redacted audit JSON for per-run results.

### Security

- Search absolute executable directories, validate workspace paths and session
  IDs, and reject Windows batch wrappers that cannot be safely resolved.
- Redact common secret patterns and credential fields in telemetry and
  diagnostic stderr tails.
- Merge MCP configuration atomically with backups and preserve Antigravity
  audit history during upgrades and uninstall.

## 1.1.0

### Added

- Prior local Antigravity plugin baseline with the five Codex MCP tools,
  structured plan and implementation reports, and the dual-agent workflow.
