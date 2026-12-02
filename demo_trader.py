
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
OKX Demo Trading System - Phase 1

SIMULATED ACCOUNT ONLY.
READ-ONLY PREFLIGHT.

This script:
- Reads BTC/ETH 15m market candles.
- Reads OKX account configuration and balance.
- Checks cross margin, hedge mode and leverage.
- NEVER places, amends or cancels orders.
- NEVER changes account settings.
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
# 1. SYSTEM CONFIGURATION
# ============================================================

BASE_URL = "https://www.okx.com"

# Force simulated trading header on every request.
SIMULATED_TRADING = "1"

SYMBOLS = [
    "BTC-USDT-SWAP",
    "ETH-USDT-SWAP",
]

BAR = "15m"

# User-approved risk parameters.
REFERENCE_EQUITY = 70000.0
RISK_FRACTION = 0.001
MAX_NOTIONAL_USDT = 3500.0
MAX_POSITIONS = 1

EXPECTED_LEVERAGE = "10"
EXPECTED_MARGIN_MODE = "cross"
EXPECTED_POSITION_MODE = "long_short_mode"

TIMEOUT = 20


# ============================================================
# 2. API CREDENTIALS
# ============================================================

API_KEY = os.getenv("OKX_DEMO_API_KEY", "").strip()
API_SECRET = os.getenv("OKX_DEMO_SECRET", "").strip()
API_PASSPHRASE = os.getenv("OKX_DEMO_PASSPHRASE", "").strip()


# ============================================================
# 3. BASIC UTILITIES
# ============================================================

def log(message):
    print(message, flush=True)


def fail(message):
    log("[ERROR] " + message)
    sys.exit(1)


def utc_timestamp():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def http_request(method, path, params=None, private=False):
    """
    Read-only HTTP request.
    No POST, PUT or DELETE operations are permitted.
    """

    method = method.upper()

    if method != "GET":
        fail("安全限制：程序只允许 GET 请求。")

    if params:
        path = path + "?" + urlencode(params)

    url = BASE_URL + path

    headers = {
    "Accept": "application/json",
    "User-Agent": "OKX-Demo-Preflight/1.0 (Read-Only)",
    "x-simulated-trading": SIMULATED_TRADING,
    }

    if private:
        if not API_KEY or not API_SECRET or not API_PASSPHRASE:
            fail("缺少模拟盘 API Secrets。")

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
        url,
        headers=headers,
        method=method,
    )

    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read().decode("utf-8")
            result = json.loads(raw)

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
        fail("API 返回的数据格式异常。")

    if str(result.get("code", "")) != "0":
        fail(
            "OKX API 返回错误："
            + str(result.get("code"))
            + " / "
            + str(result.get("msg"))
        )

    return result.get("data", [])


# ============================================================
# 4. PUBLIC MARKET CHECK
# ============================================================

def check_market():
    log("\n========== MARKET CHECK ==========")

    for symbol in SYMBOLS:
        data = http_request(
            "GET",
            "/api/v5/market/candles",
            {
                "instId": symbol,
                "bar": BAR,
                "limit": "3",
            },
        )

        if len(data) < 2:
            fail(symbol + " K线数据不足。")

        # OKX returns newest candles first.
        # Index 0 may still be forming.
        candle = data[1]

        timestamp = candle[0]
        open_price = float(candle[1])
        high_price = float(candle[2])
        low_price = float(candle[3])
        close_price = float(candle[4])
        volume = float(candle[5])

        log("[OK] " + symbol)
        log("  已收盘K线时间戳：" + str(timestamp))
        log("  Open: " + str(open_price))
        log("  High: " + str(high_price))
        log("  Low: " + str(low_price))
        log("  Close: " + str(close_price))
        log("  Volume: " + str(volume))


# ============================================================
# 5. ACCOUNT CONFIGURATION CHECK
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

    config = data[0]

    position_mode = str(config.get("posMode", ""))

    log("账户持仓模式：" + position_mode)

    if position_mode != EXPECTED_POSITION_MODE:
        fail(
            "持仓模式不符合要求。"
            "预期："
            + EXPECTED_POSITION_MODE
            + "；实际："
            + position_mode
        )

    log("[OK] 双向持仓模式检查通过。")


# ============================================================
# 6. ACCOUNT BALANCE CHECK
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

    if total_equity == "":
        fail("账户总权益字段缺失。")

    try:
        total_equity_value = float(total_equity)
    except (ValueError, TypeError):
        fail("账户总权益格式异常。")

    log("账户总权益（USD计价）：" + str(total_equity_value))

    details = account.get("details", [])

    usdt_found = False

    for item in details:
        if item.get("ccy") == "USDT":
            usdt_found = True
            log("USDT余额：" + str(item.get("cashBal", "")))
            log("USDT可用余额：" + str(item.get("availBal", "")))

    if not usdt_found:
        log("[WARNING] 未找到独立的 USDT 余额记录。")

    if total_equity_value <= 0:
        fail("账户总权益异常。")

    return total_equity_value


# ============================================================
# 7. LEVERAGE AND MARGIN MODE CHECK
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
                    symbol
                    + " "
                    + side
                    + " 方向未返回杠杆信息。"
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
                    + " 杠杆或全仓模式不符合预期。"
                    + "程序不会自动修改账户设置。"
                )

            log("[OK] " + symbol + " " + side + " 检查通过。")


# ============================================================
# 8. MAIN
# ============================================================

def main():
    log("========================================")
    log("OKX DEMO READ-ONLY PREFLIGHT")
    log("模拟盘只读预检程序")
    log("========================================")

    log("交易模式：模拟盘")
    log("下单功能：永久关闭")
    log("撤单功能：永久关闭")
    log("账户设置修改：永久关闭")
    log("K线周期：" + BAR)
    log("交易品种：" + ", ".join(SYMBOLS))

    log("\n========== RISK PARAMETERS ==========")
    log("参考权益：" + str(REFERENCE_EQUITY) + " USDT")
    log("单笔计划风险：" + str(RISK_FRACTION * 100) + "%")
    log(
        "计划风险金额："
        + str(REFERENCE_EQUITY * RISK_FRACTION)
        + " USDT"
    )
    log("最大名义仓位上限：" + str(MAX_NOTIONAL_USDT) + " USDT")
    log("最大同时持仓数：" + str(MAX_POSITIONS))
    log("注意：以上仅为配置参数，不代表实际风险保证。")

    if not API_KEY or not API_SECRET or not API_PASSPHRASE:
        fail("GitHub Actions Secrets 不完整。")

    check_market()
    check_account_config()
    check_balance()
    check_leverage()

    log("\n========================================")
    log("[OK] Read-only preflight passed")
    log("模拟盘只读预检全部通过。")
    log("当前程序没有发送任何交易订单。")
    log("========================================")


if __name__ == "__main__":
    main()
