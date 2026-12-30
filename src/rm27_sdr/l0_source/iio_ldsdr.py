"""LDSDR rev3.1 (XC7Z010 + AD9361 2R2T) libiio source adapter."""

from __future__ import annotations

from typing import Any

import numpy as np

from rm27_sdr.l0_source.base import (
    ChannelGainConfig,
    IqChunk,
    IqSource,
    RfPlan,
    compute_iq_telemetry,
    validate_ad9361_plan,
)

AD9361_FULL_SCALE = 2048.0


def read_ldsdr_temperatures(uri: str = "ip:192.168.3.10") -> dict[str, float | None]:
    """Read Zynq XADC and AD9361 die temperatures via a fresh read-only IIO context.

    Safe to call from a telemetry thread while DMA streaming runs on a separate context.
    """
    import iio  # type: ignore[import-not-found]

    zynq_c: float | None = None
    ad9361_c: float | None = None
    ctx = iio.Context(str(uri))
    try:
        xadc = ctx.find_device("xadc")
        if xadc is not None:
            tc = xadc.find_channel("temp0", False)
            if tc is not None and {"raw", "offset", "scale"}.issubset(tc.attrs):
                raw = float(tc.attrs["raw"].value)
                offset = float(tc.attrs["offset"].value)
                scale = float(tc.attrs["scale"].value)
                zynq_c = round((raw + offset) * scale / 1000.0, 2)
        phy = ctx.find_device("ad9361-phy")
        if phy is not None:
            tp = phy.find_channel("temp0", False)
            if tp is not None and "input" in tp.attrs:
                ad9361_c = round(float(tp.attrs["input"].value) / 1000.0, 2)
    finally:
        del ctx
    return {"zynq_temp_c": zynq_c, "ad9361_temp_c": ad9361_c}


def _resolve_iq_channels(rxdev: Any, ch_idx: int) -> tuple[Any | None, Any | None]:
    """Resolve AD9361 I/Q scan channels across Pluto/LDSDR libiio naming styles.

    Some firmware builds expose `voltage{ch}_i`/`voltage{ch}_q`, while LDSDR rev3.1
    (`v0.38`) exposes `voltage0`/`voltage1` (RX1 I/Q) and `voltage2`/`voltage3` (RX2 I/Q).
    """
    ch_i = rxdev.find_channel(f"voltage{ch_idx}_i", False)
    ch_q = rxdev.find_channel(f"voltage{ch_idx}_q", False)
    if ch_i is not None and ch_q is not None:
        return ch_i, ch_q
    ch_i = rxdev.find_channel(f"voltage{2 * ch_idx}", False)
    ch_q = rxdev.find_channel(f"voltage{2 * ch_idx + 1}", False)
    return ch_i, ch_q


class LdsdrIioSource(IqSource):
    """AD9361 2R2T IIO source enforcing shared RX LO and independent gains.

    `libiio` is lazily imported in `open()` so non-hardware environments and
    unit tests run cleanly without libiio installed.
    """

    def __init__(
        self,
        uri: str = "ip:192.168.3.10",
        plan: RfPlan | None = None,
        *,
        buffer_size: int = 65536,
        allow_tx: bool = False,
        clip_threshold_ratio: float = 0.98,
        clip_alarm_pct: float = 0.5,
    ) -> None:
        self._uri = str(uri)
        self._buffer_size = int(buffer_size)
        self._allow_tx = bool(allow_tx)
        self._clip_threshold_ratio = float(clip_threshold_ratio)
        self._clip_alarm_pct = float(clip_alarm_pct)

        self._plan = plan or RfPlan(
            center_freq_hz=433_920_000,
            sample_rate_hz=4_000_000,
            rx_rf_bandwidth_hz=3_600_000,
            lo_offset_hz=400_000,
            channels=(ChannelGainConfig(channel=0, gain_control_mode="manual", hardwaregain_db=30.0),),
            tx_enabled=False,
        )
        validate_ad9361_plan(self._plan, allow_tx=self._allow_tx)

        self._ctx: Any = None
        self._phy: Any = None
        self._rxdev: Any = None
        self._rxbuf: Any = None
        self._sample_index: int = 0

    @property
    def uri(self) -> str:
        return self._uri

    @property
    def plan(self) -> RfPlan:
        return self._plan

    def gr_iio_channel_mask(self) -> list[bool]:
        """Return the GNU Radio iio.fmcomms2_source_fc32 channel enable mask."""
        enabled = {ch.channel for ch in self._plan.channels if ch.enabled}
        return [0 in enabled, 0 in enabled, 1 in enabled, 1 in enabled]

    def open(self) -> None:
        try:
            import iio  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "libiio Python bindings ('iio') are not installed. "
                "Install python3-iio or use the ubuntu:22.04 SDR container."
            ) from exc

        self._ctx = iio.Context(self._uri)
        self._phy = self._ctx.find_device("ad9361-phy")
        self._rxdev = self._ctx.find_device("cf-ad9361-lpc")
        if self._phy is None or self._rxdev is None:
            raise RuntimeError(f"AD9361 devices not found at {self._uri}")

        self.apply_rf_plan(self._plan)
        for ch_idx in (0, 1):
            is_enabled = any(ch.channel == ch_idx and ch.enabled for ch in self._plan.channels)
            ch_i, ch_q = _resolve_iq_channels(self._rxdev, ch_idx)
            if ch_i is not None:
                ch_i.enabled = is_enabled
            if ch_q is not None:
                ch_q.enabled = is_enabled
        self._rxbuf = iio.Buffer(self._rxdev, self._buffer_size, False)
        self._sample_index = 0

    def read_chunk(self, num_samples: int) -> IqChunk | None:
        if self._rxbuf is None:
            raise RuntimeError("LdsdrIioSource must be opened before read_chunk().")
        self._rxbuf.refill()
        enabled = sorted(ch.channel for ch in self._plan.channels if ch.enabled)
        cols: list[np.ndarray] = []
        tels = []
        for ch_idx in enabled:
            ch_i, ch_q = _resolve_iq_channels(self._rxdev, ch_idx)
            if ch_i is None or ch_q is None:
                raise RuntimeError(f"RX{ch_idx + 1} I/Q DMA channels not found on {self._uri}.")
            raw_i = np.frombuffer(ch_i.read(self._rxbuf), dtype=np.int16).astype(np.float32)
            raw_q = np.frombuffer(ch_q.read(self._rxbuf), dtype=np.int16).astype(np.float32)
            c = raw_i + 1j * raw_q
            if num_samples > 0 and c.size > num_samples:
                c = c[:num_samples]
            tels.append(
                compute_iq_telemetry(
                    c,
                    full_scale=AD9361_FULL_SCALE,
                    sample_rate_hz=self._plan.sample_rate_hz,
                    center_freq_hz=self._plan.center_freq_hz,
                    clip_threshold_ratio=self._clip_threshold_ratio,
                    clip_alarm_pct=self._clip_alarm_pct,
                    channel_index=ch_idx,
                )
            )
            cols.append((c / np.float32(AD9361_FULL_SCALE)).astype(np.complex64))

        stacked = cols[0] if len(cols) == 1 else np.stack(cols, axis=0)
        start = self._sample_index
        self._sample_index += int(cols[0].size)
        return IqChunk(
            samples=stacked,
            sample_rate_hz=self._plan.sample_rate_hz,
            center_freq_hz=self._plan.center_freq_hz,
            start_sample_index=start,
            telemetry=tuple(tels),
        )

    def apply_rf_plan(self, plan: RfPlan) -> None:
        validate_ad9361_plan(plan, allow_tx=self._allow_tx)
        self._plan = plan
        if self._phy is None:
            return
        # Shared RX LO, sample rate, and analog RF bandwidth
        lo_ch = self._phy.find_channel("altvoltage0", True)
        if lo_ch is not None:
            lo_ch.attrs["frequency"].value = str(int(plan.center_freq_hz - plan.lo_offset_hz))
        if not plan.tx_enabled:
            tx_lo = self._phy.find_channel("altvoltage1", True)
            if tx_lo is not None and "powerdown" in tx_lo.attrs:
                tx_lo.attrs["powerdown"].value = "1"
        rx0 = self._phy.find_channel("voltage0", False)
        if rx0 is not None:
            rx0.attrs["sampling_frequency"].value = str(int(plan.sample_rate_hz))
            rx0.attrs["rf_bandwidth"].value = str(int(plan.rx_rf_bandwidth_hz))
        for ch in plan.channels:
            if ch.enabled:
                self.set_channel_gain(ch.channel, ch.gain_control_mode, ch.hardwaregain_db)

    def set_channel_gain(self, channel: int, mode: str, gain_db: float) -> None:
        if channel not in (0, 1):
            raise ValueError(f"AD9361 RX channel must be 0 or 1, got {channel}.")
        updated_channels = tuple(
            ChannelGainConfig(
                channel=ch.channel,
                enabled=ch.enabled,
                gain_control_mode=mode if ch.channel == channel else ch.gain_control_mode,
                hardwaregain_db=float(gain_db) if ch.channel == channel else ch.hardwaregain_db,
                role=ch.role,
            )
            for ch in self._plan.channels
        )
        new_plan = RfPlan(
            center_freq_hz=self._plan.center_freq_hz,
            sample_rate_hz=self._plan.sample_rate_hz,
            rx_rf_bandwidth_hz=self._plan.rx_rf_bandwidth_hz,
            lo_offset_hz=self._plan.lo_offset_hz,
            channels=updated_channels,
            tx_enabled=self._plan.tx_enabled,
        )
        validate_ad9361_plan(new_plan, allow_tx=self._allow_tx)
        self._plan = new_plan

        if self._phy is None:
            return
        ch_obj = self._phy.find_channel(f"voltage{channel}", False)
        if ch_obj is not None:
            ch_obj.attrs["gain_control_mode"].value = mode
            if mode == "manual":
                ch_obj.attrs["hardwaregain"].value = f"{float(gain_db):.1f}"

    def close(self) -> None:
        self._rxbuf = None
        self._rxdev = None
        self._phy = None
        self._ctx = None
