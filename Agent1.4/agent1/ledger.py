"""Ledger cold-wallet dock. The agent never talks to the device.

Holdings live in gitignored data/<instance>/ledger.json. USD marks come from
the same public tape the cubes use. No xpub, no address, no Ledger Live login.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agent1.config import Config
from agent1.errors import ConfigError


# CoinGecko ids for names Kraken does not list. Never a substitute for the
# fill tape — only a mark for cold dust the device actually holds.
_GECKO_IDS = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "BNB": "binancecoin",
    "XRP": "ripple",
    "XLM": "stellar",
    "HBAR": "hedera-hashgraph",
    "SOL": "solana",
    "DOGE": "dogecoin",
    "MOG": "mog-coin",
    "ELON": "dogelon-mars",
    "LUNC": "terra-luna",
    "TURBO": "turbo",
    "IOTX": "iotex",
    "KISHU": "kishu-inu",
    "POLY": "polymath",
    "LUNA": "terra-luna-2",
    "VVS": "vvs-finance",
    "POL": "polygon-ecosystem-token",
    "ETC": "ethereum-classic",
    "GALA": "gala",
    "CRO": "crypto-com-chain",
    "MATIC": "matic-network",
    "LTC": "litecoin",
    "ADA": "cardano",
    "EDGE": "edge",
    "XCN": "onyxcoin",
    "YFI": "yearn-finance",
    "ALGO": "algorand",
    "ICP": "internet-computer",
    "PEPE": "pepe",
    "MANA": "decentraland",
    "NCT": "polyswarm",
    "SPELL": "spell-token",
    "HERO": "metahero",
}


@dataclass(frozen=True)
class LedgerHolding:
    asset: str
    qty: float
    px: float | None
    usd: float | None
    change_pct: float | None
    usd_at_shot: float | None = None
    delta_usd: float | None = None
    day_usd: float | None = None


@dataclass(frozen=True)
class LedgerView:
    configured: bool
    device: str
    holdings: tuple[LedgerHolding, ...]
    total_usd: float | None
    listed_usd: float | None
    home_total_usd: float | None
    assets_n: int
    as_of: str
    note: str
    change_pct: float | None = None
    movers: tuple[LedgerHolding, ...] = ()
    shot_change_pct: float | None = None
    day_usd: float | None = None


def profile_path(cfg: Config) -> Path:
    return cfg.data_dir / "ledger.json"


def example_path() -> Path:
    return Path(__file__).resolve().parent.parent / "ledger.example.json"


def ensure_profile(cfg: Config) -> Path:
    dest = profile_path(cfg)
    if dest.is_file():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = example_path()
    if src.is_file():
        dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        dest.write_text(
            json.dumps(
                {
                    "device": "Ledger",
                    "as_of": datetime.now().date().isoformat(),
                    "holdings": [
                        {"asset": "XRP", "qty": 0},
                        {"asset": "XLM", "qty": 0},
                        {"asset": "HBAR", "qty": 0},
                    ],
                    "note": "paste qty from Ledger Live — device is never connected",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return dest


def load_profile(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"ledger.json unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("ledger.json must be a mapping")
    return raw


def _asset(name: str) -> str:
    return "".join(c for c in str(name).upper() if c.isalnum())[:12]


MOVER_ASSETS = ("BTC", "XRP", "XLM", "HBAR", "DOGE")


def view(cfg: Config, quotes: dict) -> LedgerView:
    path = profile_path(cfg)
    if not path.is_file():
        return LedgerView(
            configured=False,
            device="Ledger",
            holdings=(),
            total_usd=None,
            listed_usd=None,
            home_total_usd=None,
            assets_n=0,
            as_of="—",
            note="set data/" + cfg.instance.name + "/ledger.json — device never connected",
            change_pct=None,
            movers=(),
        )
    raw = load_profile(path)
    device = str(raw.get("device") or "Ledger")
    as_of = str(raw.get("as_of") or "—")
    note = str(raw.get("note") or "cold snapshot · not the paper book · device never connected")
    rows_in = raw.get("holdings")
    if not isinstance(rows_in, list):
        raise ConfigError("ledger.json holdings must be a list")
    quotes = quotes or {}
    out: list[LedgerHolding] = []
    total = 0.0
    priced = False
    for row in rows_in:
        if not isinstance(row, dict):
            raise ConfigError("ledger.json holding must be a mapping")
        asset = _asset(row.get("asset") or "")
        if len(asset) < 2:
            raise ConfigError("ledger.json holding needs an asset ticker")
        try:
            qty = float(row.get("qty") or 0.0)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"ledger.json {asset} qty must be a number") from exc
        if qty < 0:
            raise ConfigError(f"ledger.json {asset} qty must be >= 0")
        usd_shot = row.get("usd_at_shot")
        try:
            usd_shot_f = float(usd_shot) if usd_shot is not None else None
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"ledger.json {asset} usd_at_shot must be a number") from exc
        q = quotes.get(asset) or {}
        px = q.get("price")
        try:
            px_f = float(px) if px is not None else None
        except (TypeError, ValueError):
            px_f = None
        chg = q.get("change_pct")
        try:
            chg_f = float(chg) if chg is not None else None
        except (TypeError, ValueError):
            chg_f = None
        usd = None
        live = False
        if qty > 0 and px_f is not None:
            usd = qty * px_f
            live = True
        elif usd_shot_f is not None:
            usd = usd_shot_f
        if usd is not None:
            total += usd
            priced = True
        delta_usd = None
        if usd is not None and usd_shot_f is not None:
            delta_usd = usd - usd_shot_f
            if abs(delta_usd) < 1e-12:
                delta_usd = 0.0
        holding_day = None
        live_chg = chg_f if live else None
        if usd is not None and live_chg is not None and live_chg > -0.999999:
            holding_day = usd - (usd / (1.0 + live_chg))
            if abs(holding_day) < 1e-12:
                holding_day = 0.0
        out.append(
            LedgerHolding(
                asset=asset,
                qty=qty,
                px=px_f if live else None,
                usd=usd,
                change_pct=live_chg,
                usd_at_shot=usd_shot_f,
                delta_usd=delta_usd,
                day_usd=holding_day,
            )
        )
    out.sort(key=lambda h: (0 if h.asset == "BTC" else 1, -1.0 if h.usd is None else -float(h.usd)))
    listed = total if priced else None
    home = raw.get("home_total_usd")
    try:
        home_f = float(home) if home is not None else None
    except (TypeError, ValueError) as exc:
        raise ConfigError("ledger.json home_total_usd must be a number") from exc
    if home_f is not None and home_f < 0:
        raise ConfigError("ledger.json home_total_usd must be >= 0")
    shot_change_pct: float | None = None
    if listed is not None and home_f is not None and home_f > 0:
        shot_change_pct = (listed - home_f) / home_f
        if abs(shot_change_pct) < 1e-12:
            shot_change_pct = 0.0
    day_w = 0.0
    day_t = 0.0
    ago = 0.0
    have_ago = False
    for h in out:
        if h.usd is not None and h.change_pct is not None:
            day_w += float(h.usd) * float(h.change_pct)
            day_t += float(h.usd)
        if h.usd is not None and h.change_pct is not None and h.change_pct > -0.999999:
            ago += float(h.usd) / (1.0 + float(h.change_pct))
            have_ago = True
        elif h.usd is not None:
            ago += float(h.usd)
    change_pct = shot_change_pct
    day_usd: float | None = None
    if have_ago and ago > 0 and listed is not None:
        day_usd = listed - ago
        if abs(day_usd) < 1e-12:
            day_usd = 0.0
        change_pct = day_usd / ago
        if abs(change_pct) < 1e-12:
            change_pct = 0.0
    elif day_t > 0:
        change_pct = day_w / day_t
    by_asset = {h.asset: h for h in out}
    movers = tuple(by_asset[a] for a in MOVER_ASSETS if a in by_asset)
    if any(h.px is not None for h in out):
        note = "live marks · Kraken tape · device never connected"
    return LedgerView(
        configured=True,
        device=device,
        holdings=tuple(out),
        total_usd=listed,
        listed_usd=listed,
        home_total_usd=home_f,
        assets_n=len(out),
        as_of=as_of,
        note=note,
        change_pct=change_pct,
        movers=movers,
        shot_change_pct=shot_change_pct,
        day_usd=day_usd,
    )


def gecko_quotes(assets: tuple[str, ...], timeout: float = 6.0) -> dict:
    """Fill Yahoo holes. One CoinGecko call. Fail quiet — missing mark stays None."""
    ids = []
    back: dict[str, str] = {}
    for a in assets:
        gid = _GECKO_IDS.get(a)
        if not gid:
            continue
        ids.append(gid)
        back[gid] = a
    if not ids:
        return {}
    q = urllib.parse.urlencode(
        {
            "ids": ",".join(dict.fromkeys(ids)),
            "vs_currencies": "usd",
            "include_24hr_change": "true",
        }
    )
    req = urllib.request.Request(
        "https://api.coingecko.com/api/v3/simple/price?" + q,
        headers={"User-Agent": "Agent1-desk/1.4 (read-only marks)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, TimeoutError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for gid, row in raw.items():
        asset = back.get(gid)
        if not asset or not isinstance(row, dict):
            continue
        px = row.get("usd")
        chg = row.get("usd_24h_change")
        try:
            px_f = float(px) if px is not None else None
        except (TypeError, ValueError):
            px_f = None
        try:
            chg_f = float(chg) / 100.0 if chg is not None else None
        except (TypeError, ValueError):
            chg_f = None
        if px_f is None:
            continue
        out[asset] = {"name": asset, "price": px_f, "change_pct": chg_f, "spark": []}
    return out


def merge_quotes(yahoo: dict, gecko: dict) -> dict:
    """Yahoo first. Gecko only where Yahoo has no price."""
    merged = dict(yahoo or {})
    for asset, row in (gecko or {}).items():
        hit = merged.get(asset) or {}
        if hit.get("price") is None:
            merged[asset] = row
    return merged

