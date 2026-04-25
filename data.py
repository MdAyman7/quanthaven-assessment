"""OHLCV providers: yfinance and the Hyperliquid public info API."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal

import pandas as pd
import requests
import yfinance as yf


Source = Literal["yfinance", "hyperliquid"]

HYPERLIQUID_URL = "https://api.hyperliquid.xyz/info"
HYPERLIQUID_TIMEOUT_S = 30

OHLCV_COLS = ["Open", "High", "Low", "Close", "Volume"]


def fetch_yfinance(symbol: str, period: str, interval: str) -> pd.DataFrame:
    df = yf.download(
        symbol,
        period=period,
        interval=interval,
        auto_adjust=True,
        progress=False,
    )
    if df.empty:
        raise RuntimeError(f"No data from yfinance for {symbol} ({period}, {interval})")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df[OHLCV_COLS]


def _hl_coin(symbol: str) -> str:
    return re.sub(r"[-/](USDT?|USDC|PERP)$", "", symbol, flags=re.IGNORECASE).upper()


def _period_to_seconds(period: str) -> int:
    m = re.fullmatch(r"(\d+)([dwmy])", period.lower())
    if not m:
        raise ValueError(
            f"Unrecognized period {period!r}. Use forms like '90d', '2w', '6m', '2y'."
        )
    n, unit = int(m.group(1)), m.group(2)
    return n * {"d": 86_400, "w": 604_800, "m": 2_592_000, "y": 31_536_000}[unit]


def fetch_hyperliquid(symbol: str, period: str, interval: str) -> pd.DataFrame:
    coin = _hl_coin(symbol)
    end_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    start_ms = end_ms - _period_to_seconds(period) * 1000

    payload = {
        "type": "candleSnapshot",
        "req": {
            "coin": coin,
            "interval": interval,
            "startTime": start_ms,
            "endTime": end_ms,
        },
    }
    r = requests.post(HYPERLIQUID_URL, json=payload, timeout=HYPERLIQUID_TIMEOUT_S)
    r.raise_for_status()
    candles = r.json()
    if not candles:
        raise RuntimeError(
            f"No data from Hyperliquid for {coin} ({period}, {interval}). "
            "Check the coin symbol and the interval."
        )

    df = pd.DataFrame(candles)
    df["timestamp"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    df = df.set_index("timestamp").rename(
        columns={"o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"}
    )
    df[OHLCV_COLS] = df[OHLCV_COLS].astype(float)
    return df[OHLCV_COLS].sort_index()


def fetch(source: Source, symbol: str, period: str, interval: str) -> pd.DataFrame:
    if source == "yfinance":
        return fetch_yfinance(symbol, period, interval)
    if source == "hyperliquid":
        return fetch_hyperliquid(symbol, period, interval)
    raise ValueError(f"Unknown source: {source!r}. Use 'yfinance' or 'hyperliquid'.")
