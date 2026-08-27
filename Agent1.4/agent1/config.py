"""Load YAML plus a few env overrides. Paper is the default. Live starts only when every GO_LIVE gate is open."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from agent1.errors import ConfigError


def _require(d: Mapping[str, Any], key: str, ctx: str) -> Any:
    if key not in d:
        raise ConfigError(f"missing '{key}' in {ctx}")
    return d[key]


def _as_float(v: Any, name: str) -> float:
    try:
        return float(v)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number, got {v!r}") from exc


def _as_int(v: Any, name: str) -> int:
    try:
        return int(v)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer, got {v!r}") from exc


def _as_bool(v: Any, name: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        lowered = v.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    raise ConfigError(f"{name} must be a boolean, got {v!r}")


def _as_str_tuple(v: Any, name: str) -> tuple[str, ...]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{name} must be a list of strings")
    return tuple(v)


CONFIRM_LIVE_PHRASE = "I UNDERSTAND THIS SPENDS REAL MONEY"


@dataclass(frozen=True)
class LiveFlags:
    enabled: bool
    confirm_live: bool
    confirm_phrase: str
    venue: str


@dataclass(frozen=True)
class AccountCfg:
    starting_equity: float
    seats: int
    seat_cap_usd: float
    max_position_pct: float
    cash_reserve_pct: float
    min_notional: float
    target_atr_pct: float
    atr_period: int


@dataclass(frozen=True)
class RiskCfg:
    daily_halt_pct: float
    max_hold_hours: float
    max_new_entries_per_bar: int
    max_trades_per_day: int
    pair_lock_candles: int
    pair_lock_after_stop_candles: int
    require_trend_to_enter: bool
    # Sit measured as a drawdown off the high of a rolling window, not off the
    # trading pile and not off an all-time peak. An all-time peak is a one-way
    # door: releasing it needs profits, and profits need the trades it forbids.
    # The 2023-24 replay died in March 2023 and never traded again.
    sit_drawdown_pct: float
    sit_window_days: int
    # The floor. A rolling window cannot catch a slow grind, because the line
    # follows the book down. This one is measured off the trading pile and is
    # meant to be terminal: at this depth the answer is not "trade your way
    # back", it is "stop and let a human look".
    deep_stop_pct: float


@dataclass(frozen=True)
class UniverseCfg:
    min_venues: int
    quote_fallback: tuple[str, ...]
    kraken_required_for_entry: bool
    no_leveraged_tokens: bool
    top_n_by_volume: int


@dataclass(frozen=True)
class JailCfg:
    strikes_to_jail: int
    strikes_to_free: int


@dataclass(frozen=True)
class FeeCfg:
    taker_bps: float


@dataclass(frozen=True)
class FillCfg:
    slippage_bps: float
    max_spread_bps: float


@dataclass(frozen=True)
class BtcGateCfg:
    sma_period: int
    timeframe: str
    hard_day_drop_pct: float


@dataclass(frozen=True)
class RegimeCfg:
    adx_trend_min: float
    squeeze_lookback: int
    squeeze_quartile: float
    extreme_funding_abs: float
    adx_period: int


@dataclass(frozen=True)
class StrategyCfg:
    sma_trend: int
    bb_period: int
    bb_std: float
    donchian_entry: int
    donchian_exit: int
    exit_kind: str
    atr_trail_mult: float


@dataclass(frozen=True)
class InstanceCfg:
    name: str
    heartbeat_stale_seconds: int


@dataclass(frozen=True)
class PreserveCfg:
    equity_pct: float
    max_entries: int
    slot_mult: float


@dataclass(frozen=True)
class TreasuryCfg:
    venue: str
    min_operating_cash: float
    kraken_withdraw_fee_usd: float
    allow_withdraw: bool


@dataclass(frozen=True)
class TaxCfg:
    """Rates only. Crypto gains are taxable even with 100% P&T. Not a 1040."""

    federal_st_rate: float
    ar_st_rate: float
    federal_lt_rate: float
    ar_lt_inclusion: float
    filing: str
    state: str


@dataclass(frozen=True)
class Config:
    mode: str
    live: LiveFlags
    exchanges: tuple[str, ...]
    blacklist: tuple[str, ...]
    timeframe: str
    data_dir: Path
    account: AccountCfg
    risk: RiskCfg
    universe: UniverseCfg
    jail: JailCfg
    fees: FeeCfg
    fill: FillCfg
    btc_gate: BtcGateCfg
    regime: RegimeCfg
    strategy: StrategyCfg
    status_host: str
    status_port: int
    scan_seconds: int
    instance: InstanceCfg
    preserve: PreserveCfg
    treasury: TreasuryCfg
    tax: TaxCfg

    def lock_path(self) -> Path:
        # Per-instance: lives under this agent's data_dir, never a global path.
        return self.data_dir / "agent.lock"

    def db_path(self) -> Path:
        return self.data_dir / "agent1.sqlite"

    def journal_path(self) -> Path:
        return self.data_dir / "journal.txt"

    def heartbeat_path(self) -> Path:
        return self.data_dir / "heartbeat.json"

    def alerts_path(self) -> Path:
        return self.data_dir / "alerts.txt"

    def csv_dir(self) -> Path:
        return self.data_dir / "csv"

    def decisions_archive_path(self) -> Path:
        return self.data_dir / "archive" / "decisions.txt"

    def arm_path(self) -> Path:
        return self.data_dir / "ARM"

    def live_gates_open(self, env: Mapping[str, str] | None = None) -> bool:
        """Every gate true. Missing one = closed. Paper never opens this."""
        return not self.live_gate_gaps(env)

    def live_gate_gaps(self, env: Mapping[str, str] | None = None) -> tuple[str, ...]:
        src = env if env is not None else os.environ
        gaps: list[str] = []
        if self.mode != "live":
            gaps.append("MODE is not live")
        if self.instance.name != "live":
            gaps.append("instance_name must be live (separate DB from paper)")
        if self.data_dir.name != "live":
            gaps.append("data_dir must end in /live")
        if not self.live.enabled:
            gaps.append("live.enabled is false")
        if not self.live.confirm_live:
            gaps.append("live.confirm_live is false")
        if self.live.confirm_phrase != CONFIRM_LIVE_PHRASE:
            gaps.append("live.confirm_phrase is not the exact confirm sentence")
        if str(self.live.venue).lower() != "kraken":
            gaps.append("live.venue must be kraken")
        allow = src.get("ALLOW_LIVE", "false")
        try:
            allow_live = _as_bool(allow, "ALLOW_LIVE")
        except ConfigError:
            allow_live = False
        if not allow_live:
            gaps.append("ALLOW_LIVE is not true")
        key = str(src.get("KRAKEN_API_KEY", "")).strip()
        secret = str(src.get("KRAKEN_API_SECRET", "")).strip()
        if not key or not secret:
            gaps.append("KRAKEN_API_KEY / KRAKEN_API_SECRET empty")
        perms = str(src.get("KRAKEN_API_PERMISSIONS", "")).strip()
        if not perms:
            gaps.append("KRAKEN_API_PERMISSIONS missing (query+trade only, no withdraw)")
        else:
            from agent1.exchange.kraken_account import KrakenKeyPolicy, assert_trade_only_keys

            try:
                assert_trade_only_keys(perms, KrakenKeyPolicy(allow_withdraw=False))
            except ConfigError as exc:
                gaps.append(str(exc))
        arm = self.arm_path()
        if not arm.is_file():
            gaps.append(f"ARM file missing ({arm})")
        else:
            body = arm.read_text(encoding="utf-8").strip()
            if body != CONFIRM_LIVE_PHRASE:
                gaps.append("ARM file phrase mismatch")
        return tuple(gaps)

    def fee_rate(self) -> float:
        return self.fees.taker_bps / 10_000.0

    def slip_rate(self) -> float:
        return self.fill.slippage_bps / 10_000.0


def default_config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config.paper.yaml"


EXIT_KINDS = ("donchian_10", "atr_trail")


def _check_bounds(cfg: Config) -> None:
    """Refuse a config that cannot mean anything, at load, once.

    Every number below was reachable as a negative or a zero and the code would
    have run: seats=0 divides, a negative fee pays you to trade, a halt of 5.0
    means a 500% drawdown gate that never fires. A typo in a YAML file should
    stop the desk at the door, not turn into a strange fill three days later.
    """
    a, r, u, s = cfg.account, cfg.risk, cfg.universe, cfg.strategy
    bad: list[str] = []

    def pos(name: str, v: float) -> None:
        if not (v > 0):
            bad.append(f"{name} must be > 0 (got {v})")

    def nonneg(name: str, v: float) -> None:
        if v < 0:
            bad.append(f"{name} must be >= 0 (got {v})")

    def frac(name: str, v: float, *, hi_ok: bool = True) -> None:
        if not (0.0 <= v <= 1.0) or (not hi_ok and v >= 1.0):
            bad.append(f"{name} must be a fraction between 0 and 1 (got {v})")

    try:
        from agent1.market.candles import timeframe_delta

        timeframe_delta(cfg.timeframe)
        timeframe_delta(cfg.btc_gate.timeframe)
    except ValueError as exc:
        bad.append(str(exc))

    pos("account.starting_equity", a.starting_equity)
    pos("account.seats", a.seats)
    pos("account.seat_cap_usd", a.seat_cap_usd)
    pos("account.min_notional", a.min_notional)
    pos("account.atr_period", a.atr_period)
    frac("account.max_position_pct", a.max_position_pct)
    frac("account.cash_reserve_pct", a.cash_reserve_pct, hi_ok=False)
    nonneg("account.target_atr_pct", a.target_atr_pct)

    frac("risk.daily_halt_pct", r.daily_halt_pct, hi_ok=False)
    if not (r.daily_halt_pct > 0):
        bad.append("risk.daily_halt_pct must be > 0 or the halt never fires")
    pos("risk.max_hold_hours", r.max_hold_hours)
    frac("risk.sit_drawdown_pct", r.sit_drawdown_pct, hi_ok=False)
    if not (r.sit_drawdown_pct > 0):
        bad.append("risk.sit_drawdown_pct must be > 0 or the book never sits on a real drawdown")
    pos("risk.sit_window_days", r.sit_window_days)
    frac("risk.deep_stop_pct", r.deep_stop_pct, hi_ok=False)
    if not (r.deep_stop_pct > r.sit_drawdown_pct):
        bad.append(
            "risk.deep_stop_pct must be deeper than risk.sit_drawdown_pct "
            "or the terminal stop fires before the temporary sit"
        )
    nonneg("risk.max_new_entries_per_bar", r.max_new_entries_per_bar)
    nonneg("risk.max_trades_per_day", r.max_trades_per_day)
    nonneg("risk.pair_lock_candles", r.pair_lock_candles)
    nonneg("risk.pair_lock_after_stop_candles", r.pair_lock_after_stop_candles)

    pos("universe.min_venues", u.min_venues)
    pos("universe.top_n_by_volume", u.top_n_by_volume)
    pos("jail.strikes_to_jail", cfg.jail.strikes_to_jail)
    pos("jail.strikes_to_free", cfg.jail.strikes_to_free)

    nonneg("fees.taker_bps", cfg.fees.taker_bps)
    nonneg("fill.slippage_bps", cfg.fill.slippage_bps)
    pos("fill.max_spread_bps", cfg.fill.max_spread_bps)

    pos("btc_gate.sma_period", cfg.btc_gate.sma_period)
    if cfg.btc_gate.hard_day_drop_pct > 0:
        bad.append("btc_gate.hard_day_drop_pct is a drop and must be <= 0")

    nonneg("regime.adx_trend_min", cfg.regime.adx_trend_min)
    pos("regime.squeeze_lookback", cfg.regime.squeeze_lookback)
    pos("regime.adx_period", cfg.regime.adx_period)
    frac("regime.squeeze_quartile", cfg.regime.squeeze_quartile)
    nonneg("regime.extreme_funding_abs", cfg.regime.extreme_funding_abs)

    pos("strategy.sma_trend", s.sma_trend)
    pos("strategy.bb_period", s.bb_period)
    pos("strategy.bb_std", s.bb_std)
    pos("strategy.donchian_entry", s.donchian_entry)
    pos("strategy.donchian_exit", s.donchian_exit)
    pos("strategy.atr_trail_mult", s.atr_trail_mult)
    if s.exit_kind not in EXIT_KINDS:
        # Silently falling through to the donchian branch on a typo meant the
        # ATR trail could be configured and never run.
        bad.append(f"strategy.exit_kind must be one of {EXIT_KINDS} (got {s.exit_kind!r})")

    pos("scan_seconds", cfg.scan_seconds)
    pos("instance.heartbeat_stale_seconds", cfg.instance.heartbeat_stale_seconds)
    if not (0.0 < cfg.preserve.equity_pct <= 1.0):
        bad.append(f"preserve.equity_pct must be in (0, 1] (got {cfg.preserve.equity_pct})")
    nonneg("preserve.max_entries", cfg.preserve.max_entries)
    if not (0.0 < cfg.preserve.slot_mult <= 1.0):
        bad.append(f"preserve.slot_mult must be in (0, 1] (got {cfg.preserve.slot_mult})")
    nonneg("treasury.min_operating_cash", cfg.treasury.min_operating_cash)
    nonneg("treasury.kraken_withdraw_fee_usd", cfg.treasury.kraken_withdraw_fee_usd)

    for name, v in (
        ("tax.federal_st_rate", cfg.tax.federal_st_rate),
        ("tax.ar_st_rate", cfg.tax.ar_st_rate),
        ("tax.federal_lt_rate", cfg.tax.federal_lt_rate),
        ("tax.ar_lt_inclusion", cfg.tax.ar_lt_inclusion),
    ):
        frac(name, v)

    if a.seat_cap_usd < a.min_notional:
        bad.append(
            f"account.seat_cap_usd {a.seat_cap_usd} is below min_notional {a.min_notional} — no trade can ever clear"
        )
    if bad:
        raise ConfigError("config out of bounds: " + "; ".join(bad))


def load_config(path: Path | None = None, env: Mapping[str, str] | None = None) -> Config:
    src = dict(os.environ if env is None else env)
    cfg_path = path or Path(src.get("AGENT1_CONFIG", default_config_path()))
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {cfg_path}: {exc}") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {cfg_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config root must be a mapping: {cfg_path}")

    mode = str(src.get("MODE", raw.get("mode", "paper"))).strip().lower()
    if mode not in {"paper", "live"}:
        raise ConfigError(f"MODE must be paper or live, got {mode!r}")

    live_raw = raw.get("live") or {}
    if not isinstance(live_raw, dict):
        raise ConfigError("live: must be a mapping")
    live = LiveFlags(
        enabled=_as_bool(live_raw.get("enabled", False), "live.enabled"),
        confirm_live=_as_bool(live_raw.get("confirm_live", False), "live.confirm_live"),
        confirm_phrase=str(live_raw.get("confirm_phrase") or ""),
        venue=str(live_raw.get("venue") or "kraken"),
    )

    exchanges = _as_str_tuple(_require(raw, "exchanges", "root"), "exchanges")
    blacklist = _as_str_tuple(raw.get("blacklist") or [], "blacklist")
    if any(x.lower() == "bybit" for x in exchanges):
        raise ConfigError("bybit is blacklisted and cannot be in exchanges")

    timeframe = str(raw.get("timeframe", "1d"))
    data_dir = Path(src.get("AGENT1_DATA_DIR", raw.get("data_dir", "data/paper")))
    if not data_dir.is_absolute():
        data_dir = (cfg_path.parent / data_dir).resolve()

    acct = raw.get("account") or {}
    risk = raw.get("risk") or {}
    uni = raw.get("universe") or {}
    fees = raw.get("fees") or {}
    fill = raw.get("fill") or {}
    btc = raw.get("btc_gate") or {}
    regime = raw.get("regime") or {}
    strat = raw.get("strategy") or {}
    status = raw.get("status") or {}

    cfg = Config(
        mode=mode,
        live=live,
        exchanges=exchanges,
        blacklist=tuple(b.lower() for b in blacklist),
        timeframe=timeframe,
        data_dir=data_dir,
        account=AccountCfg(
            starting_equity=_as_float(acct.get("starting_equity", 5000), "starting_equity"),
            seats=_as_int(acct.get("seats", 2), "seats"),
            seat_cap_usd=_as_float(acct.get("seat_cap_usd", 250), "seat_cap_usd"),
            max_position_pct=_as_float(acct.get("max_position_pct", 0.05), "max_position_pct"),
            cash_reserve_pct=_as_float(acct.get("cash_reserve_pct", 0.10), "cash_reserve_pct"),
            min_notional=_as_float(acct.get("min_notional", 25), "min_notional"),
            target_atr_pct=_as_float(acct.get("target_atr_pct", 0.04), "target_atr_pct"),
            atr_period=_as_int(acct.get("atr_period", 14), "atr_period"),
        ),
        risk=RiskCfg(
            daily_halt_pct=_as_float(risk.get("daily_halt_pct", 0.08), "daily_halt_pct"),
            max_hold_hours=_as_float(risk.get("max_hold_hours", 720), "max_hold_hours"),
            max_new_entries_per_bar=_as_int(
                _require(risk, "max_new_entries_per_bar", "risk"),
                "max_new_entries_per_bar",
            ),
            max_trades_per_day=_as_int(risk.get("max_trades_per_day", 30), "max_trades_per_day"),
            pair_lock_candles=_as_int(risk.get("pair_lock_candles", 1), "pair_lock_candles"),
            pair_lock_after_stop_candles=_as_int(
                risk.get("pair_lock_after_stop_candles", 12),
                "pair_lock_after_stop_candles",
            ),
            require_trend_to_enter=_as_bool(
                risk.get("require_trend_to_enter", True), "require_trend_to_enter"
            ),
            sit_drawdown_pct=_as_float(
                risk.get("sit_drawdown_pct", 0.05), "sit_drawdown_pct"
            ),
            sit_window_days=_as_int(risk.get("sit_window_days", 30), "sit_window_days"),
            deep_stop_pct=_as_float(risk.get("deep_stop_pct", 0.25), "deep_stop_pct"),
        ),
        universe=UniverseCfg(
            min_venues=_as_int(uni.get("min_venues", 2), "min_venues"),
            quote_fallback=_as_str_tuple(uni.get("quote_fallback") or ["USD", "USDT", "USDC"], "quote_fallback"),
            kraken_required_for_entry=_as_bool(uni.get("kraken_required_for_entry", True), "kraken_required_for_entry"),
            no_leveraged_tokens=_as_bool(uni.get("no_leveraged_tokens", True), "no_leveraged_tokens"),
            top_n_by_volume=_as_int(uni.get("top_n_by_volume", 40), "top_n_by_volume"),
        ),
        jail=JailCfg(
            strikes_to_jail=_as_int((raw.get("jail") or {}).get("strikes_to_jail", 5), "jail.strikes_to_jail"),
            strikes_to_free=_as_int((raw.get("jail") or {}).get("strikes_to_free", 5), "jail.strikes_to_free"),
        ),
        fees=FeeCfg(taker_bps=_as_float(fees.get("taker_bps", 80), "taker_bps")),
        fill=FillCfg(
            slippage_bps=_as_float(fill.get("slippage_bps", 5), "slippage_bps"),
            max_spread_bps=_as_float(fill.get("max_spread_bps", 50), "max_spread_bps"),
        ),
        btc_gate=BtcGateCfg(
            sma_period=_as_int(btc.get("sma_period", 50), "btc_gate.sma_period"),
            timeframe=str(btc.get("timeframe", "4h")),
            hard_day_drop_pct=_as_float(btc.get("hard_day_drop_pct", -0.05), "hard_day_drop_pct"),
        ),
        regime=RegimeCfg(
            adx_trend_min=_as_float(regime.get("adx_trend_min", 20), "adx_trend_min"),
            squeeze_lookback=_as_int(regime.get("squeeze_lookback", 50), "squeeze_lookback"),
            squeeze_quartile=_as_float(regime.get("squeeze_quartile", 0.25), "squeeze_quartile"),
            extreme_funding_abs=_as_float(regime.get("extreme_funding_abs", 0.001), "extreme_funding_abs"),
            adx_period=_as_int(regime.get("adx_period", 14), "adx_period"),
        ),
        strategy=StrategyCfg(
            sma_trend=_as_int(strat.get("sma_trend", 200), "sma_trend"),
            bb_period=_as_int(strat.get("bb_period", 20), "bb_period"),
            bb_std=_as_float(strat.get("bb_std", 2.0), "bb_std"),
            donchian_entry=_as_int(strat.get("donchian_entry", 20), "donchian_entry"),
            donchian_exit=_as_int(strat.get("donchian_exit", 10), "donchian_exit"),
            exit_kind=str(strat.get("exit_kind", "donchian_10")),
            atr_trail_mult=_as_float(strat.get("atr_trail_mult", 2.0), "atr_trail_mult"),
        ),
        status_host=str(status.get("host", "127.0.0.1")),
        status_port=_as_int(status.get("port", 8787), "status.port"),
        scan_seconds=_as_int(raw.get("scan_seconds", 60), "scan_seconds"),
        instance=InstanceCfg(
            name=str(src.get("AGENT1_INSTANCE", raw.get("instance_name", "paper"))),
            heartbeat_stale_seconds=_as_int(
                (raw.get("instance") or {}).get("heartbeat_stale_seconds", 180)
                if isinstance(raw.get("instance"), dict)
                else raw.get("heartbeat_stale_seconds", 180),
                "heartbeat_stale_seconds",
            ),
        ),
        preserve=PreserveCfg(
            equity_pct=_as_float((raw.get("preserve") or {}).get("equity_pct", 0.85), "preserve.equity_pct"),
            max_entries=_as_int((raw.get("preserve") or {}).get("max_entries", 1), "preserve.max_entries"),
            slot_mult=_as_float((raw.get("preserve") or {}).get("slot_mult", 0.5), "preserve.slot_mult"),
        ),
        treasury=TreasuryCfg(
            venue=str((raw.get("treasury") or {}).get("venue", "kraken")),
            min_operating_cash=_as_float(
                (raw.get("treasury") or {}).get("min_operating_cash", 100),
                "treasury.min_operating_cash",
            ),
            kraken_withdraw_fee_usd=_as_float(
                (raw.get("treasury") or {}).get("kraken_withdraw_fee_usd", 5),
                "treasury.kraken_withdraw_fee_usd",
            ),
            allow_withdraw=_as_bool(
                (raw.get("treasury") or {}).get("allow_withdraw", False),
                "treasury.allow_withdraw",
            ),
        ),
        tax=TaxCfg(
            federal_st_rate=_as_float((raw.get("tax") or {}).get("federal_st_rate", 0.22), "tax.federal_st_rate"),
            ar_st_rate=_as_float((raw.get("tax") or {}).get("ar_st_rate", 0.039), "tax.ar_st_rate"),
            federal_lt_rate=_as_float((raw.get("tax") or {}).get("federal_lt_rate", 0.15), "tax.federal_lt_rate"),
            ar_lt_inclusion=_as_float((raw.get("tax") or {}).get("ar_lt_inclusion", 0.5), "tax.ar_lt_inclusion"),
            filing=str((raw.get("tax") or {}).get("filing", "unset")),
            state=str((raw.get("tax") or {}).get("state", "unset")),
        ),
    )
    _check_bounds(cfg)
    if cfg.status_host not in {"127.0.0.1", "localhost"}:
        raise ConfigError("status page must bind localhost only (127.0.0.1)")
    if cfg.treasury.allow_withdraw:
        raise ConfigError("treasury.allow_withdraw must be false — the agent never withdraws")
    if cfg.treasury.venue.lower() != "kraken":
        raise ConfigError("treasury.venue must be kraken")
    has_keys = bool(str(src.get("KRAKEN_API_KEY", "")).strip() or str(src.get("KRAKEN_API_SECRET", "")).strip())
    if has_keys and mode != "live":
        raise ConfigError(
            "refuses Kraken API keys in the environment on a paper instance. "
            "Leave KRAKEN_API_KEY and KRAKEN_API_SECRET empty. Paper only."
        )
    perms = str(src.get("KRAKEN_API_PERMISSIONS", "")).strip()
    if perms:
        from agent1.exchange.kraken_account import KrakenKeyPolicy, assert_trade_only_keys

        assert_trade_only_keys(perms, KrakenKeyPolicy(allow_withdraw=False))
    if mode == "paper" and cfg.live.enabled:
        raise ConfigError("paper instance cannot set live.enabled true — use a separate live config")
    if mode == "live":
        gaps = cfg.live_gate_gaps(src)
        if gaps:
            raise ConfigError("refuses live mode until all gates are open: " + "; ".join(gaps))
    return cfg


def peek_live_enabled(path: Path | None = None) -> bool:
    """Read only live.enabled. Used by the watchdog so it can refuse a live restart.

    Unreadable or invalid YAML raises ConfigError. Parse failure is not
    'paper is fine' — a watchdog must refuse to start on a broken file.
    """
    cfg_path = path or default_config_path()
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {cfg_path}: {exc}") from exc
    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {cfg_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config root must be a mapping: {cfg_path}")
    live = raw.get("live") or {}
    if not isinstance(live, dict):
        raise ConfigError(f"live: must be a mapping in {cfg_path}")
    return bool(live.get("enabled", False))
