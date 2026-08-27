# What could go wrong

Failure modes, not a sales pitch.

## Feeds

- **Primary first.** COMEX/NYMEX = CME. DXY = ICE. DJIA = S&P (no public feed). BTC = the named venue. CNBC is a relay, never the owner of the tape.
- **Do not sit on a block.** If CME/ICE refuses, failover to the relay *immediately* and keep the cube painting. Retry the primary on backoff (30s → 15m). Macro death does **not** halt crypto entries.
- **Do not mix feeds in one candle.** A switch CME→CNBC rebases spark and % from the *new* feed's own session. We never compute change against the other feed's last print. That fake jump is how you "see" a $80 gold spike that did not happen.
- **Latch, then STALE, then DOWN.** Last good print stays on the cube. After 90s with no fresh pack it is STALE (amber). After 5 minutes it is DOWN. We do not invent a number.
- **Kraken cube is Kraken.** If Kraken dies, that cube goes STALE/DOWN. It does not borrow Coinbase's last. New entries already stop when Kraken is dead (`kraken_required_for_entry`). Coinbase/OKX stay as cross-checks only.
- **Missing a trade vs trading blind.** Missing a Donchian print because Kraken is down is the correct miss. Taking the print off a relay book is the wrong hit. Context cubes (Dow/gold/oil) can be late; the fill tape cannot.
- **Relay lag.** CNBC can be a second or two behind CME. That is marked RELAY on the cube. Do not size off it.
- **Relay spark.** CNBC's quote has no session bars (prev / open / last — three points, looks empty). If a same-product session (Yahoo COMEX / NYMEX / ICE / DJIA) last agrees with the cube print (≤ 75 bps), we paint that session and pin the head to our print. If it disagrees, we keep the named feed's own skeleton. We do not compute % against the foreign last.
- **Recovery.** When CME answers again the label flips to `COMEX GC · CME`, spark resets, % is CME's session — not a comparison to the CNBC print we were showing.

## Data


- A venue lies, lags, or rate-limits. We soft-ban it after three **transport** failures and keep going on the others. A single unknown pair (`BadSymbol`) is not an outage and does not ban the venue. If every venue is dead, `fetch_snapshot` raises — it does not return an empty book that the clock would treat as a quiet day. Empty top-volume with no last-good cache raises the same way so we do not stare at BTC/ETH and pretend we scanned 40 names. If **Kraken** is dead, new entries stop (rehearsal rule) even if Coinbase still prints.
- Heartbeat is pulsed during a long *successful* OHLCV walk so PROCESS STALE does not lie mid-scan. Dead tickers never pulse. After a completed step it is stamped only if the snapshot had a finite mark and a closed bar (or BTC mark + bars). Empty snapshot does not get that end stamp. `run_forever` sits out `VenueIOError` (notify, sleep, continue). A seated name with no mark does not abort the step — flatten counts it $0, buys stay blocked. PersistError is still fatal.
- A forming daily candle is kept on the tape for the desk. Exits (Donchian 10-bar, SMA200 flatten) use **closed** bars only. If that filter is ever removed, an unclosed dump will sell you.
- Median mid across venues can still be wrong if several books are stale the same way.
- Funding is missing on spot-only venues. Missing funding is “no print”, not zero, and does not invent RISK_OFF by itself.
- A clock jump (laptop sleep) evicts the candle skip cache so we do not skip a real new bar — but we may also re-fetch too much.

## Execution (paper)

- Fill at ask/bid assumes you *would* have been there. In a fast tape the ask you saw is gone. Donchian and SMA200 exits use the bid (the price you can sell at), not mid — otherwise a dump is late and a winner is early.
- When there is no Kraken book: a **buy** stays unfilled (cash and seats unchanged). A **sell** still slips the mark so an exit can fire. That sell path can be kinder or crueler than a real market.
- Flatten-now **counts an unmarked seat as $0**. Equity cannot look healthier than cash plus seats we can sell. New entries stay blocked that step. The desk used to paint last week’s spark instead — that lie is gone.

## Risk

- Daily halt is UTC. If you think in Chicago time, the day rolls at 7pm/6pm, not midnight local.
- Capital-preservation is not a halt. The book can still take trend/range hits at half size.
- **The sit line cannot see a slow grind.** It measures off a rolling 30-day high, and a steady bleed drags that high down with it, so the line never fires. That is deliberate — the two rules that could see a grind (1% under the pile, 5% under an all-time high) were both one-way doors that froze the book for months on a $9 loss. What covers the grind instead is the floor: at or below 75% of the trading pile (`risk.deep_stop_pct`) the book stops taking seats and the desk footer reads `STOPPED — NEEDS A HUMAN`. That one **is** a one-way door and it is meant to be. Nothing in the code clears it; you either add to the pile or decide the strategy is done.
- After a loss that pair sits 12 candles. After a winner it sits 1 candle. Same-bar re-entry after a loss is how backtests lie.

## Process

- Two copies with the **same** `data_dir` will fight the lock. The second exits. That is correct.
- Two copies with **different** `data_dir` are two books. Do not assume they share risk.
- Lid close on AC is set to do nothing by the watchdog installer. The process also re-asks Windows not to sleep every scan. Unplugged lid-close can still sleep the machine. The watchdog restarts **paper only** if the heartbeat is dead and the lock is free. If `live.enabled` is true, it refuses.
- **Windows will reboot itself out from under the run.** It already did: 25 Aug 2026 at 10:28:41 PM CT the kernel logged a *system-initiated* reboot, clean shutdown, back up in 12 seconds. The desk process died with no traceback because nothing crashed — the machine left. The watchdog had it trading again inside five minutes and the book was intact because state lives in SQLite, not memory. So the exposure is bounded at a few missed scans, but only as long as the watchdog task exists. If you ever delete that task, an update reboot silently ends the run.
- An uncaught error now writes a full traceback to `data/paper/crash.log` before the process dies. A missing crash.log after an outage means the process did **not** crash — look at the power/reboot log instead.
- The desk cannot save you. It cannot flatten, sell, or arm live. LIVE next to the flag is a failsafe form; missing fields keep paper, and this book still cannot go live. If you need to stop, kill the process.
- The X MONEY cube is not X. It accrues from `data/paper/x_money.json` plus the published APY. If you do not update the snapshot after a deposit or spend, the cube is a lie that still ticks.
- Flipping `live.enabled` on the **paper** yaml does not go live. It refuses to start. Live is a separate instance (`data/live`), ARM file, keys, and `ALLOW_LIVE`. See `GO_LIVE.md`.

## Live

- Live is a **separate instance** (`data/live`) behind every gate in `GO_LIVE.md`. Missing one: it refuses to start.
- Unarmed `LiveBroker.execute` raises. Armed, it checks cash **before** the Kraken ticket, seats the **filled** qty (partials keep the leftover), and after a 20s poll it aborts. Zero fill → `OrderUnfilled`, seat/cash unchanged. A live fill that then fails SQLite is **not** rewound — Kraken already moved.
- A green paper week is not a gate. Watchdog still refuses `live.enabled`, so a crashed live book stays down on purpose.
- There is still no withdraw / transfer / create_order method on the broker. You withdraw on Kraken.

## Execution (paper) — more

- Wrong `fee_pct` (too cheap a tier) makes the book look better than Kraken will treat you. Default is 80 bps (Kraken Pro Tier 1 spot taker). A cheaper VIP number is a lie.
- Missing book on a **buy** → unfilled. Missing book on a **sell** / flatten-now / `check_exit` → bid if it exists, else mid×(1−slip). That exit path can be kinder or crueler than a real market.
- Dry-run ≠ live. An order that fills here can sit unfilled there. Latency is not modeled.

## Treasury

- **Wrong key permissions.** Live will not start without `KRAKEN_API_PERMISSIONS` set to query+trade. Withdraw/transfer strings are rejected. The agent still cannot withdraw — there is no withdraw method — but a leak is still a leak.
- **Sweeping into a hole.** Sweepable already refuses principal, omitted marks, halt, reserve, if-live tax, and the $5 wire friction. If you override the notebook by editing SQLite, you can record a sweep the formula would have blocked. Don't.
- **Recording a sweep you didn't actually withdraw.** The ledger will show cash leaving the instance. Kraken will still hold the coins. The desk will lie about what you can spend. Record after the bank sees the money.
- **Recording a deposit you didn't make.** Allocated rises, seats size up (next UTC day), and you are sizing from ghost money.
- **Unfund while seats are open** is refused. Flatten first.

## Tax

- The if-live tax number is **not a CPA**. Rates are conservative defaults. Your return can differ.
- Paper fills are **not** taxable. The desk says PAPER — not a 1040. We still reserve the estimate on sweepable so you do not off-ramp money you would owe if this were real.
- We do not do Form 8949, wash sales, or tax-loss harvesting.

