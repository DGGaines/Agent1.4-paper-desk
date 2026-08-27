# Going live later — no rewrite, just gates

Paper stays the default. The loop already talks to `Broker.execute()`. Live is the same call with a Kraken market ticket behind it. You do **not** rewrite the desk, Donchian, halt, or tax math.

You **do not** flip this on because a paper week was green.

## Separate books

| | Paper | Live |
|---|---|---|
| Config | `config.paper.yaml` | `config.live.yaml` (copy of `config.live.example.yaml`) |
| DB | `data/paper/` | `data/live/` |
| Desk port | 8787 | 8788 |
| Broker | `PaperBroker` | `LiveBroker` + Kraken spot adapter |

Never share SQLite.

## Gates (every one, or it refuses to start)

1. `MODE=live`
2. `instance_name: live` and `data_dir: data/live`
3. `live.enabled: true`
4. `live.confirm_live: true`
5. `live.confirm_phrase: I UNDERSTAND THIS SPENDS REAL MONEY`
6. Same sentence in `data/live/ARM` (one line, no quotes)
7. `ALLOW_LIVE=true` in the environment
8. `KRAKEN_API_KEY` + `KRAKEN_API_SECRET` in the environment, **not** in YAML
9. `KRAKEN_API_PERMISSIONS` in the environment must be query+trade only. Empty is a closed gate. Withdraw/transfer strings are rejected. Kraken is not asked; you must declare the key type.
10. Start **by hand** (`python main.py --config config.live.yaml`). The watchdog still refuses `live.enabled` so a crashed live book does not auto-respawn.

Missing any one: `refuses live mode until all gates are open`.

The paper desk has a **LIVE** control next to the flag. That popup is the failsafe: the confirm sentence can be right and this book stays paper. It does not collect Kraken keys. It cannot arm this book. Live is still a separate instance.

## What live already does (so you are not patching this later)

- Market buy/sell only. Cross the spread, same as paper.
- Cash is checked **before** the ticket. Poll up to 20s, then abort. Partial fill seats/sells the filled qty; leftover stays.
- Zero fill → `OrderUnfilled`, **seat stays**, cash unchanged.
- Fill price, qty, fee come from the **venue ticket**, not the paper guess.
- A live fill that then fails SQLite is not rewound.
- `Fill.paper = false`
- No `withdraw` / `transfer` / `create_order` methods on the broker.

## What you still test on paper first

Daily Donchian week, halt, COSTS strip, sale-eaten holds, heartbeat, lock. Live does not fix a losing paper book.
