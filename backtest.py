"""Backtest harness: fetch OHLCV, run the strategy, simulate, write metrics."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from data import Source, fetch
from strategy import add_signals


@dataclass
class Trade:
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    return_pct: float


@dataclass
class BacktestResult:
    symbol: str
    source: str
    interval: str
    start: str
    end: str
    bars: int
    initial_equity: float
    final_equity: float
    total_return_pct: float
    win_rate_pct: float
    max_drawdown_pct: float
    num_trades: int
    trades: list[Trade]


def simulate(df: pd.DataFrame, initial_equity: float) -> tuple[list[Trade], pd.Series]:
    trades: list[Trade] = []
    equity = initial_equity
    in_position = False
    entry_price = 0.0
    entry_date = ""
    units = 0.0

    equity_curve = np.empty(len(df))

    for i, (ts, row) in enumerate(df.iterrows()):
        price = float(row["Close"])

        if in_position and bool(row["cross_down"]):
            exit_price = price
            ret = (exit_price - entry_price) / entry_price
            equity = units * exit_price
            trades.append(
                Trade(
                    entry_date=entry_date,
                    exit_date=str(ts.date()),
                    entry_price=round(entry_price, 4),
                    exit_price=round(exit_price, 4),
                    return_pct=round(ret * 100, 4),
                )
            )
            in_position = False
            units = 0.0

        if not in_position and bool(row["cross_up"]):
            entry_price = price
            entry_date = str(ts.date())
            units = equity / entry_price
            in_position = True

        equity_curve[i] = units * price if in_position else equity

    return trades, pd.Series(equity_curve, index=df.index, name="equity")


def max_drawdown_pct(equity: pd.Series) -> float:
    peaks = equity.cummax()
    drawdown = (equity - peaks) / peaks
    return float(drawdown.min() * 100)


def compute_result(
    source: Source,
    symbol: str,
    period: str,
    interval: str,
    initial_equity: float,
) -> BacktestResult:
    raw = fetch(source, symbol, period, interval)
    df = add_signals(raw)
    trades, equity = simulate(df, initial_equity)

    final_equity = float(equity.iloc[-1])
    wins = sum(1 for t in trades if t.return_pct > 0)
    win_rate = (wins / len(trades) * 100) if trades else 0.0

    return BacktestResult(
        symbol=symbol,
        source=source,
        interval=interval,
        start=str(df.index[0].date()),
        end=str(df.index[-1].date()),
        bars=len(df),
        initial_equity=round(initial_equity, 2),
        final_equity=round(final_equity, 2),
        total_return_pct=round((final_equity / initial_equity - 1) * 100, 4),
        win_rate_pct=round(win_rate, 2),
        max_drawdown_pct=round(max_drawdown_pct(equity), 4),
        num_trades=len(trades),
        trades=trades,
    )


def save_result(result: BacktestResult, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w") as f:
        json.dump(asdict(result), f, indent=2)
    trades_csv = out_path.with_suffix(".csv")
    pd.DataFrame([asdict(t) for t in result.trades]).to_csv(trades_csv, index=False)


def run(
    source: Source,
    symbol: str,
    period: str,
    interval: str,
    initial_equity: float,
    out_path: Path,
) -> BacktestResult:
    result = compute_result(source, symbol, period, interval, initial_equity)
    save_result(result, out_path)
    return result


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="EMA 9/21 crossover backtest")
    p.add_argument(
        "--source",
        choices=["yfinance", "hyperliquid"],
        default="yfinance",
        help="OHLCV data provider (default: yfinance)",
    )
    p.add_argument("--symbol", default="BTC-USD", help="ticker (BTC-USD, BTC, AAPL, ...)")
    p.add_argument("--period", default="2y", help="lookback period (e.g. 90d, 2y)")
    p.add_argument("--interval", default="1d", help="bar size (1d, 1h, 15m, ...)")
    p.add_argument("--equity", type=float, default=10_000.0, help="initial equity")
    p.add_argument("--out", type=Path, default=Path("results/backtest.json"))
    return p.parse_args()


def main() -> None:
    args = parse_args()
    result = run(
        args.source, args.symbol, args.period, args.interval, args.equity, args.out
    )

    print(f"Source:           {result.source}")
    print(f"Symbol:           {result.symbol} ({result.interval})")
    print(f"Period:           {result.start} → {result.end} ({result.bars} bars)")
    print(f"Trades:           {result.num_trades}")
    print(f"Win rate:         {result.win_rate_pct:.2f}%")
    print(f"Total return:     {result.total_return_pct:.2f}%")
    print(f"Max drawdown:     {result.max_drawdown_pct:.2f}%")
    print(f"Final equity:     ${result.final_equity:,.2f}")
    print(f"Saved JSON to:    {args.out}")
    print(f"Saved trades to:  {args.out.with_suffix('.csv')}")


if __name__ == "__main__":
    main()
