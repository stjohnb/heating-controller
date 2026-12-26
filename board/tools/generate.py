#!/usr/bin/env python3
"""Generate the heating-controller carrier PCB KiCad project.

This script is the design source: it writes the schematic, the board (placed
and routed), the project file with its net classes, the custom DRC rules and
the project-local symbol and footprint libraries (under lib/). The generated
KiCad files are committed; CI (not included in this snapshot)
regenerates them in place and fails when they differ from the committed
ones, so re-run it after changing anything here and commit the regenerated
files together with the change.

It needs KiCad's own Python (it imports ``pcbnew``), so run it through
board/scripts/generate.sh with KiCad 10 on PATH.
"""

import json
import math
import os
import re
import sys
import uuid

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from autoroute import (Circle, Obstacle, Outline, RoundRect, RouteError,  # noqa: E402
                       Router, Stadium)

# The KiCad project directory (board/), one level up
# from tools/; the project-local libraries live in its lib/.
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB_DIR = os.path.join(HERE, "lib")
NAME = "heating-controller"
LIB = NAME  # project-local symbol and footprint library nickname
# The written file formats (and fp-lib-table's ${KICAD10_FOOTPRINT_DIR}) are
# KiCad 10 specific, so there is deliberately no KiCad 9 fallback.
FP_DIR = os.environ.get("KICAD10_FOOTPRINT_DIR")
if not FP_DIR:
    sys.exit("KICAD10_FOOTPRINT_DIR is not set - run through generate.sh")

NS = uuid.UUID("6c7c2f4e-2f6b-4f1e-9d8a-0b1d4a3c2e10")


def uid(*parts):
    """Stable UUIDs, so regenerating does not churn every line of the files."""
    return str(uuid.uuid5(NS, "/".join(str(p) for p in parts)))


# ---------------------------------------------------------------------------
# Board geometry (mm). Board-local coordinates: origin at the top-left corner,
# x to the right, y down. KiCad page coordinates add (OX, OY).
#
# The board is a mains power and wiring board for the existing 2-channel
# relay module (measured; the build notes are not included here). The module
# sits on four M3 nylon standoffs over a copper keepout at the top left, its
# screw-terminal edge facing down towards the mains terminals and its header
# edge facing the SELV top edge. Bands, top to bottom:
#
#   MODULE_TOP     board edge -> module outline (keepout margin + 1 mm)
#   MODULE["h"]    the module itself
#   MODULE_GAP     module terminal edge -> J9/J10 bodies: room for each link
#                  wire to come down beside the module's edge, outside its
#                  outline, and bend into the upward-facing terminal entry.
#                  Widened to 5.9 mm, the most the 100 mm cap allows (owner,
#                  2026-10-14), instead of a bend dry fit.
#   JLINK_TOP      J9/J10 courtyard above their pads (rotated 180 degrees)
#   MAINS_BAND     J9/J10 pad row -> bottom edge: the AC_L/NO lanes, F1, the
#                  B.Cu output arches and the bottom terminal row. It is the
#                  v1 board's relay-NO-row-to-edge band unchanged, which routed.
#
# Width: derived below (BOARD_W) from mounting hole H4 keeping 6 mm from
# J6 pin 4 and U1's courtyard staying on the board.

# Relay module geometry, measured by the owner 2026-10-13 (calipers,
# mounted orientation).
# Every module coordinate below derives from this dict.
MODULE = dict(
    w=38.36,            # across the terminal edge, as mounted (board x)
    h=50.07,            # header edge -> terminal edge, as mounted (board y)
    hole_dx=32.67,      # hole pattern, x (centred on the outline)
    hole_dy=44.45,      # hole pattern, y (centred on the outline)
    hole_d=3.28,        # module hole diameter (M3 clearance)
    keepout=2.0,        # copper keepout margin round the outline
    standoff=8.0,       # M3 nylon standoff height under the module
    relay_end=31.5,     # terminal edge -> header end of the relay bodies
    # Screw terminals as mounted, left to right (looking at the component
    # side, terminal edge at the bottom: the module is turned 180 degrees
    # from the photo, so K2's screws are on the left). Each relay's COM is
    # its middle screw, with NO on its left and NC on its right.
    terminals=["NO2", "COM2", "NC2", "NO1", "COM1", "NC1"],
    terminal_pitch=5.0,
)
MODULE_TOP = MODULE["keepout"] + 1.0
MODULE_GAP = 5.9
JLINK_TOP = 5.1      # MKDS courtyard above the pad row when turned 180 degrees
MAINS_BAND = 35.85
BOARD_H = math.ceil((MODULE_TOP + MODULE["h"] + MODULE_GAP + JLINK_TOP + MAINS_BAND) * 2) / 2
OX, OY = 100.0, 50.0
HOLE_INSET = 4.0
HOLE_R = 1.6                  # MountingHole_3.2mm_M3
MKDS_PAD_R = 1.2              # TerminalBlock_MKDS-*_Mains pads (write_footprints)
MAINS_HOLE_CLEARANCE = 6.0    # .kicad_dru rule 5
MAX_BOARD = 100.0             # JLCPCB's cheapest price tier, both ways
TP_PAD_R = 1.0                # TestPoint_THTPad_D2.0mm pad radius
PT_PAD_HALF = 1.2             # PT-1,5 3.5 mm terminal pad, half its width
SELV_PAD_GAP = 1.5            # check_layout(): TP2 pad edge to J11 pad edge

MAINS = ["AC_L", "AC_N", "AC_PE", "AC_L_PSU", "AC_NO_HTG", "AC_NO_HW", "AC_OUT_HTG", "AC_OUT_HW"]
POWER = ["+5V", "GND"]

W_MAINS, W_POWER, W_SIGNAL = 2.5, 0.8, 0.3
VIA_MAINS = (2.6, 1.3)
VIA_LV = (0.8, 0.4)

# ---------------------------------------------------------------------------
# Symbols. Deliberately plain boxes with named passive pins: every net is a
# local label placed on a pin end, so ERC needs no power flags or drivers.
# pins: (number, name, side) with side 'L' or 'R'; listed top to bottom.

SYMBOLS = {
    "HLK-10M05B": dict(desc="Hi-Link HLK-10M05B 230 V AC to 5 V 2 A isolated module",
                       pins=[("1", "AC/L", "L"), ("2", "AC/N", "L"),
                             ("4", "+Vo", "R"), ("3", "-Vo", "R")]),
    "Fuse": dict(desc="Fuse", pins=[("1", "~", "L"), ("2", "~", "R")]),
    "Varistor": dict(desc="Varistor (MOV)", pins=[("1", "~", "L"), ("2", "~", "R")]),
    "TestPoint": dict(desc="Test point", pins=[("1", "1", "L")]),
    "Screw_Terminal_1x02": dict(desc="Screw terminal, 2 way", pins=[(str(i), str(i), "L") for i in (1, 2)]),
    "Screw_Terminal_1x03": dict(desc="Screw terminal, 3 way", pins=[(str(i), str(i), "L") for i in (1, 2, 3)]),
    "Screw_Terminal_1x04": dict(desc="Screw terminal, 4 way", pins=[(str(i), str(i), "L") for i in (1, 2, 3, 4)]),
}

# ---------------------------------------------------------------------------
# Parts. pins: pad number -> net (None = no-connect). pos: board x, y, rotation.
# sch: schematic position (mm on the A3 sheet).

FP_MKDS = LIB + ":TerminalBlock_MKDS-1,5-{n}-5.08_Mains"
FP_PT = "TerminalBlock_Phoenix:TerminalBlock_Phoenix_PT-1,5-{n}-3.5-H_1x0{n}_P3.50mm_Horizontal"
FP_TP = "TestPoint:TestPoint_THTPad_D2.0mm_Drill1.0mm"

ROW_Y = BOARD_H - 5.6          # pad row of the bottom-edge mains terminals
# Bottom-edge terminal row, left to right: J5 | J2 | J4 | J1 | J6. Blocks
# sit 6.18 mm pad-to-pad across a joint (5.08 mm pitch + courtyard margins).
# The hot water toggle J5 is on the left, below K2's screws (the module is
# turned 180 degrees, so K2 is its left relay), and the heating toggle J4 on
# the right below K1's, so no link wire or track crosses another channel's.
# J5_X keeps J5 pin 1 (live) >= 6 mm from mounting hole H3.
J5_X = 13.0
J2_X = J5_X + 2 * 5.08 + 6.18
J4_X = J2_X + 5.08 + 6.18
J1_X = J4_X + 2 * 5.08 + 6.18
J6_X = J1_X + 5.08 + 6.18
# Module outline (top-left corner): its keepout starts 1.5 mm right of the
# boundary leg round J3, and its terminal edge sits MODULE_GAP above J9/J10.
JLINK_Y = BOARD_H - MAINS_BAND
MODULE_X0 = 16.5
MODULE_Y0 = JLINK_Y - JLINK_TOP - MODULE_GAP - MODULE["h"]


def screw_x(name):
    """Board x of one of the module's screw terminals, from MODULE."""
    i, n = MODULE["terminals"].index(name), len(MODULE["terminals"])
    return MODULE_X0 + MODULE["w"] / 2 + (i - (n - 1) / 2) * MODULE["terminal_pitch"]


# Module link terminals J9 (K1: COM1, NO1) and J10 (K2: COM2, NO2), turned
# 180 degrees so their wire entries face the module's screw terminals, each
# centred below its own relay's COM and NO screws with its pads in the same
# order as the screws. Turned, pin 1 is the right-hand pad, so pin 1 is COM
# and pin 2 (5.08 mm to its left) is NO. Measured screw positions move
# them with the module; check_layout() fails if a pad drifts off its screw.
J9_X = round((screw_x("COM1") + screw_x("NO1")) / 2 + 5.08 / 2, 4)
J10_X = round((screw_x("COM2") + screw_x("NO2")) / 2 + 5.08 / 2, 4)
# Everything below the module scales from the bottom edge as on the v1 board.
U1_XY = (73.05, BOARD_H - 37.0)
U1_CRTYD_RIGHT = U1_XY[0] + 19.4   # HLK-10Mxx courtyard, turned 90 degrees
U1_CRTYD_LEFT = U1_XY[0] - 11.6
U1_DC_PIN_DY = 42.5                # pads 3/4 (GND/+5V) above pad 1, turned 90 degrees
U1_DC_PAD_LEFT = U1_XY[0] - 7.4 - 1.1   # left edge of pad 3 (GND), its leftmost DC pad
# Width: H4 (HOLE_INSET from the bottom-right corner) keeps the 6 mm
# mounting-hole rule from J6 pin 4, and U1's courtyard stays 0.5 mm inside
# the edge; rounded up to a whole millimetre.
_J6_PIN4 = (J6_X + 3 * 5.08, ROW_Y)
_H4_DY = (BOARD_H - HOLE_INSET) - _J6_PIN4[1]
_H4_DX = math.sqrt((MAINS_HOLE_CLEARANCE + HOLE_R + MKDS_PAD_R) ** 2 - _H4_DY ** 2)
BOARD_W = float(math.ceil(max(_J6_PIN4[0] + _H4_DX + HOLE_INSET, U1_CRTYD_RIGHT + 0.5)))


def part(ref, value, sym, fp, pins, pos, sch, desc="", bom=True):
    return dict(ref=ref, value=value, sym=sym, fp=fp, pins=pins, pos=pos, sch=sch,
                desc=desc, bom=bom)


PARTS = [
    # --- 230 V side ---------------------------------------------------------
    part("J1", "Screw terminal 2P 5.08mm 300V", "Screw_Terminal_1x02", FP_MKDS.format(n=2),
         {"1": "AC_L", "2": "AC_N"}, (J1_X, ROW_Y, 0), (40, 60),
         "Mains in: 1 = L (permanent live), 2 = N"),
    part("J2", "Screw terminal 2P 5.08mm 300V", "Screw_Terminal_1x02", FP_MKDS.format(n=2),
         {"1": "AC_OUT_HW", "2": "AC_OUT_HTG"}, (J2_X, ROW_Y, 0), (40, 100),
         "Outputs: 1 = terminal 3 (hot water), 2 = terminal 4 (heating)"),
    part("J3", "Screw terminal 3P 5.08mm 300V", "Screw_Terminal_1x03", FP_MKDS.format(n=3),
         {"1": "AC_PE", "2": "AC_PE", "3": "AC_PE"}, (5.5, 12.5, 270), (40, 140),
         "Earth (CPC) link: supply CPC, outgoing CPC, faceplate/box"),
    part("J4", "Screw terminal 3P 5.08mm 300V", "Screw_Terminal_1x03", FP_MKDS.format(n=3),
         {"1": "AC_OUT_HTG", "2": "AC_NO_HTG", "3": "AC_L"}, (J4_X, ROW_Y, 0), (40, 180),
         "Heating Hand-Off-Auto toggle: 1 = POLE, 2 = AUTO throw, 3 = HAND throw"),
    part("J5", "Screw terminal 3P 5.08mm 300V", "Screw_Terminal_1x03", FP_MKDS.format(n=3),
         {"1": "AC_NO_HW", "2": "AC_L", "3": "AC_OUT_HW"}, (J5_X, ROW_Y, 0), (40, 220),
         "Hot water Hand-Off-Auto toggle: 1 = AUTO throw, 2 = HAND throw, 3 = POLE"),
    part("J6", "Screw terminal 4P 5.08mm 300V", "Screw_Terminal_1x04", FP_MKDS.format(n=4),
         {"1": "AC_N", "2": "AC_OUT_HTG", "3": "AC_OUT_HW", "4": "AC_N"}, (J6_X, ROW_Y, 0), (40, 260),
         "Lamps: 1-2 = heating lamp (N, output), 3-4 = hot water lamp (output, N)"),
    part("J9", "Screw terminal 2P 5.08mm 300V", "Screw_Terminal_1x02", FP_MKDS.format(n=2),
         {"1": "AC_L", "2": "AC_NO_HTG"}, (J9_X, JLINK_Y, 180), (110, 190),
         "Relay module K1 link: 1 = COM1 (permanent live), 2 = NO1 (to heating AUTO)"),
    part("J10", "Screw terminal 2P 5.08mm 300V", "Screw_Terminal_1x02", FP_MKDS.format(n=2),
         {"1": "AC_L", "2": "AC_NO_HW"}, (J10_X, JLINK_Y, 180), (110, 230),
         "Relay module K2 link: 1 = COM2 (permanent live), 2 = NO2 (to hot water AUTO)"),
    part("F1", "T1A 250V 5x20mm", "Fuse", "Fuse:Fuseholder_Cylinder-5x20mm_Schurter_0031_8201_Horizontal_Open",
         {"1": "AC_L", "2": "AC_L_PSU"}, (J1_X, BOARD_H - 21.5, 0), (110, 60),
         "PSU input fuse, time-lag 1 A, in a 5x20 mm PCB holder"),
    part("RV1", "10D561K", "Varistor", "Varistor:RV_Disc_D12mm_W5.4mm_P7.5mm",
         {"1": "AC_L_PSU", "2": "AC_N"}, (73.3, BOARD_H - 31.0, 0), (110, 100),
         "MOV across the fused PSU input"),
    part("U1", "HLK-10M05B", "HLK-10M05B", "Converter_ACDC:Converter_ACDC_Hi-Link_HLK-10Mxx",
         {"1": "AC_L_PSU", "2": "AC_N", "3": "GND", "4": "+5V"}, (U1_XY[0], U1_XY[1], 90), (110, 140),
         "Isolated 5 V 2 A PSU - the mains/SELV barrier"),
    # --- SELV side: the strip above U1's DC end -----------------------------
    part("J8", "Terminal 2P 3.5mm", "Screw_Terminal_1x02", FP_PT.format(n=2),
         {"1": "+5V", "2": "GND"}, (79.0, 5.6, 180), (200, 100), "5 V feed to the CYD (P1 VIN/GND)"),
    part("J11", "Terminal 2P 3.5mm", "Screw_Terminal_1x02", FP_PT.format(n=2),
         {"1": "+5V", "2": "GND"}, (67.5, 5.6, 180), (200, 130),
         "Relay module coil feed: 1 = +5V to the 3-pin header RY-VCC, 2 = GND to its GND"),
    part("TP1", "TP +5V", "TestPoint", FP_TP, {"1": "+5V"}, (85.0, 4.0, 0), (200, 150), bom=False),
    # TP2 sits just right of the module keepout, so a wider measured module
    # moves it too; check_layout() still checks it against the mains end and
    # keeps it clear of J11.
    part("TP2", "TP GND", "TestPoint", FP_TP, {"1": "GND"},
         (MODULE_X0 + MODULE["w"] + MODULE["keepout"] + 2.5, 4.0, 0), (200, 160), bom=False),
]

HOLES = [("H1", (HOLE_INSET, HOLE_INSET)), ("H2", (BOARD_W - HOLE_INSET, HOLE_INSET)),
         ("H3", (HOLE_INSET, BOARD_H - HOLE_INSET)), ("H4", (BOARD_W - HOLE_INSET, BOARD_H - HOLE_INSET))]


def module_holes():
    """H5-H8: the module's standoff holes, centred on its outline."""
    cx, cy = MODULE_X0 + MODULE["w"] / 2, MODULE_Y0 + MODULE["h"] / 2
    dx, dy = MODULE["hole_dx"] / 2, MODULE["hole_dy"] / 2
    return [("H5", (cx - dx, cy + dy)), ("H6", (cx + dx, cy + dy)),
            ("H7", (cx - dx, cy - dy)), ("H8", (cx + dx, cy - dy))]


def module_keepout():
    """(x0, y0, x1, y1) of the copper keepout: the module outline + margin."""
    m = MODULE["keepout"]
    return (MODULE_X0 - m, MODULE_Y0 - m, MODULE_X0 + MODULE["w"] + m, MODULE_Y0 + MODULE["h"] + m)


MODULE_MAINS_HALO = 6.0   # .kicad_dru rules 6 and 7: 6 mm round each end of the module


def module_mains_halo():
    """(x0, y0, x1, y1): the module's mains (relay) end, its outline from
    BOUNDARY_Y down to the terminal edge, grown by MODULE_MAINS_HALO. A
    named rule area on the board, so DRC (rule 6) fails on SELV copper in it."""
    d = MODULE_MAINS_HALO
    return (MODULE_X0 - d, BOUNDARY_Y - d, MODULE_X0 + MODULE["w"] + d, MODULE_Y0 + MODULE["h"] + d)


def module_selv_halo():
    """(x0, y0, x1, y1): the mirror of module_mains_halo() for the module's
    SELV (header) end, its outline from the top down to BOUNDARY_Y, grown by
    MODULE_MAINS_HALO (clipped at the board edge). A named rule area on the
    board, so DRC (rule 7) fails on mains copper in it."""
    d = MODULE_MAINS_HALO
    return (MODULE_X0 - d, max(0.0, MODULE_Y0 - d), MODULE_X0 + MODULE["w"] + d, BOUNDARY_Y + d)


BY_REF = {p["ref"]: p for p in PARTS}


def check_layout():
    """Fail early on placements the constants can get wrong once the module
    is measured: DRC would catch most of them, but only after a CI run."""
    problems = []
    if BOARD_W > MAX_BOARD or BOARD_H > MAX_BOARD:
        problems.append(f"board is {BOARD_W:g} x {BOARD_H:g} mm, over {MAX_BOARD:g} x {MAX_BOARD:g}")
    # Each link pad sits below its own screw (turned 180 degrees, pin k is
    # (k - 1) * 5.08 mm left of the footprint origin), on the mains side.
    for ref, names in (("J9", ("COM1", "NO1")), ("J10", ("COM2", "NO2"))):
        x, y, rot = BY_REF[ref]["pos"]
        for i, name in enumerate(names):
            off = x - i * 5.08 - screw_x(name)
            if abs(off) > 2.5:
                problems.append(f"{ref}-{i + 1} ({name}) is {off:+.2f} mm from its module screw")
        if y <= BOUNDARY_Y:
            problems.append(f"{ref} is not on the mains side of the boundary")
    # No SELV part within reach of the module's mains end (2 mm for its pads).
    hx0, hy0, hx1, hy1 = module_mains_halo()
    for p in PARTS:
        if any(net_class(n) == "Mains" for n in p["pins"].values()):
            continue
        x, y, rot = p["pos"]
        pitch = 3.5 if p["fp"].startswith("TerminalBlock_Phoenix:") else 0.0
        span = (len(p["pins"]) - 1) * pitch * (-1 if rot == 180 else 1)
        if min(x, x + span) < hx1 + 2 and max(x, x + span) > hx0 - 2 and hy0 - 2 < y < hy1 + 2:
            problems.append(f"{p['ref']} (SELV) is within {MODULE_MAINS_HALO:g} mm of the module's mains end")
    # U1 has mains pins, so the loop above skips it, but its DC pins are
    # SELV: a longer measured relay_end must not push the boundary above
    # them, and a wider module must not reach its courtyard or DC pads.
    u1_dc_y = U1_XY[1] - U1_DC_PIN_DY
    if u1_dc_y > BOUNDARY_Y - 1.0:
        problems.append(f"U1's DC pins (y {u1_dc_y:g}) are not 1 mm above the boundary (y {BOUNDARY_Y:g})")
    kx0, ky0, kx1, ky1 = module_keepout()
    if kx1 > U1_CRTYD_LEFT:
        problems.append(f"module keepout (x {kx1:g}) overlaps U1's courtyard (x {U1_CRTYD_LEFT:g})")
    if hx1 > U1_DC_PAD_LEFT and hy0 < u1_dc_y < hy1:
        problems.append(f"U1's DC pads (x {U1_DC_PAD_LEFT:g}) are within {MODULE_MAINS_HALO:g} mm "
                        "of the module's mains end")
    # The mirror: no mains part within reach of the module's SELV (header)
    # end (2 mm for its pads), as .kicad_dru rule 7 checks on the board.
    sx0, sy0, sx1, sy1 = module_selv_halo()
    for p in PARTS:
        if not all(net_class(n) == "Mains" for n in p["pins"].values()):
            continue
        x0, y0, x1, y1 = pad_row(p)
        if x0 < sx1 + 2 and x1 > sx0 - 2 and y0 < sy1 + 2 and y1 > sy0 - 2:
            problems.append(f"{p['ref']} (mains) is within {MODULE_MAINS_HALO:g} mm of the module's SELV end")
    # TP2 sits left of J11 (turned 180 degrees, so its leftmost pad is the
    # last one): keep their pads SELV_PAD_GAP apart, so a probe on TP2 cannot
    # bridge to the J11 terminal and a wider module cannot push TP2 into it.
    tp2_x = BY_REF["TP2"]["pos"][0]
    x, _, _ = BY_REF["J11"]["pos"]
    j11_left = x - (len(BY_REF["J11"]["pins"]) - 1) * 3.5
    gap = j11_left - tp2_x - TP_PAD_R - PT_PAD_HALF
    if tp2_x >= j11_left or gap < SELV_PAD_GAP:
        problems.append(f"TP2 (x {tp2_x:g}) is {gap:.2f} mm from J11's pads (x {j11_left:g}), "
                        f"need {SELV_PAD_GAP:g} mm and TP2 on the left")
    # The back silk block stays above the module's H5/H6 holes, clear of the
    # J9/J10 pads below them.
    back_bottom = BACK_TEXT_Y0 + (len(BACK_LINES) - 1) * BACK_TEXT_PITCH + 1.0
    holes_top = dict(module_holes())["H5"][1] - HOLE_R
    if back_bottom > holes_top - 0.5:
        problems.append(f"back silk ends at y {back_bottom:g}, not 0.5 mm above H5/H6 (y {holes_top:g})")
    # ... and below H7/H8 (the triangle's apex) and U1's DC pad row (any
    # text line wide enough to reach its pads), so it stays in the keepout.
    h78_bottom = dict(module_holes())["H7"][1] + HOLE_R
    apex_y = BACK_TRIANGLE_Y - 10.0 * math.sqrt(3) / 3
    if apex_y < h78_bottom + 0.5:
        problems.append(f"back warning triangle apex (y {apex_y:g}) is not 0.5 mm below H7/H8 (y {h78_bottom:g})")
    for i, line in enumerate(BACK_LINES):
        size = 2.0 if i < 3 else 1.4
        text_top = BACK_TEXT_Y0 + i * BACK_TEXT_PITCH - size / 2
        text_right = BOARD_W / 2 + len(line) * size * 0.9 / 2   # ~0.9 x size per character
        if line and text_right > U1_DC_PAD_LEFT - 0.5 and text_top < U1_XY[1] - U1_DC_PIN_DY + 1.1 + 0.5:
            problems.append(f"back silk line {line!r} (to x {text_right:.1f}) reaches U1's DC pads")
    if problems:
        raise SystemExit("layout check failed:\n  " + "\n  ".join(problems))


def pad_row(p):
    """(x0, y0, x1, y1) of a part's pad centres: the row of a terminal block
    (pin k is (k - 1) * pitch from pin 1 along its rotation), or just its
    origin for any other part."""
    x, y, rot = p["pos"]
    if p["fp"].startswith("TerminalBlock_Phoenix:"):
        pitch = 3.5
    elif p["fp"].startswith(LIB + ":TerminalBlock_MKDS"):
        pitch = 5.08
    else:
        pitch = 0.0
    span = (len(p["pins"]) - 1) * pitch
    dx, dy = {0: (span, 0), 90: (0, -span), 180: (-span, 0), 270: (0, span)}[rot]
    return (min(x, x + dx), min(y, y + dy), max(x, x + dx), max(y, y + dy))


# The PSU's live feed: only the fuse output, the MOV and U1's AC/L pin, so
# no edit can feed U1 from AC_L directly or drop the MOV unnoticed.
PSU_FEED = {("F1", "2"), ("RV1", "1"), ("U1", "1")}


def check_psu_feed():
    """Fail unless AC_L_PSU is exactly F1-2, RV1-1 and U1-1 and U1-2 is on
    AC_N (tools/check_invariants.py checks the same on the netlist)."""
    problems = []
    feed = {(p["ref"], pad) for p in PARTS for pad, n in p["pins"].items() if n == "AC_L_PSU"}
    if feed != PSU_FEED:
        problems.append("AC_L_PSU must be exactly F1-2, RV1-1 and U1-1 (PSU fed only through the fuse), "
                        f"is {sorted(feed)}")
    if BY_REF["U1"]["pins"].get("2") != "AC_N":
        problems.append(f"U1-2 must be on AC_N, is on {BY_REF['U1']['pins'].get('2')}")
    if problems:
        raise SystemExit("PSU feed check failed:\n  " + "\n  ".join(problems))


def net_class(net):
    if net is None:
        return "Mains"
    return "Mains" if net.lstrip("/") in MAINS else "LV"


def board_net(net):
    """Local labels on the root sheet become '/NAME' nets in KiCad."""
    return net if net.startswith(("unconnected-", "/")) else "/" + net


def nc_net(ref, pad):
    return f"unconnected-({ref}-{pin_name(BY_REF[ref]['sym'], pad)}-Pad{pad})"


def pin_name(sym, pad):
    for num, name, _ in SYMBOLS[sym]["pins"]:
        if num == pad:
            return name
    raise KeyError((sym, pad))


def pad_net(p, pad):
    if pad not in p["pins"]:
        raise SystemExit(f"{p['ref']} pad {pad} is not in its pin map")
    net = p["pins"][pad]
    if net is None:
        return nc_net(p["ref"], pad)
    return board_net(net)


# ---------------------------------------------------------------------------
# Schematic

def fmt(v):
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s if s not in ("-0", "") else "0"


def effects(size=1.27, hide=False, justify=None):
    j = f" (justify {justify})" if justify else ""
    h = " (hide yes)" if hide else ""
    return f"(effects (font (size {size} {size})){j}{h})"


PIN_PITCH = 2.54
BODY_HALF_W = 5.08
PIN_LEN = 2.54


def sym_geometry(sym):
    pins = SYMBOLS[sym]["pins"]
    left = [p for p in pins if p[2] == "L"]
    right = [p for p in pins if p[2] == "R"]
    rows = max(len(left), len(right), 1)
    half_h = (rows // 2 + 1) * PIN_PITCH
    out = []
    for side, group in (("L", left), ("R", right)):
        for i, (num, name, _) in enumerate(group):
            y = ((len(group) - 1) // 2) * PIN_PITCH - i * PIN_PITCH
            x = -(BODY_HALF_W + PIN_LEN) if side == "L" else BODY_HALF_W + PIN_LEN
            out.append((num, name, side, x, y))
    return half_h, out


def lib_symbol(sym, lib_prefix=True):
    half_h, pins = sym_geometry(sym)
    name = f"{LIB}:{sym}" if lib_prefix else sym
    lines = [f'(symbol "{name}"', "(pin_names (offset 1.016))",
             "(exclude_from_sim no) (in_bom yes) (on_board yes)",
             f'(property "Reference" "{ref_prefix(sym)}" (at 0 {fmt(half_h + 1.27)} 0) {effects()})',
             f'(property "Value" "{sym}" (at 0 {fmt(-half_h - 1.27)} 0) {effects()})',
             f'(property "Footprint" "" (at 0 0 0) {effects(hide=True)})',
             f'(property "Datasheet" "" (at 0 0 0) {effects(hide=True)})',
             f'(property "Description" "{SYMBOLS[sym]["desc"]}" (at 0 0 0) {effects(hide=True)})',
             f'(symbol "{sym}_0_1" (rectangle (start {fmt(-BODY_HALF_W)} {fmt(half_h)}) '
             f'(end {fmt(BODY_HALF_W)} {fmt(-half_h)}) (stroke (width 0.254) (type default)) '
             f'(fill (type background))))',
             f'(symbol "{sym}_1_1"']
    for num, pname, side, x, y in pins:
        ang = 0 if side == "L" else 180
        lines.append(f'(pin passive line (at {fmt(x)} {fmt(y)} {ang}) (length {PIN_LEN}) '
                     f'(name "{pname}" {effects()}) (number "{num}" {effects()}))')
    lines.append("))")
    return "\n".join(lines)


def ref_prefix(sym):
    return {"HLK-10M05B": "U", "Fuse": "F", "Varistor": "RV", "TestPoint": "TP"}.get(sym, "J")


def label(net, x, y, side):
    if side == "L":
        return (f'(label "{net}" (at {fmt(x)} {fmt(y)} 180) {effects(justify="right bottom")} '
                f'(uuid "{uid("lbl", net, x, y)}"))')
    return (f'(label "{net}" (at {fmt(x)} {fmt(y)} 0) {effects(justify="left bottom")} '
            f'(uuid "{uid("lbl", net, x, y)}"))')


def note(text, x, y, size=1.8):
    t = text.replace('"', "'")
    return (f'(text "{t}" (exclude_from_sim no) (at {fmt(x)} {fmt(y)} 0) '
            f'{effects(size=size, justify="left bottom")} (uuid "{uid("note", text)}"))')


SCH_NOTES = [
    ("230 V SIDE - every AC_* net is mains. Keep 6 mm from anything else.", 25, 40, 2.5),
    ("The 2-channel relay module (off-board, on standoffs) does the switching. J9/J10 link to its screws:",
     25, 45, 1.8),
    ("COM1 and COM2 are separate terminals (J9-1, J10-1), each wired on its own from AC_L (permanent live).",
     25, 49, 1.8),
    ("NO1 -> J9-2 -> J4 AUTO, NO2 -> J10-2 -> J5 AUTO. The module's NC1/NC2 screws stay empty: live when idle.",
     25, 53, 1.8),
    ("No neutral leaves the controller: AC_N only reaches J1, U1, RV1 and the lamp terminal J6.", 25, 57, 1.8),
    ("SELV SIDE - PSU 5 V to the CYD (J8) and the module's coil supply (J11).", 200, 40, 2.5),
    ("Split supply as on the bench: J11 5 V -> module RY-VCC, CYD 3.3 V -> module VCC, common GND.",
     200, 45, 1.8),
    ("The module's RY-VCC/VCC jumper cap is removed and never refitted. The CYD pigtail goes straight to",
     200, 49, 1.8),
    ("the module's 4-pin header: GPIO22 -> IN1 -> K1 -> terminal 4, GPIO27 -> IN2 -> K2 -> terminal 3.",
     200, 53, 1.8),
]


def write_schematic(path, sym_uuids):
    root = uid("root-sheet")
    out = ["(kicad_sch (version 20250114) (generator \"eeschema\") (generator_version \"9.0\")",
           f'(uuid "{root}")', '(paper "A3")',
           '(title_block (title "Heating controller carrier PCB (FP720 replacement)") '
           '(date "2026-10-08") (rev "2") (company "Brendan St. John") '
           '(comment 1 "Generated by board/tools/generate.py - edit that, not this file"))',
           "(lib_symbols"]
    for sym in sorted({p["sym"] for p in PARTS}):
        out.append(lib_symbol(sym))
    out.append(")")
    for p in PARTS:
        sx, sy = (round(v / PIN_PITCH) * PIN_PITCH for v in p["sch"])
        su = sym_uuids[p["ref"]]
        out.append("(symbol")
        out.append(f'(lib_id "{LIB}:{p["sym"]}") (at {fmt(sx)} {fmt(sy)} 0) (unit 1)')
        out.append(f'(exclude_from_sim no) (in_bom {"yes" if p["bom"] else "no"}) (on_board yes) (dnp no)')
        out.append(f'(uuid "{su}")')
        half_h, pins = sym_geometry(p["sym"])
        out.append(f'(property "Reference" "{p["ref"]}" (at {fmt(sx)} {fmt(sy - half_h - 1.27)} 0) {effects()})')
        out.append(f'(property "Value" "{p["value"]}" (at {fmt(sx)} {fmt(sy + half_h + 1.27)} 0) {effects()})')
        out.append(f'(property "Footprint" "{p["fp"]}" (at {fmt(sx)} {fmt(sy)} 0) {effects(hide=True)})')
        out.append(f'(property "Datasheet" "" (at {fmt(sx)} {fmt(sy)} 0) {effects(hide=True)})')
        out.append(f'(property "Description" "{p["desc"] or SYMBOLS[p["sym"]]["desc"]}" '
                   f'(at {fmt(sx)} {fmt(sy)} 0) {effects(hide=True)})')
        for num, _, _, _, _ in pins:
            out.append(f'(pin "{num}" (uuid "{uid("pin", p["ref"], num)}"))')
        out.append(f'(instances (project "{NAME}" (path "/{root}" (reference "{p["ref"]}") (unit 1))))')
        out.append(")")
        for num, _, side, x, y in pins:
            px, py = sx + x, sy - y  # symbol y axis points up
            net = p["pins"][num]
            if net is None:
                out.append(f'(no_connect (at {fmt(px)} {fmt(py)}) (uuid "{uid("nc", p["ref"], num)}"))')
            else:
                out.append(label(net, px, py, side))
        if p["desc"]:
            out.append(note(p["desc"], sx - BODY_HALF_W - PIN_LEN, sy + half_h + 4.2, 1.27))
    for text, x, y, size in SCH_NOTES:
        out.append(note(text, x, y, size))
    out.append(f'(sheet_instances (path "/" (page "1")))')
    out.append("(embedded_fonts no)")
    out.append(")")
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
    return root


# ---------------------------------------------------------------------------
# Project-local footprints: stock footprints with pads adjusted for 230 V.

def pad_block(num, shape, at, size, drill, offset=None, extra=""):
    off = f" (offset {fmt(offset[0])} {fmt(offset[1])})" if offset else ""
    return (f'\t(pad "{num}" thru_hole {shape}\n\t\t(at {fmt(at[0])} {fmt(at[1])})\n'
            f'\t\t(size {fmt(size[0])} {fmt(size[1])})\n\t\t(drill {fmt(drill)}{off})\n'
            f'\t\t(layers "*.Cu" "*.Mask")\n\t\t(remove_unused_layers no){extra}\n'
            f'\t\t(uuid "{uid("fp-pad", num, at, size)}")\n\t)\n')


def strip_pads(text):
    out = []
    lines = text.split("\n")
    skipping, depth = False, 0
    for line in lines:
        if not skipping and line.startswith("\t(pad "):
            skipping, depth = True, 0
        if skipping:
            depth += line.count("(") - line.count(")")
            if depth <= 0:
                skipping = False
            continue
        out.append(line)
    return "\n".join(out)


def derive_footprint(src_lib, src_name, new_name, pads, descr):
    with open(os.path.join(FP_DIR, src_lib + ".pretty", src_name + ".kicad_mod")) as f:
        text = f.read()
    text = strip_pads(text)
    text = text.replace(f'(footprint "{src_name}"', f'(footprint "{new_name}"', 1)
    text = re.sub(r'\(descr "[^"]*"\)', f'(descr "{descr}")', text, count=1)
    text = re.sub(r'\(property "Value" "[^"]*"', f'(property "Value" "{new_name}"', text, count=1)
    body = "".join(pads)
    idx = text.rstrip().rfind(")")
    text = text[:idx] + body + text[idx:]
    return text


def write_footprints(lib_dir):
    os.makedirs(lib_dir, exist_ok=True)
    for n in (2, 3, 4):
        src = f"TerminalBlock_Phoenix_MKDS-1,5-{n}-5.08_1x0{n}_P5.08mm_Horizontal"
        pads = [pad_block(str(i + 1), "roundrect" if i == 0 else "circle", (i * 5.08, 0), (2.4, 2.4), 1.3,
                          extra="\n\t\t(roundrect_rratio 0.25)" if i == 0 else "")
                for i in range(n)]
        txt = derive_footprint("TerminalBlock_Phoenix", src, f"TerminalBlock_MKDS-1,5-{n}-5.08_Mains", pads,
                               f"Phoenix MKDS 1,5/{n}-5.08 (or KF301-5.08 clone), 2.4 mm pads so adjacent "
                               "mains terminals keep 2.5 mm copper clearance")
        with open(os.path.join(lib_dir, f"TerminalBlock_MKDS-1,5-{n}-5.08_Mains.kicad_mod"), "w") as f:
            f.write(txt)


# ---------------------------------------------------------------------------
# Board helpers

def mm(v):
    return pcbnew.FromMM(v)


def P(x, y):
    return pcbnew.VECTOR2I(mm(OX + x), mm(OY + y))


def load_fp(fpid):
    lib, name = fpid.split(":", 1)
    libdir = os.path.join(LIB_DIR, LIB + ".pretty") if lib == LIB else os.path.join(FP_DIR, lib + ".pretty")
    fp = pcbnew.FootprintLoad(libdir, name)
    if fp is None:
        raise SystemExit(f"footprint not found: {fpid}")
    fp.SetFPID(pcbnew.LIB_ID(lib, name))
    return fp


def add_segment(board, a, b, layer, width=0.12):
    s = pcbnew.PCB_SHAPE(board)
    s.SetShape(pcbnew.SHAPE_T_SEGMENT)
    s.SetStart(P(*a))
    s.SetEnd(P(*b))
    s.SetLayer(layer)
    s.SetWidth(mm(width))
    board.Add(s)


def add_text(board, text, x, y, size=1.2, layer=None, bold=False, angle=0, justify="center", mirrored=False):
    t = pcbnew.PCB_TEXT(board)
    t.SetText(text)
    t.SetPosition(P(x, y))
    t.SetLayer(pcbnew.F_SilkS if layer is None else layer)
    t.SetTextSize(pcbnew.VECTOR2I(mm(size), mm(size)))
    t.SetTextThickness(mm(size * (0.2 if bold else 0.15)))
    if angle:
        t.SetTextAngleDegrees(angle)
    if justify == "left":
        t.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
    if mirrored:
        t.SetMirrored(True)
    board.Add(t)


def dashed(board, pts, dash=1.5, gap=1.0, width=0.2):
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        L = math.hypot(x1 - x0, y1 - y0)
        ux, uy = (x1 - x0) / L, (y1 - y0) / L
        s = 0.0
        while s < L:
            e = min(L, s + dash)
            add_segment(board, (x0 + ux * s, y0 + uy * s), (x0 + ux * e, y0 + uy * e), pcbnew.F_SilkS, width)
            s = e + gap


# ---------------------------------------------------------------------------
# Hand-routed 230 V copper. Mains is laid out by hand rather than by the
# router so it stays readable: almost everything is on F.Cu; B.Cu carries
# the L link from COM2 to COM1 and on to the fuse (pad to pad, under the NO
# tracks, so no vias) and the two output arches that reach the lamp
# terminal J6 underneath the other terminals' feeds. Every end point is
# read from the placed pads, so a footprint or placement change cannot
# leave a track short of its pad.
# No route enters the module keepout: every one starts at J9/J10 or lower.

def board_mm(v):
    return (round(pcbnew.ToMM(v.x) - OX, 4), round(pcbnew.ToMM(v.y) - OY, 4))


def mains_routes(fps):
    def pad(ref, num):
        return board_mm(fps[ref].FindPadByNumber(str(num)).GetPosition())

    com1, no1 = pad("J9", 1), pad("J9", 2)
    com2, no2 = pad("J10", 1), pad("J10", 2)
    j4, j5, j6 = ([pad(r, i) for i in range(1, n + 1)] for r, n in (("J4", 3), ("J5", 3), ("J6", 4)))
    j2, j1 = [pad("J2", 1), pad("J2", 2)], [pad("J1", 1), pad("J1", 2)]
    u1_l, u1_n = pad("U1", 1), pad("U1", 2)
    rv_l, rv_n = pad("RV1", 1), pad("RV1", 2)
    f1_l, f1_psu = pad("F1", 1), pad("F1", 2)
    lane = JLINK_Y + 6.85               # B.Cu L link, just below the J9/J10 bodies
    l_x = max(com1[0], f1_l[0] - (f1_l[1] - lane))  # ... then 45 degrees down to F1
    arch_h = f1_l[1] + 5.3              # B.Cu arches pass under the fuse holder
    arch_w = arch_h + 5.1
    n_x = rv_n[0] + 4.2                 # N runs down right of the fuse holder
    n_y = arch_w - 2.4

    def drop(a, b, y):
        """a -> straight down to y -> 45 degrees across to b's x -> down to b."""
        return [a, (a[0], y), (b[0], round(y + abs(b[0] - a[0]), 4)), b]

    routes = [
        ("AC_PE", 0, [pad("J3", 1), pad("J3", 3)]),
        # Each link block sits over its own toggle with NO left of COM, as
        # the toggle has AUTO left of HAND, so its two drops run side by
        # side without crossing. In each pair the track on the side the run
        # heads towards turns 3 mm higher (NO2 on the K2 run, heading left;
        # COM1 on the K1 run, heading right), so the parallel diagonals keep
        # > 2.5 mm between tracks 5.08 mm apart.
        ("AC_NO_HW", 0, drop(no2, j5[0], lane)),
        ("AC_L", 0, drop(com2, j5[1], lane + 3.0)),
        ("AC_L", 0, drop(com1, j4[2], JLINK_Y + 2.85)),
        ("AC_NO_HTG", 0, drop(no1, j4[1], JLINK_Y + 5.85)),
        # Permanent live: COM2 -> COM1 -> F1 on B.Cu, pad to pad, then F1 to
        # J1 L on F.Cu. COM1 and COM2 stay separate terminals and wires.
        ("AC_L", 1, [com2, (com2[0], lane), (com1[0], lane), com1]),
        ("AC_L", 1, [(com1[0], lane), (l_x, lane), f1_l]),
        ("AC_L", 0, [f1_l, j1[0]]),
        # Fused live into the MOV and the PSU's L pin.
        ("AC_L_PSU", 0, [f1_psu, (rv_l[0], f1_psu[1] - (f1_psu[0] - rv_l[0])), rv_l, u1_l]),
        # Neutral: PSU, MOV, J1 and both lamp neutrals on J6.
        ("AC_N", 0, [u1_n, rv_n, (n_x, rv_n[1] + (n_x - rv_n[0])), (n_x, n_y)]),
        ("AC_N", 0, [(n_x, n_y), (j6[3][0], n_y + (n_x - j6[3][0])), j6[3]]),
        ("AC_N", 0, [(n_x, n_y), (j6[0][0] + 2.2, n_y), (j6[0][0], n_y + 2.2), j6[0]]),
        ("AC_N", 0, [j1[1], j6[0]]),
        # Switched outputs: pole -> output terminal on F.Cu along the row,
        # then B.Cu arches to the lamp terminal.
        ("AC_OUT_HW", 0, [j5[2], j2[0]]),
        ("AC_OUT_HTG", 0, [j2[1], j4[0]]),
        ("AC_OUT_HW", 1, [j2[0], (j2[0][0], arch_h), (j6[2][0], arch_h), j6[2]]),
        ("AC_OUT_HTG", 1, [j4[0], (j4[0][0], arch_w), (j6[1][0], arch_w), j6[1]]),
    ]
    return routes, []


# ---------------------------------------------------------------------------
# Routing rules (mirrors heating-controller.kicad_dru)

LV_KEEPOUT_REFS = ("J8", "J11", "TP")


def rules(cls, net, obs):
    if obs.kind == "edge":
        return 0.5
    if obs.kind == "hole":
        mounting = any(t.startswith("ref:H") for t in obs.tags)
        return 6.0 if cls == "Mains" and mounting and net != "/AC_PE" else 0.6
    if obs.kind == "area":
        # SELV stays on its side of the silkscreen boundary.
        return None if cls == "Mains" else 0.0
    other = obs.cls
    if cls == "Mains" and other == "Mains":
        return 2.5
    if cls != other:
        refs = [t[4:] for t in obs.tags if t.startswith("ref:")]
        if cls == "Mains" and any(r.startswith(LV_KEEPOUT_REFS) for r in refs):
            return 10.0
        return 6.0
    return 0.25


def pad_shape(pad):
    c = pad.ShapePos(pcbnew.F_Cu)
    cx, cy = pcbnew.ToMM(c.x) - OX, pcbnew.ToMM(c.y) - OY
    sz = pad.GetSize(pcbnew.F_Cu)
    w, h = pcbnew.ToMM(sz.x), pcbnew.ToMM(sz.y)
    ang = pad.GetOrientation().AsDegrees() % 180
    if abs(ang - 90) < 1:
        w, h = h, w
    shape = pad.GetShape(pcbnew.F_Cu)
    if shape == pcbnew.PAD_SHAPE_CIRCLE:
        return Circle(cx, cy, w / 2)
    if shape == pcbnew.PAD_SHAPE_OVAL:
        if w >= h:
            d = (w - h) / 2
            return Stadium(cx - d, cy, cx + d, cy, h / 2)
        d = (h - w) / 2
        return Stadium(cx, cy - d, cx, cy + d, w / 2)
    rr = 0.0
    if shape == pcbnew.PAD_SHAPE_ROUNDRECT:
        rr = pcbnew.ToMM(pad.GetRoundRectCornerRadius(pcbnew.F_Cu))
    return RoundRect(cx, cy, w / 2, h / 2, rr)


# ---------------------------------------------------------------------------

def build_board(sym_uuids):
    # Deterministic KIIDs: KiCad sorts board items by UUID, so random ones
    # would reshuffle the whole file on every regeneration.
    pcbnew.KIID.SeedGenerator(720)
    board = pcbnew.BOARD()
    ds = board.GetDesignSettings()
    ds.SetCopperLayerCount(2)

    nets = {}

    def net(name):
        if name not in nets:
            n = pcbnew.NETINFO_ITEM(board, name)
            board.Add(n)
            nets[name] = n
        return nets[name]

    # Outline
    corners = [(0, 0), (BOARD_W, 0), (BOARD_W, BOARD_H), (0, BOARD_H), (0, 0)]
    for a, b in zip(corners, corners[1:]):
        add_segment(board, a, b, pcbnew.Edge_Cuts, 0.1)

    fps = {}
    for p in PARTS:
        fp = load_fp(p["fp"])
        fp.SetReference(p["ref"])
        fp.SetValue(p["value"])
        x, y, rot = p["pos"]
        fp.SetPosition(P(x, y))
        fp.SetOrientationDegrees(rot)
        fp.SetPath(pcbnew.KIID_PATH(f"/{sym_uuids[p['ref']]}"))
        fp.SetSheetname("/")
        fp.SetSheetfile(f"{NAME}.kicad_sch")
        fp.GetField(pcbnew.FIELD_T_DESCRIPTION).SetText(p["desc"] or SYMBOLS[p["sym"]]["desc"])
        fp.GetField(pcbnew.FIELD_T_DATASHEET).SetText("")
        if not p["bom"]:
            fp.SetAttributes(fp.GetAttributes() | pcbnew.FP_EXCLUDE_FROM_BOM)
        place_reference(fp, p)
        for pad in fp.Pads():
            num = pad.GetNumber()
            if not num or pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                continue
            n = pad_net(p, num)
            if n is not None:
                pad.SetNet(net(n))
        board.Add(fp)
        fps[p["ref"]] = fp
    for ref, (x, y) in HOLES + module_holes():
        fp = load_fp("MountingHole:MountingHole_3.2mm_M3")
        fp.SetReference(ref)
        fp.SetValue("M3 nylon standoff" if ref in dict(HOLES) else "M3 nylon standoff (relay module)")
        fp.Reference().SetVisible(False)
        fp.SetPosition(P(x, y))
        fp.SetAttributes(fp.GetAttributes() | pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM
                         | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
        board.Add(fp)
        fps[ref] = fp

    # The relay module's copper keepout: a rule area on both layers over its
    # outline + margin, so DRC (not just the router) fails on any track, via
    # or fill under the module. Pads and footprints stay allowed: the module
    # standoff holes H5-H8 sit inside it.
    kx0, ky0, kx1, ky1 = module_keepout()
    keep = pcbnew.ZONE(board)
    keep.SetIsRuleArea(True)
    keep.SetLayerSet(pcbnew.LSET.AllCuMask())
    keep.SetDoNotAllowZoneFills(True)
    keep.SetDoNotAllowTracks(True)
    keep.SetDoNotAllowVias(True)
    keep.SetDoNotAllowPads(False)
    keep.SetDoNotAllowFootprints(False)
    keep.SetZoneName("relay-module-keepout")
    ol = keep.Outline()
    ol.NewOutline()
    for x, y in ((kx0, ky0), (kx1, ky0), (kx1, ky1), (kx0, ky1)):
        ol.Append(P(x, y))
    board.Add(keep)
    # A second, named rule area with no restrictions of its own over the
    # module's mains end + 6 mm: .kicad_dru rule 6 disallows SELV copper in
    # it, so DRC holds the 6 mm from carrier SELV copper to the module's
    # relay contacts, not just the router. Its mirror over the module's
    # SELV (header) end + 6 mm, for .kicad_dru rule 7, keeps carrier mains
    # copper 6 mm from the module's header pins and the CYD pigtail.
    for name, (hx0, hy0, hx1, hy1) in (("relay-module-mains-halo", module_mains_halo()),
                                        ("relay-module-selv-halo", module_selv_halo())):
        halo = pcbnew.ZONE(board)
        halo.SetIsRuleArea(True)
        halo.SetLayerSet(pcbnew.LSET.AllCuMask())
        for disallow in (halo.SetDoNotAllowZoneFills, halo.SetDoNotAllowTracks, halo.SetDoNotAllowVias,
                         halo.SetDoNotAllowPads, halo.SetDoNotAllowFootprints):
            disallow(False)
        halo.SetZoneName(name)
        ol = halo.Outline()
        ol.NewOutline()
        for x, y in ((hx0, hy0), (hx1, hy0), (hx1, hy1), (hx0, hy1)):
            ol.Append(P(x, y))
        board.Add(halo)

    def make_router():
        """A fresh router: every pad, hole, edge, hand-routed stub and the module keepout."""
        router = Router(0, 0, BOARD_W, BOARD_H, 0.25, rules)
        router.set_net_classes({n: net_class(n) for n in nets})
        router.add(Obstacle(Outline(0, 0, BOARD_W, BOARD_H), (0, 1), kind="edge"))
        for x0, y0, x1, y1 in MAINS_AREAS:
            router.add(Obstacle(RoundRect((x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2), (0, 1),
                                kind="area"))
        # The module keepout as copper of no net: its terminal (relay
        # contact) side below the boundary is Mains, its header side LV, so
        # rules() keeps every track out of both and 6 mm across classes.
        for cls, y0, y1 in (("LV", ky0, BOUNDARY_Y), ("Mains", BOUNDARY_Y, ky1)):
            router.add(Obstacle(RoundRect((kx0 + kx1) / 2, (y0 + y1) / 2, (kx1 - kx0) / 2, (y1 - y0) / 2),
                                (0, 1), net=None, cls=cls, tags={"ref:MODULE"}))
        for ref, fp in fps.items():
            for pad in fp.Pads():
                c = pad.GetPosition()
                cx, cy = pcbnew.ToMM(c.x) - OX, pcbnew.ToMM(c.y) - OY
                if pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                    drill = pcbnew.ToMM(pad.GetDrillSize().x)
                    router.add(Obstacle(Circle(cx, cy, drill / 2), (0, 1), kind="hole", tags={"ref:" + ref}))
                    continue
                n = pad.GetNetname() or None
                router.add(Obstacle(pad_shape(pad), (0, 1), n, net_class(n), tags={"ref:" + ref, "pad"}))
        routes, vias = mains_routes(fps)
        for n, layer, pts in routes:
            for a, b in zip(pts, pts[1:]):
                router.add_track(board_net(n), layer, a, b, W_MAINS, cls="Mains")
        for n, p in vias:
            router.add_via(board_net(n), p, *VIA_MAINS, cls="Mains")
        return router

    def route(router, order):
        for n in order:
            cls = net_class(n)
            if cls == "Mains":
                router.route_net(n, cls, W_MAINS, *VIA_MAINS, layer_cost=(1.0, 1.1), via_cost=25)
            else:
                w = W_POWER if n.lstrip("/") in POWER else W_SIGNAL
                router.route_net(n, cls, w, *VIA_LV, layer_cost=(1.0, 1.3), via_cost=8)

    all_nets = set(n for n in nets if not n.startswith("unconnected"))
    mains = sorted(n for n in all_nets if net_class(n) == "Mains")
    selv = [board_net(n) for n in ["+5V", "GND"]]
    if set(mains) | set(selv) != all_nets:
        raise SystemExit(f"routing order out of date: {sorted(all_nets ^ (set(mains) | set(selv)))}")

    # The router is greedy, so net order decides what gets boxed in. When a
    # net fails, move it to the front and start again ("priority bumping").
    # Deterministic, so regenerating gives the same board.
    order = selv[:]
    for t in range(int(os.environ.get("ROUTE_TRIES", "30"))):
        router = make_router()
        try:
            route(router, order)
            break
        except RouteError as e:
            print(f"try {t}: {e.net} failed", file=sys.stderr, flush=True)
            if e.net not in order:
                raise
            order.remove(e.net)
            order.insert(0, e.net)
    else:
        raise SystemExit("no complete routing found")

    for n, layer, a, b, w in split_t_junctions(router.tracks):
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(P(*a))
        t.SetEnd(P(*b))
        t.SetWidth(mm(w))
        t.SetLayer(pcbnew.F_Cu if layer == 0 else pcbnew.B_Cu)
        t.SetNet(net(n))
        board.Add(t)
    for n, p, d, drill in router.vias:
        v = pcbnew.PCB_VIA(board)
        v.SetPosition(P(*p))
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        v.SetWidth(mm(d))
        v.SetDrill(mm(drill))
        v.SetNet(net(n))
        board.Add(v)

    silkscreen(board)
    return board


def place_reference(fp, p):
    """Keep reference designators readable and off the pin labels."""
    ref = fp.Reference()
    x, y, rot = p["pos"]
    ref.SetTextSize(pcbnew.VECTOR2I(mm(1.0), mm(1.0)))
    ref.SetTextThickness(mm(0.15))
    ref.SetTextAngleDegrees(0)
    if p["ref"].startswith("TP"):
        ref.SetVisible(False)  # labelled by the pin silkscreen instead
    elif p["fp"].startswith(LIB + ":TerminalBlock") and rot == 180:
        ref.SetPosition(P(x + 4.6, y))  # J9/J10: beside the block, clear of the module edge
    elif p["fp"].startswith(LIB + ":TerminalBlock"):
        n = len(p["pins"])
        ref.SetPosition(P(x + (n - 1) * 5.08 / 2, y - 8.0))
        ref.SetTextAngleDegrees(0)
    elif p["ref"] in ("J8", "J11"):
        ref.SetPosition(P(x - (len(p["pins"]) - 1) * 3.5 / 2, y + 2.2))  # on the body
        ref.SetTextAngleDegrees(0)


def split_t_junctions(tracks):
    """Split a track wherever another track of the same net ends on it.

    KiCad only treats a track end as connected to another track at that
    track's own end points, so a T-junction needs the through-track cut.
    """
    ends = {}
    for n, l, a, b, w in tracks:
        ends.setdefault((n, l), []).extend([a, b])
    out = []
    for n, l, a, b, w in tracks:
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy
        cuts = []
        for p in ends[(n, l)]:
            if L2 == 0 or math.dist(p, a) < 1e-6 or math.dist(p, b) < 1e-6:
                continue
            s = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
            if s <= 1e-6 or s >= 1 - 1e-6:
                continue
            q = (round(a[0] + s * dx, 4), round(a[1] + s * dy, 4))
            if math.dist(p, q) > w / 2:
                continue
            cuts.append((s, q, p))
        pts = [a] + [q for _, q, _ in sorted(cuts)] + [b]
        for u, v in zip(pts, pts[1:]):
            if math.dist(u, v) > 1e-6:
                out.append((n, l, u, v, w))
        for _, q, p in cuts:
            if math.dist(p, q) > 1e-4:
                out.append((n, l, q, p, w))
    return out


# Silkscreen mains/SELV boundary: straight across the board where the
# module's relay bodies end and its header end begins, so the module's
# screw terminals and relays are on the mains side and its headers on the
# SELV side, crossing U1 between its AC and DC pins.
BOUNDARY_Y = MODULE_Y0 + MODULE["h"] - MODULE["relay_end"]
BOUNDARY_X = 13.0            # ... and its left leg, between J3 (earth) and the module
# The router keeps SELV out of these (x0, y0, x1, y1) areas: the mains side
# of the boundary.
MAINS_AREAS = [(0, BOUNDARY_Y, BOARD_W, BOARD_H), (0, 0, BOUNDARY_X, BOUNDARY_Y)]

TERMINAL_LABELS = {
    "J3": ["E", "E", "E"],
    "J5": ["AUTO", "HAND", "POLE"],
    "J2": ["3 HW", "4 HTG"],
    "J4": ["POLE", "AUTO", "HAND"],
    "J1": ["L", "N"],
    "J6": ["N", "HTG", "HW", "N"],
    "J9": ["COM1", "NO1"],
    "J10": ["COM2", "NO2"],
    "J8": ["5V", "GND"],
    "J11": ["5V", "GND"],
}

# Back side block: the warning triangle and the text lines below it, in the
# module keepout above H5/H6, so nothing prints over the J9/J10 pads.
# check_layout() fails if the last line reaches H5/H6, the triangle apex
# reaches H7/H8, or a text line reaches U1's DC pads.
BACK_TRIANGLE_Y = 14.5   # apex 0.5 mm below the measured H7/H8
BACK_TEXT_Y0 = 21.0
BACK_TEXT_PITCH = 3.2
BACK_LINES = ("DANGER 230V AC", "ISOLATE BEFORE", "REMOVING THIS BOARD", "",
              "HEATING CONTROLLER CARRIER v2", "FP720 replacement",
              "stjohnb/heating-controller", "board",
              "2 layers, FR-4 1.6 mm, 1 oz Cu")


def warning_triangle(board, x, y, size=5.0, layer=None):
    layer = pcbnew.F_SilkS if layer is None else layer
    h = size * math.sqrt(3) / 2
    pts = [(x, y - h * 2 / 3), (x + size / 2, y + h / 3), (x - size / 2, y + h / 3), (x, y - h * 2 / 3)]
    for a, b in zip(pts, pts[1:]):
        add_segment(board, a, b, layer, 0.3)
    add_text(board, "!", x, y + h / 12, size=size * 0.4, layer=layer, bold=True, mirrored=layer == pcbnew.B_SilkS)


def module_silk(board):
    """The relay module's outline, terminal names and the jumper warning.

    Text inside the outline is an assembly aid, hidden once the module is
    on its standoffs; the warnings that matter on an assembled unit (the
    jumper, the live NC screws) are outside it."""
    x0, y0, w, h = MODULE_X0, MODULE_Y0, MODULE["w"], MODULE["h"]
    x1, y1, cx = x0 + w, y0 + h, x0 + w / 2
    for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        add_segment(board, a, b, pcbnew.F_SilkS, 0.15)
    # Header end (SELV side).
    add_text(board, "CYD PIGTAIL > 4-PIN", x0 + w / 4, y0 + 6.0, size=0.8)
    add_text(board, "J11 > 3-PIN RY-VCC/GND", x0 + 3 * w / 4, y0 + 6.0, size=0.8)
    # Between the board edge and the module's header edge, where it stays
    # visible next to the jumper once the module is mounted.
    add_text(board, "RY-VCC JUMPER REMOVED - NEVER REFIT", cx, y0 / 2, size=0.9, bold=True)
    # Relay end (mains side).
    rel = y1 - MODULE["relay_end"] / 2
    add_text(board, "2-CH RELAY MODULE - NO COPPER BELOW", cx, rel - 2.0, size=1.0, bold=True)
    add_text(board, f"ON {MODULE['standoff']:g} mm M3 NYLON STANDOFFS", cx, rel, size=0.9)
    add_text(board, "K2 HOT WATER", x0 + w / 4, rel + 3.0, size=0.9)
    add_text(board, "K1 HEATING", x0 + 3 * w / 4, rel + 3.0, size=0.9)
    p = MODULE["terminal_pitch"]
    n = len(MODULE["terminals"])
    for i, name in enumerate(MODULE["terminals"]):
        add_text(board, name, cx + (i - (n - 1) / 2) * p, y1 - 1.5, size=0.8)
    add_text(board, "NC LIVE WHEN IDLE - LEAVE EMPTY", cx, y1 - 3.5, size=0.8)
    # ... and below each empty NC screw, in the gap above J9/J10, beside the
    # link labels.
    for name in MODULE["terminals"]:
        if name.startswith("NC"):
            add_text(board, "NC LIVE", screw_x(name), JLINK_Y - 5.6, size=0.8, bold=True)


def silkscreen(board):
    B = pcbnew.B_SilkS
    dashed(board, [(BOUNDARY_X, 0.6), (BOUNDARY_X, BOUNDARY_Y), (BOARD_W - 0.6, BOUNDARY_Y)], width=0.3)
    add_text(board, "SELV 5V", BOARD_W - 2.5, BOUNDARY_Y / 2 + 3.0, size=1.2, bold=True, angle=90)
    add_text(board, "230V MAINS", BOARD_W - 2.5, BOUNDARY_Y + 14.0, size=1.2, bold=True, angle=90)
    module_silk(board)
    # Warnings in the mains area, between the K2 drops, now heading left,
    # and the K1 drops, heading right (midway between COM2 and NO1).
    wx = (BY_REF["J10"]["pos"][0] + BY_REF["J9"]["pos"][0] - 5.08) / 2
    warning_triangle(board, wx, JLINK_Y + 11.0, size=5.0)
    for i, line in enumerate(("230V AC MAINS", "ISOLATE SPUR", "BEFORE WORKING", "HAND = ALWAYS LIVE")):
        add_text(board, line, wx, JLINK_Y + 15.5 + i * 1.6, size=0.9, bold=i == 0)
    # Terminal pin labels just above the terminal bodies; references above those.
    for ref, labels in TERMINAL_LABELS.items():
        x, y, rot = BY_REF[ref]["pos"]
        for i, text in enumerate(labels):
            if ref == "J3":
                add_text(board, text, x + 6.2, y + i * 5.08, size=1.0)
            elif ref in ("J8", "J11"):
                add_text(board, text, x - i * 3.5, y + 4.8, size=0.8)
            elif rot == 180:
                # J9/J10: between the block's wire entries and the module edge.
                add_text(board, text, x - i * 5.08, y - 6.6, size=0.9)
            else:
                add_text(board, text, x + i * 5.08, y - 6.4, size=0.9)
    for ref, text in (("TP1", "5V"), ("TP2", "GND")):
        x, y, _ = BY_REF[ref]["pos"]
        add_text(board, text, x, y + 2.3, size=0.8)
    # Back side: identity, fab notes and a warning for whoever lifts the board out.
    warning_triangle(board, BOARD_W / 2, BACK_TRIANGLE_Y, size=10.0, layer=B)
    for i, line in enumerate(BACK_LINES):
        if not line:
            continue
        t = pcbnew.PCB_TEXT(board)
        t.SetText(line)
        big = i < 3
        t.SetPosition(P(BOARD_W / 2, BACK_TEXT_Y0 + i * BACK_TEXT_PITCH))
        t.SetLayer(B)
        t.SetMirrored(True)
        t.SetTextSize(pcbnew.VECTOR2I(mm(2.0 if big else 1.4), mm(2.0 if big else 1.4)))
        t.SetTextThickness(mm(0.35 if big else 0.22))
        board.Add(t)


# ---------------------------------------------------------------------------
# Project file, DRC rules, library tables

def write_project(path):
    classes = [
        dict(name="Default", clearance=0.2, track_width=W_SIGNAL, via_diameter=VIA_LV[0], via_drill=VIA_LV[1]),
        dict(name="Power", clearance=0.2, track_width=W_POWER, via_diameter=VIA_LV[0], via_drill=VIA_LV[1]),
        dict(name="Mains", clearance=2.5, track_width=W_MAINS, via_diameter=VIA_MAINS[0],
             via_drill=VIA_MAINS[1]),
    ]
    for c in classes:
        c.update(dict(bus_width=12, diff_pair_gap=0.25, diff_pair_via_gap=0.25, diff_pair_width=0.2,
                      line_style=0, microvia_diameter=0.3, microvia_drill=0.1, wire_width=6,
                      pcb_color="rgba(0, 0, 0, 0.000)", schematic_color="rgba(0, 0, 0, 0.000)",
                      priority=0 if c["name"] == "Mains" else (1 if c["name"] == "Power" else 2147483647)))
    patterns = ([dict(netclass="Mains", pattern="/AC_*")]
                + [dict(netclass="Power", pattern=f"/{n}") for n in POWER])
    proj = {
        "board": {"design_settings": {
            "defaults": {"board_outline_line_width": 0.1, "copper_line_width": 0.2, "silk_line_width": 0.12,
                         "silk_text_size_h": 1.0, "silk_text_size_v": 1.0, "silk_text_thickness": 0.15},
            "rules": {"min_clearance": 0.2, "min_copper_edge_clearance": 0.5, "min_hole_clearance": 0.25,
                      "min_hole_to_hole": 0.25, "min_through_hole_diameter": 0.3, "min_track_width": 0.2,
                      "min_via_annular_width": 0.1, "min_via_diameter": 0.6, "min_text_height": 0.8,
                      "min_text_thickness": 0.12, "min_silk_clearance": 0.0, "min_connection": 0.2,
                      "min_groove_width": 0.0, "max_error": 0.005, "allow_blind_buried_vias": False,
                      "allow_microvias": False, "solder_mask_to_copper_clearance": 0.0,
                      "use_height_for_length_calcs": True, "min_resolved_spokes": 2,
                      "min_microvia_diameter": 0.2, "min_microvia_drill": 0.1},
            "rule_severities": {},
        }},
        "boards": [],
        "libraries": {"pinned_footprint_libs": [], "pinned_symbol_libs": []},
        "meta": {"filename": f"{NAME}.kicad_pro", "version": 3},
        "net_settings": {"classes": classes, "meta": {"version": 4}, "net_colors": None,
                         "netclass_assignments": None, "netclass_patterns": patterns},
        "pcbnew": {"last_paths": {}, "page_layout_descr_file": ""},
        "schematic": {"legacy_lib_dir": "", "legacy_lib_list": []},
        "sheets": [[uid("root-sheet"), "Root"]],
        "text_variables": {},
    }
    with open(path, "w") as f:
        json.dump(proj, f, indent=2)
        f.write("\n")


DRU = """(version 1)
# Custom DRC rules for the heating-controller carrier board.
# KiCad applies the LAST matching rule for each constraint type.
# Net classes (heating-controller.kicad_pro): every /AC_* net is class
# 'Mains'; everything else is SELV. The relay module's own contacts are not
# carrier copper: the board keeps a copper rule area under it instead.

# 1. Mains <-> SELV: 6 mm clearance and 6 mm creepage (basic/reinforced
#    isolation at 230 V, pollution degree 2, FR-4 material group IIIb).
(rule "mains_selv_clearance"
  (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint clearance (min 6mm)))
(rule "mains_selv_creepage"
  (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint creepage (min 6mm)))

# 2. Mains <-> mains (L vs N, live vs switched live): 2.5 mm.
(rule "mains_mains_clearance"
  (condition "A.NetClass == 'Mains' && B.NetClass == 'Mains'")
  (constraint clearance (min 2.5mm)))

# 3. Mains tracks carry up to the 3 A spur fuse rating.
(rule "mains_track_width"
  (condition "A.NetClass == 'Mains'")
  (constraint track_width (min 2.5mm)))

# 4. Declared SELV keepout: no mains copper within 10 mm of the CYD 5 V
#    feed (J8), the relay module's coil feed (J11) or any test point.
(rule "lv_connector_keepout"
  (condition "A.NetClass == 'Mains' && (B.memberOfFootprint('J8') || B.memberOfFootprint('J11') || B.memberOfFootprint('TP*'))")
  (constraint clearance (min 10mm)))

# 5. Mounting holes: 6 mm from mains copper, so a metal M3 screw, washer or
#    standoff (which may be earthed through the box) keeps mains clearance.
#    This covers the relay module's standoff holes H5-H8 too.
#    The earth link J3 (AC_PE) is exempt: it is earth itself.
(rule "mains_mounting_hole"
  (condition "A.NetClass == 'Mains' && A.NetName != '/AC_PE' && B.memberOfFootprint('H*')")
  (constraint hole_clearance (min 6mm)))

# 6. The relay module's mains (relay contact) end is not carrier copper, so
#    rules 1-2 cannot see it. The board's 'relay-module-mains-halo' rule
#    area covers that end of the module outline grown by 6 mm; no SELV
#    track, via, pad or zone may touch it. Netless items (the module's
#    standoff holes, the rule areas themselves) are not SELV copper.
(rule "relay_module_mains_end"
  (condition "A.NetClass != 'Mains' && A.NetName != '' && A.intersectsArea('relay-module-mains-halo')")
  (constraint disallow track via pad zone))

# 7. Mirror of rule 6 for the module's SELV (header) end: the
#    'relay-module-selv-halo' rule area covers its outline from the top
#    down to the boundary, grown by 6 mm; no mains track, via, pad or zone
#    may touch it, on either copper layer. AC_PE is not exempt.
(rule "relay_module_selv_end"
  (condition "A.NetClass == 'Mains' && A.intersectsArea('relay-module-selv-halo')")
  (constraint disallow track via pad zone))
"""


def write_tables():
    stock = sorted(({p["fp"].split(":")[0] for p in PARTS} | {"MountingHole"}) - {LIB})
    with open(os.path.join(HERE, "fp-lib-table"), "w") as f:
        f.write('(fp_lib_table\n  (version 7)\n')
        f.write('  (lib (name "%s")(type "KiCad")(uri "${KIPRJMOD}/lib/%s.pretty")'
                '(options "")(descr "Project-local footprints with pads reshaped for 230 V"))\n' % (LIB, LIB))
        for lib in stock:
            f.write('  (lib (name "%s")(type "KiCad")(uri "${KICAD10_FOOTPRINT_DIR}/%s.pretty")'
                    '(options "")(descr "KiCad stock library"))\n' % (lib, lib))
        f.write(')\n')
    with open(os.path.join(HERE, "sym-lib-table"), "w") as f:
        f.write('(sym_lib_table\n  (version 7)\n  (lib (name "%s")(type "KiCad")(uri "${KIPRJMOD}/lib/%s.kicad_sym")'
                '(options "")(descr "Project-local symbols"))\n)\n' % (LIB, LIB))
    lines = ["(kicad_symbol_lib (version 20241209) (generator \"generate.py\")"]
    for sym in sorted(SYMBOLS):
        lines.append(lib_symbol(sym, lib_prefix=False))
    lines.append(")")
    with open(os.path.join(LIB_DIR, f"{LIB}.kicad_sym"), "w") as f:
        f.write("\n".join(lines) + "\n")


def main():
    check_layout()
    check_psu_feed()
    sym_uuids = {p["ref"]: uid("sym", p["ref"]) for p in PARTS}
    # write_footprints() creates lib/ before write_tables() writes the
    # symbol library into it.
    write_footprints(os.path.join(LIB_DIR, LIB + ".pretty"))
    write_tables()
    write_schematic(os.path.join(HERE, f"{NAME}.kicad_sch"), sym_uuids)
    with open(os.path.join(HERE, f"{NAME}.kicad_dru"), "w") as f:
        f.write(DRU)
    board = build_board(sym_uuids)
    pcbnew.SaveBoard(os.path.join(HERE, f"{NAME}.kicad_pcb"), board)
    # SaveBoard also writes a default project file and local settings; the
    # project file carries our net classes, so write it last.
    write_project(os.path.join(HERE, f"{NAME}.kicad_pro"))
    prl = os.path.join(HERE, f"{NAME}.kicad_prl")
    if os.path.exists(prl):
        os.remove(prl)


if __name__ == "__main__":
    main()
