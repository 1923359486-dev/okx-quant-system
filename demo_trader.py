
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
OKX Multi-Timeframe Confluence System
Phase 2: BTC/ETH 5-timeframe analysis.

DEMO ACCOUNT PREFLIGHT + MARKET ANALYSIS ONLY.
READ ONLY.
NO ORDER PLACEMENT.
NO ORDER AMENDMENT.
NO ORDER CANCELLATION.
NO ACCOUNT SETTING CHANGES.
"""

import os
import sys
import json
import hmac
import base64
import hashlib

from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


# ============================================================
# 1. CONFIGURATION
# ============================================================

BASE_URL = "https://www.okx.com"

SIMULATED_TRADING = "1"

SYMBOLS = [
    "BTC-USDT-SWAP",
    "ETH-USDT-SWAP",
]

TIMEFRAMES = [
    "1W",
    "1D",
    "4H",
    "1H",
    "15m",
]

CANDLE_LIMIT = "100"

REFERENCE_EQUITY = 70000.0
RISK_FRACTION = 0.001
MAX_NOTIONAL_USDT = 3500.0
MAX_POSITIONS = 1

EXPECTED_LEVERAGE = "10"
EXPECTED_MARGIN_MODE = "cross"
EXPECTED_POSITION_MODE = "long_short_mode"

API_KEY = os.getenv("OKX_DEMO_API_KEY", "").strip()
API_SECRET = os.getenv("OKX_DEMO_SECRET", "").strip()
API_PASSPHRASE = os.getenv(
    "OKX_DEMO_PASSPHRASE", ""
).strip()

TIMEOUT = 25


# ============================================================
# 2. LOGGING
# ============================================================

def log(message):
    print(message, flush=True)


def fail(message):
    log("\n[ERROR] " + message)
    sys.exit(1)


def utc_timestamp():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


# ============================================================
# 3. READ-ONLY HTTP REQUEST
# ============================================================

def http_request(method, path, params=None, private=False):

    method = method.upper()

    # Strict safety: GET only.
    if method != "GET":
        fail("安全限制：只允许 GET 请求。")

    if params:
        path = path + "?" + urlencode(params)

    headers = {
        "Accept": "application/json",
        "User-Agent": "OKX-Demo-Preflight/1.0 (Read-Only)",
        "x-simulated-trading": SIMULATED_TRADING,
    }

    if private:

        if not API_KEY or not API_SECRET or not API_PASSPHRASE:
            fail("GitHub Actions API Secrets 不完整。")

        timestamp = utc_timestamp()
        body = ""

        prehash = timestamp + method + path + body

        signature = hmac.new(
            API_SECRET.encode("utf-8"),
            prehash.encode("utf-8"),
            hashlib.sha256,
        ).digest()

        signature = base64.b64encode(signature).decode()

        headers.update({
            "OK-ACCESS-KEY": API_KEY,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": API_PASSPHRASE,
        })

    request = Request(
        BASE_URL + path,
        headers=headers,
        method=method,
    )

    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

    except HTTPError as exc:

        try:
            error_body = exc.read().decode("utf-8")
        except Exception:
            error_body = "无法读取错误详情"

        fail(
            "HTTP 请求失败，状态码："
            + str(exc.code)
            + "\n服务器返回："
            + error_body[:1500]
        )

    except URLError as exc:
        fail("网络连接失败：" + str(exc.reason))

    except Exception as exc:
        fail("请求处理失败：" + str(exc))

    if not isinstance(result, dict):
        fail("API 返回格式异常。")

    if str(result.get("code", "")) != "0":
        fail(
            "OKX API 错误："
            + str(result.get("code"))
            + " / "
            + str(result.get("msg"))
        )

    return result.get("data", [])


# ============================================================
# 4. CANDLE DATA
# ============================================================

def get_closed_candles(symbol, timeframe):

    data = http_request(
        "GET",
        "/api/v5/market/candles",
        {
            "instId": symbol,
            "bar": timeframe,
            "limit": CANDLE_LIMIT,
        },
    )

    if not data:
        fail(symbol + " " + timeframe + " 没有K线数据。")

    candles = []

    for item in data:

        if len(item) < 5:
            continue

        # OKX candle field 8:
        # 1 = completed, 0 = forming.
        if len(item) > 8 and str(item[8]) != "1":
            continue

        try:
            candles.append({
                "timestamp": int(item[0]),
                "open": float(item[1]),
                "high": float(item[2]),
                "low": float(item[3]),
                "close": float(item[4]),
                "volume": float(item[5]),
            })
        except (ValueError, TypeError, IndexError):
            continue

    # OKX normally returns newest first.
    candles.sort(key=lambda x: x["timestamp"])

    # Remove duplicate timestamps.
    unique = {}
    for candle in candles:
        unique[candle["timestamp"]] = candle

    candles = list(unique.values())

    if len(candles) < 60:
        fail(
            symbol + " " + timeframe
            + " 已收盘K线不足60根，无法可靠计算指标。"
        )

    return candles


# ============================================================
# 5. EMA
# ============================================================

def ema_series(values, period):

    if len(values) < period:
        raise ValueError("EMA 数据长度不足")

    alpha = 2.0 / (period + 1.0)

    result = [None] * len(values)

    initial = sum(values[:period]) / period
    result[period - 1] = initial

    current = initial

    for i in range(period, len(values)):
        current = (
            values[i] * alpha
            + current * (1.0 - alpha)
        )
        result[i] = current

    return result


# ============================================================
# 6. RSI - WILDER METHOD
# ============================================================

def rsi_series(values, period=14):

    result = [None] * len(values)

    if len(values) <= period:
        raise ValueError("RSI 数据长度不足")

    gains = []
    losses = []

    for i in range(1, period + 1):

        change = values[i] - values[i - 1]

        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def calculate_rsi(gain, loss):

        if gain == 0 and loss == 0:
            return 50.0

        if loss == 0:
            return 100.0

        rs = gain / loss
        return 100.0 - (100.0 / (1.0 + rs))

    result[period] = calculate_rsi(
        avg_gain,
        avg_loss,
    )

    for i in range(period + 1, len(values)):

        change = values[i] - values[i - 1]

        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        avg_gain = (
            avg_gain * (period - 1) + gain
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + loss
        ) / period

        result[i] = calculate_rsi(
            avg_gain,
            avg_loss,
        )

    return result


# ============================================================
# 7. INDICATOR CALCULATION
# ============================================================

def calculate_indicators(candles):

    closes = [x["close"] for x in candles]

    ema20 = ema_series(closes, 20)
    ema50 = ema_series(closes, 50)
    rsi14 = rsi_series(closes, 14)

    index = len(closes) - 1

    return {
        "close": closes[index],
        "ema20": ema20[index],
        "ema50": ema50[index],
        "rsi14": rsi14[index],
        "previous_rsi14": rsi14[index - 1],
        "timestamp": candles[index]["timestamp"],
    }


# ============================================================
# 8. HIGHER TIMEFRAME DIRECTION
# ============================================================

def determine_trend(indicators):

    close = indicators["close"]
    ema20 = indicators["ema20"]
    ema50 = indicators["ema50"]
    rsi = indicators["rsi14"]

    if (
        ema20 > ema50
        and close > ema20
        and rsi > 50
    ):
        return "LONG"

    if (
        ema20 < ema50
        and close < ema20
        and rsi < 50
    ):
        return "SHORT"

    return "NEUTRAL"


# ============================================================
# 9. 15-MINUTE ENTRY TRIGGER
# ============================================================

def determine_15m_trigger(indicators):

    close = indicators["close"]
    ema20 = indicators["ema20"]

    current_rsi = indicators["rsi14"]
    previous_rsi = indicators["previous_rsi14"]

    if previous_rsi is None or current_rsi is None:
        return "NEUTRAL"

    # Long trigger:
    # RSI crosses above 50 and close is above EMA20.
    if (
        previous_rsi <= 50
        and current_rsi > 50
        and close > ema20
    ):
        return "LONG"

    # Short trigger:
    # RSI crosses below 50 and close is below EMA20.
    if (
        previous_rsi >= 50
        and current_rsi < 50
        and close < ema20
    ):
        return "SHORT"

    return "NEUTRAL"


# ============================================================
# 10. FIVE-TIMEFRAME CONFLUENCE
# ============================================================

def analyze_symbol(symbol):

    log("\n========================================")
    log("分析品种：" + symbol)
    log("========================================")

    results = {}

    for timeframe in TIMEFRAMES:

        candles = get_closed_candles(
            symbol,
            timeframe,
        )

        indicators = calculate_indicators(candles)

        if timeframe == "15m":
            direction = determine_15m_trigger(indicators)
        else:
            direction = determine_trend(indicators)

        results[timeframe] = {
            "direction": direction,
            "indicators": indicators,
        }

        log("\n周期：" + timeframe)
        log("方向：" + direction)
        log("收盘价：" + str(round(indicators["close"], 6)))
        log("EMA20：" + str(round(indicators["ema20"], 6)))
        log("EMA50：" + str(round(indicators["ema50"], 6)))
        log("RSI14：" + str(round(indicators["rsi14"], 2)))

    higher_timeframes = [
        "1W",
        "1D",
        "4H",
        "1H",
    ]

    higher_directions = [
        results[x]["direction"]
        for x in higher_timeframes
    ]

    trigger = results["15m"]["direction"]

    all_long = (
        all(x == "LONG" for x in higher_directions)
        and trigger == "LONG"
    )

    all_short = (
        all(x == "SHORT" for x in higher_directions)
        and trigger == "SHORT"
    )

    log("\n---------- 严格共振结果 ----------")

    if all_long:

        log("[SIGNAL] LONG")
        log("五个周期全部满足多头共振条件。")
        return "LONG"

    if all_short:

        log("[SIGNAL] SHORT")
        log("五个周期全部满足空头共振条件。")
        return "SHORT"

    log("[WAIT] NEUTRAL")
    log("五周期没有全部同向，不生成入场信号。")

    for timeframe in TIMEFRAMES:

        direction = results[timeframe]["direction"]

        log(
            "未满足条件："
            + timeframe
            + " 当前为 "
            + direction
        )

    return "NEUTRAL"


# ============================================================
# 11. ACCOUNT CONFIGURATION CHECK
# ============================================================

def check_account_config():

    log("\n========== ACCOUNT CONFIG ==========")

    data = http_request(
        "GET",
        "/api/v5/account/config",
        private=True,
    )

    if not data:
        fail("无法读取账户配置。")

    position_mode = str(data[0].get("posMode", ""))

    log("持仓模式：" + position_mode)

    if position_mode != EXPECTED_POSITION_MODE:
        fail("账户持仓模式与预期不一致。")

    log("[OK] 双向持仓模式检查通过。")


# ============================================================
# 12. BALANCE CHECK
# ============================================================

def check_balance():

    log("\n========== ACCOUNT BALANCE ==========")

    data = http_request(
        "GET",
        "/api/v5/account/balance",
        private=True,
    )

    if not data:
        fail("无法读取模拟盘余额。")

    account = data[0]

    total_equity = account.get("totalEq", "")

    try:
        total_equity = float(total_equity)
    except (ValueError, TypeError):
        fail("账户总权益数据异常。")

    log("账户总权益（USD计价）：" + str(total_equity))

    for item in account.get("details", []):

        if item.get("ccy") == "USDT":

            log("USDT余额：" + str(item.get("cashBal", "")))
            log("USDT可用余额：" + str(item.get("availBal", "")))

    if total_equity <= 0:
        fail("账户总权益异常。")


# ============================================================
# 13. LEVERAGE CHECK
# ============================================================

def check_leverage():

    log("\n========== LEVERAGE CHECK ==========")

    for symbol in SYMBOLS:

        for side in ("long", "short"):

            data = http_request(
                "GET",
                "/api/v5/account/leverage-info",
                {
                    "instId": symbol,
                    "mgnMode": EXPECTED_MARGIN_MODE,
                    "posSide": side,
                },
                private=True,
            )

            if not data:
                fail(
                    symbol + " "
                    + side + " 杠杆信息缺失。"
                )

            matched = False

            for item in data:

                actual_mode = str(item.get("mgnMode", ""))
                actual_leverage = str(item.get("lever", ""))
                actual_side = str(item.get("posSide", ""))

                log(
                    symbol
                    + " / "
                    + side
                    + " / margin="
                    + actual_mode
                    + " / leverage="
                    + actual_leverage
                    + " / posSide="
                    + actual_side
                )

                if (
                    actual_mode == EXPECTED_MARGIN_MODE
                    and actual_leverage == EXPECTED_LEVERAGE
                    and actual_side == side
                ):
                    matched = True

            if not matched:
                fail(
                    symbol
                    + " "
                    + side
                    + " 杠杆检查不符合预期。"
                    + "程序不会自动修改账户设置。"
                )

            log("[OK] " + symbol + " " + side + " 检查通过。")


# ============================================================
# 14. MAIN
# ============================================================

def main():

    log("========================================")
    log("OKX FIVE-TIMEFRAME CONFLUENCE SYSTEM")
    log("五周期严格共振分析系统")
    log("READ-ONLY / DEMO ONLY")
    log("========================================")

    log("交易品种：" + ", ".join(SYMBOLS))
    log("分析周期：" + ", ".join(TIMEFRAMES))

    log("\n========== RISK CONFIGURATION ==========")

    log("参考权益：" + str(REFERENCE_EQUITY) + " USDT")
    log("单笔计划风险：" + str(REFERENCE_EQUITY * RISK_FRACTION) + " USDT")
    log("最大名义仓位：" + str(MAX_NOTIONAL_USDT) + " USDT")
    log("最大同时持仓：" + str(MAX_POSITIONS))
    log("杠杆目标：" + EXPECTED_LEVERAGE + "倍")
    log("保证金模式：" + EXPECTED_MARGIN_MODE)
    log("持仓模式：" + EXPECTED_POSITION_MODE)

    log("\n安全限制：")
    log("只读取行情和账户信息。")
    log("不发送任何订单。")
    log("不修改账户设置。")

    if not API_KEY or not API_SECRET or not API_PASSPHRASE:
        fail("GitHub Actions Secrets 不完整。")

    # Market analysis.
    signals = {}

    for symbol in SYMBOLS:
        signals[symbol] = analyze_symbol(symbol)

    # Account read-only preflight.
    check_account_config()
    check_balance()
    check_leverage()

    # Final summary.
    log("\n========================================")
    log("FINAL SIGNAL SUMMARY")
    log("========================================")

    for symbol, signal in signals.items():
        log(symbol + " : " + signal)

    log("\n[OK] Read-only preflight passed")
    log("[OK] Five-timeframe analysis completed")
    log("本次运行没有发送任何交易订单。")


if __name__ == "__main__":
    main()
