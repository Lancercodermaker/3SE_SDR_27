"""Strictly read-only complex64 IQ file replay source using numpy.memmap."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from rm27_sdr.l0_source.base import (
    ChannelGainConfig,
    IqChunk,
    IqSource,
    RfPlan,
    compute_iq_telemetry,
)


class FileReplaySource(IqSource):
    """Read-only IQ capture replay source supporting .c64, .fc32, and .bin."""

    def __init__(
        self,
        path: str | Path,
        sample_rate_hz: int,
        center_freq_hz: int,
        *,
        full_scale: float = 1.0,
        start_sample: int = 0,
        max_samples: int | None = None,
        clip_threshold_ratio: float = 0.98,
        clip_alarm_pct: float = 0.5,
    ) -> None:
        if sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive.")
        if full_scale <= 0.0:
            raise ValueError("full_scale must be positive.")
        if start_sample < 0:
            raise ValueError("start_sample must be non-negative.")

        self._path = Path(path)
        self._sample_rate_hz = int(sample_rate_hz)
        self._center_freq_hz = int(center_freq_hz)
        self._full_scale = float(full_scale)
        self._start_sample = int(start_sample)
        self._max_samples = max_samples
        self._clip_threshold_ratio = float(clip_threshold_ratio)
        self._clip_alarm_pct = float(clip_alarm_pct)

        self._memmap: np.memmap | None = None
        self._cursor: int = 0
        self._end_sample: int = 0
        self._gain_cfg = ChannelGainConfig(channel=0, role="file_replay")

    @property
    def total_samples(self) -> int:
        if self._memmap is None:
            size_bytes = self._path.stat().st_size
            return size_bytes // np.dtype(np.complex64).itemsize
        return int(self._memmap.size)

    def open(self) -> None:
        if not self._path.is_file():
            raise FileNotFoundError(f"IQ capture file not found: {self._path}")
        size_bytes = self._path.stat().st_size
        itemsize = np.dtype(np.complex64).itemsize
        if size_bytes % itemsize != 0:
            raise ValueError(
                f"IQ file size {size_bytes} is not aligned to complex64 ({itemsize} bytes)."
            )
        n_total = size_bytes // itemsize
        self._memmap = np.memmap(self._path, dtype=np.complex64, mode="r", shape=(n_total,))
        self._cursor = min(self._start_sample, n_total)
        if self._max_samples is not None:
            self._end_sample = min(self._cursor + int(self._max_samples), n_total)
        else:
            self._end_sample = n_total

    def read_chunk(self, num_samples: int) -> IqChunk | None:
        if self._memmap is None:
            raise RuntimeError("FileReplaySource must be opened before read_chunk().")
        if num_samples <= 0:
            raise ValueError("num_samples must be positive.")
        if self._cursor >= self._end_sample:
            return None

        start = self._cursor
        stop = min(start + int(num_samples), self._end_sample)
        raw = np.array(self._memmap[start:stop], dtype=np.complex64, copy=True)
        self._cursor = stop

        telemetry = compute_iq_telemetry(
            raw,
            full_scale=self._full_scale,
            sample_rate_hz=self._sample_rate_hz,
            center_freq_hz=self._center_freq_hz,
            clip_threshold_ratio=self._clip_threshold_ratio,
            clip_alarm_pct=self._clip_alarm_pct,
            channel_index=0,
        )
        normalized = (
            raw if self._full_scale == 1.0 else (raw / np.float32(self._full_scale))
        )
        return IqChunk(
            samples=normalized.astype(np.complex64, copy=False),
            sample_rate_hz=self._sample_rate_hz,
            center_freq_hz=self._center_freq_hz,
            start_sample_index=start,
            telemetry=(telemetry,),
        )

    def apply_rf_plan(self, plan: RfPlan) -> None:
        self._center_freq_hz = int(plan.center_freq_hz)
        self._sample_rate_hz = int(plan.sample_rate_hz)

    def set_channel_gain(self, channel: int, mode: str, gain_db: float) -> None:
        if channel != 0:
            raise ValueError(f"FileReplaySource only supports channel 0, got {channel}.")
        self._gain_cfg = ChannelGainConfig(
            channel=0,
            gain_control_mode=mode,
            hardwaregain_db=float(gain_db),
            role="file_replay",
        )

    def close(self) -> None:
        self._memmap = None
