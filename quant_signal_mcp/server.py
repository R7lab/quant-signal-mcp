#!/usr/bin/env python3
"""Standalone pure-stdlib MCP 2025-03-26 server for Equities & Crypto Quant Signals, Backtests & Risk Sizing.

Supports both transports:
- stdio (default, or `--stdio`): Claude Desktop, Cursor, Windsurf, Cline, etc.
  Zero stray stdout logs; all diagnostics go strictly to stderr.
- Streamable HTTP (`--http --port 8080`): JSON-RPC 2.0 over POST /mcp (or POST /).
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import sys
import threading
from typing import Any
import uuid

from . import __version__
from . import quant_engine

SERVER_NAME = "quant-signal-mcp"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
MAX_HTTP_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB

_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "quant_asset_signal",
        "title": "Single-Asset Multi-Factor Quant Signal & Risk Plan",
        "description": (
            "Analyze any stock, ETF, index (Yahoo Finance), or spot crypto pair (Binance with "
            "Binance US & Yahoo fallback) with zero API keys. Returns multi-horizon momentum "
            "(20/60/120/252d), EMA 20/50/200 trend alignment, Wilder RSI-14, Bollinger %B, 20d "
            "Z-score, volatility regime (LOW_VOL/NORMAL/HIGH_VOL/CRISIS), ATR-14 stop/target plan, "
            "quarter-Kelly risk cap, and optional out-of-sample walk-forward backtest stats."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "description": "Ticker or crypto pair (e.g. 'AAPL', 'NVDA', 'SPY', 'BTCUSDT', 'ETH').",
                },
                "capital": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 1000000000,
                    "default": 10000,
                    "description": "Reference portfolio capital in USD.",
                },
                "risk_pct": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 10,
                    "default": 1.0,
                    "description": "Risk budget per trade as a percentage of capital.",
                },
                "include_backtest": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include out-of-sample walk-forward backtest and quarter-Kelly cap.",
                },
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "quant_basket_scan",
        "title": "Multi-Asset Equities & Crypto Basket Scanner",
        "description": (
            "Fetch and rank a mixed basket of equities, ETFs, and spot crypto pairs in parallel "
            "by composite multi-factor signal score (-100 to +100), volatility regime, RSI-14, "
            "ATR stop distance, quarter-Kelly risk cap, and out-of-sample Sharpe / Max Drawdown."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 20,
                    "default": list(quant_engine.DEFAULT_BASKET),
                    "description": "List of tickers and/or crypto pairs to scan (default: AAPL, NVDA, SPY, BTCUSDT, ETHUSDT).",
                },
                "capital": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 1000000000,
                    "default": 10000,
                    "description": "Reference portfolio capital in USD.",
                },
                "risk_pct": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 10,
                    "default": 1.0,
                    "description": "Risk budget per trade as a percentage of capital.",
                },
                "include_backtest": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include OOS walk-forward Sharpe and Max Drawdown columns.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "walkforward_backtest",
        "title": "Out-of-Sample Walk-Forward Strategy Backtest",
        "description": (
            "Run a leak-free (signal strictly lagged t-1) volatility-targeted long/flat multi-factor "
            "walk-forward backtest with realistic transaction fees vs Buy & Hold. Reports in-sample "
            "and out-of-sample Total Return, CAGR, Ann. Volatility, Sharpe, Sortino, Max Drawdown, "
            "Calmar, daily 95% VaR & CVaR, Win Rate, Profit Factor, and quarter-Kelly cap."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "description": "Ticker or crypto pair (e.g. 'NVDA', 'SPY', 'BTCUSDT').",
                },
                "days": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 1000,
                    "default": 730,
                    "description": "Lookback calendar/bar window (200-1000).",
                },
                "train_ratio": {
                    "type": "number",
                    "minimum": 0.3,
                    "maximum": 0.85,
                    "default": 0.6,
                    "description": "Fraction of history used as in-sample window (remainder is OOS).",
                },
                "target_ann_vol": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 0.8,
                    "default": 0.15,
                    "description": "Target annualized portfolio volatility as decimal (e.g. 0.15 = 15%).",
                },
                "fee_bps": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "Optional fee/slippage per unit turnover in bps (default: 5 equities, 10 crypto).",
                },
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "position_risk_sizer",
        "title": "ATR Stop & Fractional Kelly Position Sizer",
        "description": (
            "Compute ATR-based stop loss distance, 2R and 3.5R profit targets, fixed-fractional "
            "position size, max-allocation cap, and optional OOS quarter-Kelly risk cap for any "
            "stock, ETF, or crypto pair using live public OHLCV volatility."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "description": "Ticker or crypto pair (e.g. 'AAPL', 'BTCUSDT').",
                },
                "capital": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 1000000000,
                    "default": 10000,
                    "description": "Account capital in USD.",
                },
                "risk_pct": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 10,
                    "default": 1.0,
                    "description": "Max risk per trade as a percentage of capital.",
                },
                "atr_multiplier": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 6.0,
                    "default": 2.0,
                    "description": "ATR(14) stop distance multiplier.",
                },
                "max_allocation_pct": {
                    "type": "number",
                    "minimum": 1.0,
                    "maximum": 100.0,
                    "default": 25.0,
                    "description": "Hard position notional cap as a percentage of capital.",
                },
                "entry_price": {
                    "type": "number",
                    "minimum": 0.000001,
                    "maximum": 100000000,
                    "description": "Optional planned entry price override (defaults to latest close).",
                },
                "include_kelly_cap": {
                    "type": "boolean",
                    "default": True,
                    "description": "Apply OOS quarter-Kelly allocation cap if history permits.",
                },
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
]

_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {t["name"]: t["inputSchema"] for t in TOOLS}


def _check_unexpected_args(tool_name: str, args: dict[str, Any]) -> None:
    allowed = set(_TOOL_SCHEMAS[tool_name]["properties"].keys())
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise ValueError(f"Unexpected argument(s) for {tool_name}: {', '.join(extra)}")


def _as_number(val: Any, name: str, *, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a number.")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be a finite number.")
    if fval < lo or fval > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}.")
    return fval


def _as_int(val: Any, name: str, *, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer.")
    if val < lo or val > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}.")
    return val


def _as_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a boolean.")
    return val


def _as_symbol(val: Any) -> str:
    if not isinstance(val, str) or not val.strip():
        raise ValueError("symbol must be a non-empty string.")
    if len(val.strip()) > 24:
        raise ValueError("symbol must be at most 24 characters.")
    return val.strip()


def _as_str_list(val: Any, name: str, *, max_items: int) -> list[str]:
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise ValueError(f"{name} must be an array of strings.")
    if len(val) > max_items:
        raise ValueError(f"{name} must contain at most {max_items} items.")
    return val


def execute_tool(name: str, arguments: Any) -> tuple[bool, Any]:
    """Execute one MCP tool call. Returns (is_error, result_or_message)."""
    if name not in _TOOL_SCHEMAS:
        return True, f"Unknown tool: {name!r}"
    args = {} if arguments is None else arguments
    if not isinstance(args, dict):
        return True, "Tool arguments must be a JSON object."

    try:
        _check_unexpected_args(name, args)

        if name == "quant_asset_signal":
            symbol = _as_symbol(args.get("symbol"))
            capital = _as_number(args.get("capital", 10000.0), "capital", lo=1, hi=1e9)
            risk_pct = _as_number(args.get("risk_pct", 1.0), "risk_pct", lo=0.05, hi=10.0)
            include_bt = _as_bool(args.get("include_backtest", True), "include_backtest")
            res = quant_engine.analyze_asset(
                symbol,
                capital=capital,
                risk_pct=risk_pct,
                do_backtest=include_bt,
            )
            return False, res

        if name == "quant_basket_scan":
            symbols = args.get("symbols", list(quant_engine.DEFAULT_BASKET))
            symbols = _as_str_list(symbols, "symbols", max_items=20)
            if not symbols:
                raise ValueError("symbols must not be empty.")
            capital = _as_number(args.get("capital", 10000.0), "capital", lo=1, hi=1e9)
            risk_pct = _as_number(args.get("risk_pct", 1.0), "risk_pct", lo=0.05, hi=10.0)
            include_bt = _as_bool(args.get("include_backtest", True), "include_backtest")
            res = quant_engine.scan_basket(
                symbols=symbols,
                capital=capital,
                risk_pct=risk_pct,
                do_backtest=include_bt,
            )
            return False, res

        if name == "walkforward_backtest":
            symbol = _as_symbol(args.get("symbol"))
            days = _as_int(args.get("days", 730), "days", lo=200, hi=1000)
            train_ratio = _as_number(args.get("train_ratio", 0.6), "train_ratio", lo=0.3, hi=0.85)
            target_ann_vol = _as_number(args.get("target_ann_vol", 0.15), "target_ann_vol", lo=0.05, hi=0.8)
            fee_raw = args.get("fee_bps")
            fee_bps = None if fee_raw is None else _as_number(fee_raw, "fee_bps", lo=0.0, hi=100.0)
            res = quant_engine.run_walkforward_backtest(
                symbol,
                days=days,
                train_ratio=train_ratio,
                target_ann_vol=target_ann_vol,
                fee_bps=fee_bps,
            )
            return False, res

        if name == "position_risk_sizer":
            symbol = _as_symbol(args.get("symbol"))
            capital = _as_number(args.get("capital", 10000.0), "capital", lo=1, hi=1e9)
            risk_pct = _as_number(args.get("risk_pct", 1.0), "risk_pct", lo=0.05, hi=10.0)
            atr_mult = _as_number(args.get("atr_multiplier", 2.0), "atr_multiplier", lo=0.5, hi=6.0)
            max_alloc = _as_number(args.get("max_allocation_pct", 25.0), "max_allocation_pct", lo=1.0, hi=100.0)
            entry_raw = args.get("entry_price")
            entry_price = None if entry_raw is None else _as_number(entry_raw, "entry_price", lo=1e-6, hi=1e8)
            include_kelly = _as_bool(args.get("include_kelly_cap", True), "include_kelly_cap")
            res = quant_engine.size_position_risk(
                symbol,
                capital=capital,
                risk_pct=risk_pct,
                atr_multiplier=atr_mult,
                max_allocation_pct=max_alloc,
                entry_price=entry_price,
                include_kelly_cap=include_kelly,
            )
            return False, res

        return True, f"Unhandled tool: {name!r}"
    except ValueError as exc:
        return True, f"Invalid input: {exc}"
    except Exception as exc:
        return True, f"Tool execution error ({type(exc).__name__}): {exc}"


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any | None = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def handle_rpc_message(msg: Any) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request or notification. Returns None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object.")

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(msg.get("id"), -32600, "Invalid Request: missing or invalid 'method'.")

    is_notification = "id" not in msg
    req_id = msg.get("id")
    params = msg.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        if is_notification:
            return None
        return _jsonrpc_error(req_id, -32602, "Invalid params: expected object.")

    if method.startswith("notifications/"):
        return None
    if is_notification:
        return None

    if method == "initialize":
        requested_ver = params.get("protocolVersion")
        proto = requested_ver if requested_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": __version__,
                },
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOLS})

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(req_id, -32602, "Invalid params: missing tool 'name'.")
        if tool_name not in _TOOL_SCHEMAS:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name!r}")
        tool_args = params.get("arguments", {})
        is_error, payload = execute_tool(tool_name, tool_args)
        text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        )

    if method in ("resources/list", "resources/templates/list"):
        key = "resources" if method == "resources/list" else "resourceTemplates"
        return _jsonrpc_result(req_id, {key: []})

    if method == "prompts/list":
        return _jsonrpc_result(req_id, {"prompts": []})

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method!r}")


def run_stdio() -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""
    stdout = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            err = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
            stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
            stdout.flush()
            continue

        if isinstance(parsed, list):
            if not parsed:
                err = _jsonrpc_error(None, -32600, "Invalid Request: empty batch.")
                stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
                stdout.flush()
                continue
            responses = []
            for item in parsed:
                resp = handle_rpc_message(item)
                if resp is not None:
                    responses.append(resp)
            if responses:
                stdout.write(json.dumps(responses, separators=(",", ":")) + "\n")
                stdout.flush()
        else:
            resp = handle_rpc_message(parsed)
            if resp is not None:
                stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
                stdout.flush()
    return 0


class _SessionStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: set[str] = set()

    def create(self) -> str:
        sid = uuid.uuid4().hex
        with self._lock:
            if len(self._sessions) > 4096:
                self._sessions.clear()
            self._sessions.add(sid)
        return sid

    def delete(self, sid: str) -> None:
        with self._lock:
            self._sessions.discard(sid)


def _make_http_handler(sessions: _SessionStore) -> type[BaseHTTPRequestHandler]:
    class MCPHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[{SERVER_NAME}] {self.address_string()} - {format % args}\n")

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version",
            )
            self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

        def _send_json(self, status: int, body: Any, *, session_id: str | None = None) -> None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if session_id:
                self.send_header("Mcp-Session-Id", session_id)
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(data)

        def _send_empty(self, status: int, *, allow: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if allow:
                self.send_header("Allow", allow)
            self._send_cors_headers()
            self.end_headers()

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send_empty(204)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/healthz", "/health"):
                self._send_json(
                    200,
                    {"status": "ok", "server": SERVER_NAME, "version": __version__, "tools": len(TOOLS)},
                )
                return
            if path == "/":
                self._send_json(
                    200,
                    {
                        "name": SERVER_NAME,
                        "version": __version__,
                        "protocol": DEFAULT_PROTOCOL_VERSION,
                        "transport": "streamable-http",
                        "endpoint": "/mcp",
                        "tools": [t["name"] for t in TOOLS],
                    },
                )
                return
            if path == "/mcp":
                self._send_empty(405, allow="POST, DELETE, OPTIONS")
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path not in ("/mcp", "/"):
                self._send_json(404, {"error": "Not found"})
                return
            sid = self.headers.get("Mcp-Session-Id")
            if sid:
                sessions.delete(sid)
            self._send_empty(204)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path not in ("/mcp", "/"):
                self._send_json(404, {"error": "Not found"})
                return

            cl_raw = self.headers.get("Content-Length")
            try:
                content_length = int(cl_raw) if cl_raw is not None else 0
            except ValueError:
                self._send_json(400, _jsonrpc_error(None, -32700, "Invalid Content-Length header."))
                return
            if content_length < 0 or content_length > MAX_HTTP_BODY_BYTES:
                self._send_json(413, _jsonrpc_error(None, -32600, "Request body exceeds 1 MiB limit."))
                return

            raw_body = self.rfile.read(content_length) if content_length > 0 else b""
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, _jsonrpc_error(None, -32700, f"Parse error: {exc}"))
                return

            sid = self.headers.get("Mcp-Session-Id")
            if isinstance(parsed, list):
                if not parsed:
                    self._send_json(400, _jsonrpc_error(None, -32600, "Invalid Request: empty batch."))
                    return
                responses = []
                for item in parsed:
                    if isinstance(item, dict) and item.get("method") == "initialize" and not sid:
                        sid = sessions.create()
                    resp = handle_rpc_message(item)
                    if resp is not None:
                        responses.append(resp)
                if not responses:
                    self._send_empty(202)
                else:
                    self._send_json(200, responses, session_id=sid)
                return

            if isinstance(parsed, dict) and parsed.get("method") == "initialize" and not sid:
                sid = sessions.create()
            resp = handle_rpc_message(parsed)
            if resp is None:
                self._send_empty(202)
            else:
                self._send_json(200, resp, session_id=sid)

    return MCPHTTPHandler


def run_http(host: str, port: int) -> int:
    sessions = _SessionStore()
    server = ThreadingHTTPServer((host, port), _make_http_handler(sessions))
    sys.stderr.write(
        f"[{SERVER_NAME}] v{__version__} listening on http://{host}:{port}/mcp "
        f"(Streamable HTTP, MCP {DEFAULT_PROTOCOL_VERSION})\n"
    )
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-signal-mcp",
        description=(
            "Zero-API-key open-source Equities & Crypto Multi-Factor Quant Signal, "
            "Walk-Forward Backtest & Risk Sizing MCP server (pure Python stdlib)."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stdio", action="store_true", help="Run over stdio transport (default).")
    mode.add_argument("--http", action="store_true", help="Run over Streamable HTTP transport.")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8080, help="HTTP bind port (default: 8080).")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.http:
        return run_http(args.host, args.port)
    return run_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
