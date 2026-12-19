# Contributing

## Local development

Install uv and run the test suite from the repository root.

```sh
uv run --with pytest pytest -q
```

The automated tests and the stdio `initialize` / `tools/list` smoke check run
without Codex credentials. Use an authenticated official Codex CLI for manual
tool-call checks.

## Architecture

| Path | Responsibility |
| --- | --- |
| [`src/codex_bridge/cli.py`](src/codex_bridge/cli.py) and [`installers.py`](src/codex_bridge/installers.py) | CLI commands, host configuration, and skill installation. |
| [`src/codex_bridge/server.py`](src/codex_bridge/server.py) and [`schemas/`](src/codex_bridge/schemas/) | Stdio MCP protocol, five tools, Codex invocation, structured output, and telemetry. |
| [`src/codex_bridge/platform_utils.py`](src/codex_bridge/platform_utils.py) | Executable and data directory discovery, workspace validation, and process cleanup. |
| [`skills/dual-agent-dev/`](skills/dual-agent-dev/) | Orchestrator workflow and host adapters. |
| [`pyproject.toml`](pyproject.toml), root plugin manifests, and [`server/codex_mcp_server.py`](server/codex_mcp_server.py) | Package entry points, wheel assets, and the native plugin launcher. |
| [`tests/`](tests/) and [CI workflow](.github/workflows/ci.yml) | Regression tests, JSON validation, and installed-wheel stdio smoke checks. |

## Implementation and testing

- Keep the Python runtime standard-library-only and compatible with Python
  3.9+. Preserve macOS and Windows parity and keep Linux working.
- Add focused, parameterized cases for meaningful platform or input differences.
  Exercise CLI or protocol entry points when the behavior crosses layers.
- Invoke the official local Codex CLI, leave authentication to Codex, and keep
  sandbox and approval rules in effect. Preserve trusted executable lookup,
  Windows shim handling, and workspace and session validation.
- Redact credentials before writing telemetry or returning stderr tails.
  Preserve unrelated MCP configuration when merging and keep existing audit
  history during plugin updates and uninstall.

## Pull request checklist

- [ ] The change is scoped to the reported issue or feature.
- [ ] The full test suite passes, with a focused regression case where needed.
- [ ] Platform-specific behavior has verification evidence and the CI matrix
  passes.
- [ ] CLI, configuration, or workflow changes are reflected in both READMEs
  and the changelog where applicable.
- [ ] The diff is free of credentials, local logs, and machine-specific paths.
