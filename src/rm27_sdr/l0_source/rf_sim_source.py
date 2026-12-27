"""In-memory RF simulation source supporting 1R and 2R complex64 streams."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from rm27_sdr.l0_source.base import (
    ChannelGainConfig,
    IqChunk,
    IqSource,
    RfPlan,
    compute_iq_telemetry,
)


class RfSimSource(IqSource):
    """Chunked L0 source backed by a numpy array or generator callable."""

    def __init__(
        self,
        samples_or_factory: np.ndarray | Callable[[], np.ndarray],
        sample_rate_hz: int,
        center_freq_hz: int,
        *,
        full_scale: float = 1.0,
        clip_threshold_ratio: float = 0.98,
        clip_alarm_pct: float = 0.5,
    ) -> None:
        if sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive.")
        if full_scale <= 0.0:
            raise ValueError("full_scale must be positive.")
        self._source = samples_or_factory
        self._sample_rate_hz = int(sample_rate_hz)
        self._center_freq_hz = int(center_freq_hz)
        self._full_scale = float(full_scale)
        self._clip_threshold_ratio = float(clip_threshold_ratio)
        self._clip_alarm_pct = float(clip_alarm_pct)

        self._buffer: np.ndarray | None = None
        self._cursor: int = 0
        self._gain_map: dict[int, ChannelGainConfig] = {0: ChannelGainConfig(channel=0, role="rf_sim")}

    def open(self) -> None:
        arr = self._source() if callable(self._source) else self._source
        arr = np.asarray(arr, dtype=np.complex64)
        if arr.ndim not in (1, 2):
            raise ValueError("RfSimSource expects 1D (N,) or 2D (C, N) complex64 array.")
        self._buffer = arr
        self._cursor = 0

    def read_chunk(self, num_samples: int) -> IqChunk | None:
        if self._buffer is None:
            raise RuntimeError("RfSimSource must be opened before read_chunk().")
        if num_samples <= 0:
            raise ValueError("num_samples must be positive.")
        n_total = self._buffer.shape[-1]
        if self._cursor >= n_total:
            return None

        start = self._cursor
        stop = min(start + int(num_samples), n_total)
        raw = self._buffer[start:stop] if self._buffer.ndim == 1 else self._buffer[:, start:stop]
        self._cursor = stop

        if raw.ndim == 1:
            tels = (
                compute_iq_telemetry(
                    raw,
                    full_scale=self._full_scale,
                    sample_rate_hz=self._sample_rate_hz,
                    center_freq_hz=self._center_freq_hz,
                    clip_threshold_ratio=self._clip_threshold_ratio,
                    clip_alarm_pct=self._clip_alarm_pct,
                    channel_index=0,
                ),
            )
        else:
            tels = tuple(
                compute_iq_telemetry(
                    raw[c],
                    full_scale=self._full_scale,
                    sample_rate_hz=self._sample_rate_hz,
                    center_freq_hz=self._center_freq_hz,
                    clip_threshold_ratio=self._clip_threshold_ratio,
                    clip_alarm_pct=self._clip_alarm_pct,
                    channel_index=c,
                )
                for c in range(raw.shape[0])
            )

        norm = raw if self._full_scale == 1.0 else (raw / np.float32(self._full_scale))
        return IqChunk(
            samples=norm.astype(np.complex64, copy=False),
            sample_rate_hz=self._sample_rate_hz,
            center_freq_hz=self._center_freq_hz,
            start_sample_index=start,
            telemetry=tels,
        )

    def apply_rf_plan(self, plan: RfPlan) -> None:
        self._center_freq_hz = int(plan.center_freq_hz)
        self._sample_rate_hz = int(plan.sample_rate_hz)

    def set_channel_gain(self, channel: int, mode: str, gain_db: float) -> None:
        if channel not in (0, 1):
            raise ValueError(f"Invalid channel index: {channel}")
        self._gain_map[channel] = ChannelGainConfig(
            channel=channel,
            gain_control_mode=mode,
            hardwaregain_db=float(gain_db),
            role="rf_sim",
        )

    def close(self) -> None:
        self._buffer = None
