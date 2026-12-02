
#!/usr/bin/env python3
# OKX Demo Trading System - Phase 1
# DEMO ONLY: read-only preflight. No order placement.

import os
import sys
import json
import hmac
import base64
import hashlib
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# 固定模拟盘 API 地址，不允许通过环境变量切换实盘
BASE_URL = "https://www.okx.com"
SIMULATED_TRADING = "1"

# 交易配置
SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"]
BAR = "15m"
LEVERAGE = "10"
MARGIN_MODE = "cross"
POSITION_MODE = "long_short_mode"

REFERENCE_EQUITY = 70000.0
RISK_FRACTION = 0.001
MAX_NOTIONAL = 3500.0
MAX_POSITIONS = 1

TIMEOUT = 15


def stop(message):
    print(f"[STOP] {message}")
    sys.exit(1)


def get_credentials():
    key = os.getenv("OKX_DEMO_API_KEY", "").strip()
    secret = os.getenv("OKX_DEMO_SECRET", "").strip()
    passphrase = os.getenv("OKX_DEMO_PASSPHRASE", "").strip()

    if not all([key, secret, passphrase]):
        stop("GitHub Secrets 不完整，请检查三个密钥名称。")

    return key, secret, passphrase


def timestamp():
    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")


def sign(secret, message):
    digest = hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode()


def request(method, path, private=False):
    headers = {
        "Content-Type": "application/json",
        "x-simulated-trading": SIMULATED_TRADING,
    }

    if private:
        key, secret, passphrase = get_credentials()
        ts = timestamp()
        signature = sign(secret, ts + method + path)

        headers.update({
            "OK-ACCESS-KEY": key,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": passphrase,
        })

    req = urllib.request.Request(
        BASE_URL + path,
        headers=headers,
        method=method
    )

    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        stop(f"请求失败：{type(exc).__name__}: {exc}")

    if result.get("code") != "0":
        stop(
            "OKX 返回错误："
            + str(result.get("code"))
            + " "
            + str(result.get("msg"))
        )

    return result.get("data", [])


def check_market():
    print("\n===== 公共行情检查 =====")

    for symbol in SYMBOLS:
        query = urllib.parse.urlencode({
            "instId": symbol,
            "bar": BAR,
            "limit": "3"
        })

        data = request(
            "GET",
            "/api/v5/market/candles?" + query
        )

        if not data:
            stop(f"{symbol} 没有获取到行情。")

        latest = data[0]
        print(
            f"{symbol}: 最新价格={latest[4]}, "
            f"K线时间戳={latest[0]}"
        )

    print("[OK] BTC 和 ETH 行情获取成功。")


def check_account():
    print("\n===== 模拟盘账户检查 =====")

    config = request(
        "GET",
        "/api/v5/account/config",
        private=True
    )

    if not config:
        stop("无法读取账户配置。")

    account = config[0]
    pos_mode = account.get("posMode")

    print("账户持仓模式：", pos_mode)

    if pos_mode != POSITION_MODE:
        stop("账户不是双向持仓模式，停止后续流程。")

    balance = request(
        "GET",
        "/api/v5/account/balance",
        private=True
    )

    if not balance:
        stop("无法读取模拟盘余额。")

    total_equity = float(balance[0].get("totalEq", 0) or 0)

    print(f"模拟盘账户总权益：{total_equity:.2f} USDT")

    if total_equity <= 0:
        stop("账户权益异常。")

    risk_budget = REFERENCE_EQUITY * RISK_FRACTION

    print(f"参考权益：{REFERENCE_EQUITY:.2f} USDT")
    print(f"单笔计划风险：{risk_budget:.2f} USDT")
    print(f"最大名义仓位：{MAX_NOTIONAL:.2f} USDT")
    print(f"目标杠杆：{LEVERAGE} 倍")
    print(f"保证金模式：{MARGIN_MODE}")
    print(f"最大同时持仓：{MAX_POSITIONS}")

    print("[OK] 模拟盘账户读取成功。")


def check_leverage():
    print("\n===== 杠杆设置检查 =====")

    for symbol in SYMBOLS:
        query = urllib.parse.urlencode({
            "instId": symbol,
            "mgnMode": MARGIN_MODE
        })

        data = request(
            "GET",
            "/api/v5/account/leverage-info?" + query,
            private=True
        )

        if not data:
            stop(f"{symbol} 无法读取杠杆信息。")

        sides = {
            item.get("posSide"): item.get("lever")
            for item in data
        }

        print(f"{symbol} 杠杆信息：{sides}")

        for side in ("long", "short"):
            if str(sides.get(side)) != LEVERAGE:
                stop(
                    f"{symbol} {side}方向杠杆不是"
                    f"{LEVERAGE}倍，停止检查。"
                )

    print("[OK] BTC、ETH 多空杠杆均为10倍。")


def main():
    print("=" * 48)
    print("OKX 模拟盘自动交易系统 - 第一阶段")
    print("模式：只读检查，不执行任何订单")
    print("模拟盘请求标识：x-simulated-trading: 1")
    print("=" * 48)

    get_credentials()
    check_market()
    check_account()
    check_leverage()

    print("\n" + "=" * 48)
    print("全部检查通过。")
    print("当前程序没有开仓、平仓或修改账户设置。")
    print("下一阶段：策略信号、仓位计算与模拟盘订单模块。")
    print("=" * 48)


if __name__ == "__main__":
    main()
