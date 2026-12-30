"""Offline unit tests for Gate M4 live-hardware adapters and helpers (no hardware needed)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gnuradio.ddc_flowgraph import DdcBranchSpec, design_channel_lpf_taps
from gnuradio.receiver_app import build_branches_for_profile
from rm27_sdr.l0_source.iio_ldsdr import _resolve_iq_channels, read_ldsdr_temperatures
from rm27_sdr.l0_source.profiles import load_rf_profile
from rm27_sdr.l4_tactical import RadarContext, ReceiverRole, TacticalStateMachine
from rm27_sdr.paths import configs_dir
from tx_nanosdr.safety import ARM_TOKEN, SafetyError, TxRequestConfig
from tx_nanosdr.synthesizer import TxWaveformArtifact
from tx_nanosdr.tx_app import PlutoIioTxBackend


class _FakeAttr:
    def __init__(self, value: str) -> None:
        self.value = value


class _FakeChannel:
    def __init__(self, ch_id: str, attrs: dict[str, str] | None = None) -> None:
        self.id = ch_id
        self.attrs = {k: _FakeAttr(v) for k, v in (attrs or {}).items()}
        self.enabled = False
        self.written: list[tuple[bytes, bool]] = []

    def write(self, _buf: Any, data: bytearray, raw: bool = False) -> None:
        self.written.append((bytes(data), raw))


class _FakeDevice:
    def __init__(self, name: str, channels: dict[tuple[str, bool], _FakeChannel]) -> None:
        self.name = name
        self._channels = channels

    def find_channel(self, ch_id: str, output: bool) -> _FakeChannel | None:
        return self._channels.get((ch_id, output))


class _FakeContext:
    def __init__(self, devices: dict[str, _FakeDevice]) -> None:
        self._devices = devices

    def find_device(self, name: str) -> _FakeDevice | None:
        return self._devices.get(name)


class _FakeBuffer:
    def __init__(self, _dev: Any, size: int, cyclic: bool) -> None:
        self.size = size
        self.cyclic = cyclic
        self.pushed = False

    def push(self) -> None:
        self.pushed = True

    def cancel(self) -> None:
        return None


def test_resolve_iq_channels_both_naming_styles() -> None:
    # Style A: standard Pluto naming voltage{ch}_i / voltage{ch}_q
    dev_a = _FakeDevice(
        "cf-ad9361-lpc",
        {
            ("voltage0_i", False): _FakeChannel("voltage0_i"),
            ("voltage0_q", False): _FakeChannel("voltage0_q"),
            ("voltage1_i", False): _FakeChannel("voltage1_i"),
            ("voltage1_q", False): _FakeChannel("voltage1_q"),
        },
    )
    i0, q0 = _resolve_iq_channels(dev_a, 0)
    i1, q1 = _resolve_iq_channels(dev_a, 1)
    assert i0 is not None and i0.id == "voltage0_i"
    assert q0 is not None and q0.id == "voltage0_q"
    assert i1 is not None and i1.id == "voltage1_i"
    assert q1 is not None and q1.id == "voltage1_q"

    # Style B: LDSDR rev3.1 v0.38 naming voltage0/1 (RX1), voltage2/3 (RX2)
    dev_b = _FakeDevice(
        "cf-ad9361-lpc",
        {
            ("voltage0", False): _FakeChannel("voltage0"),
            ("voltage1", False): _FakeChannel("voltage1"),
            ("voltage2", False): _FakeChannel("voltage2"),
            ("voltage3", False): _FakeChannel("voltage3"),
        },
    )
    bi0, bq0 = _resolve_iq_channels(dev_b, 0)
    bi1, bq1 = _resolve_iq_channels(dev_b, 1)
    assert bi0 is not None and bi0.id == "voltage0"
    assert bq0 is not None and bq0.id == "voltage1"
    assert bi1 is not None and bi1.id == "voltage2"
    assert bq1 is not None and bq1.id == "voltage3"


def test_read_ldsdr_temperatures_math(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ctx = _FakeContext(
        {
            "xadc": _FakeDevice(
                "xadc",
                {
                    ("temp0", False): _FakeChannel(
                        "temp0", {"raw": "2750", "offset": "-2219", "scale": "123.040771484"}
                    )
                },
            ),
            "ad9361-phy": _FakeDevice(
                "ad9361-phy",
                {("temp0", False): _FakeChannel("temp0", {"input": "34500"})},
            ),
        }
    )
    fake_iio = types.SimpleNamespace(Context=lambda _uri: fake_ctx)
    monkeypatch.setitem(sys.modules, "iio", fake_iio)

    temps = read_ldsdr_temperatures("ip:mock")
    expected_zynq = round((2750.0 - 2219.0) * 123.040771484 / 1000.0, 2)
    assert temps["zynq_temp_c"] == expected_zynq
    assert temps["ad9361_temp_c"] == 34.5


def test_ddc_transition_hz_and_lo_offset_alignment() -> None:
    taps_wide = design_channel_lpf_taps(4_000_000, cutoff_hz=310_000.0, transition_hz=320_000.0, stopband_db=85.0)
    taps_tight = design_channel_lpf_taps(4_000_000, cutoff_hz=310_000.0, transition_hz=60_000.0, stopband_db=85.0)
    assert len(taps_tight) > len(taps_wide)

    spec = DdcBranchSpec("info", "info", -100_000.0, 540_000.0, decimation=2, fir_stopband_db=85.0, transition_hz=60_000.0)
    assert spec.transition_hz == 60_000.0

    rf_prof = load_rf_profile(configs_dir() / "rf_profiles" / "rm26_433_dual_rx_split.yaml")
    fsm = TacticalStateMachine(role=ReceiverRole.BOTH, mode=rf_prof.mode)
    cmd = fsm.update_context(RadarContext.from_020e_payload(9, bytes([1 << 3])), now=0.0)
    # With fc=434.42 MHz and lo_offset=+400 kHz, f_LO = 434.02 MHz
    branches = build_branches_for_profile(
        rf_prof,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=1,
        plan_cmd=cmd,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
        lo_offset_hz=400_000,
    )
    by_name = {b.name: b for b in branches}
    assert by_name["info_rx1"].freq_offset_hz == pytest.approx(433_920_000 - 434_020_000)
    assert by_name["jam_l1"].freq_offset_hz == pytest.approx(434_920_000 - 434_020_000)


def test_pluto_iio_tx_backend_safety_and_mute(monkeypatch: pytest.MonkeyPatch) -> None:
    tx0 = _FakeChannel("voltage0", {"sampling_frequency": "4000000", "rf_bandwidth": "1000000", "hardwaregain": "-89.75"})
    tx_lo = _FakeChannel("altvoltage1", {"frequency": "433920000", "powerdown": "1"})
    ch_i = _FakeChannel("voltage0")
    ch_q = _FakeChannel("voltage1")
    fake_ctx = _FakeContext(
        {
            "ad9361-phy": _FakeDevice("ad9361-phy", {("voltage0", True): tx0, ("altvoltage1", True): tx_lo}),
            "cf-ad9361-dds-core-lpc": _FakeDevice("cf-ad9361-dds-core-lpc", {("voltage0", True): ch_i, ("voltage1", True): ch_q}),
        }
    )
    fake_iio = types.SimpleNamespace(Context=lambda _uri: fake_ctx, Buffer=_FakeBuffer)
    monkeypatch.setitem(sys.modules, "iio", fake_iio)

    cfg = TxRequestConfig(
        uri="ip:mock",
        sample_rate_hz=4_000_000,
        center_freq_hz=433_920_000,
        bandwidth_hz=540_000,
        gain_db=-35.0,
        duration_s=0.5,
    )
    art = TxWaveformArtifact(
        samples=np.full(256, 0.25 + 0.25j, dtype=np.complex64),
        sample_rate_hz=4_000_000,
        center_freq_hz=433_920_000,
        bandwidth_hz=540_000,
        samples_sha256="mock",
        air_profile_id="mock",
        schema_version="mock",
        provenance={},
    )
    tx = PlutoIioTxBackend(cfg)

    # Dry run must not touch hardware or require arm token
    tx.start_cyclic(art, dry_run=True, arm_token=None)
    assert tx_lo.attrs["powerdown"].value == "1"

    # Live run without arm token must raise SafetyError
    with pytest.raises(SafetyError):
        tx.start_cyclic(art, dry_run=False, arm_token="WRONG")

    # Live run with valid token writes DMA buffers, then stop() forces mute + powerdown
    tx.start_cyclic(art, dry_run=False, arm_token=ARM_TOKEN)
    assert tx_lo.attrs["powerdown"].value == "0"
    assert tx0.attrs["hardwaregain"].value == "-35.00"
    assert len(ch_i.written) == 1 and ch_i.written[0][1] is True
    assert len(ch_q.written) == 1 and ch_q.written[0][1] is True

    tx.stop()
    assert tx0.attrs["hardwaregain"].value == "-89.75"
    assert tx_lo.attrs["powerdown"].value == "1"
