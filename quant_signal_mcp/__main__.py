"""Allow running the MCP server via `python -m quant_signal_mcp`."""

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
