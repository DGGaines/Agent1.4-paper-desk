# Architecture

Plain English, then the diagram.

The clock asks the market for prices, asks the strategy engine what it thinks, asks the risk engine whether the book can take it, then asks the broker to fill, then the store writes, then the journal copies the English. The desk is a read model. It cannot send an order.

```
clock → marketdata + strategyengine + riskengine → broker → store → read models
```

- **clock** (`agent1/clock.py`): one `step()`. Phase order is fixed: marks (universe candidates) → day-roll → capital → risk exits → halt recheck → universe (filter fetched bars only) → signal sells → halt recheck after sells → ranked buys → persist. Heartbeat is pulsed during a long fetch so the desk does not go stale mid-scan, then stamped at the end of a **live** snapshot, not by the web page, and not on an empty tape.
- **marketdata** (`agent1/market/`): public ccxt. Closed candles only. Skip REST while the same candle is forming. Evict the skip cache if the clock jumps. Median mid across venues. Soft-ban a venue that keeps failing.
- **strategyengine** (`agent1/strategy/engine.py`): **pure**. Bars + snapshot in, `StrategyResult` out. No I/O. Regime is a **door** today: RISK_OFF sits; otherwise the proven playbook proposes. The only registered playbook is daily Donchian 20/10 + SMA200. 1.5 grows inside this box (`playbooks.name_for`) when a second proven book is named. TREND SMA and mean-reversion are not buy doors.
- **riskengine** (`agent1/risk/engine.py`): size, Donchian/SMA200 exits, halt, pair locks, BTC gate, omitted-mark block, capital-preservation.
- **broker**: `PaperBroker` fills paper. `LiveBroker` is locked until every gate in `GO_LIVE.md` is open. Armed, it submits a Kraken market ticket and seats from the venue fill. Unarmed `execute` raises `LiveTradingDisabled`.
- **store**: SQLite WAL. One transaction per tick. CSV is exported from that, never the other way around.
- **desk** (`agent1/status.py` + `agent1/static/`): 127.0.0.1, GET only, reject foreign Host. No flatten, sell, or withdraw. LIVE next to the flag is a failsafe that cannot arm this paper book. TREASURY + COSTS are read models.
- **treasury** (`agent1/treasury/`): ledger + sweepable policy. CLI only. No Kraken withdraw/deposit calls.
- **tax** (`agent1/tax.py`): if-live estimate on sells. Not a 1040.
- **kraken_account** (`agent1/exchange/kraken_account.py`): `fetch_spot_balances` Protocol. This paper book raises `KrakenBalanceUnavailable`. No withdraw/transfer/create_order methods exist.

Persist-before-journal and persist-before-lock-release are single functions on `DurableRecorder`. You cannot reorder them by accident at the call site.

Process lock and all files live under `data_dir` so a second instance can run beside the first.
