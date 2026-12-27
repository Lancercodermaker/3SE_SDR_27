"""Render static 3D visualization PNG of the openEMS FDTD venue near-field model.

Generates a 2-panel publication-grade figure directly from the exact millimeter
coordinates in `configs/sim_profiles/venue_nearfield_2026.yaml` and
`rf_sim/em_openems/nearfield_venue_model.py`, annotated with the solved
433.92 MHz S-parameters from `rf_sim/em_openems/reports/venue_nearfield_s_params.json`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

from rf_sim.em_openems.analytical_ref import load_venue_profile
from rm27_sdr.paths import configs_dir, repo_root


def _add_box(
    ax: Any,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    z0: float,
    z1: float,
    *,
    facecolor: str,
    edgecolor: str = "#333333",
    alpha: float = 0.25,
    linewidth: float = 0.8,
) -> None:
    # Map venue (X, Y_up, Z_depth) -> matplotlib (X, Z_depth, Y_up) so Z is vertical up!
    def _v(x: float, y: float, z: float) -> tuple[float, float, float]:
        return (x, z, y)

    v = [
        _v(x0, y0, z0),
        _v(x1, y0, z0),
        _v(x1, y1, z0),
        _v(x0, y1, z0),
        _v(x0, y0, z1),
        _v(x1, y0, z1),
        _v(x1, y1, z1),
        _v(x0, y1, z1),
    ]
    faces = [
        [v[0], v[1], v[2], v[3]],
        [v[4], v[5], v[6], v[7]],
        [v[0], v[1], v[5], v[4]],
        [v[3], v[2], v[6], v[7]],
        [v[0], v[3], v[7], v[4]],
        [v[1], v[2], v[6], v[5]],
    ]
    ax.add_collection3d(
        Poly3DCollection(faces, facecolors=facecolor, edgecolors=edgecolor, alpha=alpha, linewidths=linewidth)
    )


def _draw_common_tx(ax: Any, profile: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    pos_a_raw = np.asarray(profile["tx_antennas"]["group_a_mm"], dtype=np.float64)
    pos_b_raw = np.asarray(profile["tx_antennas"]["group_b_mm"], dtype=np.float64)
    pos_rx_raw = np.asarray(profile["rx_antenna"]["position_mm"], dtype=np.float64)
    origin = np.array([pos_a_raw[0], 0.0, pos_a_raw[2]], dtype=np.float64)
    pA = pos_a_raw - origin  # (0, 65, 0)
    pB = pos_b_raw - origin  # (93, 65, 0)
    pRX = pos_rx_raw - origin  # (-36, 211, 96)

    box_w = float(profile["tx_box_mm"]["width_x"])
    box_d = float(profile["tx_box_mm"]["depth_z"])
    box_h = float(profile["tx_box_mm"]["height_y"])
    box_x0 = -166.0
    box_x1 = box_x0 + box_w
    box_z0 = -box_d + 40.0
    box_z1 = 25.0

    # PEC lower chassis + rear flange
    _add_box(ax, box_x0, box_x1, -box_h, -12.0, box_z0, box_z1, facecolor="#4f5660", edgecolor="#22252a", alpha=0.35)
    _add_box(ax, box_x0, box_x1, -12.0, 140.0, box_z0, box_z0 + 18.0, facecolor="#4f5660", edgecolor="#22252a", alpha=0.45)

    # Acrylic front window (4 mm, eps_r = 2.6)
    _add_box(ax, -150.0, 240.0, 0.0, 210.0, 34.0, 38.0, facecolor="#38bdf8", edgecolor="#0284c7", alpha=0.22, linewidth=1.0)

    # 2x4 vertical SMA stub antennas
    stub_half = 80.0
    gap_half = 6.0
    for grp, lbl in ((pA, "TX A (P1)"), (pB, "TX B (P2)")):
        gx, gy, gz = float(grp[0]), float(grp[1]), float(grp[2])
        for dx in (-22.0, 0.0, 22.0):
            ax.plot([gx + dx, gx + dx], [gz - 28.0, gz - 28.0], [gy - stub_half, gy + stub_half], color="#f59e0b", linewidth=2.0)
        ax.plot([gx, gx], [gz, gz], [gy + gap_half, gy + stub_half], color="#dc2626", linewidth=2.8)
        ax.plot([gx, gx], [gz, gz], [gy - stub_half, gy - gap_half], color="#dc2626", linewidth=2.8)
        ax.scatter([gx], [gz], [gy], color="#b91c1c", s=34, zorder=10)
        ax.text(gx, gz - 18.0, gy - stub_half - 28.0, lbl, fontsize=8, color="#991b1b", ha="center")

    # A <-> B vector
    ax.plot([pA[0], pB[0]], [pA[2], pB[2]], [pA[1], pB[1]], color="#d97706", linestyle="--", linewidth=1.5)
    ax.text(0.5 * (pA[0] + pB[0]) + 42.0, pA[2] - 42.0, pA[1] - 32.0, "A-B 93mm", fontsize=7.5, color="#b45309", ha="center",
            bbox={"boxstyle": "round,pad=0.18", "facecolor": "white", "edgecolor": "#d97706", "alpha": 0.78})
    return pA, pB, pRX


def _style_ax(ax: Any, title: str) -> None:
    ax.set_xlim(-220, 380)
    ax.set_ylim(-500, 180)
    ax.set_zlim(-210, 390)
    ax.set_xlabel("X (mm, boom)", fontsize=8.5, labelpad=6)
    ax.set_ylabel("Z (mm, toward RX)", fontsize=8.5, labelpad=6)
    ax.set_zlabel("Y (mm, vertical up)", fontsize=8.5, labelpad=4)
    ax.set_title(title, fontsize=10, fontweight="bold", pad=10)
    ax.view_init(elev=23, azim=-118)
    ax.set_box_aspect((600, 680, 600))


def render_3d_scene_png(
    *,
    profile_path: Path | None = None,
    s_params_path: Path | None = None,
    out_png: Path | None = None,
) -> Path:
    prof_path = profile_path or (configs_dir() / "sim_profiles" / "venue_nearfield_2026.yaml")
    sp_path = s_params_path or (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json")
    png_path = out_png or (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_3d_scene.png")

    profile = load_venue_profile(prof_path)
    sp = json.loads(sp_path.read_text(encoding="utf-8"))
    ys = sp["yagi_summary_434mhz"]
    cond = sp["dual_probe_anc_metrics"]["condition_number_434mhz"]

    fig = plt.figure(figsize=(14.5, 6.8))

    # Panel 1: Yagi 6-element baseline
    ax1 = fig.add_subplot(1, 2, 1, projection="3d")
    pA, pB, pRX = _draw_common_tx(ax1, profile)
    rx_x, rx_y, rx_z = float(pRX[0]), float(pRX[1]), float(pRX[2])
    ax1.plot([rx_x - 100.0, rx_x + 365.0], [rx_z + 20.0, rx_z + 20.0], [rx_y, rx_y], color="#475569", linewidth=3.0)
    for ex_off, half_len in ((-90.0, 165.0), (85.0, 140.0), (170.0, 134.0), (260.0, 128.0), (355.0, 124.0)):
        ax1.plot([rx_x + ex_off, rx_x + ex_off], [rx_z, rx_z], [rx_y - half_len, rx_y + half_len], color="#2563eb", linewidth=2.2)
    ax1.plot([rx_x, rx_x], [rx_z, rx_z], [rx_y + 6.0, rx_y + 150.0], color="#1d4ed8", linewidth=3.0)
    ax1.plot([rx_x, rx_x], [rx_z, rx_z], [rx_y - 150.0, rx_y - 6.0], color="#1d4ed8", linewidth=3.0)
    ax1.scatter([rx_x], [rx_z], [rx_y], color="#16a34a", s=40, zorder=10)
    ax1.plot([pA[0], rx_x], [pA[2], rx_z], [pA[1], rx_y], color="#ef4444", linestyle="--", linewidth=1.6)
    ax1.plot([pB[0], rx_x], [pB[2], rx_z], [pB[1], rx_y], color="#9333ea", linestyle="--", linewidth=1.5)
    ax1.text(pA[0] - 155, pA[2] + 35, 0.5 * (pA[1] + rx_y) + 25,
             f"A→RX 178.4mm (0.26λ)\n|S|={ys['s_rx_a_db']:.2f} dB", fontsize=7.5, color="#b91c1c",
             bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "edgecolor": "#ef4444", "alpha": 0.85})
    ax1.text(pB[0] + 55, pB[2] + 30, 0.5 * (pB[1] + rx_y) + 42,
             f"B→RX 217.2mm (0.31λ)\n|S|={ys['s_rx_b_db']:.2f} dB", fontsize=7.5, color="#7e22ce",
             bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "edgecolor": "#9333ea", "alpha": 0.85})
    ax1.text(rx_x + 130, rx_z + 30, rx_y + 165, "6-Elem Yagi (P3)", fontsize=8.5, color="#1d4ed8", ha="center")
    _style_ax(ax1, f"Phase A/B Baseline: 6-Elem Yagi (|S_BA|={ys['s_ba_db']:.1f} dB)")

    # Panel 2: Phase C Dual Coherent Near-Field Probes
    ax2 = fig.add_subplot(1, 2, 2, projection="3d")
    pA, pB, pRX = _draw_common_tx(ax2, profile)
    pRX1 = np.array([float(pRX[0]), float(pRX[1]), float(pRX[2])])
    pRX2 = np.array([float(pRX[0]) + 95.0, float(pRX[1]), float(pRX[2])])
    for pr, lbl in ((pRX1, "RX1 (P3)"), (pRX2, "RX2 (P4)")):
        px, py, pz = float(pr[0]), float(pr[1]), float(pr[2])
        ax2.plot([px, px], [pz, pz], [py + 6.0, py + 80.0], color="#1d4ed8", linewidth=3.0)
        ax2.plot([px, px], [pz, pz], [py - 80.0, py - 6.0], color="#1d4ed8", linewidth=3.0)
        ax2.scatter([px], [pz], [py], color="#16a34a", s=40, zorder=10)
        ax2.text(px, pz + 18, py + 95, lbl, fontsize=8, color="#1d4ed8", ha="center")
    ax2.plot([pRX1[0], pRX2[0]], [pRX1[2], pRX2[2]], [pRX1[1], pRX2[1]], color="#0d9488", linestyle="--", linewidth=1.6)
    ax2.text(0.5 * (pRX1[0] + pRX2[0]), pRX1[2] + 20, pRX1[1] + 24, "RX1-RX2 95 mm", fontsize=7.5, color="#0f766e", ha="center",
             bbox={"boxstyle": "round,pad=0.18", "facecolor": "white", "edgecolor": "#0d9488", "alpha": 0.8})
    for ptx, col in ((pA, "#ef4444"), (pB, "#9333ea")):
        for pr in (pRX1, pRX2):
            ax2.plot([ptx[0], pr[0]], [ptx[2], pr[2]], [ptx[1], pr[1]], color=col, linestyle=":", linewidth=1.3)
    _style_ax(ax2, f"Phase C: Dual Coherent Probes (cond(H)={cond:.2f}, 2×2 NLMS)")

    fig.suptitle(
        "RM27-SDR openEMS 3D FDTD Venue Geometry @ 433.92 MHz (426×509×190 mm PEC Box + 4 mm Acrylic + 2×4 SMA)",
        fontsize=11.5,
        fontweight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=150)
    plt.close(fig)
    print(f"[3D PNG DONE] -> {png_path}")
    return png_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render static 3D PNG of openEMS venue geometry.")
    ap.add_argument("--out-png", type=Path, default=repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_3d_scene.png")
    args = ap.parse_args(argv)
    render_3d_scene_png(out_png=args.out_png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
