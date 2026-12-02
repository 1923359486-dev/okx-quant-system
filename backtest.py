
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
OKX BTC/ETH 5-year historical backtest.
Public market data only.
No API keys. No account access. No orders.
"""

import time
import json
import requests
import numpy as np
import pandas as pd
from datetime import datetime, timezone

BASE_URL = "https://www.okx.com"

SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]

START = pd.Timestamp("2021-12-03", tz="UTC")
END = pd.Timestamp("2026-12-03", tz="UTC")
WARMUP_DAYS = 250

INITIAL_EQUITY = 70000.0
RISK_PER_TRADE = 70.0
MAX_NOTIONAL = 3500.0

FEE_RATE = 0.0005
SLIPPAGE = 0.0002

ATR_MULTIPLIER = 1.5
REWARD_RISK = 2.0

session = requests.Session()
session.headers.update({"User-Agent": "OKX-Historical-Backtest/1.0"})


def get_json(path, params):
    url = BASE_URL + path
    for attempt in range(6):
        try:
            response = session.get(url, params=params, timeout=30)
            response.raise_for_status()
            result = response.json()

            if result.get("code") != "0":
                raise RuntimeError(
                    f"OKX API error: {result.get('code')} "
                    f"{result.get('msg')}"
                )

            return result.get("data", [])

        except Exception:
            if attempt == 5:
                raise
            time.sleep(2 ** attempt)


def fetch_candles(inst_id):
    print(f"Downloading OKX data: {inst_id}")

    start_ms = int(
        (START - pd.Timedelta(days=WARMUP_DAYS)).timestamp() * 1000
    )
    end_ms = int(END.timestamp() * 1000)

    cursor = end_ms
    records = []
    seen = set()

    while cursor > start_ms:
        rows = get_json(
            "/api/v5/market/history-candles",
            {
                "instId": inst_id,
                "bar": "15m",
                "after": str(cursor),
                "limit": "300"
            }
        )

        if not rows:
            break

        oldest = None

        for row in rows:
            ts = int(row[0])

            if start_ms <= ts <= end_ms and ts not in seen:
                records.append(row)
                seen.add(ts)

            if oldest is None or ts < oldest:
                oldest = ts

        if oldest is None or oldest >= cursor:
            break

        cursor = oldest
        time.sleep(0.13)

        if len(records) % 3000 < 300:
            print(f"{inst_id}: downloaded {len(records)} candles")

    if not records:
        raise RuntimeError(f"No historical candles returned for {inst_id}")

    df = pd.DataFrame(
        records,
        columns=[
            "ts", "open", "high", "low", "close",
            "volume", "volCcy", "volCcyQuote", "confirm"
        ]
    )

    df["ts"] = pd.to_datetime(
        df["ts"].astype("int64"), unit="ms", utc=True
    )

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = (
        df.drop_duplicates("ts")
          .sort_values("ts")
          .set_index("ts")
    )

    df = df[["open", "high", "low", "close"]].dropna()

    df = df[
        (df.index >= START - pd.Timedelta(days=WARMUP_DAYS))
        & (df.index < END)
    ]

    if df.empty:
        raise RuntimeError(f"Empty candle data for {inst_id}")

    print(
        f"{inst_id}: {len(df)} candles, "
        f"{df.index.min()} to {df.index.max()}"
    )

    return df


def add_indicators(df):
    df = df.copy()

    df["ema20"] = df["close"].ewm(
        span=20, adjust=False
    ).mean()

    df["ema50"] = df["close"].ewm(
        span=50, adjust=False
    ).mean()

    delta = df["close"].diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    avg_loss = loss.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    prev_close = df["close"].shift(1)

    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs()
        ],
        axis=1
    ).max(axis=1)

    df["atr"] = tr.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    return df


def higher_timeframe(df, rule):
    agg = df.resample(
        rule, closed="left", label="right"
    ).agg(
        {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last"
        }
    ).dropna()

    return add_indicators(agg)


def build_signals(df):
    base = df.copy()

    # 15-minute candles
    m15 = add_indicators(base)

    # Higher timeframe candles
    timeframes = {
        "1h": "1h",
        "4h": "4h",
        "1d": "1D",
        "1w": "W-MON"
    }

    for name, rule in timeframes.items():
        higher = higher_timeframe(base, rule)

        higher[name + "_bull"] = (
            (higher["close"] > higher["ema20"])
            & (higher["ema20"] > higher["ema50"])
        )

        higher[name + "_bear"] = (
            (higher["close"] < higher["ema20"])
            & (higher["ema20"] < higher["ema50"])
        )

        features = higher[
            [name + "_bull", name + "_bear"]
        ].copy()

        features.index.name = "available_at"

        m15 = pd.merge_asof(
            m15.sort_index(),
            features.sort_index(),
            left_index=True,
            right_index=True,
            direction="backward"
        )

    bull_columns = [
        "1h_bull", "4h_bull", "1d_bull", "1w_bull"
    ]

    bear_columns = [
        "1h_bear", "4h_bear", "1d_bear", "1w_bear"
    ]

    all_bull = m15[bull_columns].fillna(False).all(axis=1)
    all_bear = m15[bear_columns].fillna(False).all(axis=1)

    rsi_cross_up = (
        (m15["rsi"] > 50)
        & (m15["rsi"].shift(1) <= 50)
    )

    rsi_cross_down = (
        (m15["rsi"] < 50)
        & (m15["rsi"].shift(1) >= 50)
    )

    m15["signal"] = 0

    m15.loc[
        all_bull & rsi_cross_up
        & (m15["close"] > m15["ema20"]),
        "signal"
    ] = 1

    m15.loc[
        all_bear & rsi_cross_down
        & (m15["close"] < m15["ema20"]),
        "signal"
    ] = -1

    # Use candle close timestamps for the backtest timeline.
    m15.index = m15.index + pd.Timedelta(minutes=15)

    return m15


def backtest(all_data):
    equity = INITIAL_EQUITY
    peak_equity = equity
    max_drawdown = 0.0

    position = None
    trades = []
    timeline = sorted(
        set().union(*(set(df.index) for df in all_data.values()))
    )

    for t in timeline:
        # Manage existing position first.
        if position is not None:
            df = all_data[position["symbol"]]

            if t in df.index:
                bar = df.loc[t]

                stop_hit = (
                    bar["low"] <= position["stop"]
                    if position["side"] == 1
                    else bar["high"] >= position["stop"]
                )

                target_hit = (
                    bar["high"] >= position["target"]
                    if position["side"] == 1
                    else bar["low"] <= position["target"]
                )

                exit_price = None
                reason = None

                # Conservative rule: stop wins if both touched.
                if stop_hit:
                    exit_price = position["stop"]
                    reason = "STOP"
                elif target_hit:
                    exit_price = position["target"]
                    reason = "TARGET"

                if exit_price is not None:
                    if position["side"] == 1:
                        exit_fill = exit_price * (1 - SLIPPAGE)
                    else:
                        exit_fill = exit_price * (1 + SLIPPAGE)

                    exit_fee = (
                        abs(exit_fill * position["qty"]) * FEE_RATE
                    )

                    gross = (
                        (exit_fill - position["entry"])
                        * position["qty"]
                        * position["side"]
                    )

                    net = gross - position["entry_fee"] - exit_fee
                    equity += net

                    trades.append(
                        {
                            "symbol": position["symbol"],
                            "side": "LONG" if position["side"] == 1 else "SHORT",
                            "entry_time": str(position["entry_time"]),
                            "exit_time": str(t),
                            "entry": position["entry"],
                            "exit": exit_fill,
                            "qty": position["qty"],
                            "net_pnl": net,
                            "reason": reason,
                            "equity": equity
                        }
                    )

                    position = None

        # Mark-to-market equity for drawdown monitoring.
        floating = 0.0

        if position is not None:
            df = all_data[position["symbol"]]
            if t in df.index:
                close = df.loc[t, "close"]
                floating = (
                    (close - position["entry"])
                    * position["qty"]
                    * position["side"]
                )

        current_equity = equity + floating
        peak_equity = max(peak_equity, current_equity)

        if peak_equity > 0:
            dd = (peak_equity - current_equity) / peak_equity
            max_drawdown = max(max_drawdown, dd)

        if position is not None:
            continue

        # Signals are generated on the previous completed candle.
        candidates = []

        for symbol, df in all_data.items():
            idx = df.index.get_indexer([t])[0]

            if idx <= 0:
                continue

            previous = df.iloc[idx - 1]

            if previous["signal"] in (1, -1):
                candidates.append(
                    (symbol, int(previous["signal"]), previous)
                )

        # If BTC and ETH signal simultaneously, skip both.
        if len(candidates) != 1:
            continue

        symbol, side, signal_bar = candidates[0]
        df = all_data[symbol]

        if t not in df.index:
            continue

        bar = df.loc[t]
        raw_entry = float(bar["open"])
        atr = float(signal_bar["atr"])

        if not np.isfinite(atr) or atr <= 0:
            continue

        if side == 1:
            entry = raw_entry * (1 + SLIPPAGE)
            stop = entry - ATR_MULTIPLIER * atr
            target = entry + REWARD_RISK * (entry - stop)
        else:
            entry = raw_entry * (1 - SLIPPAGE)
            stop = entry + ATR_MULTIPLIER * atr
            target = entry - REWARD_RISK * (stop - entry)

        stop_distance = abs(entry - stop)

        if stop_distance <= 0:
            continue

        qty_by_risk = RISK_PER_TRADE / stop_distance
        qty_by_notional = MAX_NOTIONAL / entry
        qty = min(qty_by_risk, qty_by_notional)

        entry_fee = abs(entry * qty) * FEE_RATE

        position = {
            "symbol": symbol,
            "side": side,
            "entry": entry,
            "stop": stop,
            "target": target,
            "qty": qty,
            "entry_fee": entry_fee,
            "entry_time": t
        }

        # Entry candle is also checked for stop/target.
        stop_hit = (
            bar["low"] <= stop if side == 1
            else bar["high"] >= stop
        )

        target_hit = (
            bar["high"] >= target if side == 1
            else bar["low"] <= target
        )

        if stop_hit or target_hit:
            reason = "STOP" if stop_hit else "TARGET"
            exit_price = stop if stop_hit else target

            exit_fill = (
                exit_price * (1 - SLIPPAGE)
                if side == 1
                else exit_price * (1 + SLIPPAGE)
            )

            exit_fee = abs(exit_fill * qty) * FEE_RATE
            gross = (exit_fill - entry) * qty * side
            net = gross - entry_fee - exit_fee
            equity += net

            trades.append(
                {
                    "symbol": symbol,
                    "side": "LONG" if side == 1 else "SHORT",
                    "entry_time": str(t),
                    "exit_time": str(t),
                    "entry": entry,
                    "exit": exit_fill,
                    "qty": qty,
                    "net_pnl": net,
                    "reason": reason,
                    "equity": equity
                }
            )

            position = None

    # Close remaining position at final available close.
    if position is not None:
        df = all_data[position["symbol"]]
        last = df.iloc[-1]
        raw_exit = float(last["close"])

        exit_fill = (
            raw_exit * (1 - SLIPPAGE)
            if position["side"] == 1
            else raw_exit * (1 + SLIPPAGE)
        )

        exit_fee = abs(exit_fill * position["qty"]) * FEE_RATE

        gross = (
            (exit_fill - position["entry"])
            * position["qty"]
            * position["side"]
        )

        net = gross - position["entry_fee"] - exit_fee
        equity += net

        trades.append(
            {
                "symbol": position["symbol"],
                "side": "LONG" if position["side"] == 1 else "SHORT",
                "entry_time": str(position["entry_time"]),
                "exit_time": str(df.index[-1]),
                "entry": position["entry"],
                "exit": exit_fill,
                "qty": position["qty"],
                "net_pnl": net,
                "reason": "END",
                "equity": equity
            }
        )

    result = pd.DataFrame(trades)

    if result.empty:
        wins = 0
        win_rate = 0.0
        total_pnl = 0.0
        profit_factor = 0.0
    else:
        wins = int((result["net_pnl"] > 0).sum())
        win_rate = wins / len(result) * 100
        total_pnl = float(result["net_pnl"].sum())

        profits = result.loc[result["net_pnl"] > 0, "net_pnl"].sum()
        losses = abs(result.loc[result["net_pnl"] < 0, "net_pnl"].sum())

        profit_factor = (
            float(profits / losses) if losses > 0 else None
        )

    summary = {
        "data_source": "OKX public API",
        "instruments": SYMBOLS,
        "period_start": str(START),
        "period_end": str(END),
        "initial_equity": INITIAL_EQUITY,
        "final_equity": round(equity, 4),
        "total_net_pnl": round(total_pnl, 4),
        "total_return_pct": round(
            (equity / INITIAL_EQUITY - 1) * 100, 4
        ),
        "trade_count": len(result),
        "wins": wins,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": (
            round(profit_factor, 4)
            if profit_factor is not None else None
        ),
        "max_drawdown_pct": round(max_drawdown * 100, 4),
        "fee_per_side": FEE_RATE,
        "slippage_per_side": SLIPPAGE,
        "funding_rate": "NOT INCLUDED - five-year coverage not verified",
        "warning": (
            "Historical funding costs are not included. "
            "Results are not a complete funding-adjusted perpetual backtest."
        )
    }

    result.to_csv("backtest_trades.csv", index=False)

    with open("backtest_report.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("\n===== OKX FIVE-YEAR BACKTEST =====")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    all_data = {}

    for symbol in SYMBOLS:
        raw = fetch_candles(symbol)
        signals = build_signals(raw)

        signals = signals[
            (signals.index >= START)
            & (signals.index < END)
        ]

        if signals.empty:
            raise RuntimeError(f"No backtest data for {symbol}")

        all_data[symbol] = signals

    backtest(all_data)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
OKX BTC/ETH 5-year historical backtest.
Public market data only.
No API keys. No account access. No orders.
"""

import time
import json
import requests
import numpy as np
import pandas as pd
from datetime import datetime, timezone

BASE_URL = "https://www.okx.com"

SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]

START = pd.Timestamp("2021-12-03", tz="UTC")
END = pd.Timestamp("2026-12-03", tz="UTC")
WARMUP_DAYS = 250

INITIAL_EQUITY = 70000.0
RISK_PER_TRADE = 70.0
MAX_NOTIONAL = 3500.0

FEE_RATE = 0.0005
SLIPPAGE = 0.0002

ATR_MULTIPLIER = 1.5
REWARD_RISK = 2.0

session = requests.Session()
session.headers.update({"User-Agent": "OKX-Historical-Backtest/1.0"})


def get_json(path, params):
    url = BASE_URL + path
    for attempt in range(6):
        try:
            response = session.get(url, params=params, timeout=30)
            response.raise_for_status()
            result = response.json()

            if result.get("code") != "0":
                raise RuntimeError(
                    f"OKX API error: {result.get('code')} "
                    f"{result.get('msg')}"
                )

            return result.get("data", [])

        except Exception:
            if attempt == 5:
                raise
            time.sleep(2 ** attempt)


def fetch_candles(inst_id):
    print(f"Downloading OKX data: {inst_id}")

    start_ms = int(
        (START - pd.Timedelta(days=WARMUP_DAYS)).timestamp() * 1000
    )
    end_ms = int(END.timestamp() * 1000)

    cursor = end_ms
    records = []
    seen = set()

    while cursor > start_ms:
        rows = get_json(
            "/api/v5/market/history-candles",
            {
                "instId": inst_id,
                "bar": "15m",
                "after": str(cursor),
                "limit": "300"
            }
        )

        if not rows:
            break

        oldest = None

        for row in rows:
            ts = int(row[0])

            if start_ms <= ts <= end_ms and ts not in seen:
                records.append(row)
                seen.add(ts)

            if oldest is None or ts < oldest:
                oldest = ts

        if oldest is None or oldest >= cursor:
            break

        cursor = oldest
        time.sleep(0.13)

        if len(records) % 3000 < 300:
            print(f"{inst_id}: downloaded {len(records)} candles")

    if not records:
        raise RuntimeError(f"No historical candles returned for {inst_id}")

    df = pd.DataFrame(
        records,
        columns=[
            "ts", "open", "high", "low", "close",
            "volume", "volCcy", "volCcyQuote", "confirm"
        ]
    )

    df["ts"] = pd.to_datetime(
        df["ts"].astype("int64"), unit="ms", utc=True
    )

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = (
        df.drop_duplicates("ts")
          .sort_values("ts")
          .set_index("ts")
    )

    df = df[["open", "high", "low", "close"]].dropna()

    df = df[
        (df.index >= START - pd.Timedelta(days=WARMUP_DAYS))
        & (df.index < END)
    ]

    if df.empty:
        raise RuntimeError(f"Empty candle data for {inst_id}")

    print(
        f"{inst_id}: {len(df)} candles, "
        f"{df.index.min()} to {df.index.max()}"
    )

    return df


def add_indicators(df):
    df = df.copy()

    df["ema20"] = df["close"].ewm(
        span=20, adjust=False
    ).mean()

    df["ema50"] = df["close"].ewm(
        span=50, adjust=False
    ).mean()

    delta = df["close"].diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    avg_loss = loss.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    prev_close = df["close"].shift(1)

    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs()
        ],
        axis=1
    ).max(axis=1)

    df["atr"] = tr.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    return df


def higher_timeframe(df, rule):
    agg = df.resample(
        rule, closed="left", label="right"
    ).agg(
        {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last"
        }
    ).dropna()

    return add_indicators(agg)


def build_signals(df):
    base = df.copy()

    # 15-minute candles
    m15 = add_indicators(base)

    # Higher timeframe candles
    timeframes = {
        "1h": "1h",
        "4h": "4h",
        "1d": "1D",
        "1w": "W-MON"
    }

    for name, rule in timeframes.items():
        higher = higher_timeframe(base, rule)

        higher[name + "_bull"] = (
            (higher["close"] > higher["ema20"])
            & (higher["ema20"] > higher["ema50"])
        )

        higher[name + "_bear"] = (
            (higher["close"] < higher["ema20"])
            & (higher["ema20"] < higher["ema50"])
        )

        features = higher[
            [name + "_bull", name + "_bear"]
        ].copy()

        features.index.name = "available_at"

        m15 = pd.merge_asof(
            m15.sort_index(),
            features.sort_index(),
            left_index=True,
            right_index=True,
            direction="backward"
        )

    bull_columns = [
        "1h_bull", "4h_bull", "1d_bull", "1w_bull"
    ]

    bear_columns = [
        "1h_bear", "4h_bear", "1d_bear", "1w_bear"
    ]

    all_bull = m15[bull_columns].fillna(False).all(axis=1)
    all_bear = m15[bear_columns].fillna(False).all(axis=1)

    rsi_cross_up = (
        (m15["rsi"] > 50)
        & (m15["rsi"].shift(1) <= 50)
    )

    rsi_cross_down = (
        (m15["rsi"] < 50)
        & (m15["rsi"].shift(1) >= 50)
    )

    m15["signal"] = 0

    m15.loc[
        all_bull & rsi_cross_up
        & (m15["close"] > m15["ema20"]),
        "signal"
    ] = 1

    m15.loc[
        all_bear & rsi_cross_down
        & (m15["close"] < m15["ema20"]),
        "signal"
    ] = -1

    # Use candle close timestamps for the backtest timeline.
    m15.index = m15.index + pd.Timedelta(minutes=15)

    return m15


def backtest(all_data):
    equity = INITIAL_EQUITY
    peak_equity = equity
    max_drawdown = 0.0

    position = None
    trades = []
    timeline = sorted(
        set().union(*(set(df.index) for df in all_data.values()))
    )

    for t in timeline:
        # Manage existing position first.
        if position is not None:
            df = all_data[position["symbol"]]

            if t in df.index:
                bar = df.loc[t]

                stop_hit = (
                    bar["low"] <= position["stop"]
                    if position["side"] == 1
                    else bar["high"] >= position["stop"]
                )

                target_hit = (
                    bar["high"] >= position["target"]
                    if position["side"] == 1
                    else bar["low"] <= position["target"]
                )

                exit_price = None
                reason = None

                # Conservative rule: stop wins if both touched.
                if stop_hit:
                    exit_price = position["stop"]
                    reason = "STOP"
                elif target_hit:
                    exit_price = position["target"]
                    reason = "TARGET"

                if exit_price is not None:
                    if position["side"] == 1:
                        exit_fill = exit_price * (1 - SLIPPAGE)
                    else:
                        exit_fill = exit_price * (1 + SLIPPAGE)

                    exit_fee = (
                        abs(exit_fill * position["qty"]) * FEE_RATE
                    )

                    gross = (
                        (exit_fill - position["entry"])
                        * position["qty"]
                        * position["side"]
                    )

                    net = gross - position["entry_fee"] - exit_fee
                    equity += net

                    trades.append(
                        {
                            "symbol": position["symbol"],
                            "side": "LONG" if position["side"] == 1 else "SHORT",
                            "entry_time": str(position["entry_time"]),
                            "exit_time": str(t),
                            "entry": position["entry"],
                            "exit": exit_fill,
                            "qty": position["qty"],
                            "net_pnl": net,
                            "reason": reason,
                            "equity": equity
                        }
                    )

                    position = None

        # Mark-to-market equity for drawdown monitoring.
        floating = 0.0

        if position is not None:
            df = all_data[position["symbol"]]
            if t in df.index:
                close = df.loc[t, "close"]
                floating = (
                    (close - position["entry"])
                    * position["qty"]
                    * position["side"]
                )

        current_equity = equity + floating
        peak_equity = max(peak_equity, current_equity)

        if peak_equity > 0:
            dd = (peak_equity - current_equity) / peak_equity
            max_drawdown = max(max_drawdown, dd)

        if position is not None:
            continue

        # Signals are generated on the previous completed candle.
        candidates = []

        for symbol, df in all_data.items():
            idx = df.index.get_indexer([t])[0]

            if idx <= 0:
                continue

            previous = df.iloc[idx - 1]

            if previous["signal"] in (1, -1):
                candidates.append(
                    (symbol, int(previous["signal"]), previous)
                )

        # If BTC and ETH signal simultaneously, skip both.
        if len(candidates) != 1:
            continue

        symbol, side, signal_bar = candidates[0]
        df = all_data[symbol]

        if t not in df.index:
            continue

        bar = df.loc[t]
        raw_entry = float(bar["open"])
        atr = float(signal_bar["atr"])

        if not np.isfinite(atr) or atr <= 0:
            continue

        if side == 1:
            entry = raw_entry * (1 + SLIPPAGE)
            stop = entry - ATR_MULTIPLIER * atr
            target = entry + REWARD_RISK * (entry - stop)
        else:
            entry = raw_entry * (1 - SLIPPAGE)
            stop = entry + ATR_MULTIPLIER * atr
            target = entry - REWARD_RISK * (stop - entry)

        stop_distance = abs(entry - stop)

        if stop_distance <= 0:
            continue

        qty_by_risk = RISK_PER_TRADE / stop_distance
        qty_by_notional = MAX_NOTIONAL / entry
        qty = min(qty_by_risk, qty_by_notional)

        entry_fee = abs(entry * qty) * FEE_RATE

        position = {
            "symbol": symbol,
            "side": side,
            "entry": entry,
            "stop": stop,
            "target": target,
            "qty": qty,
            "entry_fee": entry_fee,
            "entry_time": t
        }

        # Entry candle is also checked for stop/target.
        stop_hit = (
            bar["low"] <= stop if side == 1
            else bar["high"] >= stop
        )

        target_hit = (
            bar["high"] >= target if side == 1
            else bar["low"] <= target
        )

        if stop_hit or target_hit:
            reason = "STOP" if stop_hit else "TARGET"
            exit_price = stop if stop_hit else target

            exit_fill = (
                exit_price * (1 - SLIPPAGE)
                if side == 1
                else exit_price * (1 + SLIPPAGE)
            )

            exit_fee = abs(exit_fill * qty) * FEE_RATE
            gross = (exit_fill - entry) * qty * side
            net = gross - entry_fee - exit_fee
            equity += net

            trades.append(
                {
                    "symbol": symbol,
                    "side": "LONG" if side == 1 else "SHORT",
                    "entry_time": str(t),
                    "exit_time": str(t),
                    "entry": entry,
                    "exit": exit_fill,
                    "qty": qty,
                    "net_pnl": net,
                    "reason": reason,
                    "equity": equity
                }
            )

            position = None

    # Close remaining position at final available close.
    if position is not None:
        df = all_data[position["symbol"]]
        last = df.iloc[-1]
        raw_exit = float(last["close"])

        exit_fill = (
            raw_exit * (1 - SLIPPAGE)
            if position["side"] == 1
            else raw_exit * (1 + SLIPPAGE)
        )

        exit_fee = abs(exit_fill * position["qty"]) * FEE_RATE

        gross = (
            (exit_fill - position["entry"])
            * position["qty"]
            * position["side"]
        )

        net = gross - position["entry_fee"] - exit_fee
        equity += net

        trades.append(
            {
                "symbol": position["symbol"],
                "side": "LONG" if position["side"] == 1 else "SHORT",
                "entry_time": str(position["entry_time"]),
                "exit_time": str(df.index[-1]),
                "entry": position["entry"],
                "exit": exit_fill,
                "qty": position["qty"],
                "net_pnl": net,
                "reason": "END",
                "equity": equity
            }
        )

    result = pd.DataFrame(trades)

    if result.empty:
        wins = 0
        win_rate = 0.0
        total_pnl = 0.0
        profit_factor = 0.0
    else:
        wins = int((result["net_pnl"] > 0).sum())
        win_rate = wins / len(result) * 100
        total_pnl = float(result["net_pnl"].sum())

        profits = result.loc[result["net_pnl"] > 0, "net_pnl"].sum()
        losses = abs(result.loc[result["net_pnl"] < 0, "net_pnl"].sum())

        profit_factor = (
            float(profits / losses) if losses > 0 else None
        )

    summary = {
        "data_source": "OKX public API",
        "instruments": SYMBOLS,
        "period_start": str(START),
        "period_end": str(END),
        "initial_equity": INITIAL_EQUITY,
        "final_equity": round(equity, 4),
        "total_net_pnl": round(total_pnl, 4),
        "total_return_pct": round(
            (equity / INITIAL_EQUITY - 1) * 100, 4
        ),
        "trade_count": len(result),
        "wins": wins,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": (
            round(profit_factor, 4)
            if profit_factor is not None else None
        ),
        "max_drawdown_pct": round(max_drawdown * 100, 4),
        "fee_per_side": FEE_RATE,
        "slippage_per_side": SLIPPAGE,
        "funding_rate": "NOT INCLUDED - five-year coverage not verified",
        "warning": (
            "Historical funding costs are not included. "
            "Results are not a complete funding-adjusted perpetual backtest."
        )
    }

    result.to_csv("backtest_trades.csv", index=False)

    with open("backtest_report.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("\n===== OKX FIVE-YEAR BACKTEST =====")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    all_data = {}

    for symbol in SYMBOLS:
        raw = fetch_candles(symbol)
        signals = build_signals(raw)

        signals = signals[
            (signals.index >= START)
            & (signals.index < END)
        ]

        if signals.empty:
            raise RuntimeError(f"No backtest data for {symbol}")

        all_data[symbol] = signals

    backtest(all_data)


if __name__ == "__main__":
    main()
