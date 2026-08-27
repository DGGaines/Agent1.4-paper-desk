from pathlib import Path

from agent1.store.sqlite import LIVE_DECISIONS, Store


def test_overflow_decisions_archive_and_sqlite_keeps_them(tmp_path: Path):
    store = Store(tmp_path / "book.sqlite")
    n = LIVE_DECISIONS + 7
    for i in range(n):
        store._conn.execute(
            "INSERT INTO decisions (ts, symbol, regime, strategy, action, reason, details) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                f"2026-08-21T00:{i:02d}:00+00:00",
                f"AAA/USD",
                "trend",
                "donchian_breakout",
                "hold",
                f"line {i}",
                "",
            ),
        )
    store._conn.commit()
    path = tmp_path / "archive" / "decisions.txt"
    live, archived = store.write_decision_archive(path)
    assert live == LIVE_DECISIONS
    assert archived == 7
    assert store.decision_count() == n
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 7
    assert "line 0" in lines[0]
    assert "line 6" in lines[-1]
    shown = store.load_decisions()
    assert len(shown) == LIVE_DECISIONS
    assert shown[0].reason == f"line {n - 1}"


def test_live_panel_skips_portfolio_heartbeat(tmp_path: Path):
    store = Store(tmp_path / "book.sqlite")
    for i in range(6):
        store._conn.execute(
            "INSERT INTO decisions (ts, symbol, regime, strategy, action, reason, details) "
            "VALUES (?,?,?,?,?,?,?)",
            (f"2026-08-22T00:00:0{i}+00:00", "PORTFOLIO", "trend", "capital", "hold", "heartbeat", ""),
        )
    store._conn.execute(
        "INSERT INTO decisions (ts, symbol, regime, strategy, action, reason, details) "
        "VALUES (?,?,?,?,?,?,?)",
        ("2026-08-22T00:00:10+00:00", "XRP/USD", "trend", "donchian_breakout", "buy", "broke 20-bar high", ""),
    )
    store._conn.commit()
    live = store.load_pair_decisions()
    assert [d.symbol for d in live] == ["XRP/USD"]
    assert store.load_decisions()[0].symbol == "XRP/USD"

