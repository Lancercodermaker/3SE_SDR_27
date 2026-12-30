"""Clean-room GNU Radio 3.10+ three-source wideband parallel DDC flowgraph.

Strict boundaries:
- Uses `freq_xlating_fir_filter_ccf` for parallel digital channelization
  (with a placeholder reserved for `pfb_channelizer_ccf` uniform multi-channel).
- Supports `file_replay` (read-only), `rf_sim` (1R/2R vectors), and `iio_ldsdr`
  (AD9361 2R2T shared RX LO / sample rate / bandwidth, independent per-channel gain).
- ZERO ROS 2 imports, ZERO serial port references, ZERO hardcoded Windows drive letters.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from rm27_sdr.l0_source.base import ChannelGainConfig, RfPlan, validate_ad9361_plan
from rm27_sdr.l4_tactical.fsm import RfPlanCommand

# NOTE: This module directory is named `gnuradio` at the repo root!
# When importing the system GNU Radio 3.10 package from inside this repo,
# avoid shadowing by loading via importlib or sys.path filtering helper.
import importlib
import sys


def _import_system_gnuradio() -> tuple[Any, Any, Any, Any]:
    """Import system GNU Radio (gr, filter, blocks, iio) without repo-dir shadowing."""
    repo_parent = str(Path(__file__).resolve().parents[1])
    orig_path = list(sys.path)
    # Remove any sys.path entry pointing directly to repo root if it shadows `gnuradio`
    filtered = [
        p for p in orig_path if p not in ("", ".") and str(Path(p).resolve()) != repo_parent
    ]
    cached_pkg = sys.modules.get("gnuradio")
    shadowed = (
        cached_pkg is not None
        and hasattr(cached_pkg, "__file__")
        and cached_pkg.__file__ is not None
        and str(Path(cached_pkg.__file__).resolve()).startswith(repo_parent)
    )
    saved_modules: dict[str, Any] = {}
    try:
        if shadowed:
            for k in list(sys.modules.keys()):
                if k == "gnuradio" or k.startswith("gnuradio."):
                    saved_modules[k] = sys.modules.pop(k)
        sys.path = filtered
        gr = importlib.import_module("gnuradio.gr")
        gr_filter = importlib.import_module("gnuradio.filter")
        gr_blocks = importlib.import_module("gnuradio.blocks")
        try:
            gr_iio = importlib.import_module("gnuradio.iio")
        except ImportError:
            gr_iio = None
        return gr, gr_filter, gr_blocks, gr_iio
    finally:
        sys.path = orig_path
        if shadowed:
            for k in list(sys.modules.keys()):
                if k == "gnuradio" or k.startswith("gnuradio."):
                    del sys.modules[k]
            sys.modules.update(saved_modules)


@dataclass(frozen=True)
class DdcBranchSpec:
    name: str
    stream_name: str  # "info" or "jam"
    freq_offset_hz: float
    channel_bw_hz: float
    decimation: int = 1
    fir_stopband_db: float = 60.0
    rx_channel: int = 0
    transition_hz: float | None = None


def _configure_iio_phy(uri: str, *, rf_bandwidth_hz: int | None = None, tx_enabled: bool = True) -> None:
    """Configure AD9361 attributes missing from GR 3.10 fmcomms2_source_fc32 via libiio."""
    import iio  # type: ignore[import-not-found]

    ctx = iio.Context(str(uri))
    phy = ctx.find_device("ad9361-phy")
    if phy is None:
        return
    if rf_bandwidth_hz is not None:
        rx0 = phy.find_channel("voltage0", False)
        if rx0 is not None and "rf_bandwidth" in rx0.attrs:
            rx0.attrs["rf_bandwidth"].value = str(int(rf_bandwidth_hz))
    if not tx_enabled:
        tx_lo = phy.find_channel("altvoltage1", True)
        if tx_lo is not None and "powerdown" in tx_lo.attrs:
            tx_lo.attrs["powerdown"].value = "1"


def design_channel_lpf_taps(
    sample_rate_hz: float,
    cutoff_hz: float,
    transition_hz: float | None = None,
    stopband_db: float = 60.0,
) -> list[float]:
    """Design complex-channelizer LPF taps via GNU Radio firdes.low_pass_2.

    Returns identity `[1.0]` when the target channel spans nearly full Nyquist
    (e.g., 940 kHz L1/L2 at 1 MSPS) so FM deviation peaks are never clipped.
    """
    fs = float(sample_rate_hz)
    fc = float(cutoff_hz)
    if fs <= 0.0:
        raise ValueError("sample_rate_hz must be positive.")
    if fc >= 0.45 * fs or fc <= 0.0:
        return [1.0]

    _, gr_filter, _, _ = _import_system_gnuradio()
    atten = max(40.0, float(stopband_db))
    max_tw = max(1000.0, 0.48 * fs - fc)
    tw = min(max_tw, float(transition_hz) if transition_hz is not None else max(0.08 * fs, 0.2 * fc))
    tw = max(1000.0, min(tw, 0.4 * fs))
    if fc + 0.5 * tw >= 0.495 * fs:
        tw = max(1000.0, 2.0 * (0.49 * fs - fc))
    taps = gr_filter.firdes.low_pass_2(1.0, fs, fc, tw, atten)
    return [float(t) for t in taps]


def build_pfb_channelizer_placeholder(
    *,
    num_channels: int,
    sample_rate_hz: int,
) -> None:
    """Reserved extension point for RM27 uniform multi-channel `pfb_channelizer_ccf`."""
    raise NotImplementedError(
        f"pfb_channelizer_ccf ({num_channels} ch @ {sample_rate_hz} Hz) is reserved "
        "for RM27 uniform multi-channel expansion; use freq_xlating_fir_filter_ccf."
    )


class WidebandParallelDdcFlowgraph:
    """Three-source GNU Radio 3.10 parallel DDC flowgraph.

    Wraps a real `gr.top_block` instance built via system `gnuradio` without
    shadowing collisions against this repo's `gnuradio/` package directory.
    """

    def __init__(
        self,
        *,
        source_type: str,
        sample_rate_hz: int,
        branches: list[DdcBranchSpec],
        file_path: str | Path | None = None,
        start_sample: int = 0,
        max_samples: int | None = None,
        full_scale: float = 1.0,
        sim_vectors: np.ndarray | None = None,
        iio_uri: str = "ip:192.168.3.10",
        rf_plan: RfPlan | None = None,
        buffer_size: int = 65536,
        allow_tx: bool = False,
    ) -> None:
        if source_type not in ("file_replay", "rf_sim", "iio_ldsdr"):
            raise ValueError(f"Unsupported source_type: {source_type!r}")
        if not branches:
            raise ValueError("At least one DDC branch must be specified.")
        if sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive.")

        self.source_type = source_type
        self.sample_rate_hz = int(sample_rate_hz)
        self.branches = list(branches)
        self.full_scale = float(full_scale)
        self.iio_uri = str(iio_uri)
        self.rf_plan = rf_plan
        self.branch_sample_rates: dict[str, int] = {
            b.name: max(1, int(round(self.sample_rate_hz / max(1, int(b.decimation)))))
            for b in self.branches
        }

        gr, gr_filter, gr_blocks, gr_iio = _import_system_gnuradio()
        self._gr = gr
        self._gr_filter = gr_filter
        self._gr_blocks = gr_blocks
        self._gr_iio = gr_iio

        self.tb = gr.top_block("rm27_wideband_parallel_ddc")
        self._source_block: Any = None
        self._channel_outputs: dict[int, tuple[Any, int]] = {}
        self._ddc_blocks: dict[str, Any] = {}
        self._sinks: dict[str, Any] = {}

        if source_type == "file_replay":
            if file_path is None:
                raise ValueError("file_replay source requires file_path.")
            fp = Path(file_path)
            if not fp.is_file():
                raise FileNotFoundError(f"IQ capture file not found: {fp}")
            src = gr_blocks.file_source(gr.sizeof_gr_complex, str(fp), False)
            cur_block: Any = src
            if start_sample > 0:
                skip = gr_blocks.skiphead(gr.sizeof_gr_complex, int(start_sample))
                self.tb.connect(cur_block, skip)
                cur_block = skip
            if max_samples is not None and max_samples > 0:
                head = gr_blocks.head(gr.sizeof_gr_complex, int(max_samples))
                self.tb.connect(cur_block, head)
                cur_block = head
            if abs(self.full_scale - 1.0) > 1e-6:
                scale_blk = gr_blocks.multiply_const_cc(complex(1.0 / self.full_scale, 0.0))
                self.tb.connect(cur_block, scale_blk)
                cur_block = scale_blk
            self._source_block = src
            self._channel_outputs[0] = (cur_block, 0)

        elif source_type == "rf_sim":
            if sim_vectors is None:
                raise ValueError("rf_sim source requires sim_vectors numpy array.")
            arr = np.asarray(sim_vectors, dtype=np.complex64)
            if arr.ndim == 1:
                vec0 = gr_blocks.vector_source_c(arr.tolist(), False)
                self._source_block = vec0
                self._channel_outputs[0] = (vec0, 0)
            elif arr.ndim == 2 and arr.shape[0] in (1, 2):
                for ch_idx in range(arr.shape[0]):
                    vec = gr_blocks.vector_source_c(arr[ch_idx].tolist(), False)
                    self._channel_outputs[ch_idx] = (vec, 0)
                self._source_block = self._channel_outputs[0][0]
            else:
                raise ValueError("sim_vectors must be 1D (N,) or 2D (1|2, N).")

        else:  # iio_ldsdr
            if gr_iio is None:
                raise RuntimeError(
                    "gnuradio.iio is not installed. Install gnuradio/libiio bindings."
                )
            plan = rf_plan or RfPlan(
                center_freq_hz=433_920_000,
                sample_rate_hz=self.sample_rate_hz,
                rx_rf_bandwidth_hz=min(self.sample_rate_hz, 3_600_000),
                lo_offset_hz=400_000,
                channels=(ChannelGainConfig(channel=0),),
                tx_enabled=False,
            )
            validate_ad9361_plan(plan, allow_tx=allow_tx)
            self.rf_plan = plan
            enabled = {ch.channel for ch in plan.channels if ch.enabled}
            ch_mask = [0 in enabled, 0 in enabled, 1 in enabled, 1 in enabled]
            src = gr_iio.fmcomms2_source_fc32(self.iio_uri, ch_mask, int(buffer_size))
            src.set_frequency(int(plan.center_freq_hz - plan.lo_offset_hz))
            src.set_samplerate(int(plan.sample_rate_hz))
            if hasattr(src, "set_bandwidth"):
                src.set_bandwidth(int(plan.rx_rf_bandwidth_hz))
            else:
                _configure_iio_phy(
                    self.iio_uri,
                    rf_bandwidth_hz=int(plan.rx_rf_bandwidth_hz),
                    tx_enabled=plan.tx_enabled,
                )
            for ch in plan.channels:
                if ch.enabled:
                    src.set_gain_mode(ch.channel, ch.gain_control_mode)
                    if ch.gain_control_mode == "manual":
                        src.set_gain(ch.channel, float(ch.hardwaregain_db))
            self._source_block = src
            out_port = 0
            for ch_idx in sorted(enabled):
                node: Any = src
                if max_samples is not None and max_samples > 0:
                    head = gr_blocks.head(gr.sizeof_gr_complex, int(max_samples))
                    self.tb.connect((src, out_port), head)
                    self._channel_outputs[ch_idx] = (head, 0)
                else:
                    self._channel_outputs[ch_idx] = (node, out_port)
                out_port += 1

        # Build parallel freq_xlating_fir_filter_ccf DDC branches
        for spec in self.branches:
            if spec.rx_channel not in self._channel_outputs:
                raise ValueError(
                    f"Branch {spec.name!r} requested rx_channel={spec.rx_channel}, "
                    f"available: {sorted(self._channel_outputs)}"
                )
            cutoff = 0.55 * float(spec.channel_bw_hz) + 40_000.0
            # When decimating, ensure anti-alias cutoff sits below new Nyquist
            if spec.decimation > 1:
                cutoff = min(cutoff, 0.43 * (self.sample_rate_hz / float(spec.decimation)))
            taps = design_channel_lpf_taps(
                self.sample_rate_hz,
                cutoff_hz=cutoff,
                transition_hz=spec.transition_hz,
                stopband_db=spec.fir_stopband_db,
            )
            xlate = gr_filter.freq_xlating_fir_filter_ccf(
                max(1, int(spec.decimation)),
                taps,
                float(spec.freq_offset_hz),
                float(self.sample_rate_hz),
            )
            sink = gr_blocks.vector_sink_c()
            src_node, src_port = self._channel_outputs[spec.rx_channel]
            self.tb.connect((src_node, src_port), xlate)
            self.tb.connect(xlate, sink)
            self._ddc_blocks[spec.name] = xlate
            self._sinks[spec.name] = sink

    def apply_dynamic_rf_plan(
        self,
        plan_cmd: RfPlanCommand,
        *,
        l3_rx_rf_bandwidth_hz: int = 700_000,
        l3_fir_stopband_db: float = 85.0,
    ) -> dict[str, int]:
        """Dynamically narrow analog RF BW and swap >80 dB stopband FIR on L3."""
        updated_taps: dict[str, int] = {}
        if self.source_type == "iio_ldsdr" and self._source_block is not None and self.rf_plan is not None:
            new_bw = int(l3_rx_rf_bandwidth_hz) if plan_cmd.narrow_bandwidth_active else int(self.rf_plan.rx_rf_bandwidth_hz)
            if hasattr(self._source_block, "set_bandwidth"):
                self._source_block.set_bandwidth(new_bw)
            else:
                _configure_iio_phy(
                    self.iio_uri,
                    rf_bandwidth_hz=new_bw,
                    tx_enabled=self.rf_plan.tx_enabled,
                )

        stopband = float(l3_fir_stopband_db if plan_cmd.narrow_bandwidth_active else 60.0)
        for spec in self.branches:
            if spec.stream_name != "info" and plan_cmd.narrow_bandwidth_active:
                continue
            cutoff = 0.55 * float(spec.channel_bw_hz) + 20_000.0
            if spec.decimation > 1:
                cutoff = min(cutoff, 0.43 * (self.sample_rate_hz / float(spec.decimation)))
            if plan_cmd.narrow_bandwidth_active:
                cutoff = min(cutoff, 0.42 * (self.sample_rate_hz / max(1, spec.decimation)))
            taps = design_channel_lpf_taps(
                self.sample_rate_hz,
                cutoff_hz=cutoff,
                transition_hz=spec.transition_hz,
                stopband_db=stopband,
            )
            self._ddc_blocks[spec.name].set_taps(taps)
            updated_taps[spec.name] = len(taps)
        return updated_taps

    def run_and_collect(self) -> dict[str, np.ndarray]:
        """Run the GNU Radio flowgraph to completion and return branch IQ arrays."""
        self.tb.run()
        return {
            name: np.asarray(sink.data(), dtype=np.complex64)
            for name, sink in self._sinks.items()
        }
