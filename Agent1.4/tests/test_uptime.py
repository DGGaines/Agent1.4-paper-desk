from datetime import datetime, timedelta, timezone

from agent1.heartbeat import stamp_heartbeat
from agent1.uptime import stamp_boot, view


NOW = datetime(2026, 8, 21, 23, 0, tzinfo=timezone.utc)


def test_first_boot_has_zero_down_without_prior_beat(tmp_cfg):
    v = stamp_boot(tmp_cfg, NOW)
    assert v.up_s == 0
    assert v.down_s == 0
    assert v.live is True


def test_boot_captures_gap_since_last_heartbeat(tmp_cfg):
    stamp_heartbeat(tmp_cfg.heartbeat_path(), NOW - timedelta(seconds=95))
    v = stamp_boot(tmp_cfg, NOW)
    assert abs(v.down_s - 95) < 0.01
    later = view(tmp_cfg, NOW + timedelta(seconds=12), heartbeat_age_s=12, stale=False)
    assert later.live is True
    assert abs(later.up_s - 12) < 0.01
    assert abs(later.down_s - 95) < 0.01


def test_second_boot_keeps_started_at(tmp_cfg):
    stamp_heartbeat(tmp_cfg.heartbeat_path(), NOW)
    stamp_boot(tmp_cfg, NOW)
    later = NOW + timedelta(seconds=3600)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), later - timedelta(seconds=40))
    v = stamp_boot(tmp_cfg, later)
    assert abs(v.up_s - 3600) < 0.01
    assert abs(v.down_s - 40) < 0.01
    shown = view(tmp_cfg, later + timedelta(seconds=15), heartbeat_age_s=15, stale=False)
    assert abs(shown.up_s - 3615) < 0.01
    assert abs(shown.down_s - 40) < 0.01


def test_stale_freezes_up_and_counts_down(tmp_cfg):
    stamp_heartbeat(tmp_cfg.heartbeat_path(), NOW)
    stamp_boot(tmp_cfg, NOW)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), NOW + timedelta(seconds=40))
    v = view(tmp_cfg, NOW + timedelta(seconds=220), heartbeat_age_s=180, stale=True)
    assert v.live is False
    assert abs(v.up_s - 40) < 0.01
    assert abs(v.down_s - 180) < 0.01
