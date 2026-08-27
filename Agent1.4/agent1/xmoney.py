"""X Money desk cube. The agent cannot log into X. Live numbers accrue from a snapshot.

Balance lives in gitignored data/<instance>/x_money.json (same idea as tax_profile).
APY is fetched from money.x.com when the network answers; otherwise the last
published Premium+ rate (6.00% as of 2026-07-27). Daily / month / lifetime
are computed here so the cube ticks. This is not an X Money statement.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from agent1.config import Config
from agent1.errors import ConfigError


CHICAGO = ZoneInfo("America/Chicago")
SECONDS_PER_YEAR = 365 * 24 * 3600
PUBLISHED_APY = 0.06
PUBLISHED_APY_AS_OF = "2026-07-27"
MONEY_URL = "https://money.x.com/en"
_APY_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*%\s*APY", re.IGNORECASE)

_apy_lock = threading.Lock()
_apy_cache = {
    "rate": PUBLISHED_APY,
    "as_of": PUBLISHED_APY_AS_OF,
    "source": "published fallback",
    "ts": 0.0,
    "busy": False,
}


@dataclass(frozen=True)
class Accrual:
    live_balance_usd: float
    this_hour_usd: float
    today_usd: float
    this_month_usd: float
    lifetime_usd: float
    daily_rate_usd: float
    per_second_usd: float
    as_of_unix: float
    hour_start_unix: float
    day_start_unix: float
    month_start_unix: float
    lifetime_at_snapshot_usd: float
    month_posted_usd: float
    month_posted_as_of_unix: float



@dataclass(frozen=True)
class XMoneyView:
    """Read model for the desk cube. Never used to move money."""

    configured: bool
    principal_usd: float
    live_balance_usd: float
    this_hour_usd: float
    today_usd: float
    this_month_usd: float
    lifetime_usd: float
    daily_rate_usd: float
    apy: float
    apy_as_of: str
    apy_source: str
    snapshot_as_of: str
    note: str
    per_second_usd: float
    as_of_unix: float
    hour_start_unix: float
    day_start_unix: float
    month_start_unix: float
    lifetime_at_snapshot_usd: float
    month_posted_usd: float
    month_posted_as_of_unix: float


def _empty(note: str, apy: float, apy_as_of: str, apy_source: str) -> XMoneyView:
    return XMoneyView(
        configured=False,
        principal_usd=0.0,
        live_balance_usd=0.0,
        this_hour_usd=0.0,
        today_usd=0.0,
        this_month_usd=0.0,
        lifetime_usd=0.0,
        daily_rate_usd=0.0,
        apy=apy,
        apy_as_of=apy_as_of,
        apy_source=apy_source,
        snapshot_as_of="—",
        note=note,
        per_second_usd=0.0,
        as_of_unix=0.0,
        hour_start_unix=0.0,
        day_start_unix=0.0,
        month_start_unix=0.0,
        lifetime_at_snapshot_usd=0.0,
        month_posted_usd=0.0,
        month_posted_as_of_unix=0.0,
    )


def profile_path(cfg: Config) -> Path:
    return cfg.data_dir / "x_money.json"


def example_path() -> Path:
    return Path(__file__).resolve().parent.parent / "x_money.example.json"


def _parse_as_of(raw: str) -> datetime:
    s = str(raw).strip()
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise ConfigError(f"x_money.json as_of must be ISO date/time, got {raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CHICAGO)
    return dt


def load_profile(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"x_money.json unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("x_money.json must be a mapping")
    return raw


def ensure_profile(cfg: Config) -> Path:
    """First boot: copy the example snapshot so the cube is not blank.

    Edit data/<instance>/x_money.json after you look at X. The agent never logs in.
    """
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
                    "principal_usd": 0.0,
                    "as_of": datetime.now(CHICAGO).date().isoformat(),
                    "lifetime_earnings_usd": 0.0,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return dest


def parse_apy_from_html(html: str) -> float | None:
    """Pick the first xx.xx% APY print on the public marketing page."""
    found = _APY_RE.findall(html or "")
    rates: list[float] = []
    for tok in found:
        try:
            v = float(tok) / 100.0
        except (TypeError, ValueError):
            continue
        if 0.0 < v <= 0.2:
            rates.append(v)
    if not rates:
        return None
    return max(rates)


def fetch_published_apy(timeout: float = 6.0) -> tuple[float, str]:
    req = urllib.request.Request(
        MONEY_URL,
        headers={"User-Agent": "Agent1-desk/1.0 (read-only APY)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    rate = parse_apy_from_html(html)
    if rate is None:
        raise ConfigError("money.x.com had no parseable APY")
    return rate, datetime.now(timezone.utc).date().isoformat()


def _apy_refresh() -> None:
    try:
        rate, as_of = fetch_published_apy()
        with _apy_lock:
            _apy_cache["rate"] = rate
            _apy_cache["as_of"] = as_of
            _apy_cache["source"] = "money.x.com"
            _apy_cache["ts"] = time.time()
    except (OSError, TimeoutError, urllib.error.URLError, urllib.error.HTTPError, ConfigError):
        with _apy_lock:
            if _apy_cache["ts"] == 0.0:
                _apy_cache["source"] = "published fallback"
                _apy_cache["as_of"] = PUBLISHED_APY_AS_OF
    finally:
        with _apy_lock:
            _apy_cache["busy"] = False


def current_apy() -> tuple[float, str, str]:
    """(rate, as_of, source). Kicks a refresh at most every hour."""
    with _apy_lock:
        rate = float(_apy_cache["rate"])
        as_of = str(_apy_cache["as_of"])
        source = str(_apy_cache["source"])
        stale = time.time() - float(_apy_cache["ts"] or 0.0) > 3600
        busy = bool(_apy_cache["busy"])
        if stale and not busy:
            _apy_cache["busy"] = True
            threading.Thread(target=_apy_refresh, name="xmoney-apy", daemon=True).start()
    return rate, as_of, source


def kick_apy_refresh() -> None:
    with _apy_lock:
        if _apy_cache["busy"]:
            return
        _apy_cache["busy"] = True
    threading.Thread(target=_apy_refresh, name="xmoney-apy", daemon=True).start()


def _chi_hour_start(now: datetime) -> datetime:
    return now.astimezone(CHICAGO).replace(minute=0, second=0, microsecond=0)


def _chi_day_start(now: datetime) -> datetime:
    return now.astimezone(CHICAGO).replace(hour=0, minute=0, second=0, microsecond=0)


def _chi_month_start(now: datetime) -> datetime:
    return now.astimezone(CHICAGO).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _chi_next_month(day: datetime) -> datetime:
    d = day.astimezone(CHICAGO).replace(hour=0, minute=0, second=0, microsecond=0)
    if d.month == 12:
        return d.replace(year=d.year + 1, month=1, day=1)
    return d.replace(month=d.month + 1, day=1)


def _since(start: datetime, as_of: datetime, now: datetime) -> float:
    begin = as_of if as_of > start else start
    return max(0.0, (now - begin).total_seconds())


def accrue(
    *,
    principal: float,
    lifetime_at_snapshot: float,
    as_of: datetime,
    now: datetime,
    apy: float,
    month_posted: float = 0.0,
    month_as_of: datetime | None = None,
) -> Accrual:
    """Daily accrual, monthly credit. Terms: money.x.com/en/i/stored-value-account Appendix 3.

    Interest accrues each full Chicago calendar day. It is credited when the
    month rolls (first instant of the next month) — after every day in the
    month has closed. Balance and lifetime do not move until that credit.
    Midnight posts today into this month.
    """
    if principal < 0 or apy < 0:
        raise ConfigError("x_money principal and apy must be >= 0")
    if month_posted < 0:
        raise ConfigError("x_money month_posted must be >= 0")
    hour_start = _chi_hour_start(now)
    day_start = _chi_day_start(now)
    month_start = _chi_month_start(now)
    posted_day = _chi_day_start(month_as_of or as_of)
    daily = principal * apy / 365.0
    this_hour = principal * apy * _since(hour_start, as_of, now) / SECONDS_PER_YEAR
    today = principal * apy * _since(day_start, as_of, now) / SECONDS_PER_YEAR
    rolled = (day_start.year, day_start.month) > (posted_day.year, posted_day.month)
    if rolled:
        credit = 0.0
        cursor = posted_day
        first = True
        while (cursor.year, cursor.month) < (day_start.year, day_start.month):
            nxt = _chi_next_month(cursor)
            days = max(0, (nxt - cursor).days)
            if first:
                credit += month_posted + daily * days
                first = False
            else:
                credit += daily * days
            cursor = nxt
        live = principal + credit
        life = lifetime_at_snapshot + credit
        this_month = daily * max(0, (day_start - month_start).days) + today
    else:
        credit = 0.0
        live = principal
        life = lifetime_at_snapshot
        this_month = month_posted + daily * max(0, (day_start - posted_day).days) + today
    per_second = principal * apy / SECONDS_PER_YEAR
    return Accrual(
        live_balance_usd=live,
        this_hour_usd=this_hour,
        today_usd=today,
        this_month_usd=this_month,
        lifetime_usd=life,
        daily_rate_usd=daily,
        per_second_usd=per_second,
        as_of_unix=as_of.timestamp(),
        hour_start_unix=hour_start.timestamp(),
        day_start_unix=day_start.timestamp(),
        month_start_unix=month_start.timestamp(),
        lifetime_at_snapshot_usd=lifetime_at_snapshot,
        month_posted_usd=month_posted,
        month_posted_as_of_unix=posted_day.timestamp(),
    )




def view(
    cfg: Config,
    now: datetime,
    *,
    apy: float | None = None,
    apy_as_of: str | None = None,
    apy_source: str | None = None,
) -> XMoneyView:
    if apy is None:
        rate, rate_as_of, source = current_apy()
    else:
        rate, rate_as_of, source = apy, (apy_as_of or PUBLISHED_APY_AS_OF), (apy_source or "test")
    path = profile_path(cfg)
    if not path.is_file():
        return _empty(
            "set data/" + cfg.instance.name + "/x_money.json — agent does not log into X",
            rate,
            rate_as_of,
            source,
        )
    raw = load_profile(path)
    try:
        principal = float(raw["principal_usd"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError("x_money.json principal_usd must be a number") from exc
    if principal < 0:
        raise ConfigError("x_money.json principal_usd must be >= 0")
    as_of = _parse_as_of(str(raw.get("as_of") or now.isoformat()))
    try:
        life0 = float(raw.get("lifetime_earnings_usd") or 0.0)
    except (TypeError, ValueError) as exc:
        raise ConfigError("x_money.json lifetime_earnings_usd must be a number") from exc
    if life0 < 0:
        raise ConfigError("x_money.json lifetime_earnings_usd must be >= 0")
    try:
        month_posted = float(raw.get("month_posted_usd") or 0.0)
    except (TypeError, ValueError) as exc:
        raise ConfigError("x_money.json month_posted_usd must be a number") from exc
    if month_posted < 0:
        raise ConfigError("x_money.json month_posted_usd must be >= 0")
    month_as_of_raw = raw.get("month_as_of")
    month_as_of = _chi_day_start(_parse_as_of(str(month_as_of_raw))) if month_as_of_raw else _chi_day_start(as_of)
    override = raw.get("apy")
    if override is not None:
        try:
            rate = float(override)
        except (TypeError, ValueError) as exc:
            raise ConfigError("x_money.json apy must be a number") from exc
        if rate < 0 or rate > 1:
            raise ConfigError("x_money.json apy must be in [0, 1] (0.06 = 6%)")
        source = "x_money.json override"
    a = accrue(
        principal=principal,
        lifetime_at_snapshot=life0,
        as_of=as_of,
        now=now,
        apy=rate,
        month_posted=month_posted,
        month_as_of=month_as_of,
    )
    note = str(
        raw.get("note")
        or "6% posts at month end · midnight rolls today into this month · not an X login"
    )
    return XMoneyView(
        configured=True,
        principal_usd=principal,
        live_balance_usd=a.live_balance_usd,
        this_hour_usd=a.this_hour_usd,
        today_usd=a.today_usd,
        this_month_usd=a.this_month_usd,
        lifetime_usd=a.lifetime_usd,
        daily_rate_usd=a.daily_rate_usd,
        apy=rate,
        apy_as_of=rate_as_of,
        apy_source=source,
        snapshot_as_of=as_of.astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M CT"),
        note=note,
        per_second_usd=a.per_second_usd,
        as_of_unix=a.as_of_unix,
        hour_start_unix=a.hour_start_unix,
        day_start_unix=a.day_start_unix,
        month_start_unix=a.month_start_unix,
        lifetime_at_snapshot_usd=life0,
        month_posted_usd=a.month_posted_usd,
        month_posted_as_of_unix=a.month_posted_as_of_unix,
    )

