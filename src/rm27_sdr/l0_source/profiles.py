"""RF profile YAML loader for L0 configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from rm27_sdr.l0_source.base import ChannelGainConfig, RfPlan, validate_ad9361_plan


@dataclass(frozen=True)
class TeamFreqPlan:
    info_hz: int
    info_bw_hz: int
    jam_freqs_hz: dict[int, int]
    jam_bws_hz: dict[int, int]


@dataclass(frozen=True)
class RfProfile:
    profile_id: str
    phase: str
    mode: str
    source_type: str
    device_uri: str
    sample_rate_hz: int
    rx_rf_bandwidth_hz: int
    lo_offset_hz: int
    buffer_size: int
    full_scale: float
    clip_threshold_ratio: float
    clip_alarm_pct: float
    tx_enabled: bool
    channels: tuple[ChannelGainConfig, ...]
    teams: dict[str, TeamFreqPlan]
    raw: dict[str, Any]

    def build_rf_plan(self, center_freq_hz: int, rx_rf_bandwidth_hz: int | None = None) -> RfPlan:
        plan = RfPlan(
            center_freq_hz=center_freq_hz,
            sample_rate_hz=self.sample_rate_hz,
            rx_rf_bandwidth_hz=rx_rf_bandwidth_hz or self.rx_rf_bandwidth_hz,
            lo_offset_hz=self.lo_offset_hz,
            channels=self.channels,
            tx_enabled=self.tx_enabled,
        )
        validate_ad9361_plan(plan)
        return plan


def load_rf_profile(path: str | Path) -> RfProfile:
    """Load and validate an RF profile YAML file."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid RF profile YAML: {path}")

    channels = tuple(
        ChannelGainConfig(
            channel=int(ch["index"]),
            enabled=bool(ch.get("enabled", True)),
            gain_control_mode=str(ch.get("gain_control_mode", "manual")),
            hardwaregain_db=float(ch.get("hardwaregain_db", 30.0)),
            role=str(ch.get("role", "wideband_combined")),
        )
        for ch in data.get("rx_channels", [])
    )

    teams: dict[str, TeamFreqPlan] = {}
    for team_name, team_cfg in data.get("teams", {}).items():
        teams[str(team_name).lower()] = TeamFreqPlan(
            info_hz=int(team_cfg["info"]["center_freq_hz"]),
            info_bw_hz=int(team_cfg["info"]["bw_hz"]),
            jam_freqs_hz={
                1: int(team_cfg["jam_l1"]["center_freq_hz"]),
                2: int(team_cfg["jam_l2"]["center_freq_hz"]),
                3: int(team_cfg["jam_l3"]["center_freq_hz"]),
            },
            jam_bws_hz={
                1: int(team_cfg["jam_l1"]["bw_hz"]),
                2: int(team_cfg["jam_l2"]["bw_hz"]),
                3: int(team_cfg["jam_l3"]["bw_hz"]),
            },
        )

    profile = RfProfile(
        profile_id=str(data["profile_id"]),
        phase=str(data.get("phase", "A")),
        mode=str(data["mode"]),
        source_type=str(data.get("source_type", "iio_ldsdr")),
        device_uri=str(data.get("device_uri", "ip:192.168.3.10")),
        sample_rate_hz=int(data["sample_rate_hz"]),
        rx_rf_bandwidth_hz=int(data["rx_rf_bandwidth_hz"]),
        lo_offset_hz=int(data.get("lo_offset_hz", 0)),
        buffer_size=int(data.get("buffer_size", 65536)),
        full_scale=float(data.get("full_scale", 1.0)),
        clip_threshold_ratio=float(data.get("clip_threshold_ratio", 0.98)),
        clip_alarm_pct=float(data.get("clip_alarm_pct", 0.5)),
        tx_enabled=bool(data.get("tx_enabled", False)),
        channels=channels,
        teams=teams,
        raw=data,
    )

    if profile.teams:
        first_team = next(iter(profile.teams.values()))
        profile.build_rf_plan(first_team.info_hz)
    return profile
