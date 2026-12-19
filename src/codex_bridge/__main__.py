"""Support running the CLI with ``python -m codex_bridge``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
