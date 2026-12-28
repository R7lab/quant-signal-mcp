"""Pure Python 3.10+ stdlib multi-factor quant signal, walk-forward backtest & risk sizing engine.

Zero API keys, zero pip dependencies.
Educational quantitative research tool — NOT financial advice.

Data sources (public read-only market OHLCV endpoints):
- Equities / ETFs / Indices (e.g., AAPL, NVDA, SPY): Yahoo Finance v8 chart API
- Spot Crypto (e.g., BTCUSDT, ETHUSDT, SOLUSDT): Binance public spot klines API
  (with Binance US and Yahoo Finance fallbacks)
"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime, timezone
import json
import math
import statistics
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "r7-quant-signal-mcp/1.0"
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 15

DEFAULT_BASKET = ("AAPL", "NVDA", "SPY", "BTCUSDT", "ETHUSDT")

KNOWN_CRYPTO_BASES = frozenset({
    "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT",
    "MATIC", "ARB", "OP", "SUI", "APT", "NEAR", "UNI", "AAVE", "LTC", "BCH",
})

DISCLAIMER = "Educational quantitative research only — not financial advice."


def _http_json(url: str, timeout: int = TIMEOUT) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_BYTES)
        return json.loads(raw.decode("utf-8", "replace"))


def is_crypto_symbol(sym: str) -> bool:
    s = sym.strip().upper().replace("-", "").replace("/", "")
    return s.endswith(("USDT", "USDC", "BUSD")) or s in KNOWN_CRYPTO_BASES


def normalize_crypto(sym: str) -> tuple[str, str]:
    """Return (binance_pair, yahoo_ticker)."""
    s = sym.strip().upper().replace("-", "").replace("/", "")
    for suf in ("USDT", "USDC", "BUSD"):
        if s.endswith(suf) and len(s) > len(suf):
            base = s[: -len(suf)]
            return f"{base}{suf}", f"{base}-USD"
    return f"{s}USDT", f"{s}-USD"


def _clean_symbol(symbol: str) -> str:
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("symbol must not be empty.")
    if len(sym) > 24:
        raise ValueError(f"symbol too long: {symbol!r}")
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-/^=")
    if not all(ch in allowed for ch in sym):
        raise ValueError(f"invalid characters in symbol: {symbol!r}")
    return sym


def _fetch_yahoo(symbol: str, days: int = 520) -> dict[str, Any]:
    rng = "2y" if days <= 730 else "5y"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol, safe='')}?range={rng}&interval=1d&events=div%2Csplits"
    )
    payload = _http_json(url)
    chart = payload.get("chart", {})
    results = chart.get("result") or []
    if not results:
        raise RuntimeError(f"Yahoo Finance returned no data for {symbol}: {chart.get('error')}")
    res = results[0]
    timestamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []
    bars: list[dict[str, Any]] = []
    for i, ts in enumerate(timestamps):
        c = closes[i] if i < len(closes) else None
        h = highs[i] if i < len(highs) else None
        lo = lows[i] if i < len(lows) else None
        o = opens[i] if i < len(opens) else None
        v = vols[i] if i < len(vols) else 0
        if c is None or h is None or lo is None or o is None or c <= 0:
            continue
        bars.append({
            "date": datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d"),
            "open": float(o),
            "high": float(h),
            "low": float(lo),
            "close": float(c),
            "volume": float(v or 0.0),
        })
    if len(bars) < 60:
        raise RuntimeError(f"Insufficient history for {symbol}: {len(bars)} bars")
    return {
        "symbol": symbol,
        "asset_class": "equity",
        "source": "yahoo-finance",
        "bars": bars,
        "annual_days": 252,
        "fee_bps": 5.0,
    }


def fetch_ohlcv(symbol: str, days: int = 520) -> dict[str, Any]:
    """Fetch daily OHLCV bars sorted chronologically."""
    sym_u = _clean_symbol(symbol)
    if is_crypto_symbol(sym_u):
        pair, yf_sym = normalize_crypto(sym_u)
        limit = max(120, min(1000, int(days)))
        endpoints = (
            (
                "binance",
                f"https://api.binance.com/api/v3/klines?symbol={urllib.parse.quote(pair, safe='')}&interval=1d&limit={limit}",
            ),
            (
                "binance-us",
                f"https://api.binance.us/api/v3/klines?symbol={urllib.parse.quote(pair, safe='')}&interval=1d&limit={limit}",
            ),
        )
        last_err: Exception | None = None
        for src, url in endpoints:
            try:
                rows = _http_json(url)
                if isinstance(rows, list) and len(rows) >= 60:
                    bars = [
                        {
                            "date": datetime.fromtimestamp(int(r[0]) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d"),
                            "open": float(r[1]),
                            "high": float(r[2]),
                            "low": float(r[3]),
                            "close": float(r[4]),
                            "volume": float(r[5]),
                        }
                        for r in rows
                    ]
                    return {
                        "symbol": sym_u,
                        "asset_class": "crypto",
                        "source": src,
                        "bars": bars,
                        "annual_days": 365,
                        "fee_bps": 10.0,
                    }
            except Exception as exc:
                last_err = exc
        try:
            data = _fetch_yahoo(yf_sym, days=days)
            data["symbol"] = sym_u
            data["asset_class"] = "crypto"
            data["annual_days"] = 365
            data["fee_bps"] = 10.0
            return data
        except Exception as exc:
            raise RuntimeError(
                f"Failed fetching crypto {sym_u}: {last_err}; yahoo fallback: {exc}"
            ) from exc

    return _fetch_yahoo(sym_u, days=days)


# ---------------------------------------------------------------------------
# Technical & Multi-Factor Indicators (pure math)
# ---------------------------------------------------------------------------


def ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def rsi_series(closes: list[float], period: int = 14) -> list[float]:
    if len(closes) < period + 1:
        return [50.0] * len(closes)
    gains = [0.0]
    losses = [0.0]
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    avg_g = sum(gains[1 : period + 1]) / period
    avg_l = sum(losses[1 : period + 1]) / period
    out = [50.0] * (period + 1)
    rs = (avg_g / avg_l) if avg_l > 1e-12 else 100.0
    out[-1] = 100.0 - (100.0 / (1.0 + rs)) if avg_l > 1e-12 else 100.0
    for i in range(period + 1, len(closes)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        if avg_l <= 1e-12:
            out.append(100.0)
        else:
            out.append(100.0 - (100.0 / (1.0 + avg_g / avg_l)))
    return out


def atr_series(bars: list[dict[str, Any]], period: int = 14) -> list[float]:
    if not bars:
        return []
    trs = [bars[0]["high"] - bars[0]["low"]]
    for i in range(1, len(bars)):
        prev_c = bars[i - 1]["close"]
        tr = max(
            bars[i]["high"] - bars[i]["low"],
            abs(bars[i]["high"] - prev_c),
            abs(bars[i]["low"] - prev_c),
        )
        trs.append(tr)
    out = [trs[0]]
    avg = trs[0]
    for i in range(1, len(trs)):
        if i < period:
            avg = sum(trs[: i + 1]) / (i + 1)
        else:
            avg = (avg * (period - 1) + trs[i]) / period
        out.append(avg)
    return out


def rolling_returns(closes: list[float]) -> list[float]:
    return [0.0] + [(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes))]


def _pct_change(closes: list[float], lag: int) -> float | None:
    if len(closes) <= lag or closes[-1 - lag] <= 0:
        return None
    return (closes[-1] / closes[-1 - lag] - 1.0) * 100.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _round_price(val: float, ref: float) -> float:
    return round(val, 4 if ref < 10 else 2)


def compute_score_at(
    closes: list[float],
    e20: list[float],
    e50: list[float],
    e200: list[float],
    rsis: list[float],
    idx: int,
) -> float:
    """Compute leak-free composite factor score (-100 to +100) using only data <= idx."""
    c = closes[idx]
    mom_parts: list[float] = []
    for lag, weight in ((20, 0.30), (60, 0.40), (120, 0.30)):
        if idx >= lag and closes[idx - lag] > 0:
            ret = closes[idx] / closes[idx - lag] - 1.0
            mom_parts.append(_clamp(ret * 220.0, -100.0, 100.0) * weight)
    mom_score = sum(mom_parts) if mom_parts else 0.0

    trend = 0.0
    trend += 35.0 if c > e20[idx] else -35.0
    trend += 35.0 if e20[idx] > e50[idx] else -35.0
    trend += 30.0 if e50[idx] > e200[idx] else -30.0

    r = rsis[idx]
    if r >= 75:
        mr = -40.0
    elif r <= 28:
        mr = 45.0
    elif 40 <= r <= 62 and c > e50[idx]:
        mr = 25.0
    else:
        mr = _clamp((50.0 - r) * 0.9, -30.0, 30.0)

    return _clamp(0.45 * mom_score + 0.40 * trend + 0.15 * mr, -100.0, 100.0)


def _perf_stats(rets: list[float], annual_days: int) -> dict[str, Any]:
    if len(rets) < 5:
        return {
            "days": len(rets),
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "ann_vol_pct": 0.0,
            "sharpe": 0.0,
            "sortino": 0.0,
            "max_drawdown_pct": 0.0,
            "calmar": 0.0,
            "var_95_daily_pct": 0.0,
            "cvar_95_daily_pct": 0.0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
        }
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        equity *= 1.0 + r
        if equity > peak:
            peak = equity
        dd = (equity / peak) - 1.0
        if dd < max_dd:
            max_dd = dd
    n = len(rets)
    years = n / float(annual_days)
    total_ret = (equity - 1.0) * 100.0
    cagr = ((equity ** (1.0 / years)) - 1.0) * 100.0 if years > 0 and equity > 0 else 0.0
    mean_r = statistics.mean(rets)
    std_r = statistics.stdev(rets) if n > 1 else 0.0
    ann_vol = std_r * math.sqrt(annual_days) * 100.0
    sharpe = (mean_r / std_r * math.sqrt(annual_days)) if std_r > 1e-12 else 0.0
    downside = [min(0.0, r) for r in rets]
    down_dev = math.sqrt(sum(d * d for d in downside) / n)
    sortino = (mean_r / down_dev * math.sqrt(annual_days)) if down_dev > 1e-12 else 0.0
    calmar = (cagr / abs(max_dd * 100.0)) if max_dd < -1e-6 else 0.0

    sr = sorted(rets)
    var_idx = max(0, int(math.floor(0.05 * n)))
    var_95 = sr[var_idx] * 100.0
    tail = sr[: max(1, var_idx + 1)]
    cvar_95 = statistics.mean(tail) * 100.0

    active = [r for r in rets if abs(r) > 1e-12]
    wins = [r for r in active if r > 0]
    losses = [r for r in active if r < 0]
    win_rate = (len(wins) / len(active) * 100.0) if active else 0.0
    pf = (sum(wins) / abs(sum(losses))) if losses and sum(losses) < 0 else (99.0 if wins else 0.0)
    return {
        "days": n,
        "total_return_pct": round(total_ret, 2),
        "cagr_pct": round(cagr, 2),
        "ann_vol_pct": round(ann_vol, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "calmar": round(calmar, 2),
        "var_95_daily_pct": round(var_95, 2),
        "cvar_95_daily_pct": round(cvar_95, 2),
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(min(pf, 99.0), 2),
    }


def _classify_signal(composite: float) -> str:
    if composite >= 50:
        return "STRONG_LONG"
    if composite >= 20:
        return "LONG_BIAS"
    if composite <= -50:
        return "RISK_OFF"
    if composite <= -20:
        return "CAUTION_SHORT"
    return "NEUTRAL"


def _compute_walkforward_from_series(
    closes: list[float],
    e20: list[float],
    e50: list[float],
    e200: list[float],
    rsis: list[float],
    rets: list[float],
    annual_days: int,
    fee_bps: float,
    *,
    train_ratio: float = 0.6,
    target_ann_vol: float = 0.15,
) -> tuple[dict[str, Any], float]:
    warmup = 120
    if len(closes) < warmup + 60:
        raise ValueError(
            f"Need at least {warmup + 60} bars for walk-forward backtest, got {len(closes)}."
        )
    fee = fee_bps / 10000.0
    strat_rets: list[float] = []
    bh_rets: list[float] = []
    prev_pos = 0.0
    for i in range(warmup, len(closes)):
        sc_prev = compute_score_at(closes, e20, e50, e200, rsis, i - 1)
        realized_v = (
            statistics.stdev(rets[max(1, i - 20) : i]) * math.sqrt(annual_days)
            if i >= 21
            else 0.20
        )
        vol_scalar = _clamp(target_ann_vol / max(0.05, realized_v), 0.2, 1.0)
        if sc_prev >= 20:
            pos = 1.0 * vol_scalar
        elif sc_prev >= 0:
            pos = 0.4 * vol_scalar
        else:
            pos = 0.0
        turnover = abs(pos - prev_pos)
        strat_rets.append(pos * rets[i] - turnover * fee)
        bh_rets.append(rets[i])
        prev_pos = pos

    split = max(20, min(len(strat_rets) - 20, int(len(strat_rets) * train_ratio)))
    is_strat = strat_rets[:split]
    oos_strat = strat_rets[split:]
    oos_bh = bh_rets[split:]
    is_stats = _perf_stats(is_strat, annual_days)
    oos_stats = _perf_stats(oos_strat, annual_days)
    bh_oos_stats = _perf_stats(oos_bh, annual_days)

    kelly_quarter_pct = 0.0
    active = [r for r in oos_strat if abs(r) > 1e-12]
    if len(active) >= 20:
        wins = [r for r in active if r > 0]
        losses = [abs(r) for r in active if r < 0]
        if wins and losses:
            p = len(wins) / len(active)
            b_ratio = statistics.mean(wins) / statistics.mean(losses)
            full_k = p - (1.0 - p) / max(1e-6, b_ratio)
            kelly_quarter_pct = round(_clamp(full_k * 0.25 * 100.0, 0.0, 25.0), 2)

    bt = {
        "method": "Long/flat vol-targeted multi-factor (lag t-1, no look-ahead)",
        "train_ratio": round(train_ratio, 3),
        "target_ann_vol_pct": round(target_ann_vol * 100.0, 1),
        "fee_bps_per_turn": round(fee_bps, 2),
        "in_sample_days": split,
        "out_of_sample_days": len(oos_strat),
        "in_sample_strategy": is_stats,
        "out_of_sample_strategy": oos_stats,
        "out_of_sample_buy_hold": bh_oos_stats,
        "excess_oos_return_pct": round(
            oos_stats["total_return_pct"] - bh_oos_stats["total_return_pct"], 2
        ),
        "excess_oos_sharpe": round(oos_stats["sharpe"] - bh_oos_stats["sharpe"], 2),
        "quarter_kelly_cap_pct": kelly_quarter_pct,
    }
    return bt, kelly_quarter_pct


def analyze_asset(
    symbol: str,
    capital: float = 10000.0,
    risk_pct: float = 1.0,
    do_backtest: bool = True,
    days: int = 520,
) -> dict[str, Any]:
    """Compute multi-factor signal, volatility regime, ATR risk plan, and optional OOS backtest."""
    ds = fetch_ohlcv(symbol, days=days)
    bars = ds["bars"]
    annual_days = ds["annual_days"]
    closes = [b["close"] for b in bars]
    last = closes[-1]
    e20 = ema_series(closes, 20)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    rsis = rsi_series(closes, 14)
    atrs = atr_series(bars, 14)
    rets = rolling_returns(closes)

    win20 = closes[-20:]
    sma20 = statistics.mean(win20)
    sd20 = statistics.stdev(win20) if len(win20) > 1 else 0.0
    bb_upper = sma20 + 2.0 * sd20
    bb_lower = sma20 - 2.0 * sd20
    pct_b = (last - bb_lower) / (bb_upper - bb_lower) if (bb_upper - bb_lower) > 1e-12 else 0.5
    z20 = (last - sma20) / sd20 if sd20 > 1e-12 else 0.0

    vol20 = statistics.stdev(rets[-20:]) * math.sqrt(annual_days) * 100.0 if len(rets) >= 21 else 0.0
    vol60 = statistics.stdev(rets[-60:]) * math.sqrt(annual_days) * 100.0 if len(rets) >= 61 else vol20
    hist_vols = [
        statistics.stdev(rets[i - 20 : i]) * math.sqrt(annual_days) * 100.0
        for i in range(60, len(rets))
    ]
    vol_pctile = (sum(1 for hv in hist_vols if hv <= vol20) / len(hist_vols) * 100.0) if hist_vols else 50.0
    if vol_pctile >= 90:
        vol_regime = "CRISIS"
    elif vol_pctile >= 70:
        vol_regime = "HIGH_VOL"
    elif vol_pctile <= 25:
        vol_regime = "LOW_VOL"
    else:
        vol_regime = "NORMAL"

    atr14 = atrs[-1]
    atr_pct = (atr14 / last * 100.0) if last > 0 else 0.0
    composite = round(compute_score_at(closes, e20, e50, e200, rsis, len(closes) - 1), 1)
    regime_signal = _classify_signal(composite)

    stop_dist = max(atr14 * 2.0, last * 0.01)
    stop_price = max(0.0, last - stop_dist)
    tp1 = last + stop_dist * 2.0
    tp2 = last + stop_dist * 3.5
    risk_dollars = capital * (risk_pct / 100.0)
    units_fixed_risk = risk_dollars / stop_dist if stop_dist > 0 else 0.0
    notional_fixed_risk = units_fixed_risk * last

    bt: dict[str, Any] = {}
    kelly_quarter_pct = 0.0
    if do_backtest and len(closes) >= 180:
        bt, kelly_quarter_pct = _compute_walkforward_from_series(
            closes, e20, e50, e200, rsis, rets, annual_days, ds["fee_bps"]
        )

    max_cap_notional = capital * 0.25
    suggested_notional = min(notional_fixed_risk, max_cap_notional)
    if regime_signal in ("RISK_OFF", "CAUTION_SHORT"):
        suggested_notional = 0.0

    return {
        "symbol": ds["symbol"],
        "asset_class": ds["asset_class"],
        "data_source": ds["source"],
        "as_of": bars[-1]["date"],
        "bars_count": len(bars),
        "price": _round_price(last, last),
        "composite_score": composite,
        "regime_signal": regime_signal,
        "momentum": {
            "ret_20d_pct": round(_pct_change(closes, 20) or 0.0, 2),
            "ret_60d_pct": round(_pct_change(closes, 60) or 0.0, 2),
            "ret_120d_pct": round(_pct_change(closes, 120) or 0.0, 2),
            "ret_252d_pct": round(_pct_change(closes, 252), 2) if len(closes) > 252 and _pct_change(closes, 252) is not None else None,
            "ema20": _round_price(e20[-1], last),
            "ema50": _round_price(e50[-1], last),
            "ema200": _round_price(e200[-1], last),
            "trend_aligned_bull": bool(last > e20[-1] > e50[-1] > e200[-1]),
        },
        "mean_reversion": {
            "rsi_14": round(rsis[-1], 1),
            "bb_pct_b": round(pct_b, 2),
            "zscore_20d": round(z20, 2),
        },
        "volatility": {
            "vol_20d_ann_pct": round(vol20, 2),
            "vol_60d_ann_pct": round(vol60, 2),
            "vol_percentile": round(vol_pctile, 1),
            "regime": vol_regime,
            "atr_14": _round_price(atr14, last),
            "atr_14_pct": round(atr_pct, 2),
        },
        "risk_plan": {
            "capital_usd": capital,
            "risk_pct_per_trade": risk_pct,
            "atr_stop_2x": _round_price(stop_price, last),
            "stop_distance": _round_price(stop_dist, last),
            "stop_distance_pct": round(stop_dist / last * 100.0, 2) if last > 0 else 0.0,
            "target_2r": _round_price(tp1, last),
            "target_3_5r": _round_price(tp2, last),
            "quarter_kelly_cap_pct": kelly_quarter_pct,
            "suggested_notional_usd": round(suggested_notional, 2),
            "suggested_units": round(suggested_notional / last, 4) if last > 0 else 0.0,
        },
        "backtest": bt,
        "disclaimer": DISCLAIMER,
    }


def scan_basket(
    symbols: list[str] | None = None,
    capital: float = 10000.0,
    risk_pct: float = 1.0,
    do_backtest: bool = True,
    days: int = 520,
) -> dict[str, Any]:
    """Rank a multi-asset equities + crypto basket by composite factor score and risk regime."""
    raw_syms = list(symbols) if symbols else list(DEFAULT_BASKET)
    cleaned: list[str] = []
    seen: set[str] = set()
    for s in raw_syms:
        c = _clean_symbol(s)
        if c not in seen:
            seen.add(c)
            cleaned.append(c)
    if not cleaned:
        raise ValueError("symbols must contain at least one valid ticker.")

    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(cleaned))) as ex:
        futs = {
            ex.submit(analyze_asset, sym, capital, risk_pct, do_backtest, days): sym
            for sym in cleaned
        }
        for fut in concurrent.futures.as_completed(futs):
            sym = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:
                errors.append({"symbol": sym, "error": str(exc)})

    if not results:
        raise RuntimeError(f"All symbols failed to fetch: {errors}")

    ranked = sorted(results, key=lambda r: r["composite_score"], reverse=True)
    summary = [
        {
            "rank": idx + 1,
            "symbol": r["symbol"],
            "asset_class": r["asset_class"],
            "price": r["price"],
            "composite_score": r["composite_score"],
            "regime_signal": r["regime_signal"],
            "rsi_14": r["mean_reversion"]["rsi_14"],
            "vol_regime": r["volatility"]["regime"],
            "atr_14_pct": r["volatility"]["atr_14_pct"],
            "atr_stop_2x": r["risk_plan"]["atr_stop_2x"],
            "quarter_kelly_cap_pct": r["risk_plan"]["quarter_kelly_cap_pct"],
            "oos_sharpe": (r.get("backtest") or {}).get("out_of_sample_strategy", {}).get("sharpe"),
            "oos_max_dd_pct": (r.get("backtest") or {}).get("out_of_sample_strategy", {}).get("max_drawdown_pct"),
            "data_source": r["data_source"],
            "as_of": r["as_of"],
        }
        for idx, r in enumerate(ranked)
    ]
    return {
        "count": len(summary),
        "ranked": summary,
        "errors": errors,
        "capital_usd": capital,
        "risk_pct_per_trade": risk_pct,
        "include_backtest": do_backtest,
        "disclaimer": DISCLAIMER,
    }


def run_walkforward_backtest(
    symbol: str,
    *,
    days: int = 730,
    train_ratio: float = 0.6,
    target_ann_vol: float = 0.15,
    fee_bps: float | None = None,
) -> dict[str, Any]:
    """Run a leak-free out-of-sample walk-forward strategy backtest vs Buy & Hold."""
    ds = fetch_ohlcv(symbol, days=days)
    bars = ds["bars"]
    closes = [b["close"] for b in bars]
    e20 = ema_series(closes, 20)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    rsis = rsi_series(closes, 14)
    rets = rolling_returns(closes)
    effective_fee = ds["fee_bps"] if fee_bps is None else fee_bps

    bt, _ = _compute_walkforward_from_series(
        closes,
        e20,
        e50,
        e200,
        rsis,
        rets,
        ds["annual_days"],
        effective_fee,
        train_ratio=train_ratio,
        target_ann_vol=target_ann_vol,
    )
    return {
        "symbol": ds["symbol"],
        "asset_class": ds["asset_class"],
        "data_source": ds["source"],
        "date_range": {"start": bars[0]["date"], "end": bars[-1]["date"]},
        "bars_count": len(bars),
        "annual_days": ds["annual_days"],
        "backtest": bt,
        "disclaimer": DISCLAIMER,
    }


def size_position_risk(
    symbol: str,
    *,
    capital: float = 10000.0,
    risk_pct: float = 1.0,
    atr_multiplier: float = 2.0,
    max_allocation_pct: float = 25.0,
    entry_price: float | None = None,
    include_kelly_cap: bool = True,
) -> dict[str, Any]:
    """Calculate ATR-based stop distance, position size, R-multiple targets, and fractional Kelly cap."""
    ds = fetch_ohlcv(symbol, days=520)
    bars = ds["bars"]
    closes = [b["close"] for b in bars]
    last = closes[-1]
    ref_price = float(entry_price) if entry_price is not None else last
    if ref_price <= 0:
        raise ValueError("entry_price must be positive.")

    atrs = atr_series(bars, 14)
    atr14 = atrs[-1]
    stop_dist = max(atr14 * atr_multiplier, ref_price * 0.01)
    stop_price = max(0.0, ref_price - stop_dist)
    tp1_2r = ref_price + stop_dist * 2.0
    tp2_3_5r = ref_price + stop_dist * 3.5

    risk_budget_usd = capital * (risk_pct / 100.0)
    raw_units = risk_budget_usd / stop_dist
    raw_notional = raw_units * ref_price
    max_cap_notional = capital * (max_allocation_pct / 100.0)

    e20 = ema_series(closes, 20)
    e50 = ema_series(closes, 50)
    e200 = ema_series(closes, 200)
    rsis = rsi_series(closes, 14)
    rets = rolling_returns(closes)
    composite = round(compute_score_at(closes, e20, e50, e200, rsis, len(closes) - 1), 1)
    regime_signal = _classify_signal(composite)

    kelly_quarter_pct = 0.0
    if include_kelly_cap and len(closes) >= 180:
        _, kelly_quarter_pct = _compute_walkforward_from_series(
            closes, e20, e50, e200, rsis, rets, ds["annual_days"], ds["fee_bps"]
        )

    cap_reasons: list[str] = []
    final_notional = raw_notional
    if final_notional > max_cap_notional:
        final_notional = max_cap_notional
        cap_reasons.append(f"max_allocation_pct ({max_allocation_pct}%)")
    if include_kelly_cap and kelly_quarter_pct > 0:
        kelly_notional = capital * (kelly_quarter_pct / 100.0)
        if final_notional > kelly_notional:
            final_notional = kelly_notional
            cap_reasons.append(f"quarter_kelly_cap ({kelly_quarter_pct}%)")

    final_units = final_notional / ref_price
    effective_risk_usd = final_units * stop_dist
    effective_risk_pct = (effective_risk_usd / capital * 100.0) if capital > 0 else 0.0

    return {
        "symbol": ds["symbol"],
        "asset_class": ds["asset_class"],
        "data_source": ds["source"],
        "as_of": bars[-1]["date"],
        "market_price": _round_price(last, last),
        "entry_price": _round_price(ref_price, ref_price),
        "composite_score": composite,
        "regime_signal": regime_signal,
        "atr_14": _round_price(atr14, ref_price),
        "atr_14_pct": round(atr14 / ref_price * 100.0, 2),
        "atr_multiplier": atr_multiplier,
        "stop_distance": _round_price(stop_dist, ref_price),
        "stop_distance_pct": round(stop_dist / ref_price * 100.0, 2),
        "stop_price": _round_price(stop_price, ref_price),
        "target_2r": _round_price(tp1_2r, ref_price),
        "target_3_5r": _round_price(tp2_3_5r, ref_price),
        "capital_usd": round(capital, 2),
        "target_risk_pct": risk_pct,
        "risk_budget_usd": round(risk_budget_usd, 2),
        "uncapped_notional_usd": round(raw_notional, 2),
        "uncapped_units": round(raw_units, 4),
        "max_allocation_pct": max_allocation_pct,
        "quarter_kelly_cap_pct": kelly_quarter_pct if include_kelly_cap else None,
        "sized_notional_usd": round(final_notional, 2),
        "sized_units": round(final_units, 4),
        "effective_allocation_pct": round(final_notional / capital * 100.0, 2) if capital > 0 else 0.0,
        "effective_risk_usd": round(effective_risk_usd, 2),
        "effective_risk_pct": round(effective_risk_pct, 2),
        "caps_applied": cap_reasons,
        "disclaimer": DISCLAIMER,
    }
