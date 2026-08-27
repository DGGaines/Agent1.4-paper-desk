from datetime import datetime, timedelta, timezone

from dataclasses import replace

from agent1.risk.engine import (
    REASON_SALE_EATEN,
    apply_daily_halt,
    assess_capital,
    can_enter,
    check_exit,
    flatten_now,
    net_sale_usd,
    pair_is_locked,
    roll_day,
    slot_usd,
    lock_after_exit,
    count_entries_this_bar,
)
from tests.conftest import make_bars
from agent1.tax import profile_from_cfg
from agent1.types import (
    Book,
    CapitalMode,
    DayState,
    Fill,
    FlattenNowEquity,
    Mark,
    Position,
    RegimeName,
    Side,
    Signal,
)


def _pos(sym: str, qty: float = 1.0, entry: float = 100.0) -> Position:
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    return Position(sym, Side.BUY, qty, entry, now, entry, "sma_trend")


def _sig(sym: str = "ETH/USD", strat: str = "donchian_breakout") -> Signal:
    return Signal(sym, Side.BUY, "test", strat, 1.0)


def _day(**kwargs) -> DayState:
    base = dict(utc_date="2026-06-01", start_equity=5000, halted=False, trades_today=0, yesterday_lost=False, day_pnl=0.0)
    base.update(kwargs)
    return DayState(**base)


def _mark(sym: str = "ETH/USD") -> Mark:
    return Mark(sym, 100.0, ("kraken", "coinbase"), datetime(2026, 6, 1, tzinfo=timezone.utc))


def _book(sym: str = "ETH/USD") -> Book:
    return Book(sym, "kraken", 99.95, 100.05, datetime(2026, 6, 1, tzinfo=timezone.utc))


def test_no_buy_when_marks_omitted(tmp_cfg):
    now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    marks = {}  # seated ETH has no mark
    flat = flatten_now((_pos("ETH/USD"),), marks, 4000)
    assert not flat.complete
    assert "ETH/USD" in flat.omitted_symbols
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=_sig("SOL/USD"),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(_pos("ETH/USD"),),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=14,
        mark=_mark("SOL/USD"),
    )
    assert not v.allowed
    assert "omitted" in v.reason.lower()


def test_no_buy_when_daily_halt(tmp_cfg):
    now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    flat = FlattenNowEquity(4600, 4600, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(halted=True),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=_mark(),
    )
    assert not v.allowed
    assert "halt" in v.reason.lower()


def test_pair_lock_blocks_reentry(tmp_cfg):
    now = datetime(2026, 6, 1, 12, 30, tzinfo=timezone.utc)
    lock = lock_after_exit("ETH/USD", now, tmp_cfg, "loss")
    assert pair_is_locked("ETH/USD", (lock,), now) is not None
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(lock,),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=_mark(),
    )
    assert not v.allowed
    assert "locked" in v.reason.lower()


def test_never_spend_cash_reserve(tmp_cfg):
    # $5000 equity, 10% reserve = $500. Cash is only $400 — cannot enter.
    flat = FlattenNowEquity(5000, 400, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=datetime(2026, 6, 1, tzinfo=timezone.utc),
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=_mark(),
    )
    assert not v.allowed
    assert "reserve" in v.reason.lower()


def test_slot_respects_cap_and_reserve(tmp_cfg):
    s = slot_usd(5000, tmp_cfg, preserve=False)
    assert s <= 250
    assert s <= 5000 * 0.05
    # usable 4500 / 15 = 300, cap 250
    assert s == 250
    half = slot_usd(5000, tmp_cfg, preserve=True)
    assert abs(half - 125) < 1e-9



def test_yesterday_lost_stays_one_per_bar(tmp_cfg):
    """Shipped YAML is 1/bar. A red day stays 1, not a restatement of 2."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert tmp_cfg.risk.max_new_entries_per_bar == 1
    assert tmp_cfg.preserve.max_entries == 1
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, True, tmp_cfg)
    assert cap.mode == CapitalMode.NORMAL
    kwargs = dict(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(yesterday_lost=True),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        open_seats=15,
        mark=_mark(),
        book=_book(),
    )
    first = can_enter(entries_this_bar=0, **kwargs)
    assert first.allowed
    assert abs(first.size_usd - 250.0) < 1e-9
    blocked = can_enter(entries_this_bar=1, **kwargs)
    assert not blocked.allowed
    assert "this bar already seated" in blocked.reason.lower()
    kwargs_ok = dict(kwargs)
    kwargs_ok["day"] = _day(yesterday_lost=False)
    still = can_enter(entries_this_bar=1, **kwargs_ok)
    assert not still.allowed, still.reason


def test_can_enter_refuses_risk_off(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.RISK_OFF,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=_mark(),
        book=_book(),
    )
    assert not v.allowed
    assert "RISK_OFF" in v.reason


def test_can_enter_requires_min_venues(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    one = Mark("ETH/USD", 100.0, ("kraken",), now)
    v = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=one,
    )
    assert not v.allowed
    assert "venues" in v.reason.lower()
    none = can_enter(
        signal=_sig(),
        cfg=tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=None,
    )
    assert not none.allowed
    assert "venues" in none.reason.lower()



def _enter_kwargs(tmp_cfg, *, book=None, mark=None, cfg=None):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    return dict(
        signal=_sig(),
        cfg=cfg or tmp_cfg,
        day=_day(),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=mark or _mark(),
        book=book if book is not None else _book(),
    )


def test_net_sale_usd_is_fees_not_tax(tmp_cfg):
    """Net = proceeds - sell fee - (qty*entry + entry_fee). Tax is not in here.

    Holding does not avoid tax, it defers it. An if-live estimate must never be
    the reason a profitable exit is refused.
    """
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    fee = tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 2.0, 100.0, now, 100.0, "sma_trend", entry_fee=0.52)
    sell_px = 120.0
    from agent1.money import round_usd
    from agent1.tax import if_live_tax_usd

    got = net_sale_usd(pos, sell_px, fee)
    proceeds = round_usd(2.0 * 120.0)
    sell_fee = round_usd(proceeds * fee)
    basis = round_usd(2.0 * 100.0 + 0.52)
    realized = round_usd(proceeds - sell_fee - basis)
    assert realized > 0
    assert abs(got - realized) < 1e-12
    assert if_live_tax_usd(realized, 0.0, profile_from_cfg(tmp_cfg.tax)) > 0.0


def test_day_pnl_is_not_published_from_an_incomplete_book():
    """A seat with no mark counts $0 in flatten. The day line must not print that.

    The halt already refuses to act on an incomplete number. If the day line
    publishes it anyway, one missing print shows a fake red day and latches
    yesterday_lost, which tightens the next day's entry cap for no reason.
    """
    now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    prev = DayState("2026-06-01", 5000.0, False, 2, False, -12.0)
    kept = roll_day(prev, now, 1200.0, 5000.0, complete=False)
    assert kept.day_pnl == -12.0
    assert kept.start_equity == 5000.0
    moved = roll_day(prev, now, 4900.0, 5000.0, complete=True)
    assert abs(moved.day_pnl - (-100.0)) < 1e-9


def _sma200_under(symbol="ETH/USD"):
    return make_bars([200.0] * 209 + [50.0], symbol=symbol, tf="1d")


def _donchian_low(symbol="ETH/USD"):
    return make_bars([100.0] * 15 + [80.0], symbol=symbol, tf="1d")


def test_sma200_profit_eaten_by_fees_and_tax_holds(tmp_cfg):
    """SMA200 flatten on a tiny-green bid must HOLD after costs."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    entry = 100.0
    fee = tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 1.0, entry, now, high_water=100.25, strategy="donchian_breakout", entry_fee=entry * fee,
    )
    book = Book("ETH/USD", "kraken", 100.30, 100.32, now)
    mark = Mark("ETH/USD", 100.31, ("kraken", "coinbase"), now)
    reason = check_exit(pos, mark, now, _sma200_under(), tmp_cfg, book)
    net = net_sale_usd(pos, 100.30, fee)
    assert net <= 0.0
    assert reason.should_exit is False
    assert reason.reason == REASON_SALE_EATEN


def test_donchian_profit_eaten_holds(tmp_cfg):
    """Donchian 10-bar profit-sell on a tiny-green bid must HOLD after costs."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    entry = 100.0
    fee = tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 1.0, entry, now, high_water=100.30, strategy="donchian_breakout", entry_fee=entry * fee,
    )
    book = Book("ETH/USD", "kraken", 100.30, 100.32, now)
    mark = Mark("ETH/USD", 100.31, ("kraken", "coinbase"), now)
    reason = check_exit(pos, mark, now, _donchian_low(), tmp_cfg, book)
    assert reason.should_exit is False
    assert reason.reason == REASON_SALE_EATEN


def test_sma200_flatten_still_sells_when_underwater(tmp_cfg):
    """A flatten that is already a loss vs basis still sells."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, high_water=100.0, strategy="donchian_breakout", entry_fee=0.26,
    )
    book = Book("ETH/USD", "kraken", 95.0, 95.2, now)
    mark = Mark("ETH/USD", 95.1, ("kraken", "coinbase"), now)
    reason = check_exit(pos, mark, now, _sma200_under(), tmp_cfg, book)
    assert reason.should_exit is True
    assert reason.reason.startswith("SMA200")
    net = net_sale_usd(pos, 95.0, tmp_cfg.fee_rate())
    assert net < 0.0


def test_donchian_loss_still_sells_as_protection(tmp_cfg):
    """Donchian 10-bar through a real loss vs basis is protection — sell."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, high_water=100.0, strategy="donchian_breakout", entry_fee=0.26,
    )
    book = Book("ETH/USD", "kraken", 80.0, 80.2, now)
    mark = Mark("ETH/USD", 80.1, ("kraken", "coinbase"), now)
    reason = check_exit(pos, mark, now, _donchian_low(), tmp_cfg, book)
    assert reason.should_exit is True
    assert reason.reason.startswith("Donchian")


def test_can_enter_allows_default_book(tmp_cfg):
    """A real Kraken book still sizes a seat. TP-clears-costs is gone."""
    v = can_enter(**_enter_kwargs(tmp_cfg))
    assert v.allowed, v.reason
    assert v.size_usd > 0


def test_second_buy_on_same_closed_bar_is_refused(tmp_cfg):
    kwargs = _enter_kwargs(tmp_cfg)
    first = can_enter(**{**kwargs, "entries_this_bar": 0})
    assert first.allowed, first.reason
    second = can_enter(**{**kwargs, "entries_this_bar": 1})
    assert not second.allowed
    assert "this bar already seated 1" in second.reason
    assert "seven tickets" in second.reason


def test_count_entries_this_bar_uses_fill_day_bucket():
    now = datetime(2026, 6, 1, 23, 0, 52, tzinfo=timezone.utc)
    def _fill(sym, ts, side=Side.BUY, paper=True):
        return Fill(sym, side, 1.0, 1.0, 0.0, ts, "buy", f"id-{sym}-{ts.isoformat()}", paper=paper)
    fills = (
        _fill("AAA/USD", now),
        _fill("BBB/USD", now),
        _fill("OLD/USD", datetime(2026, 5, 31, 22, 0, 10, tzinfo=timezone.utc)),
        _fill("SEL/USD", now, side=Side.SELL),
        _fill("LIV/USD", now, paper=False),
    )
    assert count_entries_this_bar(fills, now, "1d") == 2
    later = datetime(2026, 6, 2, 0, 0, 17, tzinfo=timezone.utc)
    assert count_entries_this_bar(fills, later, "1d") == 0


def test_loss_lock_lasts_twelve_candles_winner_stays_short(tmp_cfg):
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    stop_lock = lock_after_exit("PUMP/USD", now, tmp_cfg, "SMA200 flatten", stop_or_loss=True)
    win_lock = lock_after_exit("ETH/USD", now, tmp_cfg, "Donchian exit", stop_or_loss=False)
    assert stop_lock.until == datetime(2026, 6, 13, 0, 0, tzinfo=timezone.utc)
    assert win_lock.until == datetime(2026, 6, 2, 0, 0, tzinfo=timezone.utc)
    assert "2026-06-13T00:00:00+00:00" in stop_lock.reason
    assert pair_is_locked("PUMP/USD", (stop_lock,), now + timedelta(days=11)) is not None
    assert pair_is_locked("PUMP/USD", (stop_lock,), now + timedelta(days=12)) is None
    assert pair_is_locked("ETH/USD", (win_lock,), now + timedelta(hours=11)) is not None
    assert pair_is_locked("ETH/USD", (win_lock,), now + timedelta(days=1)) is None

