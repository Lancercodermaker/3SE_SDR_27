"""Parametric build123d (OpenCASCADE 8.0) build script for LDSDR (7010_20_rev3.1) + 5025 fan top plate.

Run with:
    E:\\Tools\\cad_venv\\Scripts\\python.exe E:\\SDR27\\RM27-SDR\\hw_cooling\\generate_ldsdr_5025_plate.py

Outputs (in hw_cooling/output/):
    - LDSDR_5025_TopPlate.step       (AP214 BREP — opens natively in SolidWorks 2025 & FreeCAD)
    - LDSDR_5025_TopPlate.stl        (fine watertight mesh)
    - LDSDR_5025_TopPlate.3mf        (valid OPC 3MF in millimeter units for Bambu/Orca/Prusa)
    - LDSDR_5025_Assembly_Ref.step   (full hardware stack clearance reference assembly)
    - asm_*.stl                      (component meshes for preview rendering)
"""

from __future__ import annotations

import math
import os
import struct
import zipfile
from xml.sax.saxutils import escape

import numpy as np
from build123d import (
    Align,
    Box,
    Compound,
    Cone,
    Cylinder,
    Location,
    Locations,
    Plane,
    Polygon,
    RectangleRounded,
    Rot,
    SlotCenterToCenter,
    SlotOverall,
    export_step,
    export_stl,
    extrude,
    loft,
)

# ---------------------------------------------------------------------------
# Parametric Dimensions (all in millimeters, derived from 板框层.dxf & photos)
# ---------------------------------------------------------------------------
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
os.makedirs(OUT_DIR, exist_ok=True)

# Board outline (exact from 板框层.dxf: X=[-41.4275, 58.5725], Y=[-32.0041, 29.7968])
BOARD_W = 100.00
BOARD_H = 61.80
CORNER_R = 4.064
PCB_THICKNESS = 1.60

# Board M3 mounting holes (exact DXF pitch: 92.38 x 54.18 mm)
M3_PITCH_X = 92.38
M3_PITCH_Y = 54.18
M3_CLEAR_D = 3.50          # FDM clearance for M3 screw
STANDOFF_OD = 5.50
STANDOFF_H = 20.00         # clears 13.5 mm RJ45 + 6 mm heatsink with generous gap

# Top plate
PLATE_T = 3.50             # rigid thickness for heavier ~45-55 g 5025 fan
PLATE_CHAMFER = 0.60       # outer top & bottom edge bevel

# 5025 Fan (Taobao drawing: 50.0±0.5, pitch 40.0±0.3 drawing / 41.0 table, 4-Ø4.4±0.2)
FAN_SIZE = 50.00
FAN_H = 25.00
FAN_CX = 5.00              # shifted +5 mm toward SMA side to clear RJ45 & cover Zynq+AD9361
FAN_CY = 0.00
FAN_BORE_D = 46.00
FAN_BORE_CHAMFER = 0.80
FAN_PITCH_MIN = 39.60      # covers 40.0±0.3 mm lower bound
FAN_PITCH_MAX = 41.40      # covers 41.0 mm table spec + tolerance
FAN_SLOT_W = 4.40          # M4 clearance (also works with M3 + washer)

# Left vents (-X: RJ45/PHY/USB exhaust + green LED window)
LEFT_VENT_X = -33.00
LEFT_VENT_YS = (-12.00, 0.00, 12.00)
LEFT_VENT_L = 14.00
LEFT_VENT_W = 4.00

# Left-bottom cable zip-tie slots (route fan wire away from right-side SMA RF ports)
TIE_XS = (-35.50, -29.50)
TIE_Y = -23.00
TIE_L = 2.50               # along X
TIE_W = 5.50               # along Y

# Right vents (+X: exhaust between fan and right M3 holes)
RIGHT_VENT_X = 36.50
RIGHT_VENT_YS = (-10.00, 10.00)
RIGHT_VENT_W = 5.00        # along X
RIGHT_VENT_L = 14.00       # along Y

# Top-face orientation arrow (recessed 0.4 mm, points +X toward SMA side)
ARROW_DEPTH = 0.40
ARROW_PTS = [(43.0, -2.0), (43.0, 2.0), (46.2, 0.0)]

# Reference assembly hardware footprints (for clearance verification & preview)
RJ45_BOX = (-50.0, 11.0, 21.0, 16.0, 13.5)       # x0, y0, dx, dy, dz
ZYNQ_IC = (-8.5, -5.0, 17.0, 17.0, 2.0)
ZYNQ_HS = (-10.0, -6.5, 20.0, 20.0, 6.0)
AD9361_IC = (15.0, -5.0, 10.0, 10.0, 2.0)
AD9361_HS = (13.0, -7.0, 14.0, 14.0, 6.0)
DDR3_IC = (-6.0, -21.0, 12.0, 9.0, 1.3)
SMA_YS = (-21.0, -7.0, 7.0, 21.0)
USB_BOXES = [(-50.0, -22.0, 7.5, 9.0, 3.3), (-50.0, -8.5, 7.5, 9.0, 3.3)]


def make_beveled_rounded_plate(w: float, h: float, r: float, thickness: float, z0: float = 0.0, chamfer: float = 0.0):
    """Build a rounded-rectangle plate with guaranteed robust top/bottom chamfers."""
    if chamfer <= 0.0:
        f = Plane.XY.offset(z0) * RectangleRounded(w, h, r)
        return extrude(f, amount=thickness)

    w_in = w - 2.0 * chamfer
    h_in = h - 2.0 * chamfer
    r_in = max(r - chamfer, 0.2)

    s_bot = Plane.XY.offset(z0) * RectangleRounded(w_in, h_in, r_in)
    s_lo = Plane.XY.offset(z0 + chamfer) * RectangleRounded(w, h, r)
    s_hi = Plane.XY.offset(z0 + thickness - chamfer) * RectangleRounded(w, h, r)
    s_top = Plane.XY.offset(z0 + thickness) * RectangleRounded(w_in, h_in, r_in)

    bot = loft([s_bot, s_lo], ruled=True)
    mid = extrude(s_lo, amount=thickness - 2.0 * chamfer)
    top = loft([s_hi, s_top], ruled=True)
    return (bot + mid + top).clean()


def make_box_at(x0: float, y0: float, z0: float, dx: float, dy: float, dz: float):
    return Location((x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0)) * Box(dx, dy, dz)


def read_binary_stl_triangles(path: str) -> np.ndarray:
    with open(path, "rb") as f:
        data = f.read()
    tri_count = struct.unpack_from("<I", data, 80)[0]
    if 84 + tri_count * 50 != len(data):
        raise ValueError(f"Expected binary STL, got unexpected size: {len(data)}")
    dt = np.dtype([
        ("n", "<f4", (3,)),
        ("v0", "<f4", (3,)),
        ("v1", "<f4", (3,)),
        ("v2", "<f4", (3,)),
        ("attr", "<u2"),
    ])
    arr = np.frombuffer(data, dtype=dt, count=tri_count, offset=84)
    tris = np.empty((tri_count, 3, 3), dtype=np.float64)
    tris[:, 0, :] = arr["v0"]
    tris[:, 1, :] = arr["v1"]
    tris[:, 2, :] = arr["v2"]
    return tris


def write_3mf_from_stl(stl_path: str, mf3_path: str, part_name: str = "LDSDR_5025_TopPlate") -> tuple[int, int]:
    """Convert binary STL into a clean, deduplicated OPC .3mf file (millimeter units)."""
    tris = read_binary_stl_triangles(stl_path)
    vert_map: dict[tuple[float, float, float], int] = {}
    verts: list[tuple[float, float, float]] = []
    facets: list[tuple[int, int, int]] = []

    for tri in tris:
        idx = []
        for p in tri:
            key = (round(float(p[0]), 5), round(float(p[1]), 5), round(float(p[2]), 5))
            vi = vert_map.get(key)
            if vi is None:
                vi = len(verts)
                vert_map[key] = vi
                verts.append(key)
            idx.append(vi)
        if idx[0] != idx[1] and idx[1] != idx[2] and idx[0] != idx[2]:
            facets.append((idx[0], idx[1], idx[2]))

    v_lines = [f'          <vertex x="{x:.5f}" y="{y:.5f}" z="{z:.5f}" />' for x, y, z in verts]
    t_lines = [f'          <triangle v1="{a}" v2="{b}" v3="{c}" />' for a, b, c in facets]

    model_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        f'  <metadata name="Title">{escape(part_name)}</metadata>',
        '  <metadata name="Application">build123d-RM27-SDR</metadata>',
        '  <resources>',
        f'    <object id="1" type="model" name="{escape(part_name)}">',
        '      <mesh>',
        '        <vertices>',
        *v_lines,
        '        </vertices>',
        '        <triangles>',
        *t_lines,
        '        </triangles>',
        '      </mesh>',
        '    </object>',
        '  </resources>',
        '  <build>',
        '    <item objectid="1" />',
        '  </build>',
        '</model>',
        '',
    ])

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />\n'
        '</Types>\n'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n'
        '</Relationships>\n'
    )
    with zipfile.ZipFile(mf3_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", rels.encode("utf-8"))
        zf.writestr("3D/3dmodel.model", model_xml.encode("utf-8"))
    return len(verts), len(facets)


def build_top_plate():
    plate = make_beveled_rounded_plate(BOARD_W, BOARD_H, CORNER_R, PLATE_T, z0=0.0, chamfer=PLATE_CHAMFER)
    z_cut = -1.0
    h_cut = PLATE_T + 2.0

    cutters = []

    # 1. Four M3 corner holes (exact DXF pitch 92.38 x 54.18 mm, Ø3.5 mm)
    for sx in (-1, 1):
        for sy in (-1, 1):
            cutters.append(
                Locations((sx * M3_PITCH_X / 2.0, sy * M3_PITCH_Y / 2.0, PLATE_T / 2.0))
                * Cylinder(M3_CLEAR_D / 2.0, h_cut)
            )

    # 2. Central Ø46.0 mm airflow bore + top/bottom 0.8 mm 45° chamfers (cone frustums)
    r_bore = FAN_BORE_D / 2.0
    cutters.append(Locations((FAN_CX, FAN_CY, PLATE_T / 2.0)) * Cylinder(r_bore, h_cut))
    cutters.append(
        Locations((FAN_CX, FAN_CY, FAN_BORE_CHAMFER / 2.0 - 0.01))
        * Cone(r_bore + FAN_BORE_CHAMFER + 0.01, r_bore, FAN_BORE_CHAMFER + 0.02)
    )
    cutters.append(
        Locations((FAN_CX, FAN_CY, PLATE_T - FAN_BORE_CHAMFER / 2.0 + 0.01))
        * Cone(r_bore, r_bore + FAN_BORE_CHAMFER + 0.01, FAN_BORE_CHAMFER + 0.02)
    )

    # 3. Four 45° diagonal mounting slots (pitch 39.6 -> 41.4 mm, width 4.4 mm)
    d_mid = (FAN_PITCH_MIN + FAN_PITCH_MAX) / 4.0            # 20.25 mm
    slot_cc = math.hypot((FAN_PITCH_MAX - FAN_PITCH_MIN) / 2.0, (FAN_PITCH_MAX - FAN_PITCH_MIN) / 2.0)  # 1.2728 mm
    for sx in (-1, 1):
        for sy in (-1, 1):
            cx = FAN_CX + sx * d_mid
            cy = FAN_CY + sy * d_mid
            rot_deg = 45.0 if (sx * sy > 0) else -45.0
            sk = Location((cx, cy, z_cut), (0, 0, rot_deg)) * SlotCenterToCenter(slot_cc, FAN_SLOT_W)
            cutters.append(extrude(sk, amount=h_cut))

    # 4. Left exhaust / green LED inspection vents (3 horizontal stadium slots)
    for vy in LEFT_VENT_YS:
        sk = Location((LEFT_VENT_X, vy, z_cut)) * SlotOverall(LEFT_VENT_L, LEFT_VENT_W)
        cutters.append(extrude(sk, amount=h_cut))

    # 5. Left-bottom zip-tie strain-relief slots (2 vertical slots)
    for tx in TIE_XS:
        sk = Location((tx, TIE_Y, z_cut), (0, 0, 90)) * SlotOverall(TIE_W, TIE_L)
        cutters.append(extrude(sk, amount=h_cut))

    # 6. Right exhaust vents (2 vertical stadium slots)
    for vy in RIGHT_VENT_YS:
        sk = Location((RIGHT_VENT_X, vy, z_cut), (0, 0, 90)) * SlotOverall(RIGHT_VENT_L, RIGHT_VENT_W)
        cutters.append(extrude(sk, amount=h_cut))

    # 7. Shallow 0.4 mm recessed orientation arrow pointing +X toward SMA side
    arrow_sk = Plane.XY.offset(PLATE_T - ARROW_DEPTH) * Polygon(*ARROW_PTS, align=None)
    cutters.append(extrude(arrow_sk, amount=ARROW_DEPTH + 0.2))

    # Subtract all cutters cleanly
    result = plate
    for c in cutters:
        result = result - c
    return result.clean()


def build_reference_assembly(top_plate_local):
    parts = {}

    # PCB (Z = 0.0 .. 1.6)
    pcb = make_beveled_rounded_plate(BOARD_W, BOARD_H, CORNER_R, PCB_THICKNESS, z0=0.0, chamfer=0.0)
    for sx in (-1, 1):
        for sy in (-1, 1):
            pcb = pcb - (
                Location((sx * M3_PITCH_X / 2.0, sy * M3_PITCH_Y / 2.0, PCB_THICKNESS / 2.0))
                * Cylinder(3.10 / 2.0, PCB_THICKNESS + 2.0)
            )
    parts["PCB"] = pcb.clean()

    z_pcb = PCB_THICKNESS

    # RJ45 jack
    parts["RJ45"] = make_box_at(RJ45_BOX[0], RJ45_BOX[1], z_pcb, RJ45_BOX[2], RJ45_BOX[3], RJ45_BOX[4])

    # Dual USB Type-C
    usb = None
    for ux, uy, udx, udy, udz in USB_BOXES:
        b = make_box_at(ux, uy, z_pcb, udx, udy, udz)
        usb = b if usb is None else (usb + b)
    parts["USB_TypeC"] = usb.clean()

    # ICs & Heatsinks
    parts["Zynq7010"] = make_box_at(ZYNQ_IC[0], ZYNQ_IC[1], z_pcb, ZYNQ_IC[2], ZYNQ_IC[3], ZYNQ_IC[4])
    parts["HS_Zynq"] = make_box_at(ZYNQ_HS[0], ZYNQ_HS[1], z_pcb + ZYNQ_IC[4], ZYNQ_HS[2], ZYNQ_HS[3], ZYNQ_HS[4])
    parts["AD9361"] = make_box_at(AD9361_IC[0], AD9361_IC[1], z_pcb, AD9361_IC[2], AD9361_IC[3], AD9361_IC[4])
    parts["HS_AD9361"] = make_box_at(AD9361_HS[0], AD9361_HS[1], z_pcb + AD9361_IC[4], AD9361_HS[2], AD9361_HS[3], AD9361_HS[4])
    parts["DDR3"] = make_box_at(DDR3_IC[0], DDR3_IC[1], z_pcb, DDR3_IC[2], DDR3_IC[3], DDR3_IC[4])

    # 4x SMA edge connectors (+X side)
    sma = None
    for sy in SMA_YS:
        base = make_box_at(BOARD_W / 2.0 - 7.0, sy - 3.1, z_pcb, 7.0, 6.2, 6.2)
        barrel = Location((BOARD_W / 2.0 + 4.25, sy, z_pcb + 3.1), (0, 90, 0)) * Cylinder(3.1, 8.5)
        s = base + barrel
        sma = s if sma is None else (sma + s)
    parts["SMA_x4"] = sma.clean()

    # 4x M3x20 brass standoffs
    so = None
    for sx in (-1, 1):
        for sy in (-1, 1):
            st = Location((sx * M3_PITCH_X / 2.0, sy * M3_PITCH_Y / 2.0, z_pcb + STANDOFF_H / 2.0)) * (
                Cylinder(STANDOFF_OD / 2.0, STANDOFF_H) - Cylinder(1.5, STANDOFF_H + 1.0)
            )
            so = st if so is None else (so + st)
    parts["Standoffs_M3x20"] = so.clean()

    # Top plate at Z = 21.6 .. 25.1
    z_plate = z_pcb + STANDOFF_H
    parts["TopPlate"] = Location((0, 0, z_plate)) * top_plate_local

    # 5025 Fan housing at Z = 25.1 .. 50.1
    z_fan = z_plate + PLATE_T
    fan = Location((FAN_CX, FAN_CY, z_fan + FAN_H / 2.0)) * Box(FAN_SIZE, FAN_SIZE, FAN_H)
    fan = fan - (Location((FAN_CX, FAN_CY, z_fan + FAN_H / 2.0)) * Cylinder(FAN_BORE_D / 2.0, FAN_H + 2.0))
    for sx in (-1, 1):
        for sy in (-1, 1):
            fan = fan - (
                Location((FAN_CX + sx * 20.0, FAN_CY + sy * 20.0, z_fan + FAN_H / 2.0))
                * Cylinder(2.2, FAN_H + 2.0)
            )
    hub = Location((FAN_CX, FAN_CY, z_fan + FAN_H / 2.0)) * Cylinder(11.0, FAN_H - 4.0)
    parts["Fan_5025"] = (fan + hub).clean()

    return parts


def main() -> None:
    print("=== Generating LDSDR 5025 Cooling Top Plate (build123d / OCC 8.0) ===")
    plate = build_top_plate()

    assert plate.is_valid, "Top plate BREP shape is INVALID!"
    solids = plate.solids()
    assert len(solids) == 1, f"Expected 1 solid, got {len(solids)}"
    bb = plate.bounding_box()
    dims = (bb.size.X, bb.size.Y, bb.size.Z)
    print(f"Plate valid={plate.is_valid}, solids={len(solids)}, volume={plate.volume:.2f} mm^3")
    print(f"Plate bbox: X=[{bb.min.X:.3f}, {bb.max.X:.3f}] ({dims[0]:.3f}), "
          f"Y=[{bb.min.Y:.3f}, {bb.max.Y:.3f}] ({dims[1]:.3f}), "
          f"Z=[{bb.min.Z:.3f}, {bb.max.Z:.3f}] ({dims[2]:.3f})")
    assert abs(dims[0] - BOARD_W) < 0.05, f"X dim mismatch: {dims[0]}"
    assert abs(dims[1] - BOARD_H) < 0.05, f"Y dim mismatch: {dims[1]}"
    assert abs(dims[2] - PLATE_T) < 0.05, f"Z dim mismatch: {dims[2]}"

    # Check wall thickness invariant: bore radius (23.0) to closest slot edge
    r_slot_inner = math.hypot(FAN_PITCH_MIN / 2.0, FAN_PITCH_MIN / 2.0) - FAN_SLOT_W / 2.0
    print(f"Radial solid wall (bore -> slot edge): {r_slot_inner - FAN_BORE_D / 2.0:.2f} mm")
    print(f"Edge wall (slot outer -> plate edge) : {BOARD_H / 2.0 - (FAN_PITCH_MAX / 2.0 + FAN_SLOT_W / 2.0):.2f} mm")

    # Export STEP & fine STL & OPC 3MF
    step_path = os.path.join(OUT_DIR, "LDSDR_5025_TopPlate.step")
    stl_path = os.path.join(OUT_DIR, "LDSDR_5025_TopPlate.stl")
    mf3_path = os.path.join(OUT_DIR, "LDSDR_5025_TopPlate.3mf")

    export_step(plate, step_path)
    export_stl(plate, stl_path, tolerance=0.02, angular_tolerance=0.05)
    nv, nf = write_3mf_from_stl(stl_path, mf3_path, "LDSDR_5025_TopPlate")
    print(f"Exported 3MF: vertices={nv}, triangles={nf}")

    # Build reference assembly & check zero interference
    print("\n=== Building Reference Assembly & Checking Clearances ===")
    asm_parts = build_reference_assembly(plate)
    tp_asm = asm_parts["TopPlate"]
    for name in ("PCB", "RJ45", "USB_TypeC", "Zynq7010", "AD9361", "DDR3", "HS_Zynq", "HS_AD9361", "SMA_x4", "Fan_5025"):
        inter = tp_asm & asm_parts[name]
        vol = inter.volume if inter is not None else 0.0
        print(f"  Interference TopPlate vs {name:<10}: {vol:.6f} mm^3")
        assert vol < 1e-3, f"INTERFERENCE DETECTED with {name}: {vol} mm^3"

    tp_bb = tp_asm.bounding_box()
    print(f"  Clearance RJ45 top -> Plate bottom   : {tp_bb.min.Z - asm_parts['RJ45'].bounding_box().max.Z:.2f} mm")
    print(f"  Clearance HS_Zynq top -> Plate bottom: {tp_bb.min.Z - asm_parts['HS_Zynq'].bounding_box().max.Z:.2f} mm")
    print(f"  Clearance HS_AD9361 -> Plate bottom  : {tp_bb.min.Z - asm_parts['HS_AD9361'].bounding_box().max.Z:.2f} mm")
    print(f"  Total stack height (PCB bottom->fan) : {asm_parts['Fan_5025'].bounding_box().max.Z:.2f} mm")
    print(f"  (On existing ~15 mm standoffs est.)  : {asm_parts['Fan_5025'].bounding_box().max.Z - 5.0:.2f} mm")

    # Export assembly STEP + component preview STLs
    labeled_parts = []
    for name, shp in asm_parts.items():
        shp.label = name
        labeled_parts.append(shp)
        export_stl(shp, os.path.join(OUT_DIR, f"asm_{name}.stl"), tolerance=0.12, angular_tolerance=0.20)
    asm_compound = Compound(children=labeled_parts, label="LDSDR_5025_Assembly_Ref")
    export_step(asm_compound, os.path.join(OUT_DIR, "LDSDR_5025_Assembly_Ref.step"))

    print("\n=== ALL CAD EXPORTS COMPLETED ===")
    for fn in sorted(os.listdir(OUT_DIR)):
        fp = os.path.join(OUT_DIR, fn)
        print(f"  {fn:<38} {os.path.getsize(fp)/1024:8.1f} KB")


if __name__ == "__main__":
    main()
