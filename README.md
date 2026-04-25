# QuantHaven Assessment

Take-home for the QuantHaven full-stack role. The assessment has three parts:

1. **EMA(9/21) crossover backtest** ported from Pine Script, on free OHLCV data.
2. **FastAPI webhook** that ingests trading signals and dispatches them to a mock broker.
3. **Reporting view** that combines the two into one summary, in HTML and JSON.

Every part is reachable two ways: the **HTTP API** (with a Swagger UI for click-through use) or the **command line**. Pick whichever you prefer.

## Setup

```bash
git clone <repo> quanthaven-assessment
cd quanthaven-assessment

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

That installs everything for all three parts.

## Running it

Start the FastAPI server once and you have access to all three parts:

```bash
python webhook.py
# binds 0.0.0.0:8000

python webhook.py --reload          # auto-reload on file change (uvicorn watches the file)
python webhook.py --port 9000       # different port
```

Then open `http://127.0.0.1:8000/` in a browser for the Swagger UI (it's served at the root, not `/docs`). Sections are ordered to match the assessment: **Webhook** first, then **Backtest**, then **Reporting**.

If you'd rather not use the API, every part has a command-line equivalent. Both flows are documented below.

## Part 1: Backtest

Run the EMA(9/21) crossover strategy on free OHLCV data. Two data sources are supported.

### API

```
GET /backtest?source=yfinance&symbol=BTC-USD&period=2y&interval=1d
GET /backtest?source=hyperliquid&symbol=BTC&period=2y&interval=1d
```

Or open Swagger at `/`, expand `GET /backtest`, hit **Try it out**, and tweak the dropdowns.

`save=true` (the default) writes the result to `results/backtest.json` so the report endpoints pick it up.

### CLI

```bash
# defaults: yfinance, BTC-USD, 2y daily
python backtest.py

# pick a market and timeframe
python backtest.py --source yfinance     --symbol AAPL --period 5y --interval 1d
python backtest.py --source hyperliquid  --symbol BTC  --period 2y --interval 1d
```

### Parameters

| Param      | Default           | Notes                                   |
| ---------- | ----------------- | --------------------------------------- |
| `source`   | `yfinance`        | `yfinance` or `hyperliquid`             |
| `symbol`   | `BTC-USD`         | Whatever ticker your source understands |
| `period`   | `2y`              | Lookback (`90d`, `2w`, `6m`, `2y`)      |
| `interval` | `1d`              | Bar size (`1d`, `1h`, `30m`, `15m`)     |
| `equity`   | `10000`           | Starting capital                        |
| `save`     | `true` (API only) | Write to `results/backtest.json`        |

`BTC-USD` works against Hyperliquid too. The `-USD`, `-USDT`, `-USDC`, `-PERP` suffixes get stripped before the request.

### Output

Two files in `results/` (CLI always writes; API writes when `save=true`):

- `backtest.json` summary: total return, win rate, max drawdown, trade count, final equity, full trade log.
- `backtest.csv` one row per trade.

## Part 2: Webhook

Accept a trading signal over HTTP, validate it, deduplicate, log, dispatch to a mock broker.

### API

```
POST /webhook
Content-Type: application/json

{
  "symbol": "BTC-USD",
  "side":   "buy",
  "qty":    0.5,
  "price":  64250.10,
  "signal_id": "tv-001"
}
```

In Swagger: expand `POST /webhook`, **Try it out**, paste the payload, **Execute**.

### CLI (curl)

```bash
# happy path, returns 202
curl -X POST http://127.0.0.1:8000/webhook \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"buy","qty":0.5,"price":64250.10,"signal_id":"tv-001"}'

# replay the same one, returns 409 (duplicate)
curl -X POST http://127.0.0.1:8000/webhook \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"buy","qty":0.5,"price":64250.10,"signal_id":"tv-001"}'

# missing field, returns 422 (validation)
curl -X POST http://127.0.0.1:8000/webhook \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"buy","qty":0.5}'
```

### Schema

| Field       | Type   | Required | Notes                      |
| ----------- | ------ | -------- | -------------------------- |
| `symbol`    | string | yes      | Non-empty, auto-uppercased |
| `side`      | enum   | yes      | `buy` or `sell`            |
| `qty`       | float  | yes      | Must be > 0                |
| `price`     | float  | yes      | Must be > 0                |
| `signal_id` | string | no       | Optional idempotency key   |

If `signal_id` is absent the server hashes `(symbol, side, qty, price)` to detect duplicates.

### Status codes

| Code | When                                                                  |
| ---- | --------------------------------------------------------------------- |
| 202  | Accepted, mock broker filled it.                                      |
| 409  | Duplicate. Same `signal_id`, or same payload, in the last 60 seconds. |
| 422  | Validation failed. Missing field, wrong type, or unparseable JSON.    |

### What gets logged

Every accepted signal goes to:

- **stdout**, with a UTC timestamp, e.g.
  ```
  2026-04-25T07:33:15.769Z INFO webhook signal.received fingerprint=id:tv-001 symbol=BTC-USD side=buy qty=0.5 price=64250.1
  2026-04-25T07:33:15.769Z INFO webhook broker.execute order_id=ord_17fadd10112f symbol=BTC-USD side=buy qty=0.5 price=64250.1
  ```
- **`results/signals.jsonl`**, one JSON record per accepted signal (used by the report).

### Mock broker

`mock_broker_execute()` in [webhook.py](webhook.py) generates an order ID and pretends the order filled at the request price. To wire up a real broker, swap that function for an Alpaca / IBKR / whatever SDK call. Nothing else needs to change.

## Part 3: Report

A combined view: the most recent backtest plus the running signal log.

### API

```
GET /report           # styled HTML page, open in a browser
GET /report.json      # same content as JSON
```

### CLI

```bash
# 1. start the server (Part 2)
python webhook.py &

# 2. run a backtest so /report has something to show
python backtest.py
# or via the API
curl "http://127.0.0.1:8000/backtest?source=yfinance&symbol=BTC-USD&period=2y&interval=1d"

# 3. send a few signals
curl -X POST http://127.0.0.1:8000/webhook -H 'Content-Type: application/json' \
  -d '{"symbol":"BTC-USD","side":"buy","qty":0.5,"price":64250.10,"signal_id":"r-1"}'

# 4. view the report
open  http://127.0.0.1:8000/report          # HTML in browser (macOS)
curl  http://127.0.0.1:8000/report.json     # raw JSON
```

### What's in it

- **Backtest summary**: symbol, period, bars, trades, win rate, return, drawdown, final equity.
- **Signal totals**: count, total notional, broken down by side and by symbol.
- **Recent signals**: the 10 most recent with their mock broker order IDs.

The HTML page is self-contained (inline CSS, no JS, no external assets) so you can save it as a single file or share it without dependencies.

## Endpoint summary

| Method | Path           | Purpose                            |
| ------ | -------------- | ---------------------------------- |
| POST   | `/webhook`     | Ingest a signal (Part 2)           |
| GET    | `/backtest`    | Run the EMA backtest live (Part 1) |
| GET    | `/report`      | HTML report (Part 3)               |
| GET    | `/report.json` | JSON report (Part 3)               |
| GET    | `/health`      | Liveness probe                     |
| GET    | `/`            | Swagger UI                         |

## Sample run

Same strategy and window, two markets. yfinance pulls Yahoo's BTC-USD spot, Hyperliquid pulls the BTC perp. Slightly different fills, same shape:

```
Source:           yfinance
Symbol:           BTC-USD (1d)
Period:           2024-04-25 → 2026-04-25 (731 bars)
Trades:           18
Win rate:         22.22%
Total return:     25.57%
Max drawdown:     -26.53%
Final equity:     $12,557.48
```

```
Source:           hyperliquid
Symbol:           BTC (1d)
Period:           2024-04-25 → 2026-04-25 (731 bars)
Trades:           17
Win rate:         23.53%
Total return:     23.57%
Max drawdown:     -26.52%
Final equity:     $12,357.46
```

22% win rate looks bad on its own but it's normal for trend following. Lots of small chops, a few big winners that pay for them.

## File structure

```
.
├── strategy.py        # Pine Script port. Pure DataFrame in / signals out.
├── data.py            # OHLCV providers (yfinance, hyperliquid).
├── backtest.py        # Simulator, metrics, CLI.
├── webhook.py         # FastAPI app: webhook, backtest endpoint, /report.
├── requirements.txt
├── results/           # Generated at runtime (gitignored):
│                      #   backtest.json, backtest.csv, signals.jsonl
└── README.md
```

## Stack

Python 3.9+, pandas/numpy for the indicator math, yfinance and the Hyperliquid public info API for data, FastAPI + Pydantic for the webhook, uvicorn to serve it. No backtesting framework. The simulator is a plain Python loop so the logic is easy to read.

## Caveats

- No fees or slippage in the simulator. Add a per-trade cost if you want a realistic number.
- All-in sizing on every entry. Fine as a sanity check, not for a live book.
- yfinance only gives ~60 days of intraday data on sub-daily intervals.
- Hyperliquid's candle endpoint caps at 5000 candles per request.
- The webhook stores dedupe state in memory. A restart clears the window, which is fine for a take-home but would need Redis or a database for production.
