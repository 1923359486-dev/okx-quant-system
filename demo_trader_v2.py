
#!/usr/bin/env python3
"""
OKX V2.0 demo trading safety bootstrap.
No live-account trading.
"""
import os
import sys
import json

def main():
    if os.getenv("OKX_DEMO_TRADING") != "1":
        raise RuntimeError("拒绝运行：未明确启用模拟盘")

    if os.getenv("LIVE_TRADING", "0") != "0":
        raise RuntimeError("拒绝运行：真实账户交易必须关闭")

    required = [
        "OKX_API_KEY",
        "OKX_SECRET_KEY",
        "OKX_PASSPHRASE",
    ]
    missing = [k for k in required if not os.getenv(k)]
    if missing:
        raise RuntimeError("缺少模拟盘 API 配置：" + ", ".join(missing))

    config = {
        "mode": "DEMO_ONLY",
        "initial_equity": 70000,
        "leverage": 10,
        "margin_mode": "cross",
        "symbols": ["BTC-USDT-SWAP", "ETH-USDT-SWAP"],
        "live_trading": False,
        "max_positions": 1,
        "risk_per_trade": 0.001,
        "max_daily_loss": 0.015,
        "allow_averaging_down": False,
        "require_protective_orders": True,
    }

    print(json.dumps(config, indent=2))
    print("模拟盘安全配置检查通过。")
    print("注意：当前文件仅为安全启动检查，不会下单。")

if __name__ == "__main__":
    main()
