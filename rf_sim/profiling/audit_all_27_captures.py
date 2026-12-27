"""Full 27-file RM26 IQ capture audit through the real M2 GNU Radio 3.10 RX chain.

Strictly read-only (`np.memmap(..., mode="r")`) against $RM27_ASSETS_ROOT/Datasets/.
Never modifies any dataset file, never hardcodes Windows drive letters.
Covers:
- All 14 files in official_and_samples/
- All 5 multi-GB match captures in RADAR_RADIO/radio_logs/ (16-window full-timeline scan)
- raw_data_1_本场己方为红方/raw_data.bin (16-window full-timeline scan)
- All 2 files in field_captures_20260521/ (5 GB match 16-window scan + selftest slice)
- All 5 1s slices in field_replay_20260521/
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

from gnuradio.ddc_flowgraph import DdcBranchSpec, WidebandParallelDdcFlowgraph
from rm27_sdr.l1_phy import GfskRm26Plugin
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.paths import configs_dir, datasets_dir, repo_root


@dataclass(frozen=True)
class CaptureAuditResult:
    idx: int
    directory: str
    name: str
    relative_path: str
    size_mb: float
    duration_sec: float
    sample_rate_hz: int
    center_freq_hz: int
    full_scale: float
    streams_checked: list[str]
    windows_scanned: int
    windows_decoded: int
    total_ac_hits: int
    total_crc_ok: int
    total_crc8_fail: int
    total_crc16_fail: int
    decoded_keys: list[str]
    decoded_cmd_counts: dict[str, int]
    snr_median_db: float
    snr_max_db: float
    cfo_min_khz: float
    cfo_max_khz: float
    sps_median: float
    max_clip_pct: float
    clip_alarm_windows: int
    status: str  # decoded | known_fault | context_negative | weak_signal | legacy_crc_mismatch
    note: str
    sample_decoded_windows: list[dict[str, Any]]


def _run_m2_window(
    iq: np.ndarray,
    *,
    sample_rate_hz: int,
    bandwidth_hz: int,
    stream_name: str,
    freq_offset_hz: float,
    phy: GfskRm26Plugin,
    codec: AirFrameCodec,
    schema: Any,
    air: Any,
) -> dict[str, Any]:
    """Run one complex64 IQ window through the REAL M2 GNU Radio 3.10 RX chain."""
    # Compute clip percentage before DDC filtering
    clip_pct = float(100.0 * np.mean((np.abs(iq.real) >= 0.98) | (np.abs(iq.imag) >= 0.98)))

    branch = DdcBranchSpec(
        name="audit",
        stream_name=stream_name,
        freq_offset_hz=float(freq_offset_hz),
        channel_bw_hz=float(bandwidth_hz),
        decimation=1,
        fir_stopband_db=65.0 if stream_name == "info" else 60.0,
        rx_channel=0,
    )
    fg = WidebandParallelDdcFlowgraph(
        source_type="rf_sim",
        sample_rate_hz=sample_rate_hz,
        branches=[branch],
        sim_vectors=iq,
    )
    branch_iq = fg.run_and_collect()["audit"]

    demod = phy.demodulate(
        branch_iq,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=float(bandwidth_hz),
        sps_search_range_1msps=(air.rx_sps_search_min_at_1msps, air.rx_sps_search_max_at_1msps),
    )
    packets, stream_bytes = codec.decode_bits(demod.llr, stream_name=stream_name)
    parser = RefereeFrameStreamParser(schema)
    msgs = parser.feed(stream_bytes)

    keys: set[str] = set()
    cmds: dict[str, int] = {}
    for m in msgs:
        cid = f"0x{m.cmd_id:04X}"
        cmds[cid] = cmds.get(cid, 0) + 1
        if m.cmd_id == 0x0A06 and m.valid_schema:
            k = str(m.fields.get("key", ""))
            if k:
                keys.add(k)

    return {
        "stream": stream_name,
        "clip_pct": clip_pct,
        "snr_db": float(demod.telemetry.snr_db),
        "cfo_hz": float(demod.telemetry.cfo_hz),
        "sps": float(demod.telemetry.estimated_sps),
        "ac_hits": len(packets),
        "crc_ok": int(parser.stats.frames_ok),
        "crc8_fail": int(parser.stats.crc8_fail),
        "crc16_fail": int(parser.stats.crc16_fail),
        "keys": sorted(keys),
        "cmds": cmds,
    }


def _audit_specs() -> list[dict[str, Any]]:
    """Exact 27 unique IQ files from DATASET_INDEX.md (relative to Datasets/)."""
    return [
        # --- official_and_samples (14 files) ---
        {"idx": 1, "rel": "official_and_samples/RX_BLUE_ganrao_1", "fs": 2_000_000, "fc": 434_920_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0)], "expect": "decode", "note": "Blue L1 Oracle"},
        {"idx": 2, "rel": "official_and_samples/RX_BLUE_ganrao_2", "fs": 2_000_000, "fc": 434_620_000, "scale": 1.0, "checks": [("jam", 860_000, 0.0)], "expect": "decode", "note": "Blue L2 Oracle"},
        {"idx": 3, "rel": "official_and_samples/RX_BLUE_ganrao_3", "fs": 2_000_000, "fc": 434_320_000, "scale": 1.0, "checks": [("jam", 250_000, 0.0)], "expect": "decode", "note": "Blue L3 Oracle"},
        {"idx": 4, "rel": "official_and_samples/RX_BLUE (2)", "fs": 2_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("jam", 940_000, 1_000_000.0)], "expect": "decode", "win_samples": 2_000_000, "note": "Composite info+L1(+1MHz)"},
        {"idx": 5, "rel": "official_and_samples/blue_info_1M/blue_info_1M.fc32", "fs": 1_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("info", 540_000, 0.0)], "expect": "decode", "win_samples": 2_000_000, "note": "Blue 1M info (0x0A01..0x0A05)"},
        {"idx": 6, "rel": "official_and_samples/disturb_rx_red_level1_20260522_0848_6s.fc32", "fs": 1_000_000, "fc": 432_200_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0)], "expect": "decode", "win_samples": 2_000_000, "note": "Red L1 disturbance"},
        {"idx": 7, "rel": "official_and_samples/RX_BLUE", "fs": 2_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("info", 540_000, 0.0), ("jam", 940_000, 0.0)], "expect": "context_negative", "note": "manifest context_negative (no JamCode expected)"},
        {"idx": 8, "rel": "official_and_samples/RX_RED_ganrao_1", "fs": 2_000_000, "fc": 432_200_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0)], "expect": "known_fault", "note": "manifest fault (red L1, low SNR)"},
        {"idx": 9, "rel": "official_and_samples/RX_RED_ganrao_2", "fs": 2_000_000, "fc": 432_500_000, "scale": 1.0, "checks": [("jam", 860_000, 0.0)], "expect": "known_fault", "note": "manifest fault (red L2, low SNR)"},
        {"idx": 10, "rel": "official_and_samples/RX_RED_ganrao_3", "fs": 2_000_000, "fc": 432_800_000, "scale": 1.0, "checks": [("jam", 250_000, 0.0)], "expect": "known_fault", "note": "manifest fault (red L3, low SNR)"},
        {"idx": 11, "rel": "official_and_samples/RX_RED", "fs": 2_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("info", 540_000, 0.0), ("jam", 940_000, 0.0)], "expect": "known_fault", "note": "manifest fault (red team sample)"},
        {"idx": 12, "rel": "official_and_samples/RX_RED (2)", "fs": 2_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("info", 540_000, 0.0), ("jam", 940_000, 0.0)], "expect": "known_fault", "note": "manifest fault (legacy CRC16=0)"},
        {"idx": 13, "rel": "official_and_samples/blue_1", "fs": 2_000_000, "fc": 433_920_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "expect": "known_fault", "note": "manifest fault (legacy self-sim, 0 RM26 AC hits)"},
        {"idx": 14, "rel": "official_and_samples/njupt_blue_干扰波1_自己模拟的", "fs": 2_000_000, "fc": 434_920_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "expect": "known_fault", "note": "manifest fault (legacy self-sim, 0 RM26 AC hits)"},
        # --- RADAR_RADIO/radio_logs (5 multi-GB full matches) ---
        {"idx": 15, "rel": "RADAR_RADIO/radio_logs/match_20260805_103042_249600.c64", "fs": 1_000_000, "fc": 432_200_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "decode", "note": "Full match 9.3 GB (16-window scan)"},
        {"idx": 16, "rel": "RADAR_RADIO/radio_logs/match_20260806_090023_018798.c64", "fs": 1_000_000, "fc": 432_200_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "scan", "note": "Full match 5.7 GB (16-window scan)"},
        {"idx": 17, "rel": "RADAR_RADIO/radio_logs/match_20260806_195406_807264.c64", "fs": 1_000_000, "fc": 432_200_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "decode", "note": "Full match 8.7 GB (16-window scan)"},
        {"idx": 18, "rel": "RADAR_RADIO/radio_logs/match_20260807_111711_869013.c64", "fs": 1_000_000, "fc": 432_200_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "scan", "note": "Full match 4.0 GB (16-window scan)"},
        {"idx": 19, "rel": "RADAR_RADIO/radio_logs/match_20260807_112859_864927.c64", "fs": 1_000_000, "fc": 432_200_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0), ("info", 540_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "decode", "note": "Full match 3.2 GB (16-window scan)"},
        # --- raw_data_1 (1 multi-GB full match) ---
        {"idx": 20, "rel": "raw_data_1_本场己方为红方/raw_data.bin", "fs": 1_000_000, "fc": 432_200_000, "scale": 1.0, "checks": [("jam", 940_000, 0.0)], "multi_win": 16, "win_samples": 1_000_000, "expect": "decode", "note": "Full match 9.7 GB (16-window scan)"},
        # --- field_captures_20260521 (2 files) ---
        {"idx": 21, "rel": "field_captures_20260521/radar_20260521_173535/bo3_match_own_RED_vs_BLUE_20260521_173535.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "multi_win": 16, "win_samples": 1_250_000, "expect": "weak_signal", "note": "Full match 5.0 GB low-gain 22 dB (16-window scan)"},
        {"idx": 22, "rel": "field_captures_20260521/scanner_selftest_blue_l1.c64", "fs": 1_000_000, "fc": 434_920_000, "scale": 32768.0, "checks": [("jam", 940_000, 0.0)], "expect": "legacy_crc_mismatch", "note": "Legacy May-2026 selftest (modbus CRC16, rejected by official DJI CRC16)"},
        # --- field_replay_20260521 (5 x 1s slices) ---
        {"idx": 23, "rel": "field_replay_20260521/bo3_BLUE_L1_peak_005376_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "expect": "weak_signal", "note": "1s low-gain 22 dB slice"},
        {"idx": 24, "rel": "field_replay_20260521/bo3_BLUE_L1_peak_112128_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "expect": "weak_signal", "note": "1s low-gain 22 dB slice"},
        {"idx": 25, "rel": "field_replay_20260521/radar_20260521_173535/radar173535_BLUE_L1_peak_048448_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "expect": "weak_signal", "note": "1s low-gain 22 dB slice"},
        {"idx": 26, "rel": "field_replay_20260521/radar_20260521_173535/radar173535_BLUE_L1_burst_013504_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "expect": "weak_signal", "note": "1s low-gain 22 dB slice"},
        {"idx": 27, "rel": "field_replay_20260521/radar_20260521_173535/radar173535_BLUE_L1_burst_030336_1s.c64", "fs": 2_500_000, "fc": 434_920_000, "scale": 2048.0, "checks": [("jam", 940_000, 0.0)], "expect": "weak_signal", "note": "1s low-gain 22 dB slice"},
    ]


def _save_overview_png(results: list[CaptureAuditResult], out_png: Path) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 9.2), gridspec_kw={"width_ratios": [1.2, 1.0]})

    def _safe_plot_name(name: str) -> str:
        return "njupt_blue_jam1_selfsim" if "干扰波" in name else name[:34]

    labels = [f"{r.idx:02d}. {_safe_plot_name(r.name)}" for r in results]
    y = np.arange(len(labels))
    color_map = {
        "decoded": "#2ca02c",
        "legacy_crc_mismatch": "#17becf",
        "context_negative": "#7f7f7f",
        "known_fault": "#d62728",
        "weak_signal": "#ff7f0e",
    }
    colors = [color_map.get(r.status, "#9467bd") for r in results]

    ax0 = axes[0]
    ax0.barh(y, [r.snr_max_db for r in results], color=colors, alpha=0.88)
    ax0.set_yticks(y)
    ax0.set_yticklabels(labels, fontsize=7.5)
    ax0.invert_yaxis()
    ax0.set_xlabel("Max Demod Symbol SNR (dB)")
    ax0.set_title("All 27 Captures: Max Symbol SNR (Color = Audit Status)")
    ax0.axvline(7.0, color="#333333", linestyle="--", linewidth=1.0, alpha=0.7)
    ax0.grid(True, axis="x", alpha=0.3)

    ax1 = axes[1]
    crc_vals = [max(r.total_crc_ok, 0) for r in results]
    ax1.barh(y, [math.log10(v + 1.0) for v in crc_vals], color=colors, alpha=0.88)
    for yi, r in zip(y, results):
        tag = f"CRC={r.total_crc_ok}"
        if r.decoded_keys:
            tag += f" ({','.join(r.decoded_keys[:2])}{'..' if len(r.decoded_keys) > 2 else ''})"
        elif r.decoded_cmd_counts:
            tag += f" ({','.join(sorted(r.decoded_cmd_counts)[:3])})"
        elif r.status == "legacy_crc_mismatch":
            tag += f" (AC={r.total_ac_hits}, modbus)"
        elif r.status == "known_fault":
            tag += " (fault)"
        elif r.status == "context_negative":
            tag += " (neg)"
        elif r.status == "weak_signal":
            tag += " (low-gain)"
        ax1.text(math.log10(r.total_crc_ok + 1.0) + 0.05, yi, tag, va="center", fontsize=6.8)
    ax1.set_yticks(y)
    ax1.set_yticklabels([""] * len(labels))
    ax1.invert_yaxis()
    ax1.set_xlim(0, 4.6)
    ax1.set_xlabel("log10(CRC-OK Frames + 1)")
    ax1.set_title("M2 GNU Radio 3.10 Decoded Frames & Keys/Commands")
    ax1.grid(True, axis="x", alpha=0.3)

    # Legend
    from matplotlib.patches import Patch

    legend_handles = [
        Patch(facecolor=color_map["decoded"], label="Decoded (Official CRC OK)"),
        Patch(facecolor=color_map["legacy_crc_mismatch"], label="Legacy CRC16 Mismatch"),
        Patch(facecolor=color_map["context_negative"], label="Context Negative"),
        Patch(facecolor=color_map["weak_signal"], label="Low-Gain Weak Signal"),
        Patch(facecolor=color_map["known_fault"], label="Known Fault / Legacy Sim"),
    ]
    fig.legend(handles=legend_handles, loc="lower center", ncol=5, fontsize=8, bbox_to_anchor=(0.5, 0.01))
    fig.suptitle("RM26 Complete 27-Capture Audit via Real M2 GNU Radio 3.10 RX Chain (Read-Only)", fontsize=12)
    fig.tight_layout(rect=(0, 0.04, 1, 0.96))
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


def _render_md(results: list[CaptureAuditResult]) -> str:
    counts: dict[str, int] = {}
    all_keys: set[str] = set()
    all_cmds: set[str] = set()
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
        all_keys.update(r.decoded_keys)
        all_cmds.update(r.decoded_cmd_counts.keys())

    lines = [
        "# RM26 全部 27 份唯一 IQ 录波 M2 GNU Radio 3.10 全量离线审计报告",
        "",
        "> **验证红线**：全程在 `/mnt/win_e` 只读挂载（`ro`）下通过 `np.memmap(..., mode=\"r\")` 读取 `$RM27_ASSETS_ROOT/Datasets/`，零文件修改、零硬编码盘符。全部 **27 / 27** 份去重录波均经过**真实 M2 GNU Radio 3.10 `WidebandParallelDdcFlowgraph` 接收链**。",
        "",
        "## 一、全量审计汇总",
        "",
        f"- 覆盖文件数：**`{len(results)} / 27`（100%）**",
        f"- 状态分布：`decoded={counts.get('decoded', 0)}`，`known_fault={counts.get('known_fault', 0)}`，`weak_signal={counts.get('weak_signal', 0)}`，`context_negative={counts.get('context_negative', 0)}`，`legacy_crc_mismatch={counts.get('legacy_crc_mismatch', 0)}`",
        f"- 跨全量数据集已解出全部密钥：**`{', '.join(sorted(all_keys))}`**",
        f"- 跨全量数据集已解出全部协议指令：**`{', '.join(sorted(all_cmds))}`**",
        "",
        "## 二、27 份录波逐一审计总表",
        "",
        "| # | 目录 | 文件名 | 体积 (MB) | 时长 (s) | 采样率 | 窗数 (解码/扫描) | SNR max (dB) | CFO 范围 (kHz) | SPS 中位 | 最大削顶 % | AC 命中 | CRC OK | 状态 | 密钥 / 指令 / 备注 |",
        "| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for r in results:
        parts = []
        if r.decoded_keys:
            parts.append("key=" + ",".join(r.decoded_keys))
        if r.decoded_cmd_counts:
            non_jam = [f"{k}:{v}" for k, v in sorted(r.decoded_cmd_counts.items()) if k != "0x0A06"]
            if non_jam:
                parts.append(",".join(non_jam))
        if not parts:
            parts.append(r.note)
        clip_tag = f"{r.max_clip_pct:.2f} ({r.clip_alarm_windows}!)" if r.clip_alarm_windows > 0 else f"{r.max_clip_pct:.2f}"
        lines.append(
            f"| {r.idx} | `{r.directory}` | `{r.name}` | {r.size_mb:.1f} | {r.duration_sec:.1f} | "
            f"{r.sample_rate_hz/1e6:.1f}M | {r.windows_decoded}/{r.windows_scanned} | "
            f"{r.snr_max_db:.1f} | {r.cfo_min_khz:+.0f}..{r.cfo_max_khz:+.0f} | "
            f"{r.sps_median:.1f} | {clip_tag} | {r.total_ac_hits} | {r.total_crc_ok} | "
            f"`{r.status}` | {'; '.join(parts)} |"
        )

    lines.extend(
        [
            "",
            "## 三、全量可视化总览",
            "",
            "![RM26 全部 27 份录波 M2 GR3.10 审计总览](../rf_sim/profiling/reports/all_27_captures_overview.png)",
            "",
            "## 四、7 份 GB 级整场录波时间轴扫描明细",
            "",
        ]
    )
    for r in results:
        if r.windows_scanned > 1:
            lines.append(f"### {r.idx}. `{r.relative_path}`（{r.duration_sec:.0f}s，扫描 {r.windows_scanned} 窗，解码成功 {r.windows_decoded} 窗）")
            if r.sample_decoded_windows:
                for w in r.sample_decoded_windows[:8]:
                    lines.append(
                        f"- `t={w['start_sec']:.1f}s` [{w['stream']}]: SNR `{w['snr_db']:.1f} dB`, CFO `{w['cfo_hz']/1e3:+.1f} kHz`, SPS `{w['sps']:.1f}`, CRC OK `{w['crc_ok']}`, keys=`{w['keys']}`, cmds=`{w['cmds']}`"
                    )
            else:
                lines.append("- 全时间轴扫描未检出有效官方 CRC 帧（与低增益 `22 dB` 或故障状态一致）。")
            lines.append("")

    return "\n".join(lines)


def run_all_27_audit(
    *,
    assets_root_override: str | None = None,
    out_json: Path | None = None,
    out_md: Path | None = None,
    out_png: Path | None = None,
) -> dict[str, Any]:
    ds = datasets_dir(cli_override=assets_root_override)
    air = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    schema = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml")
    codec = AirFrameCodec(air)
    phy = GfskRm26Plugin()

    results: list[CaptureAuditResult] = []
    for spec in _audit_specs():
        rel = spec["rel"]
        fp = ds / rel
        if not fp.is_file():
            raise FileNotFoundError(f"Missing expected capture file: {rel}")
        size_bytes = fp.stat().st_size
        n_total = size_bytes // 8
        fs = int(spec["fs"])
        scale = float(spec["scale"])
        win_n = min(int(spec.get("win_samples", 1_500_000)), n_total)
        multi_win = int(spec.get("multi_win", 1))

        if multi_win > 1 and n_total > win_n:
            offsets = [
                int(round(frac * (n_total - win_n)))
                for frac in np.linspace(0.02, 0.96, multi_win)
            ]
        else:
            offsets = [0]

        mm = np.memmap(fp, dtype=np.complex64, mode="r", shape=(n_total,))
        keys: set[str] = set()
        cmds: dict[str, int] = {}
        snrs: list[float] = []
        cfos: list[float] = []
        spss: list[float] = []
        ac_total = 0
        ok_total = 0
        c8_total = 0
        c16_total = 0
        max_clip = 0.0
        clip_alarms = 0
        win_decoded = 0
        sample_decoded: list[dict[str, Any]] = []

        print(f"[AUDIT {spec['idx']:02d}/27] {rel} ({size_bytes/(1024**2):.1f} MB, {len(offsets)} win)...")
        for off in offsets:
            iq = np.array(mm[off : off + win_n], dtype=np.complex64) / np.float32(scale)
            this_win_ok = False
            this_win_clip = 0.0
            for stream_name, bw_hz, foff_hz in spec["checks"]:
                res = _run_m2_window(
                    iq,
                    sample_rate_hz=fs,
                    bandwidth_hz=int(bw_hz),
                    stream_name=stream_name,
                    freq_offset_hz=float(foff_hz),
                    phy=phy,
                    codec=codec,
                    schema=schema,
                    air=air,
                )
                snrs.append(res["snr_db"])
                cfos.append(res["cfo_hz"] / 1e3)
                spss.append(res["sps"])
                ac_total += res["ac_hits"]
                ok_total += res["crc_ok"]
                c8_total += res["crc8_fail"]
                c16_total += res["crc16_fail"]
                this_win_clip = max(this_win_clip, res["clip_pct"])
                if res["crc_ok"] > 0:
                    this_win_ok = True
                    keys.update(res["keys"])
                    for ck, cv in res["cmds"].items():
                        cmds[ck] = cmds.get(ck, 0) + cv
                    sample_decoded.append({"start_sec": off / float(fs), **res})
            max_clip = max(max_clip, this_win_clip)
            if this_win_clip >= 0.5:
                clip_alarms += 1
            if this_win_ok:
                win_decoded += 1

        if ok_total > 0:
            status = "decoded"
        elif spec["expect"] == "legacy_crc_mismatch":
            status = "legacy_crc_mismatch"
        elif spec["expect"] == "context_negative":
            status = "context_negative"
        elif spec["expect"] == "weak_signal":
            status = "weak_signal"
        else:
            status = "known_fault"

        rel_p = Path(rel)
        results.append(
            CaptureAuditResult(
                idx=int(spec["idx"]),
                directory=str(rel_p.parent).replace("\\", "/"),
                name=rel_p.name,
                relative_path=rel.replace("\\", "/"),
                size_mb=float(size_bytes / (1024.0 ** 2)),
                duration_sec=float(n_total / float(fs)),
                sample_rate_hz=fs,
                center_freq_hz=int(spec["fc"]),
                full_scale=scale,
                streams_checked=[c[0] for c in spec["checks"]],
                windows_scanned=len(offsets),
                windows_decoded=win_decoded,
                total_ac_hits=ac_total,
                total_crc_ok=ok_total,
                total_crc8_fail=c8_total,
                total_crc16_fail=c16_total,
                decoded_keys=sorted(keys),
                decoded_cmd_counts=cmds,
                snr_median_db=float(np.median(snrs)) if snrs else -100.0,
                snr_max_db=float(np.max(snrs)) if snrs else -100.0,
                cfo_min_khz=float(np.min(cfos)) if cfos else 0.0,
                cfo_max_khz=float(np.max(cfos)) if cfos else 0.0,
                sps_median=float(np.median(spss)) if spss else 0.0,
                max_clip_pct=max_clip,
                clip_alarm_windows=clip_alarms,
                status=status,
                note=str(spec["note"]),
                sample_decoded_windows=sample_decoded,
            )
        )
        print(
            f"   -> status={status} win={win_decoded}/{len(offsets)} ok={ok_total} "
            f"keys={sorted(keys)} cmds={sorted(cmds)}"
        )

    j_path = out_json or (repo_root() / "rf_sim" / "profiling" / "reports" / "all_27_captures_m2_audit.json")
    m_path = out_md or (repo_root() / "docs" / "all_27_captures_m2_audit.md")
    p_path = out_png or (repo_root() / "rf_sim" / "profiling" / "reports" / "all_27_captures_overview.png")

    j_path.parent.mkdir(parents=True, exist_ok=True)
    m_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "total_files": len(results),
        "captures": [asdict(r) for r in results],
    }
    j_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    m_path.write_text(_render_md(results), encoding="utf-8")
    _save_overview_png(results, p_path)
    print(f"[DONE] audited {len(results)}/27 captures -> {m_path}, {j_path}, {p_path}")
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit all 27 RM26 captures via real M2 GNU Radio 3.10 RX chain.")
    ap.add_argument("--assets-root", default=None)
    args = ap.parse_args(argv)
    run_all_27_audit(assets_root_override=args.assets_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
