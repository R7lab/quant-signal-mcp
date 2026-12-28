"""Unit, mocked, stdio, ephemeral HTTP, and optional live smoke tests for quant-signal-mcp."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import math
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

from quant_signal_mcp import quant_engine as qe
from quant_signal_mcp import server


def _make_synthetic_bars(
    n: int = 320,
    start_price: float = 100.0,
    drift: float = 0.0012,
    amp: float = 0.015,
) -> list[dict]:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    bars = []
    price = start_price
    for i in range(n):
        cyc = math.sin(i / 9.0) * amp + drift
        open_p = price
        close_p = max(1.0, price * (1.0 + cyc))
        high_p = max(open_p, close_p) * 1.008
        low_p = min(open_p, close_p) * 0.992
        bars.append({
            "date": (start + timedelta(days=i)).strftime("%Y-%m-%d"),
            "open": round(open_p, 4),
            "high": round(high_p, 4),
            "low": round(low_p, 4),
            "close": round(close_p, 4),
            "volume": 1_000_000.0 + (i % 7) * 50_000.0,
        })
        price = close_p
    return bars


def _fake_dataset(symbol: str, asset_class: str = "equity", drift: float = 0.0012, n: int = 320) -> dict:
    return {
        "symbol": symbol.upper(),
        "asset_class": asset_class,
        "source": "mock-source",
        "bars": _make_synthetic_bars(n=n, drift=drift),
        "annual_days": 365 if asset_class == "crypto" else 252,
        "fee_bps": 10.0 if asset_class == "crypto" else 5.0,
    }


class TestQuantEngineMath(unittest.TestCase):
    def test_symbol_classification(self) -> None:
        self.assertTrue(qe.is_crypto_symbol("BTCUSDT"))
        self.assertTrue(qe.is_crypto_symbol("eth"))
        self.assertTrue(qe.is_crypto_symbol("SOL-USDC"))
        self.assertFalse(qe.is_crypto_symbol("AAPL"))
        self.assertFalse(qe.is_crypto_symbol("SPY"))
        self.assertEqual(qe.normalize_crypto("eth"), ("ETHUSDT", "ETH-USD"))
        self.assertEqual(qe.normalize_crypto("BTC-USDC"), ("BTCUSDC", "BTC-USD"))

    def test_indicators_and_leak_free_score(self) -> None:
        bars = _make_synthetic_bars(240, drift=0.002)
        closes = [b["close"] for b in bars]
        e20 = qe.ema_series(closes, 20)
        e50 = qe.ema_series(closes, 50)
        e200 = qe.ema_series(closes, 200)
        rsis = qe.rsi_series(closes, 14)
        atrs = qe.atr_series(bars, 14)
        self.assertEqual(len(e20), len(closes))
        self.assertEqual(len(rsis), len(closes))
        self.assertEqual(len(atrs), len(closes))
        self.assertTrue(all(0.0 <= r <= 100.0 for r in rsis))
        self.assertTrue(all(a > 0.0 for a in atrs))

        # Mutating future bars after idx must NOT alter score at idx.
        idx = 180
        s1 = qe.compute_score_at(closes, e20, e50, e200, rsis, idx)
        closes_mod = list(closes)
        for j in range(idx + 1, len(closes_mod)):
            closes_mod[j] *= 0.1
        e20_m = qe.ema_series(closes_mod, 20)
        e50_m = qe.ema_series(closes_mod, 50)
        e200_m = qe.ema_series(closes_mod, 200)
        rsis_m = qe.rsi_series(closes_mod, 14)
        s2 = qe.compute_score_at(closes_mod, e20_m, e50_m, e200_m, rsis_m, idx)
        self.assertAlmostEqual(s1, s2, places=9)

    def test_perf_stats(self) -> None:
        rets = [0.01, -0.005, 0.02, -0.01, 0.015] * 20
        stats = qe._perf_stats(rets, 252)
        self.assertEqual(stats["days"], 100)
        self.assertGreater(stats["total_return_pct"], 0.0)
        self.assertGreater(stats["sharpe"], 0.0)
        self.assertLessEqual(stats["max_drawdown_pct"], 0.0)
        self.assertLessEqual(stats["cvar_95_daily_pct"], stats["var_95_daily_pct"])


class TestFetchParsers(unittest.TestCase):
    def test_yahoo_parser(self) -> None:
        bars = _make_synthetic_bars(80)
        start_ts = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp())
        payload = {
            "chart": {
                "result": [
                    {
                        "timestamp": [start_ts + i * 86400 for i in range(len(bars))],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [b["open"] for b in bars],
                                    "high": [b["high"] for b in bars],
                                    "low": [b["low"] for b in bars],
                                    "close": [b["close"] for b in bars],
                                    "volume": [b["volume"] for b in bars],
                                }
                            ]
                        },
                    }
                ]
            }
        }
        with mock.patch.object(qe, "_http_json", return_value=payload):
            ds = qe.fetch_ohlcv("AAPL", days=120)
        self.assertEqual(ds["symbol"], "AAPL")
        self.assertEqual(ds["asset_class"], "equity")
        self.assertEqual(ds["source"], "yahoo-finance")
        self.assertEqual(len(ds["bars"]), 80)

    def test_crypto_binance_fallback_to_yahoo(self) -> None:
        bars = _make_synthetic_bars(80)
        start_ts = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp())
        yahoo_payload = {
            "chart": {
                "result": [
                    {
                        "timestamp": [start_ts + i * 86400 for i in range(len(bars))],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [b["open"] for b in bars],
                                    "high": [b["high"] for b in bars],
                                    "low": [b["low"] for b in bars],
                                    "close": [b["close"] for b in bars],
                                    "volume": [b["volume"] for b in bars],
                                }
                            ]
                        },
                    }
                ]
            }
        }

        def fake_http(url: str, timeout: int = 15):
            if "binance" in url:
                raise RuntimeError("geo blocked")
            return yahoo_payload

        with mock.patch.object(qe, "_http_json", side_effect=fake_http):
            ds = qe.fetch_ohlcv("BTCUSDT", days=120)
        self.assertEqual(ds["symbol"], "BTCUSDT")
        self.assertEqual(ds["asset_class"], "crypto")
        self.assertEqual(ds["annual_days"], 365)
        self.assertEqual(len(ds["bars"]), 80)


class TestMCPToolsAndValidation(unittest.TestCase):
    def test_all_four_tools_mocked(self) -> None:
        def fake_fetch(symbol: str, days: int = 520) -> dict:
            sym = symbol.upper()
            if sym == "BADTICKER":
                raise RuntimeError("not found")
            if sym.startswith("BTC"):
                return _fake_dataset(sym, asset_class="crypto", drift=0.0025, n=320)
            if sym == "SPY":
                return _fake_dataset(sym, asset_class="equity", drift=-0.001, n=320)
            return _fake_dataset(sym, asset_class="equity", drift=0.0015, n=320)

        with mock.patch.object(qe, "fetch_ohlcv", side_effect=fake_fetch):
            # 1. quant_asset_signal
            is_err, res = server.execute_tool(
                "quant_asset_signal",
                {"symbol": "NVDA", "capital": 25000, "risk_pct": 1.5, "include_backtest": True},
            )
            self.assertFalse(is_err, res)
            self.assertEqual(res["symbol"], "NVDA")
            self.assertIn("composite_score", res)
            self.assertIn("out_of_sample_strategy", res["backtest"])

            # 2. quant_basket_scan (with partial error resilience)
            is_err, basket = server.execute_tool(
                "quant_basket_scan",
                {"symbols": ["BTCUSDT", "NVDA", "SPY", "BADTICKER"], "include_backtest": True},
            )
            self.assertFalse(is_err, basket)
            self.assertEqual(basket["count"], 3)
            self.assertEqual(len(basket["errors"]), 1)
            scores = [r["composite_score"] for r in basket["ranked"]]
            self.assertEqual(scores, sorted(scores, reverse=True))

            # 3. walkforward_backtest
            is_err, bt = server.execute_tool(
                "walkforward_backtest",
                {"symbol": "BTCUSDT", "days": 400, "train_ratio": 0.6, "target_ann_vol": 0.2, "fee_bps": 8.0},
            )
            self.assertFalse(is_err, bt)
            self.assertEqual(bt["backtest"]["fee_bps_per_turn"], 8.0)
            self.assertIn("cvar_95_daily_pct", bt["backtest"]["out_of_sample_strategy"])
            self.assertIn("out_of_sample_buy_hold", bt["backtest"])

            # 4. position_risk_sizer (with entry_price override)
            is_err, sz = server.execute_tool(
                "position_risk_sizer",
                {
                    "symbol": "AAPL",
                    "capital": 20000,
                    "risk_pct": 1.0,
                    "atr_multiplier": 2.5,
                    "max_allocation_pct": 20.0,
                    "entry_price": 150.0,
                    "include_kelly_cap": True,
                },
            )
            self.assertFalse(is_err, sz)
            self.assertEqual(sz["entry_price"], 150.0)
            self.assertLessEqual(sz["sized_notional_usd"], 4000.0 + 0.01)
            self.assertLess(sz["stop_price"], 150.0)
            self.assertGreater(sz["target_3_5r"], sz["target_2r"])

    def test_input_validation_errors(self) -> None:
        is_err, msg = server.execute_tool("unknown_tool", {})
        self.assertTrue(is_err)
        self.assertIn("Unknown tool", msg)

        is_err, msg = server.execute_tool("quant_asset_signal", {"symbol": "AAPL", "bogus": 1})
        self.assertTrue(is_err)
        self.assertIn("Unexpected argument", msg)

        is_err, msg = server.execute_tool("quant_asset_signal", {"symbol": "AAPL", "capital": True})
        self.assertTrue(is_err)
        self.assertIn("number", msg)

        is_err, msg = server.execute_tool("quant_asset_signal", {"symbol": "AAPL", "capital": float("nan")})
        self.assertTrue(is_err)
        self.assertIn("finite", msg)

        is_err, msg = server.execute_tool("walkforward_backtest", {"symbol": "AAPL", "days": True})
        self.assertTrue(is_err)
        self.assertIn("integer", msg)

        is_err, msg = server.execute_tool("quant_basket_scan", {"symbols": []})
        self.assertTrue(is_err)
        self.assertIn("empty", msg)


class TestMCPProtocolAndTransports(unittest.TestCase):
    def test_rpc_handlers(self) -> None:
        resp = server.handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            }
        )
        self.assertEqual(resp["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "quant-signal-mcp")

        self.assertIsNone(server.handle_rpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(server.handle_rpc_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"], {})

        tools_resp = server.handle_rpc_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertEqual(
            names,
            ["quant_asset_signal", "quant_basket_scan", "walkforward_backtest", "position_risk_sizer"],
        )

        self.assertEqual(server.handle_rpc_message({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})["result"], {"resources": []})
        self.assertEqual(server.handle_rpc_message({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})["result"], {"prompts": []})
        self.assertEqual(server.handle_rpc_message({"jsonrpc": "2.0", "id": 6, "method": "nope"})["error"]["code"], -32601)

    def test_stdio_subprocess_clean_framing(self) -> None:
        payload = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "quant_signal_mcp", "--stdio"],
            input=payload,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2, f"Unexpected stdout lines: {proc.stdout!r}")
        init_msg = json.loads(lines[0])
        tools_msg = json.loads(lines[1])
        self.assertEqual(init_msg["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(len(tools_msg["result"]["tools"]), 4)
        self.assertEqual(proc.stderr, "")

    def test_ephemeral_http_transport(self) -> None:
        from http.server import ThreadingHTTPServer

        sessions = server._SessionStore()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._make_http_handler(sessions))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

            # /healthz
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["tools"], 4)

            # GET /mcp -> 405
            conn.request("GET", "/mcp")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 405)

            # OPTIONS /mcp -> 204
            conn.request("OPTIONS", "/mcp")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 204)

            # POST /mcp initialize -> 200 + Mcp-Session-Id
            init_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            })
            conn.request("POST", "/mcp", body=init_req, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            init_body = json.loads(resp.read().decode("utf-8"))
            sid = resp.getheader("Mcp-Session-Id")
            self.assertEqual(resp.status, 200)
            self.assertTrue(sid)
            self.assertEqual(init_body["result"]["serverInfo"]["name"], "quant-signal-mcp")

            # POST /mcp tools/call with mocked OHLCV
            with mock.patch.object(qe, "fetch_ohlcv", return_value=_fake_dataset("SPY", "equity", drift=0.001, n=320)):
                call_req = json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "quant_asset_signal", "arguments": {"symbol": "SPY"}},
                })
                conn.request(
                    "POST",
                    "/mcp",
                    body=call_req,
                    headers={"Content-Type": "application/json", "Mcp-Session-Id": sid},
                )
                resp = conn.getresponse()
                call_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertFalse(call_body["result"]["isError"])
                parsed = json.loads(call_body["result"]["content"][0]["text"])
                self.assertEqual(parsed["symbol"], "SPY")

            # DELETE /mcp -> 204
            conn.request("DELETE", "/mcp", headers={"Mcp-Session-Id": sid})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 204)
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)


@unittest.skipUnless(os.environ.get("QUANT_SIGNAL_LIVE_TEST") == "1", "Set QUANT_SIGNAL_LIVE_TEST=1 for live network smoke test")
class TestLiveSmoke(unittest.TestCase):
    def test_live_spy_and_btcusdt(self) -> None:
        is_err, spy = server.execute_tool("quant_asset_signal", {"symbol": "SPY", "include_backtest": True})
        self.assertFalse(is_err, spy)
        self.assertGreater(spy["price"], 0)
        is_err, btc = server.execute_tool("position_risk_sizer", {"symbol": "BTCUSDT", "capital": 10000})
        self.assertFalse(is_err, btc)
        self.assertGreater(btc["market_price"], 0)


if __name__ == "__main__":
    unittest.main()
