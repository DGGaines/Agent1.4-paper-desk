# Agent 1.4

A paper-trading desk for crypto. It watches public daily closes, sits a Donchian 20/10 + SMA200 door, and writes pretend fills to a local book. **This paper book does not place live orders.** Live is a separate instance behind every gate in `GO_LIVE.md`. There is no profit claim. The point of the week is to grow a *paper* book carefully enough that you could later fund more paper agents — not to get rich on a backtest screenshot.

This tree is the 22 Aug 2026 desk reader rewrite. One book. Python owns the tape. See `SNAPSHOT.txt` and `CLOCKS.txt`.

**A green paper week is not permission to raise seats or go live.** Paper fills are not live fills. Do not size up because one week printed green. Live is a **separate instance** (`data/live`) behind gates in `GO_LIVE.md` — not a rewrite of this desk.

You do not need to read the code. This file, `DECISIONS.md`, and `RAMP.md` (how money gets in and out) are the story.

## What it does

The **paper desk** is the daily Donchian book: $5,000 seed, 15 seats, $250 cap, Donchian 20/10, SMA200 long/flat, 8% UTC day halt. ETH is a tradeable door, same as BTC. One new seat per closed day. 4-3-6 is not the engine. Kraken bid required. Paper only.

Between daily closes the agent still:

1. Pulls public marks from several exchanges (Kraken, Coinbase, OKX, KuCoin, Gate, Bitstamp, Bitfinex). Bybit is banned. Marks keep the desk alive. They do not invent daily seats.
2. Checks the clock and the daily loss halt (8% from this UTC day’s start). Halt does not panic-flatten.
3. Looks at the book: if a seat has no price, that seat is counted **$0** in flatten-now equity (not last week’s number) and **no new buys** happen that step.
4. Exits first: SMA200 flatten, then Donchian 10-bar low. Always before any new buy. Stop / trail / take-profit are not exits. `max_hold` is a journal warning, not a sell.
5. Daily Donchian 20/10 is the engine. RISK_OFF still blocks new buys. One seat per name. No add-on. No “approve this trade” prompt. Hands-off.
6. May buy only if risk says yes: Kraken listed, real Kraken bid, flatten complete, not halted, reserve intact.
7. Saves SQLite first, then writes the English journal. Heartbeat is stamped here — not by the pretty screen — if the snapshot had a finite mark **and** a closed daily bar. During a long *successful* OHLCV walk it is pulsed so PROCESS STALE does not lie mid-scan. A dead tape never pulses and never stamps (`run_forever` sits out). A seated name with no mark does not abort the step: flatten counts it $0, buys stay blocked, exits still run on marked seats.
8. Buys fill at the live Kraken book (ask + 80 bps taker). There is no next-open helper. No Kraken book = no buy. `execute` refuses a buy that would take cash negative and a sell with no seat.
9. If we cannot sell it on Kraken, or there is no bid, we do not buy it. Unlisted names can still be watched so Crypto Jail can lock them. Fiat, pegs, and leveraged tokens stay out.

## How to run (Windows)

1. Install Python 3.12+ and `pip install -r requirements.txt`.
2. Double-click `Start-Agent1.bat` (or `python main.py`). The desk opens at http://127.0.0.1:8787/
3. Leave it. Do not confirm trades. There is nothing to click.

`Start-Status.bat` opens the desk only (read-only). `Start-Paper-Week.bat` installs the watchdog (every 3 minutes, paper only) and turns off AC sleep / lid-sleep, then starts paper.

`python main.py --once --fake` is a dry step with no network.

## The desk

Navy and amber, like the mockup. **Read-only.** “EQUITY (FLATTEN NOW)” is a *label* for conservative mark-to-market (slip+fee, no tax). It is not a flatten button. TREASURY and COSTS are always visible — no hover, no tabs. There is no sell button, no withdraw button, no add-on. **LIVE** next to the flag is a confirm-sentence failsafe. The sentence can be right and this paper book still cannot go live. It does not collect Kraken keys. If the heartbeat is older than three minutes a thin red banner says PROCESS STALE.

The **LEDGER** dock sits after LAST DEPOSIT and before X MONEY. It is a cold-wallet snapshot, not the paper book and not the device. Copy `ledger.example.json` to `data/paper/ledger.json` and paste XRP / XLM / HBAR quantities from Ledger Live. USD values mark to the public tape. No xpub, no address, no USB.

The **X MONEY** aside is a live accrual meter. The agent cannot log into X. Copy `x_money.example.json` to `data/paper/x_money.json` and paste BALANCE / LIFETIME from the X Money app. **THIS HOUR** counts up (resets at the Chicago hour). **TODAY** rolls from Chicago midnight. APY is the published Premium+ 6.00% (as of 2026-07-27), refreshed from money.x.com when it answers. This is not an X Money statement.

## Money rules (protect the book)

- Start $5,000 paper (treasury **seed**). 15 seats. $250 cap. 5% of equity max. 10% cash reserve that is **never** spent to chase. After a real Kraken deposit, record it with `python -m agent1.treasury deposit` — new allocation sizes seats the **next UTC day**.
- Exit: close under the prior 10-day low, or flatten if close is under SMA200. No 4% stop / 3% trail / 6% take-profit.
- After a losing day, risk is **not** loosened.
- After an exit that pair sits one daily candle (a loss sits 12 days; a winner sits 1 day). Same-bar re-entry is how backtests lie.
- If flatten-now equity falls below 85% of the $5,000 start: **capital-preservation** — still at most 1 new entry, half-size seats. Exits still run. This is not a second daily halt.
- Daily halt at −8% UTC still stands. Halt blocks new seats only.

## Laptop close / leaving it alone

Closing the lid used to sleep this PC and kill the week. Paper now asks Windows to stay awake each scan, installs a 3-minute paper-only watchdog, and sets AC sleep and lid-close to do nothing while plugged in.

- Keep AC power plugged in. Battery lid-close is still the machine’s own setting.
- The watchdog (`tools/keep_agent.py --once`) restarts **paper only** if the heartbeat is dead and the lock is free. If `live.enabled` is true, it refuses.

The running agent asks Windows not to sleep (`agent1/power.py`) and re-asks every scan. On shutdown it allows sleep again.

## Two agents later

Each agent has its own `data_dir`. The lock file, SQLite, journal, and heartbeat all live under that folder. A second YAML with `data_dir: data/paper2` and `instance_name: paper2` will not collide.

## What is off-limits

- Live orders. Unarmed `LiveBroker.execute` always refuses. Armed, it submits a Kraken market ticket. `MODE=live` will not start without the gates in `GO_LIVE.md`. Paper is not auto-promoted.
- Raising seats or going live because a paper week was green. That week is rehearsal, not a gate.
- API keys. `.env.example` is empty on purpose. Withdraw-permission keys are rejected if ever loaded.
- Withdraw/transfer. Not implemented. You withdraw on Kraken. See `RAMP.md`.
- A second copy of this book. The old Agent 1 folder is gone. Do not clone.

## Tests

```
pip install -r requirements.txt
pytest
```

No network required.
