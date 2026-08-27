# Decisions

What we kept, what we refuse, and why. Sources at the bottom. Reddit TAKE/LEAVE is its own section — quotes are from the linked threads, not invented.

## Take

- **Separate paper DB from any future live DB.** Freqtrade uses `--db-url` / `tradesv3.dryrun.sqlite` so dry-run never writes the live book ([bot-basics](https://www.freqtrade.io/en/stable/bot-basics/)). Our `data_dir` is the same idea: paper lives under `data/paper`. A live instance would get its own folder. Do not share SQLite.
- **Cross the spread on paper fills.** Buy the ask, sell the bid when a book exists. Freqtrade maintainers say dry-run that fills at mid is optimistic ([#3685](https://github.com/freqtrade/freqtrade/issues/3685), [#3968](https://github.com/freqtrade/freqtrade/issues/3968)). A **buy** with no fillable Kraken book is **unfilled** (cash and seats unchanged). A **sell** with no book still uses mark − slip so an exit can fire. We never stack slip on the bid/ask.
- **Fee both sides at Kraken Pro Tier 1 spot taker.** `taker_bps: 80` (0.80% a side). A live dry-run that assumes a cheaper VIP tier lies ([#3696](https://github.com/freqtrade/freqtrade/issues/3696), [bot-basics](https://www.freqtrade.io/en/stable/bot-basics/)). Round-trip is 1.6% before slip and tax. Fees are on the Fill and on the desk COSTS panel. Never dropped. Hummingbot paper used to miss fees on some orders until BudgetChecker ([PR 5067](https://github.com/hummingbot/hummingbot/pull/5067)).
- **Closed bars only.** No lookahead, no `iloc` into a future bar ([strategy-customization 2026.3](https://docs.freqtrade.io/en/2026.3/strategy-customization/)). Candle keys persist for every evaluated close (buy, hold, or skip) so the same close cannot be traded twice — including after a stop when the pair lock has expired but the last closed bar is still T.
- **Pair lock after every exit** until the next candle (strictly after the signal bar's close when known); a loss sits 12 days, a green Donchian or SMA200 exit sits 1. Same-bar re-entry after a stop is how backtests print fake PnL. AlgoGrade’s postmortem: same-bar re-entry inflated returns 30–50× ([bot-journey](https://algograde.com/strategies/bot-journey-backtest-lied)).
- **Cap new fills per closed daily bar, not per 60s scan.** `max_new_entries_per_bar: 1`. One rip does not get fifteen tickets in one day.
- **Daily Donchian 20/10** is the engine. Entry is a close that clears the prior 20-day high. Exit is a close under the prior 10-day low. SMA200 is the long/flat gate. Regime is a door (RISK_OFF sits). A second playbook is not registered yet; 1.5 will pick it inside the same strategy box when it is named.
- **No 4-3-6 engine.** Stop / trail / take-profit are not exits.
- **Show every cost.** Fees, spread/slip, if-live tax. On the ticket, in the store, on the desk. No hover-only numbers.
- **Dry-run ≠ live.** Unfilled orders, latency, and queue position do not exist in this paper book. We do not claim paper = live ([bot-basics](https://www.freqtrade.io/en/stable/bot-basics/), [Hummingbot paper-trade](https://hummingbot.org/client/global-configs/paper-trade/), [dev.to: four ways backtests lie](https://dev.to/aurora_systems/your-trading-bots-backtest-is-lying-to-you-here-are-the-4-ways-5044)).
- **Hands-off, no leverage, no withdraw API.** Hummingbot and Freqtrade never withdraw for you. Off-ramp is a human on Kraken plus an immutable ledger row.
- **Snapshot is seated + BTC/ETH + top-volume Kraken names.** ETH is a door. Marks refresh every scan.
- **If we cannot sell it on Kraken, or there is no bid, we do not buy it.** Fiat FX, USD pegs, and leveraged tokens are dropped from the universe. Unlisted names can still be **watched** so Crypto Jail can lock them after five scans with no Kraken sell. Five clean Kraken-sellable scans free them. Jail is not a DEX honeypot scanner. A Coinbase-only book is not a Kraken bid. A brand-new Kraken listing with a live bid is still a candidate — age is not a *universe* gate. It is an entry gate by side effect: the SMA200 trend filter needs 200 closed bars, so a new name is watched and jailable immediately but cannot be bought until it has that much history. Watching is not a promise to trade.
- **Daily halt is sticky for the UTC day.** `halted = day.halted or flatten_equity <= threshold`. A same-day bounce does not un-halt. After strategy sells, flatten / halt / capital are recomputed before any ranked buy.
- **Paper fill is one function.** `PaperBroker.execute` prices, moves cash, and seats together. A crash between send() and apply_fill() used to leave cash gone and no position. BUY that would spend past cash raises `InsufficientCash`. SELL with no seat raises `NoSeat`.
- **Size on the Kraken ask.** `can_enter` refuses when there is no usable Kraken bid (book missing, bid ≤ 0, ask < bid, or a non-Kraken book). No mid+slip sizing for a buy we could not sell.
- **Pair lock is `lock_after_exit`.** A loss sits 12 days, a green Donchian or SMA200 exit sits 1. Same-bar re-entry is how backtests lie.
- **One SQLite connection, one lock.** The desk thread and the loop share the connection (`check_same_thread=False`). Every public Store method holds `Store._lock` for the whole operation, including multi-statement transactions.
- **Dead tape raises.** `fetch_snapshot` does not swallow all-venue failure into an empty snapshot. Soft-ban is transport only — `BadSymbol` does not ban a venue. Prices must be finite and > 0. Funding is appended only when the rate is a real finite number.
- **Treasury apply is one commit.** Cash + `treasury_applied_id` write together. A crash cannot apply cash and leave the id stale (that would double-apply).
- **The paper desk is daily Donchian 20/10 + SMA200.** $5k, 15 seats, $250 cap, 8% halt. RISK_OFF still blocks. ETH is tradeable. Halt blocks new seats only.
- **The book stands on its own feet.** This folder, `pip install`, `pytest` green, `python main.py`. Notes that contradict the code are bugs. Do not bolt on a patch and leave the old sentence in place. Live stays a locked separate instance — this paper book does not arm it.


## Leave (must not exist)

- Hyperopt / parameter search that fits noise.
- 4-3-6 as the engine (4% stop / 3% trail / 6% take-profit).
- Tight **< 0.5%** stops.
- Same-bar re-entry after a stop.
- Treating a backtest as a promise.
- Hidden fees or mid-price fantasy fills.
- Leverage / perps / Bybit.
- `withdraw` / `transfer` / `create_order` methods. A withdraw URL must not exist even as a stub.
- A **24h time-exit**. TrendRider’s `time_exit_24h` was a P&L killer (tax on winners). Our `max_hold_hours` is **720** (30 days): a journal warning for a stuck seat, not a sell.
- Auto-promote paper to live. `LiveBroker` stays locked until every gate in `GO_LIVE.md` is open. `MODE=live` without those gates will not start. The watchdog still refuses `live.enabled`.

## Treasury (added)

- Ledger + policy. The agent never calls Kraken deposit/withdraw APIs.
- `allocated_capital = seed + deposits + rung keeps − unfunds`. Sweeps and banks take money off the trading pile; they do not shrink principal.
- **Motivation (standing why).** Every $1,000 of growth: $500 stays in the trading pile, $500 is banked and never traded. Bigger book is earned. Donchian stays the hands. This chat does not pick extra buys.
- **Sit line is a rolling drawdown, never an all-time peak (`risk.sit_drawdown_pct` 5%, `risk.sit_window_days` 30).** No new seats once flatten-now is 5% or more below the highest equity of the last 30 days. Money moving in or out (deposit, sweep, bank, rung keep) restarts the window, because older equity rows are not comparable to today's.
- **Why the reference must expire.** The rule was first 1% under the trading pile, then 5% under an all-time high-water mark. Both are one-way doors: climbing back above the line needs profits, and profits need the trades the rule forbids. Evidence, not theory — the 2023-24 replay peaked at $5,124.50 on 4 Feb 2023, fell $9.20 through the line, took its last ticket on 9 Mar 2023, and then refused every entry for 21 months while BTC rose 452%. A rolling window releases on its own as the window passes the old high.
- **The rolling window's own flaw, and the floor that covers it (`risk.deep_stop_pct` 25%).** A rolling reference cannot see a slow grind, because the reference drifts down with the book: bleed $5,000 to $3,700 in small steps and the 30-day high sits right above you the whole way, so the sit line never fires. That is the mirror image of the all-time-peak bug and it was known the night the window went in. The cover is a ladder where only the bottom rung is a stop — a fast recent drop of 5% off the 30-day high sits temporarily and releases itself; below 85% of the pile PRESERVE already halves the slot and allows one entry a day; at or below 75% of the pile the book **stops** and says `STOPPED — NEEDS A HUMAN` on the desk. That last rung is a one-way door on purpose. The old broken rules pretended a 1% dent was temporary; this one fires only at real capital loss and is honest that trading back out is not the answer. Nothing auto-clears it: raising the pile or a human changing the number is the only way through.
- After a real deposit or a growth rung, seat sizing uses the new allocation on the **next UTC day** so today’s halt baseline is not rewritten mid-day.
- Sweepable subtracts cash reserve, min operating cash, unpaid if-live tax (calendar year), and `kraken_withdraw_fee_usd`. Flatten-now for halt does **not** subtract tax.
- Paper seed $5,000 on first boot so the week runs without a Kraken deposit.


## Reddit (r/algotrading + r/CryptoCurrency)

r/freqtrade is banned. The threads below are the ones we actually read. Quotes are from those posts/comments. Claims we keep as rules but could not quote are written as our TAKE, not as fake speech.

### TAKE

- **Next-bar fills; no lookahead.** OP of the 17-strategy post: inside-bar breakout "started at 84% WR, dropped to 53% after I found my lookahead bug." They later buffer the signal on bar N and submit on bar N+1 so the fill is not inside the signal bar. We already trade **closed bars only** and never `iloc` into a future candle. ([1spd5nf](https://www.reddit.com/r/algotrading/comments/1spd5nf/6_months_full_time_on_algo_17_strategies_dead_on/))
- **±10% parameter nudge: collapse = curve-fit.** If knocking SMA / ADX / RSI by ten percent wrecks the book, the edge was a fit, not a rule. We do **not** hyperopt. `tests/test_perturb.py` only asserts the engine still returns a typed Regime + Signal after a nudge — no search, no scoring.
- **Do not size up after a green paper week.** Paper ≠ live. A green week is not permission to raise seats or flip live. Dry-run misses unfilled orders, latency, and queue. ([1u9ongr](https://www.reddit.com/r/algotrading/comments/1u9ongr/genuine_question_is_anyone_here_actually/): "Please don't tell me about your back test PF. I've had several hundred back tests that looked great.")
- **Fees, slippage, and tax must be in the model.** OP: "How do you survive the constant bleed of slippage, bid-ask spreads, and fees without taking on stupid amounts of leverage?" ([1sj92sg](https://www.reddit.com/r/algotrading/comments/1sj92sg/i_am_convinced_retail_algo_trading_is_just/)). On crypto bots: "Micro transactions from bot trading can make for a tax time nightmare" and "every sale it makes is a taxable event so those small profits will be eaten up by taxes." ([1t29lbm](https://www.reddit.com/r/CryptoCurrency/comments/1t29lbm/bots_for_trading_crypto_on_platforms_like_kraken/)). Desk COSTS (today / since seed / unrealized) and sell-ticket fields stay visible. Sweepable subtracts if-live tax.
- **One strategy across all regimes gets obliterated.** Comment: "the issue is usually overfitting on similar regimes." Another: 11 of 14 retired strategies were "regime-specific" and only lived in low-vol. ([1spd5nf](https://www.reddit.com/r/algotrading/comments/1spd5nf/6_months_full_time_on_algo_17_strategies_dead_on/)). Daily Donchian 20/10 + SMA200 is the paying door. RISK_OFF still blocks. We do not propose TREND SMA or mean-reversion buys.
- **Bought bots are garbage.** "The only bots worth it are the ones not being sold." OP: "If you could just buy bot and make money, why would they be selling it." ([1t29lbm](https://www.reddit.com/r/CryptoCurrency/comments/1t29lbm/bots_for_trading_crypto_on_platforms_like_kraken/))
- **High-frequency crypto is a tax nightmare.** Same thread: HFT/arb is fee-eaten for retail, and the tax software bill scales with every tiny sale. We stay on daily closed bars, not tick spam.
- **Do not override during a losing streak.** Hands-off: no confirm, no "just this once." The liquidation post is what hope-override looks like: "At my pick, I had 1.6 million $. Now I have 0. I shouldve cashed out some." ([1uip6gh](https://www.reddit.com/r/CryptoCurrency/comments/1uip6gh/im_officially_liquidated_lost_all_my_money_that_i/)). Sweeps are a ledger after *you* withdraw on Kraken — the agent never "lets it ride" by trading more.
- **Do not go live on a short bull backtest.** "Would you go live?" was a 4-week TradingView dump "starting Jan 1 (as much data as I could pull from TV)." ([1slhphs](https://www.reddit.com/r/algotrading/comments/1slhphs/would_you_go_live/)). That is a screenshot, not a gate. Live stays locked until every gate in `GO_LIVE.md` is open.

### LEAVE

- Hyperopt / bought-bot parameter packs.
- One strategy married to every regime.
- Going live because a paper week or a Jan–now TV curve looked good.
- High-frequency crypto (fee bleed + tax event per sale).
- Overriding the bot mid-streak or sizing up after one green week.
- Treating Reddit P&L screenshots as evidence.

### Threads (do not invent more)

- https://www.reddit.com/r/algotrading/comments/1slhphs/would_you_go_live/
- https://www.reddit.com/r/algotrading/comments/1u9ongr/genuine_question_is_anyone_here_actually/
- https://www.reddit.com/r/algotrading/comments/1sj92sg/i_am_convinced_retail_algo_trading_is_just/
- https://www.reddit.com/r/algotrading/comments/1spd5nf/6_months_full_time_on_algo_17_strategies_dead_on/
- https://www.reddit.com/r/CryptoCurrency/comments/1t29lbm/bots_for_trading_crypto_on_platforms_like_kraken/
- https://www.reddit.com/r/CryptoCurrency/comments/1uip6gh/im_officially_liquidated_lost_all_my_money_that_i/

## Sources

- Freqtrade bot-basics (dry-run DB, fees, dry-run ≠ live): https://www.freqtrade.io/en/stable/bot-basics/
- Freqtrade #3685 (dry-run pricing / side swap discussion): https://github.com/freqtrade/freqtrade/issues/3685
- Freqtrade #3968: https://github.com/freqtrade/freqtrade/issues/3968
- Freqtrade #3696 (fee tier lies in dry-run): https://github.com/freqtrade/freqtrade/issues/3696
- Freqtrade #12824 (tight stops vs live emergency exits): https://github.com/freqtrade/freqtrade/issues/12824
- Freqtrade strategy customization 2026.3 (closed candles, no lookahead): https://docs.freqtrade.io/en/2026.3/strategy-customization/
- Hummingbot paper-trade config: https://hummingbot.org/client/global-configs/paper-trade/
- Hummingbot PR 5067 (paper fees / BudgetChecker): https://github.com/hummingbot/hummingbot/pull/5067
- AlgoGrade — the backtest lied (same-bar re-entry): https://algograde.com/strategies/bot-journey-backtest-lied
- “Your trading bot’s backtest is lying” (four ways): https://dev.to/aurora_systems/your-trading-bots-backtest-is-lying-to-you-here-are-the-4-ways-5044
- Hummingbot / Freqtrade never withdraw; we follow that. Off-ramp is human + ledger.
- Reddit threads listed in the Reddit section above (r/freqtrade is banned).
