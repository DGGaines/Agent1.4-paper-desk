from pathlib import Path

from agent1.config import load_config
from agent1.lock import ProcessLock, lock_is_free


def test_lock_paths_are_per_data_dir(tmp_path):
    root = Path(__file__).resolve().parent.parent
    yaml = root / "config.paper.yaml"
    a = load_config(yaml, env={"MODE": "paper", "AGENT1_DATA_DIR": str(tmp_path / "a")})
    b = load_config(yaml, env={"MODE": "paper", "AGENT1_DATA_DIR": str(tmp_path / "b")})
    assert a.lock_path() != b.lock_path()
    la = ProcessLock(a.lock_path())
    la.acquire()
    assert lock_is_free(b.lock_path())
    lb = ProcessLock(b.lock_path())
    lb.acquire()
    la.release()
    lb.release()


def test_live_mode_refused():
    from agent1.errors import ConfigError
    import pytest
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError):
        load_config(root / "config.paper.yaml", env={"MODE": "live", "AGENT1_DATA_DIR": "/tmp/x"})


def test_readme_says_paper_daily_donchian():
    readme = Path(__file__).resolve().parent.parent.joinpath("README.md").read_text(encoding="utf-8").lower()
    assert "paper" in readme
    assert "does not place live orders" in readme
    assert "no enable-live control" not in readme
    assert "failsafe" in readme
    assert "donchian" in readme
    assert "sma200" in readme
    assert "1-hour regime router" not in readme
