"""Verify STL geometry and render 2D engineering blueprint + 4-panel 3D assembly preview."""

from __future__ import annotations

import math
import os
import struct
import zipfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import numpy as np

# Configure CJK font fallback safely on Windows
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
STL_PATH = os.path.join(OUT_DIR, "LDSDR_5025_TopPlate.stl")
MF3_PATH = os.path.join(OUT_DIR, "LDSDR_5025_TopPlate.3mf")


def read_stl(path: str) -> np.ndarray:
    """Read binary or ASCII STL into shape (N, 3, 3) float64 triangles."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) >= 84:
        tri_count = struct.unpack_from("<I", data, 80)[0]
        if 84 + tri_count * 50 == len(data):
            tris = np.empty((tri_count, 3, 3), dtype=np.float64)
            dt = np.dtype([
                ("n", "<f4", (3,)),
                ("v0", "<f4", (3,)),
                ("v1", "<f4", (3,)),
                ("v2", "<f4", (3,)),
                ("attr", "<u2"),
            ])
            arr = np.frombuffer(data, dtype=dt, count=tri_count, offset=84)
            tris[:, 0, :] = arr["v0"]
            tris[:, 1, :] = arr["v1"]
            tris[:, 2, :] = arr["v2"]
            return tris
    # ASCII fallback
    verts = []
    for line in data.decode("utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s.startswith("vertex "):
            parts = s.split()
            verts.append([float(parts[1]), float(parts[2]), float(parts[3])])
    return np.array(verts, dtype=np.float64).reshape(-1, 3, 3)


def mesh_signed_volume(tris: np.ndarray) -> float:
    v0, v1, v2 = tris[:, 0, :], tris[:, 1, :], tris[:, 2, :]
    return float(np.sum(np.einsum("ij,ij->i", v0, np.cross(v1, v2))) / 6.0)


def shade_triangles(tris: np.ndarray, base_rgb: tuple[float, float, float], light_dir=(0.45, -0.55, 0.72), ambient=0.40):
    v0, v1, v2 = tris[:, 0, :], tris[:, 1, :], tris[:, 2, :]
    n = np.cross(v1 - v0, v2 - v0)
    norm = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.divide(n, np.where(norm == 0, 1.0, norm))
    ld = np.array(light_dir, dtype=np.float64)
    ld /= np.linalg.norm(ld)
    diff = np.clip(np.abs(n @ ld), 0.0, 1.0)
    intensity = np.clip(ambient + (1.0 - ambient) * diff, 0.0, 1.0)
    rgb = np.array(base_rgb)[None, :] * intensity[:, None]
    return np.clip(rgb, 0.0, 1.0)


def draw_stadium(ax, p1, p2, width, **kwargs):
    r = width / 2.0
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    length = math.hypot(dx, dy)
    ang = math.atan2(dy, dx)
    t = np.linspace(0, math.pi, 32)
    # Arc around p2
    a2 = ang - math.pi / 2 + t
    pts2 = np.column_stack([p2[0] + r * np.cos(a2), p2[1] + r * np.sin(a2)])
    # Arc around p1
    a1 = ang + math.pi / 2 + t
    pts1 = np.column_stack([p1[0] + r * np.cos(a1), p1[1] + r * np.sin(a1)])
    poly = np.vstack([pts2, pts1])
    ax.add_patch(patches.Polygon(poly, closed=True, **kwargs))


def render_2d_blueprint(save_path: str) -> None:
    fig, ax = plt.subplots(figsize=(12.5, 8.2), dpi=180)
    fig.patch.set_facecolor("#F8FAFC")
    ax.set_facecolor("#FFFFFF")

    # Board / TopPlate outer outline (100 x 61.8, R=4.064)
    outer = FancyBboxPatch(
        (-50, -30.9), 100.0, 61.8,
        boxstyle="round,pad=0,rounding_size=4.064",
        facecolor="#E2E8F0", edgecolor="#0F172A", linewidth=2.0, zorder=1,
    )
    ax.add_patch(outer)
    # Chamfer inner hint
    inner_chamf = FancyBboxPatch(
        (-49.4, -30.3), 98.8, 60.6,
        boxstyle="round,pad=0,rounding_size=3.464",
        facecolor="none", edgecolor="#64748B", linewidth=0.7, linestyle="-", zorder=2,
    )
    ax.add_patch(inner_chamf)

    # Dashed PCB hardware overlays (underneath top plate)
    overlays = [
        ((-50.0, 11.0), 21.0, 16.0, "#EF4444", "RJ45 (13.5mm)"),
        ((-50.0, -22.0), 7.5, 9.0, "#F97316", "Type-C"),
        ((-50.0, -8.5), 7.5, 9.0, "#F97316", "Type-C"),
        ((-10.0, -6.5), 20.0, 20.0, "#2563EB", "Zynq 散热片\n20×20×6"),
        ((-8.5, -5.0), 17.0, 17.0, "#1D4ED8", ""),
        ((13.0, -7.0), 14.0, 14.0, "#059669", "AD9361\n14×14×6"),
        ((-6.0, -21.0), 12.0, 9.0, "#7C3AED", "DDR3"),
    ]
    for (x0, y0), w, h, col, label in overlays:
        ax.add_patch(patches.Rectangle(
            (x0, y0), w, h,
            facecolor=col, alpha=0.12, edgecolor=col, linestyle="--", linewidth=1.2, zorder=3,
        ))
        if label:
            ax.text(x0 + w / 2, y0 + h / 2, label, color=col, fontsize=7.5,
                    ha="center", va="center", fontweight="bold", zorder=6)

    # 4x SMA connectors (+X edge)
    for sy in (-21.0, -7.0, 7.0, 21.0):
        ax.add_patch(patches.Rectangle((50.0, sy - 3.1), 8.5, 6.2,
                                       facecolor="#F59E0B", alpha=0.35, edgecolor="#B45309", lw=1.0, zorder=2))
    ax.text(56.5, 26.5, "4× SMA\n(TX1/RX1\nRX2/TX2)", fontsize=7.0, color="#B45309", ha="center", va="bottom")

    # 5025 fan outer footprint dashed square
    fan_cx, fan_cy = 5.0, 0.0
    ax.add_patch(patches.Rectangle(
        (fan_cx - 25.0, fan_cy - 25.0), 50.0, 50.0,
        facecolor="none", edgecolor="#0EA5E9", linestyle="-.", linewidth=1.5, zorder=4,
        label="5025 风扇外框 (50×50 mm, X=+5.0)",
    ))

    # Central Ø46.0 mm bore + Ø47.6 chamfer
    ax.add_patch(patches.Circle((fan_cx, fan_cy), 23.8, facecolor="none", edgecolor="#64748B", lw=0.8, zorder=4))
    ax.add_patch(patches.Circle((fan_cx, fan_cy), 23.0, facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.8, zorder=4))

    # 4x M3 corner holes (Ø3.5 mm)
    for sx in (-1, 1):
        for sy in (-1, 1):
            ax.add_patch(patches.Circle((sx * 46.19, sy * 27.09), 1.75,
                                        facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.4, zorder=5))
            # Standoff OD dashed hint
            ax.add_patch(patches.Circle((sx * 46.19, sy * 27.09), 2.75,
                                        facecolor="none", edgecolor="#94A3B8", ls=":", lw=0.9, zorder=4))

    # 4x Diagonal stadium fan slots (pitch 39.6 -> 41.4, W=4.4)
    for sx in (-1, 1):
        for sy in (-1, 1):
            draw_stadium(
                ax,
                (fan_cx + sx * 19.8, fan_cy + sy * 19.8),
                (fan_cx + sx * 20.7, fan_cy + sy * 20.7),
                4.4,
                facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.4, zorder=5,
            )
            # Mark 40.0 and 41.0 reference centers
            ax.plot(fan_cx + sx * 20.0, fan_cy + sy * 20.0, "+", color="#0284C7", ms=6, mew=1.0, zorder=6)
            ax.plot(fan_cx + sx * 20.5, fan_cy + sy * 20.5, "x", color="#DC2626", ms=5, mew=1.0, zorder=6)

    # Left exhaust / LED vents
    for vy in (-12.0, 0.0, 12.0):
        draw_stadium(ax, (-38.0, vy), (-28.0, vy), 4.0,
                     facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.3, zorder=5)

    # Zip-tie slots
    for tx in (-35.5, -29.5):
        draw_stadium(ax, (tx, -24.5), (tx, -21.5), 2.5,
                     facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.3, zorder=5)
    ax.text(-32.5, -27.2, "扎带孔\n(2.5×5.5)", fontsize=6.5, ha="center", va="top", color="#334155")

    # Right exhaust vents
    for vy in (-10.0, 10.0):
        draw_stadium(ax, (36.5, vy - 4.5), (36.5, vy + 4.5), 5.0,
                     facecolor="#FFFFFF", edgecolor="#0F172A", lw=1.3, zorder=5)

    # Orientation arrow (+X SMA side)
    arrow = patches.Polygon([(43.0, -2.0), (43.0, 2.0), (46.2, 0.0)],
                            closed=True, facecolor="#CBD5E1", edgecolor="#0F172A", lw=1.0, zorder=5)
    ax.add_patch(arrow)

    # Centerlines
    ax.axhline(0, color="#94A3B8", ls="--", lw=0.6, zorder=0)
    ax.axvline(0, color="#94A3B8", ls="--", lw=0.6, zorder=0)
    ax.plot([fan_cx, fan_cx], [-26, 26], color="#0EA5E9", ls=":", lw=0.9, zorder=3)

    # Dimension arrows
    def dim_h(x1, x2, y, text, va="bottom"):
        ax.annotate("", xy=(x1, y), xytext=(x2, y),
                    arrowprops=dict(arrowstyle="<->", color="#1E293B", lw=1.0))
        ax.text((x1 + x2) / 2, y + (0.6 if va == "bottom" else -0.6), text,
                ha="center", va=va, fontsize=8.5, fontweight="bold", color="#0F172A",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85))

    def dim_v(y1, y2, x, text):
        ax.annotate("", xy=(x, y1), xytext=(x, y2),
                    arrowprops=dict(arrowstyle="<->", color="#1E293B", lw=1.0))
        ax.text(x - 1.0, (y1 + y2) / 2, text, ha="right", va="center", rotation=90,
                fontsize=8.5, fontweight="bold", color="#0F172A",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85))

    dim_h(-50.0, 50.0, 40.5, "板宽 100.00 mm (R4.064 圆角)")
    dim_h(-46.19, 46.19, 34.0, "M3 孔距 92.38 mm (4× Ø3.5 mm)")
    dim_h(0.0, 5.0, -35.5, "风扇偏置 +5.0 mm", va="top")
    dim_v(-30.9, 30.9, -59.5, "板高 61.80 mm")
    dim_v(-27.09, 27.09, -54.0, "M3 孔距 54.18 mm")

    # Callouts
    ax.annotate("Ø46.0 mm 主风道\n(上下 0.8 mm 倒角)", xy=(5.0 + 16.2, -16.2), xytext=(19.0, -37.2),
                arrowprops=dict(arrowstyle="->", color="#0F172A", lw=0.9),
                fontsize=8.0, ha="center", va="top", color="#0F172A")
    ax.annotate("45° 长圆孔 (宽 4.4 mm)\n兼容孔距 39.6–41.4 mm\n(+为40.0 / ×为41.0)",
                xy=(25.7, 20.7), xytext=(44.5, 34.0),
                arrowprops=dict(arrowstyle="->", color="#0284C7", lw=0.9),
                fontsize=7.3, ha="center", va="bottom", color="#0369A1")
    ax.annotate("最小径向壁厚 2.80 mm", xy=(5.0 + 17.8, 18.0), xytext=(5.0, 27.0),
                arrowprops=dict(arrowstyle="->", color="#475569", lw=0.8),
                fontsize=7.3, ha="center", va="bottom", color="#475569",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85))
    ax.annotate("厚 3.5 mm (PETG 推荐)", xy=(-49.5, -29.0), xytext=(-49.5, -37.5),
                fontsize=8.0, ha="left", va="top", color="#0F172A", fontweight="bold")
    ax.annotate("RJ45 净空 9.0 mm", xy=(-29.0, 19.0), xytext=(-24.5, 27.5),
                arrowprops=dict(arrowstyle="->", color="#DC2626", lw=0.8),
                fontsize=7.0, ha="left", va="bottom", color="#B91C1C")

    ax.set_xlim(-66, 68)
    ax.set_ylim(-44, 46)
    ax.set_aspect("equal")
    ax.set_xlabel("X (mm)   [-X: 网口 / Type-C 侧   |   +X: 4× SMA 射频侧]", fontsize=9.5)
    ax.set_ylabel("Y (mm)", fontsize=9.5)
    ax.set_title("LDSDR (7010_20_rev3.1) + 5025 风扇 3D 打印顶板 — 2D 工程蓝图", fontsize=13, fontweight="bold", pad=12)
    ax.grid(True, linestyle=":", linewidth=0.45, color="#CBD5E1", zorder=0)
    plt.tight_layout()
    fig.savefig(save_path, dpi=180)
    plt.close(fig)


def plot_stl_on_ax(ax, stl_file: str, rgb: tuple[float, float, float], alpha: float = 1.0, edge_alpha: float = 0.0):
    tris = read_stl(stl_file)
    colors = shade_triangles(tris, rgb)
    coll = Poly3DCollection(
        tris,
        facecolors=colors,
        alpha=alpha,
        edgecolor=(0.05, 0.08, 0.12, edge_alpha) if edge_alpha > 0 else "none",
        linewidths=0.15 if edge_alpha > 0 else 0.0,
    )
    ax.add_collection3d(coll)
    return tris


def set_equal_3d(ax, xs, ys, zs):
    mid = [(xs[0] + xs[1]) / 2, (ys[0] + ys[1]) / 2, (zs[0] + zs[1]) / 2]
    span = max(xs[1] - xs[0], ys[1] - ys[0], zs[1] - zs[0]) * 0.56
    ax.set_xlim(mid[0] - span, mid[0] + span)
    ax.set_ylim(mid[1] - span, mid[1] + span)
    ax.set_zlim(mid[2] - span, mid[2] + span)
    ax.set_box_aspect([1, 1, 1])


def render_3d_assembly(save_path: str) -> None:
    fig = plt.figure(figsize=(14.0, 10.5), dpi=160)
    fig.patch.set_facecolor("#F8FAFC")

    # Panel 1: Top Plate Isometric
    ax1 = fig.add_subplot(2, 2, 1, projection="3d")
    plot_stl_on_ax(ax1, STL_PATH, (0.20, 0.55, 0.85), alpha=1.0, edge_alpha=0.0)
    set_equal_3d(ax1, (-52, 52), (-33, 33), (-1, 5))
    ax1.view_init(elev=36, azim=-52)
    ax1.set_title("① 顶板等轴测视图（正面朝上 / +X 为 SMA 侧）", fontsize=10.5, fontweight="bold")
    ax1.set_xlabel("X (mm)"); ax1.set_ylabel("Y (mm)"); ax1.set_zlabel("Z (mm)")

    # Panel 2: Top Plate Bottom View
    ax2 = fig.add_subplot(2, 2, 2, projection="3d")
    plot_stl_on_ax(ax2, STL_PATH, (0.16, 0.64, 0.58), alpha=1.0, edge_alpha=0.0)
    set_equal_3d(ax2, (-52, 52), (-33, 33), (-1, 5))
    ax2.view_init(elev=-32, azim=-125)
    ax2.set_title("② 顶板底面视图（完全平整，免支撑打印）", fontsize=10.5, fontweight="bold", pad=16)
    ax2.set_xlabel("X (mm)"); ax2.set_ylabel("Y (mm)"); ax2.set_zlabel("Z (mm)")

    # Panel 3: Full Reference Assembly Isometric
    ax3 = fig.add_subplot(2, 2, 3, projection="3d")
    asm_palette = [
        ("PCB", (0.10, 0.42, 0.25), 1.0, 0.0),
        ("RJ45", (0.76, 0.78, 0.80), 1.0, 0.0),
        ("USB_TypeC", (0.72, 0.74, 0.76), 1.0, 0.0),
        ("Zynq7010", (0.15, 0.16, 0.18), 1.0, 0.0),
        ("AD9361", (0.15, 0.16, 0.18), 1.0, 0.0),
        ("DDR3", (0.15, 0.16, 0.18), 1.0, 0.0),
        ("HS_Zynq", (0.78, 0.48, 0.22), 1.0, 0.0),
        ("HS_AD9361", (0.78, 0.48, 0.22), 1.0, 0.0),
        ("SMA_x4", (0.85, 0.68, 0.18), 1.0, 0.0),
        ("Standoffs_M3x20", (0.82, 0.65, 0.20), 1.0, 0.0),
        ("TopPlate", (0.18, 0.54, 0.86), 0.94, 0.0),
        ("Fan_5025", (0.24, 0.26, 0.30), 0.52, 0.0),
    ]
    for name, rgb, alpha, ea in asm_palette:
        p = os.path.join(OUT_DIR, f"asm_{name}.stl")
        if os.path.exists(p):
            plot_stl_on_ax(ax3, p, rgb, alpha=alpha, edge_alpha=ea)
    set_equal_3d(ax3, (-54, 60), (-34, 34), (0, 52))
    ax3.view_init(elev=25, azim=-48)
    ax3.set_title("③ 完整参考装配体（20mm 铜柱 + 顶板 + 5025 风扇）", fontsize=10.5, fontweight="bold")
    ax3.set_xlabel("X (mm)"); ax3.set_ylabel("Y (mm)"); ax3.set_zlabel("Z (mm)")

    # Panel 4: Side Elevation Cross-Section (X-Z Plane)
    ax4 = fig.add_subplot(2, 2, 4)
    ax4.set_facecolor("#FFFFFF")
    # PCB
    ax4.add_patch(patches.Rectangle((-50, 0.0), 100.0, 1.6, fc="#15803D", ec="#0F172A", lw=1.0, label="PCB (1.6 mm)"))
    # RJ45
    ax4.add_patch(patches.Rectangle((-50, 1.6), 21.0, 13.5, fc="#CBD5E1", ec="#334155", lw=1.0, label="RJ45 (13.5 mm)"))
    # Zynq + HS
    ax4.add_patch(patches.Rectangle((-8.5, 1.6), 17.0, 2.0, fc="#1E293B", ec="#0F172A", lw=0.8))
    ax4.add_patch(patches.Rectangle((-10.0, 3.6), 20.0, 6.0, fc="#D97706", ec="#78350F", lw=0.9, label="散热片 (6 mm)"))
    # AD9361 + HS
    ax4.add_patch(patches.Rectangle((15.0, 1.6), 10.0, 2.0, fc="#1E293B", ec="#0F172A", lw=0.8))
    ax4.add_patch(patches.Rectangle((13.0, 3.6), 14.0, 6.0, fc="#D97706", ec="#78350F", lw=0.9))
    # SMA
    ax4.add_patch(patches.Rectangle((43.0, 1.6), 15.5, 6.2, fc="#EAB308", ec="#854D0E", lw=0.9, label="SMA ×4"))
    # Standoffs
    for sx in (-46.19, 46.19):
        ax4.add_patch(patches.Rectangle((sx - 2.75, 1.6), 5.5, 20.0, fc="#F59E0B", alpha=0.75, ec="#78350F", lw=0.8))
    # TopPlate
    ax4.add_patch(patches.Rectangle((-50, 21.6), 100.0, 3.5, fc="#3B82F6", ec="#1E3A8A", lw=1.2, label="顶板 (3.5 mm)"))
    # Bore gap hint on TopPlate
    ax4.add_patch(patches.Rectangle((-18, 21.6), 46.0, 3.5, fc="#FFFFFF", ec="#1E3A8A", ls="--", lw=0.8))
    # 5025 fan
    ax4.add_patch(patches.Rectangle((-20.0, 25.1), 50.0, 25.0, fc="#334155", alpha=0.85, ec="#0F172A", lw=1.2, label="5025 风扇 (25 mm)"))
    ax4.annotate("↓ 下吹风道", xy=(5.0, 11.5), xytext=(5.0, 20.0),
                 arrowprops=dict(arrowstyle="->", color="#0284C7", lw=2.2),
                 ha="center", va="bottom", fontsize=9, fontweight="bold", color="#0369A1")

    # Height callouts
    def vdim(x, z1, z2, txt, ha="left", col="#0F172A"):
        ax4.annotate("", xy=(x, z1), xytext=(x, z2), arrowprops=dict(arrowstyle="<->", color=col, lw=0.95))
        ax4.text(x + (1.2 if ha == "left" else -1.2), (z1 + z2) / 2, txt,
                 ha=ha, va="center", fontsize=7.6, color=col, fontweight="bold")

    vdim(61.5, 0.0, 50.1, "总高 50.1 mm\n(换15mm铜柱\n约 45.1 mm)")
    vdim(-55.5, 1.6, 21.6, "铜柱\n20.0 mm", ha="right")
    vdim(-39.0, 15.1, 21.6, "6.5 mm", ha="left", col="#DC2626")
    vdim(20.0, 9.6, 21.6, "12.0 mm", ha="left", col="#059669")

    ax4.set_xlim(-68, 86)
    ax4.set_ylim(-3, 58)
    ax4.set_aspect("equal")
    ax4.set_xlabel("X (mm)")
    ax4.set_ylabel("Z (mm)")
    ax4.set_title("④ X-Z 侧视堆叠与净空校核（零干涉）", fontsize=10.5, fontweight="bold")
    ax4.grid(True, ls=":", lw=0.45, color="#CBD5E1")
    ax4.legend(loc="upper left", fontsize=7.2, ncol=2, framealpha=0.92)

    fig.suptitle("LDSDR (XC7Z010 + AD9361) 5025 主动散热顶板 — 3D 装配与堆叠校验", fontsize=13.5, fontweight="bold")
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(save_path, dpi=160)
    plt.close(fig)


def main() -> None:
    tris = read_stl(STL_PATH)
    pts = tris.reshape(-1, 3)
    mn, mx = pts.min(axis=0), pts.max(axis=0)
    dims = mx - mn
    vol_mm3 = abs(mesh_signed_volume(tris))
    vol_cm3 = vol_mm3 / 1000.0
    petg_g = vol_cm3 * 1.27

    print("=== STL & 3MF VERIFICATION ===")
    print(f"STL triangles : {len(tris)}")
    print(f"BBox X        : [{mn[0]:.3f}, {mx[0]:.3f}] -> {dims[0]:.3f} mm")
    print(f"BBox Y        : [{mn[1]:.3f}, {mx[1]:.3f}] -> {dims[1]:.3f} mm")
    print(f"BBox Z        : [{mn[2]:.3f}, {mx[2]:.3f}] -> {dims[2]:.3f} mm")
    print(f"Volume        : {vol_cm3:.2f} cm^3 ({vol_mm3:.1f} mm^3)")
    print(f"Est. PETG mass: {petg_g:.1f} g (100% solid equiv; ~{petg_g*0.65:.1f} g @ 4 walls / 30% infill)")
    assert zipfile.is_zipfile(MF3_PATH), "3MF is not a valid ZIP/OPC package!"
    with zipfile.ZipFile(MF3_PATH) as zf:
        print(f"3MF entries   : {zf.namelist()}")

    bp_path = os.path.join(OUT_DIR, "plate_2d_blueprint.png")
    pv_path = os.path.join(OUT_DIR, "assembly_3d_preview.png")
    render_2d_blueprint(bp_path)
    render_3d_assembly(pv_path)
    print(f"Rendered: {bp_path} ({os.path.getsize(bp_path)/1024:.1f} KB)")
    print(f"Rendered: {pv_path} ({os.path.getsize(pv_path)/1024:.1f} KB)")


if __name__ == "__main__":
    main()
