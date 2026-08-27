# How money gets in and out

You do not need to read the code. The agent never holds your money. You deposit and withdraw on Kraken yourself. This file is the ledger.

Paper week is still required before any live thought.

## What this paper book will never do

- Place a live order. Live is a **separate** instance, locked until every gate in `GO_LIVE.md` is open. This paper book cannot arm it.
- Call Kraken deposit, withdraw, or transfer APIs.
- See a seed phrase.
- Accept an API key that has withdraw permission.
- Put a withdraw or trade button on the desk.

You own the money. The agent keeps a notebook.

## On-ramp (fund this instance)

1. You send USD or crypto to **your** Kraken account. Outside this app.
2. You tell the agent how much of that is for **this** instance:

```
python -m agent1.treasury deposit --amount 5000 --ref "kraken ACH 8/20" --note "first fund"
```

3. That writes an immutable `deposit` row (amount > 0, time, ref, note).
4. `allocated_capital` = paper seed + deposits + rung keeps − unfunds. Sweeps and banks do **not** lower this number. It is the trading pile the seats are sized from.

## Growth rung (the why)

This is a long project. The agent does not get a bigger bank by grinding until empty.

Every **$1,000** flatten-now is above the trading pile:

- **$500 stays in the trading pile** (next UTC day’s seat sizing).
- **$500 is banked** and never used for seats.

The split happens on a **new UTC day**, and only if there is $500 cash (not all sitting in seats). Missing cash waits.

While flatten-now is **5% or more below the highest equity of the last 30 days**, **no new seats** (`risk.sit_drawdown_pct`, `risk.sit_window_days`). The reference is a rolling window, never an all-time peak: an all-time peak can only be climbed back to by trading, so it shut the 2023-24 replay down for 21 months after a $9 miss. Money moving in or out (deposit, sweep, bank, rung keep) restarts the window, so a $500 bank is not read as a fall. Exits still run. Halt, jail, and one-seat-per-day still apply. The playbook stays Donchian.

First boot, if the notebook is empty, the agent writes a **seed** of $5,000 so the paper week works without a real Kraken deposit. The desk says: `PAPER SEED $5,000 — Kraken deposit is how this becomes real`. The banner also shows **NEXT RUNG** and **BANKED**.

After a real deposit, allocated can rise. The book uses the new allocation on the **next UTC day**. It will not resize mid-day in a way that undoes today’s halt baseline (the 8% daily halt is measured from this UTC day’s start equity).

## Off-ramp (take profit)

You withdraw on Kraken yourself. Then you record it:

```
python -m agent1.treasury sweep --amount 200 --ref "kraken bank 8/28"
```

The amount cannot exceed **sweepable**. Cash in the paper book goes down. Allocated stays (you took profit; you did not un-fund the agent).

### Sweepable — one formula

```
if halted or marks incomplete or flatten_now ≤ allocated:
    sweepable = 0
else:
    raw = min(cash − allocated × 10% − $100,
              flatten_now − allocated)
    sweepable = max(0, raw − if_live_tax_this_year − $5 withdraw fee)
```

- Flatten-now is conservative: each open seat is `qty × bid × (1 − fee)` when a book exists, else `qty × mid × (1 − slip) × (1 − fee)`. Tax is **not** taken out of halt equity.
- Open seats live in flatten, not in cash, so the cash leg cannot spend money that is in a seat.
- `if_live_tax_this_year` is the sum of `if_live_tax_usd` on sells this calendar year. Paper fills are **not** taxable; we still reserve the estimate so you do not off-ramp money you would owe if this were real.
- The $5 is `treasury.kraken_withdraw_fee_usd` (Kraken wire/ACH friction). No withdraw API is called.

### Numeric example

Paper seed $5,000. You bought 1 unit at $100 plus $0.80 fee (80 bps). Later you sold at the $200 bid, sell fee $1.60.

- proceeds = $200.00
- cost basis = $100.80
- realized P&L = 200 − 1.60 − 100.80 = **$97.60**
- short-term if-live tax = 97.60 × (0.22 + 0.039) = **$25.28**
- cash after the round trip ≈ 5000 − 100.80 + 198.40 = **$5,097.60**
- allocated = $5,000
- flatten-now (no seats) = $5,097.60
- from cash = 5097.60 − 500 − 100 = $4,497.60
- from principal = 5097.60 − 5000 = $97.60
- raw = $97.60
- sweepable = 97.60 − 25.28 − 5.00 = **$67.32**

A sweep of $5,000 (principal) is refused. A sweep of $97 (larger than sweepable) is refused. If a seat is open and a mark is missing, sweepable is $0.

If you sweep $67.32 and you did **not** actually withdraw on Kraken, the notebook is now lying. That is on you. See WHAT_COULD_GO_WRONG.md.

## Shrink the agent (not a sweep)

```
python -m agent1.treasury unfund --amount 1000 --ref "leaving some on Kraken"
```

Only when there are **zero** open seats. Amount must be ≤ cash − reserve, and ≤ allocated. This **does** lower allocated. Different from a sweep.

## Live later (not now)

When you flip to live, you still deposit and withdraw on Kraken yourself. The agent may one day read balances with a **query + trade** key. Withdraw-permission keys are rejected if ever loaded. `LiveBroker.execute` stays locked until every gate in `GO_LIVE.md` is open. A flag on the paper yaml does not arm it.

## Paper week

Run paper about seven days. Watch the desk. Do not skip this because the on-ramp exists. On-ramp is a notebook. Live is a gate plus your own Kraken clicks — not a rewrite, and not a promise.
