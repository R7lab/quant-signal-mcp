# Quant Signal MCP (`quant-signal-mcp`)

Zero-API-key, pure **Python 3.10+ standard library** open-source **MCP (`2025-03-26`)** server for **Equities, ETFs & Crypto Multi-Factor Quant Signals, Leak-Free Walk-Forward Backtesting, and ATR / Quarter-Kelly Risk Sizing**.

- **Zero runtime dependencies** (stdlib only)
- **Zero API keys** (public Yahoo Finance v8 chart API & Binance spot klines with Binance US + Yahoo fallbacks)
- **Dual transport**: `--stdio` (default, zero stray stdout logs) and `--http` (Streamable HTTP with `/healthz`, `GET 405`, `DELETE 204`, `Mcp-Session-Id`)
- **Multi-arch OCI image**: `ghcr.io/r7lab/quant-signal-mcp:1.0.0` (`linux/amd64`, `linux/arm64`, non-root UID `10001`)
- **MIT Licensed** — Educational quantitative research tool, **NOT financial advice**.

## Tools (4)

| Tool | Description |
| --- | --- |
| `quant_asset_signal` | Multi-horizon momentum (`20/60/120/252d`), EMA `20/50/200` alignment, Wilder RSI-14, Bollinger `%B`, 20d Z-score, volatility regime (`LOW_VOL` / `NORMAL` / `HIGH_VOL` / `CRISIS`), `2x ATR` stop & `2R` / `3.5R` targets, quarter-Kelly risk cap, and optional OOS walk-forward stats. |
| `quant_basket_scan` | Parallel fetcher & ranker for a mixed basket of equities, ETFs, and spot crypto pairs (default: `AAPL, NVDA, SPY, BTCUSDT, ETHUSDT`) sorted by composite factor score (`-100` to `+100`). |
| `walkforward_backtest` | Leak-free (`t-1` lagged signal) volatility-targeted long/flat multi-factor walk-forward backtest with realistic fees (`5 bps` equities, `10 bps` crypto). Reports IS & OOS Return, CAGR, Ann. Vol, Sharpe, Sortino, MaxDD, Calmar, 95% daily VaR / CVaR, Win Rate, Profit Factor, and quarter-Kelly cap vs Buy & Hold. |
| `position_risk_sizer` | Computes ATR-based stop loss distance, `2R` / `3.5R` profit targets, fixed-fractional risk sizing, hard allocation cap, optional planned `entry_price` override, and OOS quarter-Kelly cap using live volatility. |

## Quick Start

### 1. Run via Docker / GHCR (stdio)

```bash
docker run -i --rm ghcr.io/r7lab/quant-signal-mcp:1.0.0
```

### 2. Run from Source (Python >= 3.10)

```bash
git clone https://github.com/R7lab/quant-signal-mcp.git
cd quant-signal-mcp
python3 -m quant_signal_mcp --stdio
```

Or install the `quant-signal-mcp` console script:

```bash
pip install .
quant-signal-mcp --stdio
```

### 3. Run as Streamable HTTP Server

```bash
python3 -m quant_signal_mcp --http --host 127.0.0.1 --port 8080
# Health check: GET http://127.0.0.1:8080/healthz
# MCP endpoint: POST http://127.0.0.1:8080/mcp (GET returns 405, DELETE returns 204)
```

### MCP Client Configuration (Claude Desktop / Cursor / Cline)

```json
{
  "mcpServers": {
    "quant-signal-mcp": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "ghcr.io/r7lab/quant-signal-mcp:1.0.0"]
    }
  }
}
```

## Methodology

1. **Multi-Factor Composite Score (`-100` to `+100`)**: `45%` multi-horizon momentum (`20/60/120d`), `40%` EMA `20/50/200` trend alignment, `15%` RSI(14) mean-reversion tilt.
2. **Signal Regimes**: `STRONG_LONG` (`>=50`), `LONG_BIAS` (`>=20`), `NEUTRAL`, `CAUTION_SHORT` (`<=-20`), `RISK_OFF` (`<=-50`).
3. **Volatility Regime**: 20-day annualized realized volatility percentile (`CRISIS >= p90`, `HIGH_VOL >= p70`, `LOW_VOL <= p25`, else `NORMAL`).
4. **No Look-Ahead Bias**: Walk-forward signals are strictly evaluated at `t-1` and applied to bar `t` returns with turnover-proportional slippage/fees.

## Related R7lab Resources

- **R7lab Crypto Intelligence Hub**: [https://r7ai.xyz/crypto](https://r7ai.xyz/crypto)
- **Hosted Remote MCP Server**: [https://r7ai.xyz/mcp](https://r7ai.xyz/mcp)
- **Equities & Crypto Multi-Factor Quant Signal & Risk CLI Pro ($9)**: [https://www.agensi.io/skills/equities-crypto-multi-factor-quant-signal-risk-cli-pro](https://www.agensi.io/skills/equities-crypto-multi-factor-quant-signal-risk-cli-pro)
- **Crypto Perps Funding, Arbitrage & Technical Scanner Pro CLI ($7)**: [https://www.agensi.io/skills/crypto-perps-funding-arbitrage-technical-scanner-pro-cli](https://www.agensi.io/skills/crypto-perps-funding-arbitrage-technical-scanner-pro-cli)

## Development & Tests

```bash
python3 -m compileall -q quant_signal_mcp tests
python3 -m unittest discover -s tests -v
QUANT_SIGNAL_LIVE_TEST=1 python3 -m unittest tests.test_server.TestLiveSmoke -v
```

## Disclaimer

This software is provided for **educational and quantitative research purposes only**. It is **not** financial advice, investment advisory, or automated trading execution. Public market data endpoints may throttle, lag, or change without notice.
