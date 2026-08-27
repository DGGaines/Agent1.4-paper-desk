"""Paper must price Kraken Pro Tier 1 spot taker, not the old 26 bps."""

from pathlib import Path

from agent1.config import load_config

ROOT = Path(__file__).resolve().parent.parent


def test_paper_taker_bps_is_kraken_tier1_spot():
    cfg = load_config(ROOT / "config.paper.yaml")
    assert cfg.fees.taker_bps == 80
    assert abs(cfg.fee_rate() - 0.008) < 1e-12


def test_old_26bps_is_not_the_paper_taker():
    text = (ROOT / "config.paper.yaml").read_text(encoding="utf-8")
    assert "taker_bps: 26" not in text


def test_docs_do_not_claim_26bps_default():
    for name in ("WHAT_COULD_GO_WRONG.md", "RAMP.md", "README.md", "FILL_MODEL.md", "DECISIONS.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "Default 26 bps" not in text
        assert "0.26%" not in text


def test_notes_do_not_claim_v1_never_live():
    """Old sentences that contradicted the locked live path are bugs."""
    files = (
        "WHAT_COULD_GO_WRONG.md",
        "RAMP.md",
        "README.md",
        "FILL_MODEL.md",
        "DECISIONS.md",
        "ARCHITECTURE.md",
        "SNAPSHOT.txt",
        "agent1/config.py",
        "agent1/errors.py",
    )
    banned = (
        "v1 still refuses",
        "always true in v1",
        "no enable-live control",
        "live mode requested in v1",
        "When there is no book we slip the mark",
        "Missing book → slip fallback",
    )
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8")
        for phrase in banned:
            assert phrase not in text, f"{name} still says {phrase!r}"
