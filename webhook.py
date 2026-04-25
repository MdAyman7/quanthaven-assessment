"""FastAPI app: webhook ingestion, backtest endpoint, and report views."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from backtest import compute_result, save_result


DEDUPE_WINDOW_S = 60
DEDUPE_MAX_KEYS = 10_000

RESULTS_DIR = Path("results")
SIGNAL_LOG_PATH = RESULTS_DIR / "signals.jsonl"
BACKTEST_PATH = RESULTS_DIR / "backtest.json"


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03dZ %(levelname)s %(name)s %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logging.Formatter.converter = time.gmtime
log = logging.getLogger("webhook")


class Signal(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["buy", "sell"]
    qty: float = Field(gt=0)
    price: float = Field(gt=0)
    signal_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("side", mode="before")
    @classmethod
    def normalize_side(cls, v):
        if isinstance(v, str):
            return v.strip().lower()
        return v


class DedupeStore:
    """Bounded TTL set. Returns True if the key is new, False if duplicate."""

    def __init__(self, ttl_s: int, max_keys: int) -> None:
        self._ttl = ttl_s
        self._max = max_keys
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._lock = Lock()

    def add(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            self._evict(now)
            if key in self._seen:
                return False
            self._seen[key] = now
            if len(self._seen) > self._max:
                self._seen.popitem(last=False)
            return True

    def _evict(self, now: float) -> None:
        cutoff = now - self._ttl
        while self._seen:
            oldest_key, oldest_ts = next(iter(self._seen.items()))
            if oldest_ts >= cutoff:
                break
            self._seen.popitem(last=False)


def append_signal_log(record: dict) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with SIGNAL_LOG_PATH.open("a") as f:
        f.write(json.dumps(record) + "\n")


def mock_broker_execute(signal: Signal) -> dict:
    """Pretend to send an order to a broker. Returns a fake fill."""
    order_id = f"ord_{uuid.uuid4().hex[:12]}"
    log.info(
        "broker.execute order_id=%s symbol=%s side=%s qty=%s price=%s",
        order_id,
        signal.symbol,
        signal.side,
        signal.qty,
        signal.price,
    )
    return {
        "order_id": order_id,
        "status": "filled",
        "filled_qty": signal.qty,
        "filled_price": signal.price,
        "executed_at": datetime.now(timezone.utc).isoformat(),
    }


def signal_fingerprint(s: Signal) -> str:
    if s.signal_id:
        return f"id:{s.signal_id}"
    payload = f"{s.symbol}|{s.side}|{s.qty}|{s.price}"
    return "hash:" + hashlib.sha256(payload.encode()).hexdigest()[:16]


TAGS = [
    {"name": "Webhook", "description": "Ingest a trading signal."},
    {"name": "Backtest", "description": "Run the EMA(9/21) backtest live."},
    {"name": "Reporting", "description": "Combined view of backtest + signals."},
    {"name": "Health", "description": "Liveness probe."},
]

app = FastAPI(
    title="QuantHaven Assessment API",
    description="Webhook for trading signals, plus a live backtest endpoint and a combined report.",
    version="0.2.0",
    openapi_tags=TAGS,
    docs_url="/",
    redoc_url=None,
)
dedupe = DedupeStore(ttl_s=DEDUPE_WINDOW_S, max_keys=DEDUPE_MAX_KEYS)


class TradeOut(BaseModel):
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    return_pct: float


class BacktestOut(BaseModel):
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
    trades: list[TradeOut]


@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.post(
    "/webhook",
    tags=["Webhook"],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a trading signal",
    response_description="Signal accepted; mock broker fill returned.",
    responses={
        409: {"description": "Duplicate signal within the 60s dedupe window."},
        422: {"description": "Validation failed (missing field, wrong type, bad JSON)."},
    },
)
def receive_signal(signal: Signal) -> dict:
    received_at = datetime.now(timezone.utc).isoformat()
    fp = signal_fingerprint(signal)

    log.info(
        "signal.received fingerprint=%s symbol=%s side=%s qty=%s price=%s received_at=%s",
        fp,
        signal.symbol,
        signal.side,
        signal.qty,
        signal.price,
        received_at,
    )

    if not dedupe.add(fp):
        log.warning("signal.duplicate fingerprint=%s", fp)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Duplicate signal within {DEDUPE_WINDOW_S}s window",
        )

    fill = mock_broker_execute(signal)

    record = {
        "received_at": received_at,
        "fingerprint": fp,
        "symbol": signal.symbol,
        "side": signal.side,
        "qty": signal.qty,
        "price": signal.price,
        "signal_id": signal.signal_id,
        "broker": fill,
    }
    append_signal_log(record)

    return {"accepted": True, **record}


def load_backtest() -> Optional[dict]:
    if not BACKTEST_PATH.exists():
        return None
    data = json.loads(BACKTEST_PATH.read_text())
    data.pop("trades", None)
    return data


def load_signals() -> list[dict]:
    if not SIGNAL_LOG_PATH.exists():
        return []
    out = []
    for line in SIGNAL_LOG_PATH.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def build_report() -> dict:
    backtest = load_backtest()
    signals = load_signals()

    by_side = Counter(s["side"] for s in signals)
    by_symbol = Counter(s["symbol"] for s in signals)
    total_notional = sum(float(s["qty"]) * float(s["price"]) for s in signals)
    recent = sorted(signals, key=lambda s: s["received_at"], reverse=True)[:10]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "backtest": backtest,
        "signals": {
            "total": len(signals),
            "by_side": dict(by_side),
            "by_symbol": dict(by_symbol),
            "total_notional": round(total_notional, 2),
            "recent": recent,
        },
    }


def render_html(report: dict) -> str:
    bt = report["backtest"]
    sig = report["signals"]
    out = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        "<title>QuantHaven Report</title></head><body>",
        "<h1>QuantHaven Report</h1>",
        f"<p>Generated {report['generated_at']} (<a href='/report.json'>JSON</a>)</p>",
        "<h2>Backtest</h2>",
    ]

    if bt:
        out.append("<table border='1'>")
        for k, v in bt.items():
            out.append(f"<tr><td>{k}</td><td>{v}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p>No backtest results yet. Run <code>python backtest.py</code> or hit <code>/backtest</code>.</p>")

    out.append("<h2>Signals</h2>")
    out.append(f"<p>Total: {sig['total']}. Total notional: ${sig['total_notional']:,.2f}.</p>")

    out.append("<h3>By side</h3><table border='1'><tr><th>Side</th><th>Count</th></tr>")
    for side, n in sig["by_side"].items():
        out.append(f"<tr><td>{side}</td><td>{n}</td></tr>")
    out.append("</table>")

    out.append("<h3>By symbol</h3><table border='1'><tr><th>Symbol</th><th>Count</th></tr>")
    for sym, n in sig["by_symbol"].items():
        out.append(f"<tr><td>{sym}</td><td>{n}</td></tr>")
    out.append("</table>")

    out.append("<h3>Recent signals</h3>")
    out.append("<table border='1'><tr><th>Received</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Price</th><th>Order ID</th></tr>")
    if sig["recent"]:
        for s in sig["recent"]:
            out.append(
                f"<tr><td>{s['received_at']}</td><td>{s['symbol']}</td>"
                f"<td>{s['side']}</td><td>{s['qty']}</td>"
                f"<td>{s['price']}</td><td>{s['broker']['order_id']}</td></tr>"
            )
    else:
        out.append("<tr><td colspan='6'>no signals yet</td></tr>")
    out.append("</table>")

    out.append("</body></html>")
    return "".join(out)


@app.get(
    "/backtest",
    tags=["Backtest"],
    response_model=BacktestOut,
    summary="Run the EMA(9/21) crossover backtest live",
    responses={400: {"description": "Bad source / symbol / period / interval."}},
)
def run_backtest_endpoint(
    source: Literal["yfinance", "hyperliquid"] = Query(
        "yfinance",
        description="OHLCV provider. `yfinance` for stocks, FX, crypto spot. `hyperliquid` for perp DEX candles.",
    ),
    symbol: str = Query(
        "BTC-USD",
        min_length=1,
        description="Ticker. yfinance: `BTC-USD`, `AAPL`, `EURUSD=X`. Hyperliquid: `BTC`, `ETH`, `SOL` (the `-USD`/`-USDT` suffix is stripped automatically).",
    ),
    period: str = Query(
        "2y",
        description="Lookback window. Examples: `90d`, `2w`, `6m`, `2y`.",
    ),
    interval: str = Query(
        "1d",
        description="Bar size. Examples: `1d`, `4h`, `1h`, `30m`, `15m`.",
    ),
    equity: float = Query(10_000, gt=0, description="Starting capital, in USD."),
    save: bool = Query(
        True,
        description="If true, also write `results/backtest.json` + `.csv` so `/report` reflects this run.",
    ),
) -> dict:
    try:
        result = compute_result(source, symbol, period, interval, equity)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))

    if save:
        save_result(result, BACKTEST_PATH)

    return asdict(result)


@app.get("/report.json", tags=["Reporting"], summary="Combined report (JSON)")
def report_json() -> dict:
    return build_report()


@app.get("/report", tags=["Reporting"], response_class=HTMLResponse, summary="Combined report (HTML)")
def report_html() -> HTMLResponse:
    return HTMLResponse(render_html(build_report()))


@app.get("/health", tags=["Health"], summary="Liveness probe")
def health() -> dict:
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="QuantHaven webhook server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart on code change (dev-only; nodemon-style)",
    )
    args = parser.parse_args()

    uvicorn.run(
        "webhook:app" if args.reload else app,
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
