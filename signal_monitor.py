#!/usr/bin/env python3
"""OKX BTC/ETH 15m signal monitor. Public market data only; never places orders."""
import json, os, sys
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.parse import urlencode

BASE = os.getenv("OKX_API_BASE", "https://www.okx.com")
SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]
BAR = "15m"
LIMIT = "200"
EQUITY = float(os.getenv("REFERENCE_EQUITY_USDT", "500"))
RISK_FRACTION = 0.005        # 0.5% = 2.50 USDT on 500 USDT
MAX_NOTIONAL_FRACTION = 0.25 # cap reference exposure at 125 USDT, 1x basis
ATR_STOP_MULT = 1.5
REWARD_RISK = 2.0


def get_candles(inst_id):
    query = urlencode({"instId": inst_id, "bar": BAR, "limit": LIMIT})
    req = Request(f"{BASE}/api/v5/market/candles?{query}",
                  headers={"User-Agent": "OKX-15m-signal-monitor/1.0"})
    with urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if payload.get("code") != "0":
        raise RuntimeError(f"OKX API error for {inst_id}: {payload}")
    rows = payload.get("data", [])
    # OKX returns newest first. Keep only confirmed/closed candles (confirm='1').
    rows = [r for r in rows if len(r) >= 9 and r[8] == "1"]
    rows.reverse()
    if len(rows) < 60:
        raise RuntimeError(f"Not enough closed candles for {inst_id}: {len(rows)}")
    return [{
        "ts": int(r[0]), "open": float(r[1]), "high": float(r[2]),
        "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])
    } for r in rows]


def ema(values, period):
    alpha = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1 - alpha) * out[-1])
    return out


def rsi(values, period=14):
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i-1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    result = [None] * period
    result.append(100 if al == 0 else 100 - 100 / (1 + ag/al))
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        result.append(100 if al == 0 else 100 - 100 / (1 + ag/al))
    return result


def atr(candles, period=14):
    trs = []
    for i, c in enumerate(candles):
        if i == 0:
            tr = c["high"] - c["low"]
        else:
            prev = candles[i-1]["close"]
            tr = max(c["high"] - c["low"],
                     abs(c["high"] - prev), abs(c["low"] - prev))
        trs.append(tr)
    # Wilder smoothing
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def analyze(inst_id):
    candles = get_candles(inst_id)
    closes = [c["close"] for c in candles]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    r = rsi(closes, 14)
    m12, m26 = ema(closes, 12), ema(closes, 26)
    macd = [a-b for a, b in zip(m12, m26)]
    sig = ema(macd, 9)
    i = len(candles) - 1
    prev = i - 1
    side = "观望"
    if (e20[i] > e50[i] and closes[i] > e20[i] and
        52 <= r[i] <= 70 and macd[i] > sig[i] and macd[prev] <= sig[prev]):
        side = "做多候选"
    elif (e20[i] < e50[i] and closes[i] < e20[i] and
          30 <= r[i] <= 48 and macd[i] < sig[i] and macd[prev] >= sig[prev]):
        side = "做空候选"

    price = closes[i]
    a = atr(candles)
    stop_dist = ATR_STOP_MULT * a
    risk_budget = EQUITY * RISK_FRACTION
    max_notional = EQUITY * MAX_NOTIONAL_FRACTION
    # Notional is capped; the resulting loss at stop can be below risk budget.
    risk_sized_notional = (risk_budget * price / stop_dist) if stop_dist > 0 else 0
    notional = min(max_notional, risk_sized_notional)
    if side == "做多候选":
        stop = price - stop_dist
        target = price + REWARD_RISK * stop_dist
    elif side == "做空候选":
        stop = price + stop_dist
        target = price - REWARD_RISK * stop_dist
    else:
        stop = target = None
        notional = 0

    ts = datetime.fromtimestamp(candles[i]["ts"]/1000, timezone.utc)
    return {
        "instrument": inst_id,
        "timeframe": BAR,
        "closed_candle_utc": ts.isoformat(),
        "signal": side,
        "close": round(price, 8),
        "ema20": round(e20[i], 8),
        "ema50": round(e50[i], 8),
        "rsi14": round(r[i], 2),
        "macd": round(macd[i], 8),
        "macd_signal": round(sig[i], 8),
        "atr14": round(a, 8),
        "reference_entry": round(price, 8) if side != "观望" else None,
        "reference_stop": round(stop, 8) if stop is not None else None,
        "reference_take_profit_2R": round(target, 8) if target is not None else None,
        "reference_notional_usdt": round(notional, 2),
        "risk_budget_usdt": round(risk_budget, 2),
        "max_notional_usdt": round(max_notional, 2),
        "note": "仅为信号和参考计划；不构成订单，不含手续费/滑点/资金费率。"
    }


def main():
    results, errors = [], []
    for symbol in SYMBOLS:
        try:
            results.append(analyze(symbol))
        except Exception as exc:
            errors.append({"instrument": symbol, "error": str(exc)})
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "PUBLIC_DATA_SIGNAL_ONLY_NO_ORDER_EXECUTION",
        "reference_equity_usdt": EQUITY,
        "risk_fraction": RISK_FRACTION,
        "results": results,
        "errors": errors
    }
    os.makedirs("reports", exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = f"reports/signal-{stamp}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if errors and not results:
        sys.exit(1)


if __name__ == "__main__":
    main()
