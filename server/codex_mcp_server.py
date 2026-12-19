#!/usr/bin/env python3
"""Launch the MCP server bundled with this plugin."""

import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    if len(sys.argv) > 1 and sys.argv[1] in {"wait", "status", "doctor"}:
        from codex_bridge.cli import main as cli_main

        return cli_main(sys.argv[1:])

    from codex_bridge.server import main as server_main

    return server_main()


if __name__ == "__main__":
    raise SystemExit(main())
