# Fill model (accuracy contract)

This is how a paper fill is priced. If a test fails here, the book is lying. Dry-run ≠ live: unfilled orders, latency, and queue do not exist here. A paper **buy** with no fillable Kraken book now raises unfilled instead of slipping — cash and seats stay. Sells without a book still slip so an exit can fire.

## Book exists (bid and ask, ask ≥ bid > 0)

- Buy fills at the **ask**.
- Sell fills at the **bid**.
- **Do not** add extra slippage on top of the book. Crossing the spread *is* the cost.

## No book

- **Buy:** unfilled. Do not slip-fill a buy you could not lift on Kraken.
- **Sell:** mark × (1 − slip) so a Donchian / SMA200 exit can still fire.

## Fees

Fee = round_usd(notional × taker rate), **each side**. Paper and the default are **80 bps** (0.80%) — Kraken Pro Tier 1 spot taker after the July 2026 schedule, not a cheaper VIP tier. Round-trip is 1.6% before slip. Cash moves include the fee (buy pays price+fee, sell receives price−fee). The seat's `entry_fee` is always the fill fee, never the caller's guess. Qty is **floored** to 8 decimals so sizing cannot spend past the budget. USD ticks are 8 decimals. If-live tax is **whole cents**.

A Kraken book wider than `fill.max_spread_bps` (default **50 bps**) is not a seat. Crossing that plus 1.6% taker is a fee mill. BTC/ETH/XRP usually clear it. Dust often does not.

## Sell ticket (every exit)

A hostile reviewer reconstructs net cash from one Fill. Every sell (Donchian, SMA200 flatten, or other ticket) stores:

| Field | Meaning |
| --- | --- |
| `proceeds_usd` | qty × sell price (gross notional) |
| `fee_usd` | qty × price × fee_pct |
| `cost_basis_usd` | qty × entry_price + entry_fee |
| `slip_vs_mid_usd` | money left vs mid (cost-positive) |
| `realized_pnl_usd` | proceeds − fee − cost_basis |
| `if_live_tax_usd` | max(0, realized) × combined rate; 0 on a loss |
| `hold_seconds` / `holding` | short if hold < 365d, else long |
| `paper` | true on this paper book. A live fill sets `paper` false |

If-live tax is an estimate, not a filing. Paper fills are **not** taxable. We still compute it so sweepable profit is not money you would owe if this were real.

- Short-term: federal rate + state rate, both from config.
- Long-term: federal LT rate + the state's inclusion share of the LT gain at the ordinary state rate.
- Fees already reduced realized P&L; tax is not subtracted from fees a second time.
- Losses: tax 0. No refund invented.
- Crypto gains are taxable even with 100% P&T. That is the only tax comment. No benefit dollars in source.
- Optional override: gitignored `data/<instance>/tax_profile.json`. Filing status and
  state live there, not in the committed config, so they are not published with the code.
- We do not build Form 8949, wash-sale, or a tax optimizer. Lots, timestamps, and USD stay so a CPA can file later.

## Flatten-now equity

`cash + Σ qty × sell_px × (1 − fee)` for seats that **have** a mark. Unmarked seats add **$0**. `sell_px` is the **bid** when a book exists, else mid × (1 − slip). Same number `check_exit` uses for Donchian / SMA200 exits.

- A seat with no mark is **omitted from the sum** (counted $0), never guessed, and the desk does **not** reuse last week’s spark in its place.
- If any seat is omitted: **no new entries** that step. Sweepable is $0. The strip still shows the conservative number.
- Daily halt uses this flatten-now number. **If-live tax is not subtracted** (tax is not a same-day cash event).
- The desk label “EQUITY (FLATTEN NOW)” is that number. It is not a button.

## One seat

One position per symbol. No add-on buys. After a stop or a loss the pair sits 12 candles; after a winner it sits 1 candle (same-bar re-entry is how backtests lie).

## Desk COSTS panel

Rolling totals from the store, always visible (not a tooltip):

- Today (UTC day, same clock as the halt)
- Since seed (all-time for the instance)
- Unrealized exit cost if flattened now — labeled **UNREALIZED — not owed yet**

Fees and spread are amber (a cost, not a loss flash). P&L is green/red. Empty: `$0.00 fees · $0.00 spread · $0.00 if-live tax — no fills yet`.

## Snapshot, halt, candle keys, atomic fill

The snapshot fetch list is seated names + BTC/ETH (every `quote_fallback`) + `top_volume_symbols(top_n)`. The feed caches the last good top-N; empty top-volume with no cache raises (dead tape) — it does not silently scan only BTC/ETH. `_scan_universe` only filters that fetched set — it does not invent names that have no bars. Daily halt is sticky for the same UTC day: a bounce does not un-halt (`halted = day.halted or flatten <= threshold`). After strategy sells the clock recomputes flatten / halt / capital before ranked buys. Candle keys persist for every evaluated close (buy, hold, or skip) so the same last-closed bar cannot print a second ticket after a stop and lock expiry. `PaperBroker.execute` prices, moves cash, and seats in one call — a crash is either before the trade or after a complete book. Do not split send() then apply_fill(). BUY refuses with `InsufficientCash` when notional+fee exceeds cash (never negative). SELL of a symbol with no seat raises `NoSeat` (never invents free money). If persist fails after execute, the clock rolls the in-memory book back.

## Donchian / SMA200 exits

Exits fire on the **fillable sell price** (bid, or mid × (1 − slip) if no book), not mid. A Donchian 10-bar or SMA200 profit-sell still refuses if `net_sale_usd <= 0` (sale eaten). A flatten that is already a loss vs basis still sells. There is no 4% stop, 3% trail, or 6% take-profit. `max_hold_hours` is a journal warning only — never a hard sell.
