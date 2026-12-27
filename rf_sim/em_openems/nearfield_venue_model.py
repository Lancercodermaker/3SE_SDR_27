"""Full-wave 3D FDTD near-field S-parameter model of the RM26/27 venue using openEMS/CSXCAD.

Models:
1. Venue Yagi Baseline:
   - Official black metal TX box (426 x 509 x 190 mm, PEC)
   - Front acrylic window (eps_r = 2.6, 4 mm thick)
   - 2 groups x 4 vertical polarized SMA stub elements (A-B spacing 93 mm)
   - 6-element vertically polarized RX Yagi centered at RX=(633, 211, 516) mm
     (A->RX = 178 mm ~0.26 lambda, B->RX = 217 mm ~0.31 lambda)
2. Dual Coherent Near-Field Probe Array (for Phase C 2x2 NLMS/MVDR ANC validation):
   - Extracts complex 2x2 near-field transfer matrix H = [[S_RX1,A, S_RX1,B], [S_RX2,A, S_RX2,B]]

All temporary FDTD dumps go strictly to /tmp/openems_run_rm27 (never inside repo).
Zero hardcoded Windows drive letters.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from rf_sim.em_openems.analytical_ref import compute_analytical_nearfield_summary, load_venue_profile
from rm27_sdr.paths import configs_dir, repo_root

OPENEMS_ROOT = Path.home() / ".local" / "openEMS"
OPENEMS_PYTHON = OPENEMS_ROOT / "venv" / "bin" / "python"
OPENEMS_LIB = OPENEMS_ROOT / "lib"


def _has_openems_direct() -> bool:
    try:
        import CSXCAD  # noqa: F401
        import openEMS  # noqa: F401

        return True
    except ImportError:
        return False


def _complex_to_pair(val: complex) -> list[float]:
    return [float(np.real(val)), float(np.imag(val))]


def _db20(arr: np.ndarray) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(np.abs(arr), 1e-12))


def _build_and_run_fdtd(
    *,
    sim_dir: Path,
    profile: dict[str, Any],
    mode: str,  # "yagi" or "dual_probe"
    excite_port: int,  # 1 (Group A) or 2 (Group B)
    freqs_hz: np.ndarray,
    nr_ts: int = 22000,
    end_criteria: float = 1e-4,
) -> dict[str, np.ndarray]:
    from CSXCAD import ContinuousStructure
    from openEMS import openEMS
    from openEMS.physical_constants import EPS0

    if sim_dir.exists():
        shutil.rmtree(sim_dir)
    sim_dir.mkdir(parents=True, exist_ok=True)

    f0 = 434.0e6
    fc = 120.0e6
    unit = 1e-3  # mm

    fdtd = openEMS(NrTS=int(nr_ts), EndCriteria=float(end_criteria))
    fdtd.SetGaussExcite(f0, fc)
    fdtd.SetBoundaryCond(["PML_8", "PML_8", "PML_8", "PML_8", "PML_8", "PML_8"])

    csx = ContinuousStructure()
    fdtd.SetCSX(csx)
    mesh = csx.GetGrid()
    mesh.SetDeltaUnit(unit)

    # Shift coordinates relative to Group A = (0, 65, 0) mm for clean compact FDTD box
    # Note: In venue profile, Y is vertical UP, X is along boom, Z is toward stairs/RX.
    # Here we map venue (X, Y, Z) -> FDTD (x, z_up, y) or keep (x, y_up, z) directly.
    pos_a_raw = np.asarray(profile["tx_antennas"]["group_a_mm"], dtype=np.float64)
    pos_b_raw = np.asarray(profile["tx_antennas"]["group_b_mm"], dtype=np.float64)
    pos_rx_raw = np.asarray(profile["rx_antenna"]["position_mm"], dtype=np.float64)
    origin = np.array([pos_a_raw[0], 0.0, pos_a_raw[2]], dtype=np.float64)

    pA = pos_a_raw - origin  # (0, 65, 0)
    pB = pos_b_raw - origin  # (93, 65, 0)
    pRX = pos_rx_raw - origin  # (-36, 211, 96)

    # 1) Official black metal TX box (426 x 509 x 190 mm, PEC), recessed behind/below window
    # Place metal chassis so antennas sit cleanly outside/above the metallic floor (25 mm clearance)
    box_w = float(profile["tx_box_mm"]["width_x"])  # 426 mm
    box_d = float(profile["tx_box_mm"]["depth_z"])  # 509 mm
    box_h = float(profile["tx_box_mm"]["height_y"])  # 190 mm
    metal = csx.AddMetal("tx_metal_box")
    # Horizontal ground plate & rear enclosure wall (open toward acrylic window at z = +20 mm)
    box_x0 = -166.0
    box_x1 = box_x0 + box_w
    box_y0 = -box_h
    box_y1 = -12.0  # 12 mm standoff beneath port feeds so stubs don't short the PEC floor
    box_z0 = -box_d + 40.0
    box_z1 = 25.0
    metal.AddBox([box_x0, box_y0, box_z0], [box_x1, box_y1, box_z1], priority=5)
    # Side & back shielding flange
    metal.AddBox([box_x0, box_y1, box_z0], [box_x1, 140.0, box_z0 + 18.0], priority=5)

    # 2) Acrylic front window (eps_r = 2.6, 4 mm thick) between TX stubs (z=0) and RX (z=96)
    acrylic = csx.AddMaterial("acrylic_window", epsilon=2.6, kappa=1e-4)
    acrylic.AddBox([-150.0, 0.0, 34.0], [240.0, 210.0, 38.0], priority=4)

    # 3) 2 x 4 vertical SMA stub antennas (Group A & Group B, 45 mm vertical half-wave-ish stubs)
    # Active element at group center (pA, pB), surrounding 3 passive stubs per group spaced along X/Z
    stub_half_len = 80.0  # 160 mm total vertical dipole (~0.23 lambda each arm, near 434 MHz resonance!)
    feed_gap = 12.0
    stubs_metal = csx.AddMetal("tx_sma_stubs")
    for group_center, active_name in ((pA, "A"), (pB, "B")):
        # Passive 3 companion stubs offset behind/side inside acrylic window
        for dx, dz in ((-22.0, -28.0), (0.0, -28.0), (22.0, -28.0)):
            sx = group_center[0] + dx
            sz = group_center[2] + dz
            stubs_metal.AddBox(
                [sx - 2.0, group_center[1] - stub_half_len, sz - 2.0],
                [sx + 2.0, group_center[1] + stub_half_len, sz + 2.0],
                priority=8,
            )
        # Active dipole upper & lower arms (feed gap centered at group_center[1])
        ax, ay, az = float(group_center[0]), float(group_center[1]), float(group_center[2])
        stubs_metal.AddBox(
            [ax - 2.0, ay + feed_gap / 2.0, az - 2.0],
            [ax + 2.0, ay + stub_half_len, az + 2.0],
            priority=8,
        )
        stubs_metal.AddBox(
            [ax - 2.0, ay - stub_half_len, az - 2.0],
            [ax + 2.0, ay - feed_gap / 2.0, az + 2.0],
            priority=8,
        )

    ports: dict[str, Any] = {}
    z_ref = 50.0
    # Port 1: TX Group A
    ports["tx_a"] = fdtd.AddLumpedPort(
        1,
        z_ref,
        [float(pA[0]) - 2.0, float(pA[1]) - feed_gap / 2.0, float(pA[2]) - 2.0],
        [float(pA[0]) + 2.0, float(pA[1]) + feed_gap / 2.0, float(pA[2]) + 2.0],
        "y",
        1.0 if excite_port == 1 else 0.0,
        priority=10,
        edges2grid="all",
    )
    # Port 2: TX Group B
    ports["tx_b"] = fdtd.AddLumpedPort(
        2,
        z_ref,
        [float(pB[0]) - 2.0, float(pB[1]) - feed_gap / 2.0, float(pB[2]) - 2.0],
        [float(pB[0]) + 2.0, float(pB[1]) + feed_gap / 2.0, float(pB[2]) + 2.0],
        "y",
        1.0 if excite_port == 2 else 0.0,
        priority=10,
        edges2grid="all",
    )

    # 4) RX antenna configuration
    rx_metal = csx.AddMetal("rx_elements")
    if mode == "yagi":
        # 6-element vertically polarized Yagi centered around pRX, boom along +X
        rx_x, rx_y, rx_z = float(pRX[0]), float(pRX[1]), float(pRX[2])
        # Driven dipole at pRX
        rx_metal.AddBox([rx_x - 2.0, rx_y + feed_gap / 2.0, rx_z - 2.0], [rx_x + 2.0, rx_y + 150.0, rx_z + 2.0], priority=8)
        rx_metal.AddBox([rx_x - 2.0, rx_y - 150.0, rx_z - 2.0], [rx_x + 2.0, rx_y - feed_gap / 2.0, rx_z + 2.0], priority=8)
        ports["rx1"] = fdtd.AddLumpedPort(
            3,
            z_ref,
            [rx_x - 2.0, rx_y - feed_gap / 2.0, rx_z - 2.0],
            [rx_x + 2.0, rx_y + feed_gap / 2.0, rx_z + 2.0],
            "y",
            0.0,
            priority=10,
            edges2grid="all",
        )
        # Reflector + 4 directors along X-axis boom (compact 433 MHz Yagi geometry)
        for ex_off, half_len in ((-90.0, 165.0), (85.0, 140.0), (170.0, 134.0), (260.0, 128.0), (355.0, 124.0)):
            ex = rx_x + ex_off
            rx_metal.AddBox([ex - 2.0, rx_y - half_len, rx_z - 2.0], [ex + 2.0, rx_y + half_len, rx_z + 2.0], priority=8)
        # Aluminum boom bar offset slightly below feed
        rx_metal.AddBox([rx_x - 100.0, rx_y - 2.0, rx_z + 18.0], [rx_x + 365.0, rx_y + 2.0, rx_z + 22.0], priority=7)
    else:
        # Dual coherent near-field probes (RX1 at pRX, RX2 shifted +95 mm laterally along X)
        pRX1 = np.array([float(pRX[0]), float(pRX[1]), float(pRX[2])])
        pRX2 = np.array([float(pRX[0]) + 95.0, float(pRX[1]), float(pRX[2])])
        for idx, (pname, pr) in enumerate((("rx1", pRX1), ("rx2", pRX2)), start=3):
            rx_x, rx_y, rx_z = float(pr[0]), float(pr[1]), float(pr[2])
            rx_metal.AddBox([rx_x - 2.0, rx_y + feed_gap / 2.0, rx_z - 2.0], [rx_x + 2.0, rx_y + 80.0, rx_z + 2.0], priority=8)
            rx_metal.AddBox([rx_x - 2.0, rx_y - 80.0, rx_z - 2.0], [rx_x + 2.0, rx_y - feed_gap / 2.0, rx_z + 2.0], priority=8)
            ports[pname] = fdtd.AddLumpedPort(
                idx,
                z_ref,
                [rx_x - 2.0, rx_y - feed_gap / 2.0, rx_z - 2.0],
                [rx_x + 2.0, rx_y + feed_gap / 2.0, rx_z + 2.0],
                "y",
                0.0,
                priority=10,
                edges2grid="all",
            )

    # 5) Graded rectilinear mesh (~16 mm inner, ~36 mm outer, >=220 mm air pad to PML)
    mesh.AddLine("x", [-420.0, box_x0, -100.0, -36.0, 0.0, 46.0, 93.0, 150.0, box_x1, 480.0])
    mesh.AddLine("y", [-380.0, box_y0, -12.0, 0.0, 65.0, 145.0, 211.0, 360.0, 560.0])
    mesh.AddLine("z", [-680.0, box_z0, -28.0, 0.0, 34.0, 38.0, 96.0, 320.0])
    mesh.SmoothMeshLines("x", 28.0, 1.35)
    mesh.SmoothMeshLines("y", 28.0, 1.35)
    mesh.SmoothMeshLines("z", 28.0, 1.35)

    fdtd.Run(str(sim_dir), verbose=0, cleanup=True)

    # Extract complex S-parameters referenced to excited port
    exc_key = "tx_a" if excite_port == 1 else "tx_b"
    exc_port = ports[exc_key]
    exc_port.CalcPort(str(sim_dir), freqs_hz)
    uf_inc = exc_port.uf_inc
    uf_ref = exc_port.uf_ref
    out: dict[str, np.ndarray] = {}
    out[f"s_{exc_key}_{exc_key}"] = uf_ref / np.where(np.abs(uf_inc) > 1e-18, uf_inc, 1e-18)

    for pname, port_obj in ports.items():
        if pname == exc_key:
            continue
        port_obj.CalcPort(str(sim_dir), freqs_hz)
        # Note: openEMS port.uf_ref is outgoing wave on passive matched load port
        out[f"s_{pname}_{exc_key}"] = port_obj.uf_ref / np.where(np.abs(uf_inc) > 1e-18, uf_inc, 1e-18)

    return out


def _save_plot(report: dict[str, Any], out_png: Path) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    freqs_mhz = np.asarray(report["freqs_hz"], dtype=np.float64) / 1e6

    def _c(key: str) -> np.ndarray:
        pairs = np.asarray(report["yagi_s_params"][key], dtype=np.float64)
        return pairs[:, 0] + 1j * pairs[:, 1]

    s11 = _c("s_tx_a_tx_a")
    s22 = _c("s_tx_b_tx_b")
    s_ab = _c("s_tx_b_tx_a")
    s_arx = _c("s_rx1_tx_a")
    s_brx = _c("s_rx1_tx_b")

    fig, axes = plt.subplots(2, 1, figsize=(10.5, 7.2))
    ax0 = axes[0]
    ax0.plot(freqs_mhz, _db20(s11), label="|S_AA| (Return Loss A)", linewidth=1.4)
    ax0.plot(freqs_mhz, _db20(s22), label="|S_BB| (Return Loss B)", linewidth=1.4, linestyle="--")
    ax0.plot(freqs_mhz, _db20(s_ab), label="|S_BA| (A-B Mutual Coupling, 93 mm)", linewidth=1.4)
    ax0.plot(freqs_mhz, _db20(s_arx), label="|S_RX,A| (A->Yagi, 178 mm ~0.26λ)", linewidth=1.8)
    ax0.plot(freqs_mhz, _db20(s_brx), label="|S_RX,B| (B->Yagi, 217 mm ~0.31λ)", linewidth=1.8)
    ax0.set_title("openEMS 3D FDTD Near-Field S-Parameters (426x509x190 mm Metal Box + 2x4 SMA + 6-Elem Yagi)")
    ax0.set_xlabel("Frequency (MHz)")
    ax0.set_ylabel("Magnitude (dB)")
    ax0.grid(True, alpha=0.3)
    ax0.legend(fontsize=8, ncol=2)

    ax1 = axes[1]
    dp = report["dual_probe_s_params"]
    for key, label in (
        ("s_rx1_tx_a", "RX1 <- A"),
        ("s_rx1_tx_b", "RX1 <- B"),
        ("s_rx2_tx_a", "RX2 <- A"),
        ("s_rx2_tx_b", "RX2 <- B"),
    ):
        arr = np.asarray(dp[key], dtype=np.float64)
        c = arr[:, 0] + 1j * arr[:, 1]
        ax1.plot(freqs_mhz, _db20(c), label=f"{label} (dB)", linewidth=1.5)
    cond_val = report["dual_probe_anc_metrics"]["condition_number_434mhz"]
    ax1.set_title(
        f"Dual Coherent Near-Field Probes (Phase C 2x2 ANC H-Matrix, cond@433.92MHz = {cond_val:.2f})"
    )
    ax1.set_xlabel("Frequency (MHz)")
    ax1.set_ylabel("Magnitude (dB)")
    ax1.grid(True, alpha=0.3)
    ax1.legend(fontsize=8, ncol=2)

    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


def run_openems_venue_study(
    *,
    profile_path: Path | None = None,
    out_json: Path | None = None,
    out_png: Path | None = None,
    work_root: Path = Path("/tmp/openems_run_rm27"),
    nr_ts: int = 22000,
) -> dict[str, Any]:
    """Run full-wave openEMS study (automatically delegating to openEMS venv if needed)."""
    prof_path = profile_path or (configs_dir() / "sim_profiles" / "venue_nearfield_2026.yaml")
    json_path = out_json or (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json")
    png_path = out_png or (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.png")

    if not _has_openems_direct():
        if not OPENEMS_PYTHON.is_file():
            raise RuntimeError(
                f"openEMS Python venv not found at {OPENEMS_PYTHON}. Build openEMS first."
            )
        env = dict(os.environ)
        prev_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = f"{OPENEMS_LIB}:{prev_ld}" if prev_ld else str(OPENEMS_LIB)
        env["PYTHONPATH"] = f"{repo_root() / 'src'}:{repo_root()}"
        cmd = [
            str(OPENEMS_PYTHON),
            "-m",
            "rf_sim.em_openems.nearfield_venue_model",
            "--profile",
            str(prof_path),
            "--out-json",
            str(json_path),
            "--out-png",
            str(png_path),
            "--work-root",
            str(work_root),
            "--nr-ts",
            str(nr_ts),
        ]
        subprocess.run(cmd, env=env, check=True)
        return json.loads(json_path.read_text(encoding="utf-8"))

    profile = load_venue_profile(prof_path)
    analytical = compute_analytical_nearfield_summary(profile)
    freqs_hz = np.linspace(425.0e6, 445.0e6, 41)
    idx_434 = int(np.argmin(np.abs(freqs_hz - 433.92e6)))

    print("[openEMS] Run 1/4: Yagi venue, excite TX Group A...")
    yagi_a = _build_and_run_fdtd(sim_dir=work_root / "yagi_a", profile=profile, mode="yagi", excite_port=1, freqs_hz=freqs_hz, nr_ts=nr_ts)
    print("[openEMS] Run 2/4: Yagi venue, excite TX Group B...")
    yagi_b = _build_and_run_fdtd(sim_dir=work_root / "yagi_b", profile=profile, mode="yagi", excite_port=2, freqs_hz=freqs_hz, nr_ts=nr_ts)
    print("[openEMS] Run 3/4: Dual-probe Phase C, excite TX Group A...")
    dp_a = _build_and_run_fdtd(sim_dir=work_root / "dp_a", profile=profile, mode="dual_probe", excite_port=1, freqs_hz=freqs_hz, nr_ts=nr_ts)
    print("[openEMS] Run 4/4: Dual-probe Phase C, excite TX Group B...")
    dp_b = _build_and_run_fdtd(sim_dir=work_root / "dp_b", profile=profile, mode="dual_probe", excite_port=2, freqs_hz=freqs_hz, nr_ts=nr_ts)

    yagi_all = {**yagi_a, **yagi_b}
    dp_all = {**dp_a, **dp_b}

    h_mat = np.array(
        [
            [dp_all["s_rx1_tx_a"][idx_434], dp_all["s_rx1_tx_b"][idx_434]],
            [dp_all["s_rx2_tx_a"][idx_434], dp_all["s_rx2_tx_b"][idx_434]],
        ],
        dtype=np.complex128,
    )
    sv = np.linalg.svd(h_mat, compute_uv=False)
    cond = float(sv[0] / max(sv[-1], 1e-12))

    s_rx_a_434 = complex(yagi_all["s_rx1_tx_a"][idx_434])
    s_rx_b_434 = complex(yagi_all["s_rx1_tx_b"][idx_434])
    s_ba_434 = complex(yagi_all["s_tx_b_tx_a"][idx_434])

    report: dict[str, Any] = {
        "profile_id": profile["profile_id"],
        "solver": "openEMS_FDTD_3D_PML8",
        "nr_ts": int(nr_ts),
        "freqs_hz": [float(f) for f in freqs_hz],
        "freq_ref_hz": float(freqs_hz[idx_434]),
        "analytical_ref": analytical,
        "yagi_summary_434mhz": {
            "s_aa_db": float(20.0 * math.log10(max(abs(yagi_all["s_tx_a_tx_a"][idx_434]), 1e-12))),
            "s_bb_db": float(20.0 * math.log10(max(abs(yagi_all["s_tx_b_tx_b"][idx_434]), 1e-12))),
            "s_ba_db": float(20.0 * math.log10(max(abs(s_ba_434), 1e-12))),
            "s_rx_a_db": float(20.0 * math.log10(max(abs(s_rx_a_434), 1e-12))),
            "s_rx_b_db": float(20.0 * math.log10(max(abs(s_rx_b_434), 1e-12))),
            "s_rx_a_phase_deg": float(np.degrees(np.angle(s_rx_a_434))),
            "s_rx_b_phase_deg": float(np.degrees(np.angle(s_rx_b_434))),
            "a_minus_b_db": float(
                20.0 * math.log10(max(abs(s_rx_a_434), 1e-12) / max(abs(s_rx_b_434), 1e-12))
            ),
            "max_abs_s": float(max(np.max(np.abs(v)) for v in yagi_all.values())),
        },
        "dual_probe_anc_metrics": {
            "h_matrix_434mhz_re_im": [
                [_complex_to_pair(h_mat[0, 0]), _complex_to_pair(h_mat[0, 1])],
                [_complex_to_pair(h_mat[1, 0]), _complex_to_pair(h_mat[1, 1])],
            ],
            "singular_values": [float(sv[0]), float(sv[1])],
            "condition_number_434mhz": cond,
            "max_abs_s": float(max(np.max(np.abs(v)) for v in dp_all.values())),
        },
        "yagi_s_params": {k: [_complex_to_pair(z) for z in v] for k, v in yagi_all.items()},
        "dual_probe_s_params": {k: [_complex_to_pair(z) for z in v] for k, v in dp_all.items()},
    }

    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    _save_plot(report, png_path)
    print(
        f"[openEMS DONE] |S_RX,A|={report['yagi_summary_434mhz']['s_rx_a_db']:.2f} dB, "
        f"|S_RX,B|={report['yagi_summary_434mhz']['s_rx_b_db']:.2f} dB, "
        f"|S_BA|={report['yagi_summary_434mhz']['s_ba_db']:.2f} dB, "
        f"cond(H)={cond:.2f} -> {json_path}"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run openEMS 433 MHz venue near-field simulation (Gate M3).")
    ap.add_argument("--profile", type=Path, default=configs_dir() / "sim_profiles" / "venue_nearfield_2026.yaml")
    ap.add_argument("--out-json", type=Path, default=repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json")
    ap.add_argument("--out-png", type=Path, default=repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.png")
    ap.add_argument("--work-root", type=Path, default=Path("/tmp/openems_run_rm27"))
    ap.add_argument("--nr-ts", type=int, default=22000)
    args = ap.parse_args(argv)
    run_openems_venue_study(
        profile_path=args.profile,
        out_json=args.out_json,
        out_png=args.out_png,
        work_root=args.work_root,
        nr_ts=args.nr_ts,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
