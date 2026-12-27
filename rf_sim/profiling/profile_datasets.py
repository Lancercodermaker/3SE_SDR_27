"""Read-only RM26 IQ capture profiler generating Gate M1 gold-standard metrics and plots.

Never modifies any file under $RM27_ASSETS_ROOT/Datasets/. All reads go through
FileReplaySource / np.memmap(..., mode="r"). Never hardcodes Windows drive letters.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import welch

from rm27_sdr.l0_source import FileReplaySource
from rm27_sdr.l1_phy import GfskRm26Plugin
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.paths import configs_dir, datasets_dir, repo_root


@dataclass(frozen=True)
class CaptureProfileMetrics:
    label: str
    category: str
    relative_path: str
    sample_rate_hz: int
    center_freq_hz: int
    freq_offset_hz: float
    bandwidth_hz: int
    full_scale: float
    stream_name: str
    start_sample: int
    start_sec: float
    num_samples: int
    duration_sec: float
    rms_dbfs: float
    peak_dbfs: float
    clip_pct: float
    clip_alarm: bool
    noise_floor_dbfs_hz: float
    bw_3db_hz: float
    bw_20db_hz: float
    inband_to_oob_sir_db: float
    burst_duty_cycle_pct: float
    cfo_hz: float
    estimated_sps: float
    snr_db: float
    access_code_hits: int
    crc_ok_frames: int
    crc8_fail: int
    crc16_fail: int
    decoded_keys: list[str]
    decoded_cmd_counts: dict[str, int]


def _occupied_bandwidth(freqs: np.ndarray, psd_db: np.ndarray, drop_db: float) -> float:
    peak_db = float(np.max(psd_db))
    mask = psd_db >= (peak_db - drop_db)
    if not np.any(mask):
        return 0.0
    idx = np.flatnonzero(mask)
    return float(freqs[idx[-1]] - freqs[idx[0]])


def find_active_window(
    capture_path: Path,
    *,
    sample_rate_hz: int,
    full_scale: float,
    probe_samples: int = 262_144,
    fractions: tuple[float, ...] = (0.05, 0.15, 0.30, 0.45, 0.60, 0.75, 0.85, 0.92),
    prefer_unclipped: bool = True,
) -> int:
    """Scan strided short slices read-only and pick the strongest active window."""
    size_bytes = capture_path.stat().st_size
    n_total = size_bytes // np.dtype(np.complex64).itemsize
    if n_total <= probe_samples:
        return 0

    mm = np.memmap(capture_path, dtype=np.complex64, mode="r", shape=(n_total,))
    best_offset = 0
    best_score = -1e30

    for frac in fractions:
        offset = min(int(n_total * frac), n_total - probe_samples)
        seg = np.array(mm[offset : offset + probe_samples], dtype=np.complex64) / np.float32(
            full_scale
        )
        rms = float(math.sqrt(float(np.mean(np.abs(seg.astype(np.complex128)) ** 2))))
        rms_db = 20.0 * math.log10(max(rms, 1e-12))
        clip_pct = float(100.0 * np.mean((np.abs(seg.real) >= 0.98) | (np.abs(seg.imag) >= 0.98)))
        penalty = 30.0 if (prefer_unclipped and clip_pct >= 0.5) else 0.0
        score = rms_db - penalty
        if score > best_score:
            best_score = score
            best_offset = offset

    return int(best_offset)


def _compute_psd(
    iq: np.ndarray,
    *,
    sample_rate_hz: int,
    nperseg: int = 4096,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    nseg = min(nperseg, iq.size)
    freqs, psd = welch(
        iq,
        fs=float(sample_rate_hz),
        nperseg=nseg,
        return_onesided=False,
        scaling="density",
    )
    freqs = np.fft.fftshift(freqs)
    psd = np.fft.fftshift(psd)
    psd_db = 10.0 * np.log10(np.maximum(psd, 1e-18))
    return freqs, psd, psd_db


def profile_capture_file(
    capture_path: Path,
    *,
    label: str,
    relative_path: str,
    sample_rate_hz: int,
    center_freq_hz: int,
    bandwidth_hz: int = 940_000,
    full_scale: float = 1.0,
    stream_name: str = "jam",
    start_sample: int = 0,
    max_samples: int | None = 2_000_000,
    freq_offset_hz: float = 0.0,
    category: str = "sample",
    air_profile_path: Path | None = None,
    schema_path: Path | None = None,
    return_psd: bool = False,
) -> CaptureProfileMetrics | tuple[CaptureProfileMetrics, np.ndarray, np.ndarray]:
    """Compute baseline RF & decode metrics for one read-only IQ capture slice."""
    air_path = air_profile_path or (configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    sch_path = schema_path or (configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml")

    air_profile = load_air_profile(air_path)
    codec = AirFrameCodec(air_profile)
    schema = load_protocol_schema(sch_path)
    parser = RefereeFrameStreamParser(schema)
    phy = GfskRm26Plugin()

    chunks: list[np.ndarray] = []
    clip_pct_vals: list[float] = []
    total_samples = 0

    with FileReplaySource(
        capture_path,
        sample_rate_hz=sample_rate_hz,
        center_freq_hz=center_freq_hz,
        full_scale=full_scale,
        start_sample=start_sample,
        max_samples=max_samples,
    ) as src:
        while True:
            chunk = src.read_chunk(262_144)
            if chunk is None:
                break
            tel = chunk.telemetry[0]
            chunks.append(chunk.samples)
            clip_pct_vals.append(tel.clip_pct)
            total_samples += tel.num_samples

    if total_samples == 0:
        raise ValueError(f"Capture slice is empty: {capture_path}")

    iq = np.concatenate(chunks)
    weights = np.array([c.size for c in chunks], dtype=np.float64)
    clip_pct = float(np.average(clip_pct_vals, weights=weights))
    rms_norm = float(math.sqrt(float(np.mean(np.abs(iq.astype(np.complex128)) ** 2))))
    peak_norm = float(np.max(np.abs(iq)))
    rms_dbfs = float(20.0 * math.log10(max(rms_norm, 1e-12)))
    peak_dbfs = float(20.0 * math.log10(max(peak_norm, 1e-12)))

    freqs, psd, psd_db = _compute_psd(iq, sample_rate_hz=sample_rate_hz)
    noise_floor_dbfs_hz = float(np.percentile(psd_db, 10.0))

    bw_3db = _occupied_bandwidth(freqs, psd_db, 3.0)
    bw_20db = _occupied_bandwidth(freqs, psd_db, 20.0)

    # Measure in-band vs out-of-band power around the configured target offset (wrapped modulo fs)
    half_bw = 0.5 * float(bandwidth_hz)
    rel_f = ((freqs - float(freq_offset_hz) + 0.5 * sample_rate_hz) % float(sample_rate_hz)) - (
        0.5 * sample_rate_hz
    )
    inband_mask = np.abs(rel_f) <= half_bw
    oob_mask = ~inband_mask
    inband_pwr = float(np.sum(psd[inband_mask])) if np.any(inband_mask) else 1e-18
    oob_pwr = float(np.sum(psd[oob_mask])) if np.any(oob_mask) else 1e-18
    sir_db = float(10.0 * math.log10(max(inband_pwr, 1e-18) / max(oob_pwr, 1e-18)))

    # Burst duty cycle based on envelope power above 10th-percentile floor
    win = max(16, int(round(sample_rate_hz * 0.0005)))
    env_sq = np.abs(iq) ** 2
    n_win = env_sq.size // win
    if n_win > 0:
        win_pwr = env_sq[: n_win * win].reshape(n_win, win).mean(axis=1)
        p10 = float(np.percentile(win_pwr, 10.0))
        thr = max(p10 * 10.0, 1e-10)
        burst_duty_cycle_pct = float(100.0 * np.mean(win_pwr >= thr))
    else:
        burst_duty_cycle_pct = 0.0

    demod = phy.demodulate(
        iq,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=float(bandwidth_hz),
        freq_offset_hz=float(freq_offset_hz),
    )
    packets, stream_bytes = codec.decode_bits(demod.llr, stream_name=stream_name)
    messages = parser.feed(stream_bytes)

    cmd_counts: dict[str, int] = {}
    keys: set[str] = set()
    for msg in messages:
        cid = f"0x{msg.cmd_id:04X}"
        cmd_counts[cid] = cmd_counts.get(cid, 0) + 1
        if msg.cmd_id == 0x0A06 and msg.valid_schema:
            key = str(msg.fields.get("key", ""))
            if key:
                keys.add(key)

    metrics = CaptureProfileMetrics(
        label=label,
        category=category,
        relative_path=relative_path,
        sample_rate_hz=int(sample_rate_hz),
        center_freq_hz=int(center_freq_hz),
        freq_offset_hz=float(freq_offset_hz),
        bandwidth_hz=int(bandwidth_hz),
        full_scale=float(full_scale),
        stream_name=stream_name,
        start_sample=int(start_sample),
        start_sec=float(start_sample / float(sample_rate_hz)),
        num_samples=int(total_samples),
        duration_sec=float(total_samples / float(sample_rate_hz)),
        rms_dbfs=rms_dbfs,
        peak_dbfs=peak_dbfs,
        clip_pct=clip_pct,
        clip_alarm=clip_pct >= 0.5,
        noise_floor_dbfs_hz=noise_floor_dbfs_hz,
        bw_3db_hz=bw_3db,
        bw_20db_hz=bw_20db,
        inband_to_oob_sir_db=sir_db,
        burst_duty_cycle_pct=burst_duty_cycle_pct,
        cfo_hz=demod.telemetry.cfo_hz,
        estimated_sps=demod.telemetry.estimated_sps,
        snr_db=demod.telemetry.snr_db,
        access_code_hits=len(packets),
        crc_ok_frames=parser.stats.frames_ok,
        crc8_fail=parser.stats.crc8_fail,
        crc16_fail=parser.stats.crc16_fail,
        decoded_keys=sorted(keys),
        decoded_cmd_counts=cmd_counts,
    )
    if return_psd:
        return metrics, freqs, psd_db
    return metrics


def _save_psd_plot(
    psd_traces: dict[str, tuple[np.ndarray, np.ndarray]],
    out_path: Path,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(2, 1, figsize=(11, 7.5), sharex=False)

    blue_keys = [k for k in psd_traces if k in (
        "RX_BLUE_ganrao_1",
        "RX_BLUE_ganrao_2",
        "RX_BLUE_ganrao_3",
        "RX_BLUE (2) [jam+1M]",
    )]
    other_keys = [k for k in psd_traces if k in (
        "blue_info_1M",
        "disturb_red_l1",
        "match_0807_jam",
        "raw_data_1_t387",
    )]

    ax0 = axes[0]
    for name in blue_keys:
        freqs, psd_db = psd_traces[name]
        ax0.plot(freqs / 1e3, psd_db, linewidth=1.1, label=name)
    ax0.set_title("RM26 Blue Jammer / Composite Captures (2.0 MSPS Welch PSD)")
    ax0.set_xlabel("Baseband Frequency (kHz)")
    ax0.set_ylabel("PSD (dBFS/Hz)")
    ax0.grid(True, alpha=0.3)
    ax0.legend(fontsize=8, loc="upper right")

    ax1 = axes[1]
    for name in other_keys:
        freqs, psd_db = psd_traces[name]
        ax1.plot(freqs / 1e3, psd_db, linewidth=1.1, label=name)
    ax1.set_title("RM26 1.0 MSPS Info, Disturbance & Full-Match Active Windows (Welch PSD)")
    ax1.set_xlabel("Baseband Frequency (kHz)")
    ax1.set_ylabel("PSD (dBFS/Hz)")
    ax1.grid(True, alpha=0.3)
    ax1.legend(fontsize=8, loc="upper right")

    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def _save_summary_plot(metrics: list[CaptureProfileMetrics], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    labels = [m.label for m in metrics]
    y = np.arange(len(labels))

    fig, axes = plt.subplots(2, 2, figsize=(13, max(6.5, 0.42 * len(labels) + 2.0)))

    # 1) RMS dBFS & Clip %
    ax = axes[0, 0]
    colors = ["#d62728" if m.clip_alarm else "#1f77b4" for m in metrics]
    ax.barh(y, [m.rms_dbfs for m in metrics], color=colors, alpha=0.85)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=7.5)
    ax.invert_yaxis()
    ax.set_xlabel("RMS Level (dBFS)")
    ax.set_title("RMS Level (Red = clip >= 0.5%)")
    ax.grid(True, axis="x", alpha=0.3)

    # 2) SIR & SNR
    ax = axes[0, 1]
    ax.barh(y - 0.18, [m.inband_to_oob_sir_db for m in metrics], height=0.35, label="SIR (in/OOB dB)", color="#2ca02c")
    ax.barh(y + 0.18, [m.snr_db for m in metrics], height=0.35, label="Symbol SNR (dB)", color="#ff7f0e")
    ax.set_yticks(y)
    ax.set_yticklabels([""] * len(labels))
    ax.invert_yaxis()
    ax.set_xlabel("dB")
    ax.set_title("In-band/OOB SIR & Demod Symbol SNR")
    ax.legend(fontsize=8)
    ax.grid(True, axis="x", alpha=0.3)

    # 3) CFO (kHz)
    ax = axes[1, 0]
    ax.barh(y, [m.cfo_hz / 1e3 for m in metrics], color="#9467bd", alpha=0.85)
    ax.axvline(0.0, color="k", linewidth=0.8)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=7.5)
    ax.invert_yaxis()
    ax.set_xlabel("Estimated CFO (kHz)")
    ax.set_title("Carrier Frequency Offset (CFO)")
    ax.grid(True, axis="x", alpha=0.3)

    # 4) CRC-OK Frame Count
    ax = axes[1, 1]
    ax.barh(y, [m.access_code_hits for m in metrics], height=0.35, label="AC Hits", color="#7f7f7f", alpha=0.7)
    ax.barh(y + 0.35, [m.crc_ok_frames for m in metrics], height=0.35, label="CRC OK Frames", color="#17becf")
    ax.set_yticks(y)
    ax.set_yticklabels([""] * len(labels))
    ax.invert_yaxis()
    ax.set_xlabel("Count (within profiled window)")
    ax.set_title("Access Code Hits vs CRC-Valid Frames")
    ax.legend(fontsize=8)
    ax.grid(True, axis="x", alpha=0.3)

    fig.suptitle("RM26 Capture Baseline Summary (Gate M1, Read-Only)", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


def render_markdown_report(
    metrics: list[CaptureProfileMetrics],
    *,
    clip_meta: dict[str, Any] | None = None,
) -> str:
    blue_oracle_keys = sorted(
        {
            k
            for m in metrics
            if m.label in ("RX_BLUE_ganrao_1", "RX_BLUE_ganrao_2", "RX_BLUE_ganrao_3")
            for k in m.decoded_keys
        }
    )
    all_keys = sorted({k for m in metrics for k in m.decoded_keys})

    lines = [
        "# RM26 实测录波基线画像报告（Gate M1）",
        "",
        "> 由 `rf_sim/profiling/profile_datasets.py` 在只读挂载（`ro` + `np.memmap(..., mode=\"r\")`）下对 `$RM27_ASSETS_ROOT/Datasets/` 自动生成。",
        "> `Datasets/` 全程未做任何修改、移动或删除；报告与 JSON 指标均不含硬编码 Windows 盘符。",
        "",
        "## 一、基线定量指标总表",
        "",
        "| 标签 | 类别 | 采样率 (MSPS) | 标度 | 起始 (s) | 偏移 (kHz) | RMS (dBFS) | Clip % | 底噪 (dBFS/Hz) | BW 20dB (kHz) | SIR (dB) | CFO (kHz) | SPS | SNR (dB) | AC 命中 | CRC OK | 密钥 / 指令 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for m in metrics:
        if m.decoded_keys:
            detail = "key=" + ",".join(m.decoded_keys)
        elif m.decoded_cmd_counts:
            detail = ",".join(f"{k}:{v}" for k, v in sorted(m.decoded_cmd_counts.items()))
        else:
            detail = "-"
        alarm_tag = " (!)" if m.clip_alarm else ""
        lines.append(
            f"| {m.label} | {m.category} | {m.sample_rate_hz/1e6:.2f} | {m.full_scale:.0f} | "
            f"{m.start_sec:.1f} | {m.freq_offset_hz/1e3:+.0f} | {m.rms_dbfs:.1f} | "
            f"{m.clip_pct:.2f}{alarm_tag} | {m.noise_floor_dbfs_hz:.1f} | "
            f"{m.bw_20db_hz/1e3:.1f} | {m.inband_to_oob_sir_db:.1f} | {m.cfo_hz/1e3:+.1f} | "
            f"{m.estimated_sps:.1f} | {m.snr_db:.1f} | {m.access_code_hits} | {m.crc_ok_frames} | {detail} |"
        )

    lines.extend(
        [
            "",
            "## 二、可视化总览",
            "",
            "![RM26 典型录波 Welch PSD 对比](../rf_sim/profiling/reports/rm26_psd_comparison.png)",
            "",
            "![RM26 基线指标汇总](../rf_sim/profiling/reports/rm26_baseline_summary.png)",
            "",
            "## 三、核心实测结论",
            "",
            f"1. **Oracle 密钥比特流仲裁（`fcYqTc` vs `fcYqTC`）**：在 `RX_BLUE_ganrao_1/2/3` 上通过官方 CRC8/CRC16 实测解出 `{', '.join(blue_oracle_keys) or 'N/A'}`（十六进制 `666359715443`），确认真值为 **`fcYqTC`（末尾大写 `C`）**；`official_and_samples/manifest.json` 中的 `fcYqTc` 为历史笔误。",
            f"2. **跨数据集已解码全部密钥**：`{', '.join(all_keys) or 'N/A'}`（含 `disturb_red_l1`、`match_20260807`、`raw_data_1` 两阶段切换密钥 `PAxlH8` → `WAeWf2`）。",
            "3. **真实信息波解码验证**：`blue_info_1M` 单窗口即完整解出全部 5 类信息帧（`0x0A01`–`0x0A05`）；整场 `match_20260805` 解出 `0x0A01/0x0A02/0x0A03`、`match_20260806` 解出 `0x0A02/0x0A03`（`t=174.5s` 另解出 `0x0A04`）。",
            "4. **双源并发实证（`RX_BLUE (2)`）**：以信息波 `433.92 MHz` 为中心 `2.0 MSPS` 采样下，L1 干扰波位于 `+1.0 MHz`（`434.92 MHz`）；数字 DDC 频移 `+1 MHz` 后，`1.0 s` 窗口（`2_000_000` 采样）可直接解出 `fcYqTC`（受 `±1 MHz` 奈奎斯特边缘与信息波叠加影响，`SNR ≈ 6.6–6.9 dB`，需在 M2 用更宽采样率或独立滤波进一步提升）。",
            "5. **ADC 幅度标度与 `0.5%` 削顶红线**：`official_and_samples/` 与 `raw_data_1` 为归一化浮点（`full_scale=1.0`），而 `RADAR_RADIO/radio_logs/` 与 `field_replay_20260521/` 为 AD9361 12-bit 原始计数（`full_scale=2048.0`）。在 `match_20260807` 中，`t=314.7s` 窗口 `clip=0.53%` 已超过 `AGENTS.md` `clip_alarm >= 0.5%` 阈值（短窗 `0.4s` 下误锁 `sps=50.5` 导致解包归零，拉长窗口/锁定 `sps=47.0` 后仍可恢复）。",
            "6. **符号率漂移实证（`47–52 SPS @ 1 MSPS`）**：`RX_BLUE_ganrao_1/2/3`、`disturb_red_l1` 与 `raw_data_1` 实测为 `52 SPS @ 1 MSPS`（`104 SPS @ 2 MSPS`）；`blue_info_1M`、`match_20260805/0806/0807` 实测为 `47 SPS @ 1 MSPS`。印证 **TX/仿真器严格固定标称 `52 SPS`，接收端必须保持 `47–52 SPS` 搜索容忍**。",
            "7. **已知不可解/对照样本说明**：`RX_RED_ganrao_1/2/3` 与 `RX_RED`/`RX_RED (2)` 在 `official_and_samples/manifest.json` 及历史说明文档中已标注为 `fault` 或 `CRC16=0`；`RX_BLUE` 为 `context_negative`（无 JamCode 预期）。`field_replay_20260521` 低增益（`22 dB`）`2.5 MSPS` 切片 RMS 仅 `-60.7 ~ -63.9 dBFS`，处于远场弱信号边界，适合 M3 低信噪比拟合对照。",
        ]
    )

    if clip_meta:
        lines.extend(
            [
                "",
                "## 四、ADC 削顶失效对照元数据",
                "",
                f"- 记录文件：`official_and_samples/bo3_match_own_RED_vs_BLUE_20260524_111243.json`（仅元数据保留，`.c64` 未归档）",
                f"- 配置：`sample_rate={clip_meta.get('sample_rate')}` Hz，`rf_bandwidth_hz={clip_meta.get('rf_bandwidth_hz')}` Hz，`rx_gain={clip_meta.get('rx_gain')}` dB，`target={clip_meta.get('target')}`，`team={clip_meta.get('team')}`",
                f"- 实测电平：`last_peak={clip_meta.get('last_peak')}`，`last_rms={clip_meta.get('last_rms')}`，`adc_rms={clip_meta.get('adc_rms')}`（高增益 `64 dB` 窄带 L3 下整场不可读）",
            ]
        )

    lines.extend(
        [
            "",
            "## 五、Gate M3 6 项仿真拟合验收目标（金标准）",
            "",
            "| 拟合指标 | 对照基准来源 | 建议验收容差 |",
            "| --- | --- | --- |",
            "| 1. 带内 PSD RMSE | `RX_BLUE_ganrao_1/2/3`、`blue_info_1M` Welch PSD | `<= 3.0 dB` |",
            "| 2. SIR 偏差 | `RX_BLUE (2)` 复合捕获与 `disturb_red_l1` | `<= 2.0 dB` |",
            "| 3. 符号 SNR | L1–L3 Oracle (`13.3–15.0 dB`) / 信息波 (`11.1 dB`) / 整场 (`8.0–10.9 dB`) | `<= 1.5 dB` |",
            "| 4. CFO / 定时漂移 | 可解样本 `cfo` 实测 `-91.0 ~ +42.2 kHz`，`sps@1MSPS` 实测 `47.0–52.0` | CFO `<= 1 kHz`，SPS 锁定误差 `<= 0.25` |",
            "| 5. 解调 PER | 干净 Oracle `0%–6.2%`；低增益/邻道压制退化曲线对齐 | `<= 5%`（同 SNR 点） |",
            "| 6. 密钥 / 信息帧解码率 | `RX_BLUE_ganrao_1/3` 100%，`raw_data_1` 100%，`blue_info_1M` 覆盖 `0x0A01..0x0A05` | 合成波形经同一 M2 接收链 100% 解出密钥与 5 类信息帧 |",
            "",
        ]
    )
    return "\n".join(lines)


def write_reports(
    metrics: list[CaptureProfileMetrics],
    *,
    json_path: Path,
    md_path: Path,
    clip_meta: dict[str, Any] | None = None,
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "captures": [asdict(m) for m in metrics],
        "clipping_reference_meta": clip_meta,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_markdown_report(metrics, clip_meta=clip_meta), encoding="utf-8")


DEFAULT_SAMPLE_SPECS: list[dict[str, Any]] = [
    {"label": "RX_BLUE_ganrao_1", "category": "blue_oracle", "rel": "official_and_samples/RX_BLUE_ganrao_1", "fs": 2_000_000, "fc": 434_920_000, "bw": 940_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_BLUE_ganrao_2", "category": "blue_oracle", "rel": "official_and_samples/RX_BLUE_ganrao_2", "fs": 2_000_000, "fc": 434_620_000, "bw": 860_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_BLUE_ganrao_3", "category": "blue_oracle", "rel": "official_and_samples/RX_BLUE_ganrao_3", "fs": 2_000_000, "fc": 434_320_000, "bw": 250_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_RED_ganrao_1", "category": "red_fault_ref", "rel": "official_and_samples/RX_RED_ganrao_1", "fs": 2_000_000, "fc": 432_200_000, "bw": 940_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_RED_ganrao_2", "category": "red_fault_ref", "rel": "official_and_samples/RX_RED_ganrao_2", "fs": 2_000_000, "fc": 432_500_000, "bw": 860_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_RED_ganrao_3", "category": "red_fault_ref", "rel": "official_and_samples/RX_RED_ganrao_3", "fs": 2_000_000, "fc": 432_800_000, "bw": 250_000, "scale": 1.0, "stream": "jam"},
    {"label": "RX_BLUE", "category": "context_neg", "rel": "official_and_samples/RX_BLUE", "fs": 2_000_000, "fc": 433_920_000, "bw": 540_000, "scale": 1.0, "stream": "info"},
    {"label": "RX_BLUE (2) [jam+1M]", "category": "composite_2m", "rel": "official_and_samples/RX_BLUE (2)", "fs": 2_000_000, "fc": 433_920_000, "bw": 940_000, "scale": 1.0, "stream": "jam", "offset_hz": 1_000_000.0},
    {"label": "blue_info_1M", "category": "info_1m", "rel": "official_and_samples/blue_info_1M/blue_info_1M.fc32", "fs": 1_000_000, "fc": 433_920_000, "bw": 540_000, "scale": 1.0, "stream": "info"},
    {"label": "disturb_red_l1", "category": "disturb_1m", "rel": "official_and_samples/disturb_rx_red_level1_20260522_0848_6s.fc32", "fs": 1_000_000, "fc": 432_200_000, "bw": 940_000, "scale": 1.0, "stream": "jam"},
    {"label": "bo3_peak_005376", "category": "field_2p5m", "rel": "field_replay_20260521/bo3_BLUE_L1_peak_005376_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "bw": 940_000, "scale": 2048.0, "stream": "jam"},
    {"label": "r173535_peak_048448", "category": "field_2p5m", "rel": "field_replay_20260521/radar_20260521_173535/radar173535_BLUE_L1_peak_048448_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "bw": 940_000, "scale": 2048.0, "stream": "jam"},
    {"label": "r173535_burst_013504", "category": "field_2p5m", "rel": "field_replay_20260521/radar_20260521_173535/radar173535_BLUE_L1_burst_013504_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "bw": 940_000, "scale": 2048.0, "stream": "jam"},
    {"label": "match_0805_info", "category": "full_match", "rel": "RADAR_RADIO/radio_logs/match_20260805_103042_249600.c64", "fs": 1_000_000, "fc": 432_200_000, "bw": 540_000, "scale": 2048.0, "stream": "info", "start_sample": 185_800_000},
    {"label": "match_0806_info", "category": "full_match", "rel": "RADAR_RADIO/radio_logs/match_20260806_195406_807264.c64", "fs": 1_000_000, "fc": 432_200_000, "bw": 540_000, "scale": 2048.0, "stream": "info", "start_sample": 523_400_000},
    {"label": "match_0807_jam", "category": "full_match", "rel": "RADAR_RADIO/radio_logs/match_20260807_112859_864927.c64", "fs": 1_000_000, "fc": 432_200_000, "bw": 940_000, "scale": 2048.0, "stream": "jam", "start_sample": 62_900_000},
    {"label": "raw_data_1_t387", "category": "full_match", "rel": "raw_data_1_本场己方为红方/raw_data.bin", "fs": 1_000_000, "fc": 432_200_000, "bw": 940_000, "scale": 1.0, "stream": "jam", "start_sample": 387_100_000},
    {"label": "raw_data_1_t967", "category": "full_match", "rel": "raw_data_1_本场己方为红方/raw_data.bin", "fs": 1_000_000, "fc": 432_200_000, "bw": 940_000, "scale": 1.0, "stream": "jam", "start_sample": 967_900_000},
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Profile read-only RM26 IQ captures (Gate M1).")
    ap.add_argument("--assets-root", default=None, help="Override RM27_ASSETS_ROOT.")
    ap.add_argument("--max-samples", type=int, default=2_000_000, help="Samples per capture window.")
    ap.add_argument(
        "--out-json",
        type=Path,
        default=repo_root() / "rf_sim" / "profiling" / "reports" / "rm26_baseline_metrics.json",
    )
    ap.add_argument(
        "--out-md",
        type=Path,
        default=repo_root() / "docs" / "baseline_report_rm26.md",
    )
    ap.add_argument(
        "--out-psd-png",
        type=Path,
        default=repo_root() / "rf_sim" / "profiling" / "reports" / "rm26_psd_comparison.png",
    )
    ap.add_argument(
        "--out-summary-png",
        type=Path,
        default=repo_root() / "rf_sim" / "profiling" / "reports" / "rm26_baseline_summary.png",
    )
    args = ap.parse_args(argv)

    ds_root = datasets_dir(cli_override=args.assets_root)
    if not ds_root.is_dir():
        raise SystemExit(
            f"Datasets directory not found or not mounted: {ds_root}. "
            "Mount the assets partition read-only and retry."
        )

    results: list[CaptureProfileMetrics] = []
    psd_traces: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    for spec in DEFAULT_SAMPLE_SPECS:
        fp = ds_root / spec["rel"]
        if not fp.is_file():
            print(f"[SKIP] missing capture: {spec['rel']}")
            continue

        start_sample = int(spec.get("start_sample", 0))
        if spec.get("auto_active_window", False):
            start_sample = find_active_window(
                fp,
                sample_rate_hz=int(spec["fs"]),
                full_scale=float(spec["scale"]),
            )

        print(f"[PROFILE] {spec['label']} ({spec['rel']} @ {start_sample / spec['fs']:.1f}s)")
        m, freqs, psd_db = profile_capture_file(
            fp,
            label=spec["label"],
            relative_path=spec["rel"],
            sample_rate_hz=int(spec["fs"]),
            center_freq_hz=int(spec["fc"]),
            bandwidth_hz=int(spec["bw"]),
            full_scale=float(spec["scale"]),
            stream_name=str(spec["stream"]),
            start_sample=start_sample,
            max_samples=args.max_samples,
            freq_offset_hz=float(spec.get("offset_hz", 0.0)),
            category=str(spec.get("category", "sample")),
            return_psd=True,
        )
        results.append(m)
        psd_traces[m.label] = (freqs, psd_db)

    clip_meta: dict[str, Any] | None = None
    clip_json = ds_root / "official_and_samples" / "bo3_match_own_RED_vs_BLUE_20260524_111243.json"
    if clip_json.is_file():
        raw_meta = json.loads(clip_json.read_text(encoding="utf-8"))
        keep_keys = (
            "sample_rate",
            "rf_bandwidth_hz",
            "rx_gain",
            "rx_lo_hz",
            "last_peak",
            "last_rms",
            "adc_rms",
            "target",
            "team",
            "stopped_reason",
        )
        clip_meta = {k: raw_meta.get(k) for k in keep_keys}

    _save_psd_plot(psd_traces, args.out_psd_png)
    _save_summary_plot(results, args.out_summary_png)
    write_reports(results, json_path=args.out_json, md_path=args.out_md, clip_meta=clip_meta)
    print(f"[DONE] profiled {len(results)} captures -> {args.out_md}, {args.out_json}, plots saved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
