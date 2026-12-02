#!/usr/bin/env python3
# Binance BTC/ETH USDT-M perpetual 5-timeframe backtest
# Public market data only. Never places orders.

import os
import time
import json
import csv
import math
import requests
import pandas as pd
import numpy as np
from datetime import datetime, timezone

BASE = "https://fapi.binance.com"
START = pd.Timestamp("2021-12-03 00:00:00", tz="UTC")
END = pd.Timestamp("2026-12-03 00:00:00", tz="UTC")
WARMUP = START - pd.Timedelta(days=400)

SYMBOLS = ["BTCUSDT", "ETHUSDT"]
INITIAL_EQUITY = 70000.0
RISK_USDT = 70.0
MAX_NOTIONAL = 3500.0
STOP_ATR = 1.5
TAKE_PROFIT_R = 2.0
FEE_RATE = 0.0005
SLIPPAGE = 0.0002
MAX_POSITIONS = 1

session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 backtest/1.0"})


def utc_ms(ts):
    return int(ts.timestamp() * 1000)


def api_get(path, params):
    for attempt in range(6):
        try:
            r = session.get(BASE + path, params=params, timeout=30)
            if r.status_code in (418, 429):
                time.sleep(3 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if attempt == 5:
                raise
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("API request failed")


def download_klines(symbol):
    print(f"Downloading {symbol} 15m candles...")
    start_ms = utc_ms(WARMUP)
    end_ms = utc_ms(END)
    rows = []

    while start_ms < end_ms:
        batch = api_get("/fapi/v1/klines", {
            "symbol": symbol,
            "interval": "15m",
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": 1500
        })
        if not batch:
            break
        rows.extend(batch)
        next_ms = int(batch[-1][0]) + 15 * 60 * 1000
        if next_ms <= start_ms:
            break
        start_ms = next_ms
        time.sleep(0.12)

    if not rows:
        raise RuntimeError(f"{symbol}: no kline data returned")

    df = pd.DataFrame(rows, columns=[
        "time", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trades",
        "taker_base", "taker_quote", "ignore"
    ])
    df = df.drop_duplicates("time").sort_values("time")
    for c in ["open", "high", "low", "close"]:
        df[c] = df[c].astype(float)
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    df = df.set_index("time")
    df = df[~df.index.duplicated(keep="last")]
    return df[["open", "high", "low", "close"]]


def download_funding(symbol):
    print(f"Downloading {symbol} funding history...")
    start_ms = utc_ms(START)
    end_ms = utc_ms(END)
    rows = []

    while start_ms < end_ms:
        batch = api_get("/fapi/v1/fundingRate", {
            "symbol": symbol,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": 1000
        })
        if not batch:
            break
        rows.extend(batch)
        next_ms = int(batch[-1]["fundingTime"]) + 1
        if next_ms <= start_ms:
            break
        start_ms = next_ms
        time.sleep(0.15)

    if not rows:
        raise RuntimeError(f"{symbol}: funding data unavailable")

    df = pd.DataFrame(rows).drop_duplicates("fundingTime")
    df["time"] = pd.to_datetime(df["fundingTime"], unit="ms", utc=True)
    df["rate"] = df["fundingRate"].astype(float)
    df["mark"] = pd.to_numeric(df["markPrice"], errors="coerce")
    return df.sort_values("time")[["time", "rate", "mark"]]


def rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out = 100 - (100 / (1 + rs))
    out = out.mask((avg_loss == 0) & (avg_gain > 0), 100)
    out = out.mask((avg_gain == 0) & (avg_loss > 0), 0)
    return out


def indicators(df):
    x = df.copy()
    x["ema20"] = x["close"].ewm(span=20, adjust=False, min_periods=20).mean()
    x["ema50"] = x["close"].ewm(span=50, adjust=False, min_periods=50).mean()
    x["rsi"] = rsi(x["close"], 14)
    return x


def aggregate(df, rule):
    # Each aggregate bar is only available at its closing timestamp.
    return df.resample(rule, closed="left", label="right").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last"
    }).dropna()


def make_signals(df):
    base = indicators(df)
    prev_rsi = base["rsi"].shift(1)

    base["atr"] = pd.concat([
        base["high"] - base["low"],
        (base["high"] - base["close"].shift()).abs(),
        (base["low"] - base["close"].shift()).abs()
    ], axis=1).max(axis=1).ewm(
        alpha=1 / 14, adjust=False, min_periods=14
    ).mean()

    # 15m signal is evaluated at candle close, not before.
    long_trigger = (
        (prev_rsi <= 50) & (base["rsi"] > 50) &
        (base["close"] > base["ema20"])
    )
    short_trigger = (
        (prev_rsi >= 50) & (base["rsi"] < 50) &
        (base["close"] < base["ema20"])
    )

    close_time = base.index + pd.Timedelta(minutes=15)
    features = pd.DataFrame(index=close_time)
    features["long15"] = long_trigger.to_numpy()
    features["short15"] = short_trigger.to_numpy()
    features["atr"] = base["atr"].to_numpy()

    for rule, name in [
        ("1h", "1h"), ("4h", "4h"), ("1D", "1d"), ("W-MON", "1w")
    ]:
        higher = indicators(aggregate(df, rule))
        higher["bull"] = (
            (higher["ema20"] > higher["ema50"]) &
            (higher["close"] > higher["ema20"]) &
            (higher["rsi"] > 50)
        )
        higher["bear"] = (
            (higher["ema20"] < higher["ema50"]) &
            (higher["close"] < higher["ema20"]) &
            (higher["rsi"] < 50)
        )
        h = higher[["bull", "bear"]].copy()
        h.index.name = "available_at"
        features = pd.merge_asof(
            features.sort_index(),
            h.sort_index(),
            left_index=True,
            right_index=True,
            direction="backward"
        )
        features = features.rename(columns={
            "bull": name + "_bull",
            "bear": name + "_bear"
        })

    bull_cols = ["1h_bull", "4h_bull", "1d_bull", "1w_bull"]
    bear_cols = ["1h_bear", "4h_bear", "1d_bear", "1w_bear"]

    features["signal"] = 0
    features.loc[
        features["long15"] & features[bull_cols].all(axis=1), "signal"
    ] = 1
    features.loc[
        features["short15"] & features[bear_cols].all(axis=1), "signal"
    ] = -1

    features.index.name = "close_time"
    out = df.copy()
    out["close_time"] = out.index + pd.Timedelta(minutes=15)
    out = out.join(features[["signal", "atr"]], on="close_time")
    out = out[(out.index >= START) & (out.index < END)]
    out["signal"] = out["signal"].fillna(0).astype(int)
    return out.reset_index()


def funding_cost(funding, entry_time, exit_time, direction, qty):
    events = funding[
        (funding["time"] > entry_time) &
        (funding["time"] <= exit_time)
    ]
    cost = 0.0
    for row in events.itertuples():
        if pd.notna(row.mark):
            # Positive funding: longs pay, shorts receive.
            cost += direction * qty * row.mark * row.rate
    return cost


def execute_backtest(data, funding):
    timeline = sorted(set(
        t for df in data.values() for t in df["time"].tolist()
    ))
    indexed = {
        s: df.set_index("time") for s, df in data.items()
    }
    equity = INITIAL_EQUITY
    peak = equity
    max_dd = 0.0
    position = None
    trades = []
    equity_curve = []

    for t in timeline:
        bars = {}
        for s in SYMBOLS:
            if t in indexed[s].index:
                bars[s] = indexed[s].loc[t]

        # Manage an existing position first.
        if position and position["symbol"] in bars:
            s = position["symbol"]
            bar = bars[s]
            direction = position["direction"]
            stop = position["stop"]
            target = position["target"]
            exit_price = None
            reason = None

            if direction == 1:
                if bar["open"] <= stop:
                    exit_price, reason = bar["open"], "STOP_GAP"
                elif bar["open"] >= target:
                    exit_price, reason = target, "TAKE_PROFIT"
                elif bar["low"] <= stop and bar["high"] >= target:
                    exit_price, reason = stop, "STOP_AND_TP_SAME_BAR_STOP_FIRST"
                elif bar["low"] <= stop:
                    exit_price, reason = stop, "STOP"
                elif bar["high"] >= target:
                    exit_price, reason = target, "TAKE_PROFIT"
            else:
                if bar["open"] >= stop:
                    exit_price, reason = bar["open"], "STOP_GAP"
                elif bar["open"] <= target:
                    exit_price, reason = target, "TAKE_PROFIT"
                elif bar["high"] >= stop and bar["low"] <= target:
                    exit_price, reason = stop, "STOP_AND_TP_SAME_BAR_STOP_FIRST"
                elif bar["high"] >= stop:
                    exit_price, reason = stop, "STOP"
                elif bar["low"] <= target:
                    exit_price, reason = target, "TAKE_PROFIT"

            if exit_price is not None:
                fill_exit = exit_price * (
                    1 - SLIPPAGE if direction == 1 else 1 + SLIPPAGE
                )
                gross = direction * (
                    fill_exit - position["entry_fill"]
                ) * position["qty"]
                fees = (
                    position["entry_fill"] * position["qty"] * FEE_RATE +
                    fill_exit * position["qty"] * FEE_RATE
                )
                fcost = funding_cost(
                    funding[s], position["entry_time"], t,
                    direction, position["qty"]
                )
                net = gross - fees - fcost
                equity += net
                trades.append({
                    "symbol": s,
                    "side": "LONG" if direction == 1 else "SHORT",
                    "entry_time": str(position["entry_time"]),
                    "exit_time": str(t),
                    "entry_price": position["entry_fill"],
                    "exit_price": fill_exit,
                    "qty": position["qty"],
                    "stop": position["stop"],
                    "target": position["target"],
                    "gross_pnl": gross,
                    "fees": fees,
                    "funding_cost": fcost,
                    "net_pnl": net,
                    "exit_reason": reason,
                    "equity_after": equity
                })
                position = None

        # Entries are based on the previous fully closed 15m candle.
        if position is None:
            candidates = []
            for s in SYMBOLS:
                if s not in bars:
                    continue
                df = indexed[s]
                loc = df.index.get_loc(t)
                if isinstance(loc, slice) or loc == 0:
                    continue
                prev = df.iloc[loc - 1]
                if int(prev["signal"]) != 0 and pd.notna(prev["atr"]):
                    candidates.append((s, int(prev["signal"]), float(prev["atr"])))

            # If both symbols signal simultaneously, skip both conservatively.
            if len(candidates) == 1:
                s, direction, atr = candidates[0]
                bar = bars[s]
                raw_entry = float(bar["open"])
                stop_distance = STOP_ATR * atr
                if stop_distance > 0 and raw_entry > 0:
                    qty = min(
                        RISK_USDT / stop_distance,
                        MAX_NOTIONAL / raw_entry
                    )
                    entry_fill = raw_entry * (
                        1 + SLIPPAGE if direction == 1 else 1 - SLIPPAGE
                    )
                    if direction == 1:
                        stop = entry_fill - stop_distance
                        target = entry_fill + TAKE_PROFIT_R * stop_distance
                    else:
                        stop = entry_fill + stop_distance
                        target = entry_fill - TAKE_PROFIT_R * stop_distance
                    position = {
                        "symbol": s,
                        "direction": direction,
                        "entry_time": t,
                        "entry_fill": entry_fill,
                        "qty": qty,
                        "stop": stop,
                        "target": target
                    }

        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0
        max_dd = max(max_dd, dd)
        equity_curve.append({"time": str(t), "equity": equity})

    # Close any remaining position at the final available candle close.
    if position:
        s = position["symbol"]
        last = indexed[s].iloc[-1]
        t = indexed[s].index[-1] + pd.Timedelta(minutes=15)
        direction = position["direction"]
        raw_exit = float(last["close"])
        fill_exit = raw_exit * (
            1 - SLIPPAGE if direction == 1 else 1 + SLIPPAGE
        )
        gross = direction * (fill_exit - position["entry_fill"]) * position["qty"]
        fees = (
            position["entry_fill"] * position["qty"] * FEE_RATE +
            fill_exit * position["qty"] * FEE_RATE
        )
        fcost = funding_cost(
            funding[s], position["entry_time"], t,
            direction, position["qty"]
        )
        net = gross - fees - fcost
        equity += net
        trades.append({
            "symbol": s,
            "side": "LONG" if direction == 1 else "SHORT",
            "entry_time": str(position["entry_time"]),
            "exit_time": str(t),
            "entry_price": position["entry_fill"],
            "exit_price": fill_exit,
            "qty": position["qty"],
            "stop": position["stop"],
            "target": position["target"],
            "gross_pnl": gross,
            "fees": fees,
            "funding_cost": fcost,
            "net_pnl": net,
            "exit_reason": "END_OF_TEST",
            "equity_after": equity
        })

    return trades, equity, max_dd


def summarize(trades, final_equity, max_dd):
    wins = [x for x in trades if x["net_pnl"] > 0]
    losses = [x for x in trades if x["net_pnl"] < 0]
    gross_profit = sum(x["net_pnl"] for x in wins)
    gross_loss = abs(sum(x["net_pnl"] for x in losses))
    total_fees = sum(x["fees"] for x in trades)
    total_funding = sum(x["funding_cost"] for x in trades)
    total_gross = sum(x["gross_pnl"] for x in trades)
    net = sum(x["net_pnl"] for x in trades)

    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else 0,
        "initial_equity": INITIAL_EQUITY,
        "final_equity": round(final_equity, 2),
        "net_profit": round(net, 2),
        "gross_pnl": round(total_gross, 2),
        "total_fees": round(total_fees, 2),
        "total_funding_cost": round(total_funding, 2),
        "profit_factor": round(gross_profit / gross_loss, 3) if gross_loss else None,
        "max_drawdown_pct": round(max_dd * 100, 2),
        "average_trade_pnl": round(net / len(trades), 2) if trades else 0
    }


def main():
    all_data = {}
    all_funding = {}
    data_coverage = {}

    for symbol in SYMBOLS:
        candles = download_klines(symbol)
        funding = download_funding(symbol)
        all_funding[symbol] = funding
        all_data[symbol] = make_signals(candles)

        first = all_data[symbol]["time"].min()
        last = all_data[symbol]["time"].max()
        data_coverage[symbol] = {
            "first_candle_utc": str(first),
            "last_candle_utc": str(last),
            "candles": int(len(all_data[symbol])),
            "funding_records": int(len(funding)),
            "expected_start_utc": str(START),
            "expected_end_utc": str(END)
        }
        if pd.isna(first) or first > START + pd.Timedelta(minutes=15):
            raise RuntimeError(
                f"{symbol}: history does not cover the requested start date"
            )

    trades, final_equity, max_dd = execute_backtest(
        all_data, all_funding
    )

    with open("backtest_trades.csv", "w", newline="", encoding="utf-8-sig") as f:
        if trades:
            writer = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
            writer.writeheader()
            writer.writerows(trades)

    by_symbol = {}
    for symbol in SYMBOLS:
        subset = [x for x in trades if x["symbol"] == symbol]
        pnl = sum(x["net_pnl"] for x in subset)
        wins = sum(1 for x in subset if x["net_pnl"] > 0)
        by_symbol[symbol] = {
            "trades": len(subset),
            "wins": wins,
            "win_rate_pct": round(wins / len(subset) * 100, 2) if subset else 0,
            "net_pnl": round(pnl, 2),
            "fees": round(sum(x["fees"] for x in subset), 2),
            "funding_cost": round(sum(x["funding_cost"] for x in subset), 2)
        }

    report = {
        "data_source": "Binance USD-M Futures public REST API",
        "symbols": SYMBOLS,
        "period_start_utc": str(START),
        "period_end_utc": str(END),
        "strategy": "1W+1D+4H+1H trend alignment; 15m RSI50 cross trigger",
        "exit": f"ATR14 x {STOP_ATR} stop; {TAKE_PROFIT_R}R take profit",
        "assumptions": {
            "initial_equity_usdt": INITIAL_EQUITY,
            "risk_budget_per_trade_usdt": RISK_USDT,
            "max_notional_usdt": MAX_NOTIONAL,
            "fee_per_side": FEE_RATE,
            "slippage_per_side": SLIPPAGE,
            "max_simultaneous_positions": MAX_POSITIONS,
            "simultaneous_btc_eth_signals": "skip both",
            "same_bar_stop_and_target": "stop first",
            "funding": "historical funding rate charged at funding timestamps"
        },
        "coverage": data_coverage,
        "combined": summarize(trades, final_equity, max_dd),
        "by_symbol": by_symbol,
        "warning": "Backtest is hypothetical. It does not guarantee future performance."
    }

    with open("backtest_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("Created backtest_trades.csv and backtest_report.json")


if __name__ == "__main__":
    main()
