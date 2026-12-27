"""Base abstractions, telemetry, and AD9361 2R2T hardware constraint checks."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np

VALID_GAIN_MODES = frozenset({"manual", "slow_attack", "fast_attack", "hybrid"})


@dataclass(frozen=True)
class ChannelGainConfig:
    channel: int
    enabled: bool = True
    gain_control_mode: str = "manual"
    hardwaregain_db: float = 30.0
    role: str = "wideband_combined"


@dataclass(frozen=True)
class RfPlan:
    center_freq_hz: int
    sample_rate_hz: int
    rx_rf_bandwidth_hz: int
    lo_offset_hz: int = 0
    channels: tuple[ChannelGainConfig, ...] = field(
        default_factory=lambda: (ChannelGainConfig(channel=0),)
    )
    tx_enabled: bool = False


@dataclass(frozen=True)
class IqTelemetry:
    channel_index: int
    sample_rate_hz: int
    center_freq_hz: int
    full_scale: float
    rms: float
    peak: float
    dbfs: float
    clip_pct: float
    clip_alarm: bool
    num_samples: int


@dataclass(frozen=True)
class IqChunk:
    samples: np.ndarray  # shape (N,) for 1R or (C, N) for multi-channel, complex64
    sample_rate_hz: int
    center_freq_hz: int
    start_sample_index: int
    telemetry: tuple[IqTelemetry, ...]


def validate_ad9361_plan(
    plan: RfPlan,
    per_channel_overrides: Mapping[int, Mapping[str, Any]] | None = None,
    *,
    allow_tx: bool = False,
) -> None:
    """Enforce AD9361 2R2T hardware boundaries and RX-only competition rule.

    RX1 and RX2 share a single RX LO, sample rate, and rx_rf_bandwidth, while
    gain_control_mode and hardwaregain_db are completely independent.
    """
    if plan.tx_enabled and not allow_tx:
        raise ValueError("Competition RX-only mode forbids enabling TX on LDSDR.")
    if plan.sample_rate_hz <= 0:
        raise ValueError("sample_rate_hz must be positive.")
    if plan.rx_rf_bandwidth_hz <= 0:
        raise ValueError("rx_rf_bandwidth_hz must be positive.")
    if plan.center_freq_hz <= 0:
        raise ValueError("center_freq_hz must be positive.")
    if not plan.channels:
        raise ValueError("At least one RX channel must be configured.")

    seen_indices: set[int] = set()
    for ch in plan.channels:
        if ch.channel not in (0, 1):
            raise ValueError(f"AD9361 RX channel index must be 0 or 1, got {ch.channel}.")
        if ch.channel in seen_indices:
            raise ValueError(f"Duplicate RX channel index: {ch.channel}.")
        seen_indices.add(ch.channel)
        if ch.gain_control_mode not in VALID_GAIN_MODES:
            raise ValueError(
                f"Invalid gain_control_mode {ch.gain_control_mode!r} for RX{ch.channel}."
            )

    if per_channel_overrides:
        shared_keys = ("center_freq_hz", "sample_rate_hz", "rx_rf_bandwidth_hz")
        for key in shared_keys:
            values = {
                ch_idx: cfg[key]
                for ch_idx, cfg in per_channel_overrides.items()
                if key in cfg and cfg[key] is not None
            }
            if len(set(values.values())) > 1:
                raise ValueError(
                    f"AD9361 RX1/RX2 share a single {key}; conflicting values requested: {values}"
                )


def compute_iq_telemetry(
    samples: np.ndarray,
    *,
    full_scale: float,
    sample_rate_hz: int,
    center_freq_hz: int,
    clip_threshold_ratio: float = 0.98,
    clip_alarm_pct: float = 0.5,
    channel_index: int = 0,
) -> IqTelemetry:
    """Compute RMS, peak, dBFS, and ADC clipping percentage telemetry."""
    if full_scale <= 0.0:
        raise ValueError("full_scale must be positive.")
    arr = np.asarray(samples, dtype=np.complex64)
    if arr.size == 0:
        return IqTelemetry(
            channel_index=channel_index,
            sample_rate_hz=sample_rate_hz,
            center_freq_hz=center_freq_hz,
            full_scale=float(full_scale),
            rms=0.0,
            peak=0.0,
            dbfs=-240.0,
            clip_pct=0.0,
            clip_alarm=False,
            num_samples=0,
        )

    abs_sq = arr.real.astype(np.float64) ** 2 + arr.imag.astype(np.float64) ** 2
    rms = float(math.sqrt(float(np.mean(abs_sq))))
    peak = float(math.sqrt(float(np.max(abs_sq))))
    dbfs = float(20.0 * math.log10(max(rms / full_scale, 1e-12)))

    thr = float(full_scale * clip_threshold_ratio)
    clipped = (np.abs(arr.real) >= thr) | (np.abs(arr.imag) >= thr)
    clip_pct = float(100.0 * np.mean(clipped))
    return IqTelemetry(
        channel_index=channel_index,
        sample_rate_hz=sample_rate_hz,
        center_freq_hz=center_freq_hz,
        full_scale=float(full_scale),
        rms=rms,
        peak=peak,
        dbfs=dbfs,
        clip_pct=clip_pct,
        clip_alarm=clip_pct >= clip_alarm_pct,
        num_samples=int(arr.size),
    )


class IqSource(ABC):
    """Unified L0 IQ stream interface shared by hardware, file replay, and sim."""

    @abstractmethod
    def open(self) -> None:
        """Open and initialize the underlying IQ source."""

    @abstractmethod
    def read_chunk(self, num_samples: int) -> IqChunk | None:
        """Read the next chunk of complex64 samples, or None at EOF."""

    @abstractmethod
    def apply_rf_plan(self, plan: RfPlan) -> None:
        """Update center frequency, sample rate, RF bandwidth, and gains."""

    @abstractmethod
    def set_channel_gain(self, channel: int, mode: str, gain_db: float) -> None:
        """Independently update gain mode and gain for one RX channel."""

    @abstractmethod
    def close(self) -> None:
        """Release resources."""

    def __enter__(self) -> "IqSource":
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
