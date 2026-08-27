# Line-by-line review — Agent 1.4

Running record of a full read of this build. Every file gets read start to
finish, and every file is listed below whether it was clean or not. A file with
no entry under Findings was read and had nothing worth changing.

Coverage is stated as a fact, not a feeling. If a file is not marked READ, it
has not been read, and nothing in this document should be taken as a claim about it.

## Coverage

### READ

| File | Lines |
|---|---|
| agent1/__init__.py | 2 |
| agent1/broker/__init__.py | 20 |
| agent1/broker/base.py | 21 |
| agent1/broker/fake_venue.py | 60 |
| agent1/broker/live.py | 264 |
| agent1/broker/paper.py | 205 |
| agent1/broker/venue.py | 22 |
| agent1/clock.py | 669 |
| agent1/errors.py | 41 |
| agent1/exchange/kraken_account.py | 42 |
| agent1/exchange/kraken_spot.py | 124 |
| agent1/heartbeat.py | 64 |
| agent1/jail.py | 138 |
| agent1/journal.py | 64 |
| agent1/lock.py | 56 |
| agent1/market/candles.py | 48 |
| agent1/market/universe.py | 159 |
| agent1/money.py | 21 |
| agent1/notify.py | 21 |
| agent1/persist.py | 47 |
| agent1/power.py | 39 |
| agent1/risk/engine.py | 424 |
| agent1/strategy/donchian_breakout.py | 118 |
| agent1/strategy/engine.py | 64 |
| agent1/strategy/indicators.py | 214 |
| agent1/strategy/playbooks.py | 26 |
| agent1/strategy/regime.py | 166 |
| agent1/tax.py | 99 |
| agent1/ledger.py | 321 |
| agent1/treasury/__init__.py | 301 |
| agent1/treasury/__main__.py | 111 |
| agent1/treasury/policy.py | 317 |
| agent1/types.py | 375 |
| agent1/uptime.py | 91 |
| main.py | 119 |

### PARTIALLY READ — not a clean bill of health

| File | Lines | What was read |
|---|---|---|
| agent1/config.py | 506 | dataclasses, load_config, the bounds check added today |
| agent1/market/feed.py | 472 | `_pull_venue`, `fetch_snapshot`, median/filter paths |
| agent1/store/sqlite.py | 752 | schema, `write_tick`, `load_fills`, capital/tax readers |

### NOT READ

| File | Lines |
|---|---|
| agent1/status.py | 1046 |
| agent1/market/venues.py | 351 |
| agent1/xmoney.py | 369 |
| agent1/static/desk.js | 1506 |
| agent1/static/desk.css | 1427 |
| agent1/static/desk.html | 318 |
| agent1/static/xmoney.html | 362 |
| agent1/static/preview-ledger.html | 115 |
| tools/ (9 files) | 2043 |
| tests/ (30 files) | 5027 |
| docs + configs | ~600 |

## Findings — fixed

Numbering continues across passes. 1–14 were the first pass and are described in
`DECISIONS.md` and the git history; 15–20 are this pass.

15. **A base ending in UP was treated as a leveraged token.** `JUP` (Jupiter,
    a real Kraken spot pair) matched the leveraged-token pattern and was dropped
    from the universe with no log line. The rule now requires a real ticker stem
    to remain after removing UP/DOWN/BULL/BEAR, so `BTCUP` is leveraged and `JUP`
    is Jupiter. `3L`/`3S` suffixes are unchanged.
16. **The per-bar entry cap counted zero in live mode.** The count filtered to
    `paper=1`, and live fills are written with `paper=0`, so live would have let
    a single breakout take every seat in one bar. Paper and live keep separate
    databases, so the count no longer filters at all.
17. **A second buy on an already-seated symbol silently erased the first lot.**
    `PaperBroker.execute` overwrote the position dict entry: cash for both buys
    was gone, only the second lot's quantity survived. `can_enter` refuses
    add-ons, so this was unreachable in normal flow — which is exactly why it
    would have gone unnoticed. It now raises.
18. **`if_live_tax_usd` pointed readers at a function that does not exist.** The
    docstring told the next reader to use `marginal_tax_usd` for anything
    deciding money. That function was removed earlier today.
19. **`SECONDS_PER_YEAR` was dead** after the 366-day fix and left a second,
    wrong-looking definition of the long-term line in the file.
20. **The treasury CLI printed em-dashes as garbage** on a Windows console.

## Findings — open

25. **`in_lowest_quartile` is the minimum, not the 25th percentile, on short
    windows.** `ordered[int(n*0.25)-1]` is index 0 for any window under eight
    samples. It errs toward refusing to call a squeeze, so it is conservative,
    but it is not what the name says.
26. **`Holding` enum is defined and never used.** Fills carry the plain strings
    `"short"` / `"long"`, so the enum is decoration that suggests a type safety
    the code does not have.
27. **`PaperBroker` ignores `intent.qty` on a sell** and always closes the whole
    seat. Correct for every caller today, and a trap for the first partial exit.
28. **`in_seats_usd` values seats at mid** while flatten values them at the
    conservative sell price, so the treasury panel reads slightly richer than
    the equity line it sits next to.
30. **`run_forever` sleeps a fixed `scan_seconds`** after each step rather than
    to the next boundary, so the scan clock drifts by the duration of the work.
31. **A typo in `ledger.json` takes the desk down instead of showing a blank
    panel.** `ledger.view` raises `ConfigError` on a bad quantity, a bad asset
    name, or a malformed `home_total_usd`. That file is meant to be hand-pasted
    from Ledger Live, so a fat finger in a display-only panel can stop the whole
    render. It should show the panel as unreadable and keep serving the book.
32. **The desk render can block six seconds on CoinGecko.** `gecko_quotes` is a
    synchronous outbound call with a 6s timeout, made while building the page.
    It fails quiet, but it fails quiet *slowly*, and it is on the render path.
33. **`_asset` silently mangles a bad ticker** rather than refusing it: it strips
    every non-alphanumeric character and truncates to twelve, so a mistyped
    entry becomes a different, plausible-looking asset instead of an error.
34. **`lock_is_free` probes by taking the lock.** Two treasury commands run at
    the same moment can both see the lock free and both decide their event is
    already applied to cash.
35. **`in_seats_usd` values seats at mid** while flatten values them at the
    conservative sell price, so the treasury panel reads richer than the equity
    line beside it. (Same root as 28; listed once more because it is the number
    the sweep gate reads.)
