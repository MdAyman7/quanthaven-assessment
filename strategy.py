"""EMA(9/21) crossover strategy ported from Pine Script. Pure DataFrame in / signals out."""

from __future__ import annotations

import pandas as pd


FAST_PERIOD = 9
SLOW_PERIOD = 21


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def add_signals(
    df: pd.DataFrame,
    fast: int = FAST_PERIOD,
    slow: int = SLOW_PERIOD,
) -> pd.DataFrame:
    if "Close" not in df.columns:
        raise ValueError("DataFrame must have a 'Close' column")

    df = df.copy()
    df["ema_fast"] = ema(df["Close"], fast)
    df["ema_slow"] = ema(df["Close"], slow)

    above = df["ema_fast"] > df["ema_slow"]
    df["cross_up"] = above & ~above.shift(1, fill_value=False)
    df["cross_down"] = ~above & above.shift(1, fill_value=False)
    return df
