#!/usr/bin/env python3
"""Check the carrier board still wires the heating controller as documented.

ERC and DRC prove the design is self-consistent; they do not prove it is the
circuit in the build notes (not included here). The carrier is a mains
power and wiring board for the 2-channel relay module, which does the
switching off-board. This script re-derives the behaviour that matters from
the exported netlist and the board file:

  * Hand-Off-Auto: HAND is permanent live, AUTO only reaches its NO link
    terminal, the pole is the output, so OFF (pole open) leaves the output
    dead.
  * COM1 and COM2 are two separate link terminals (J9-1, J10-1), both on
    permanent live; NO1 (J9-2) reaches only the heating AUTO throw and NO2
    (J10-2) only the hot water AUTO throw.
  * Each output joins only its J2 terminal, its toggle pole and its lamp.
  * No neutral leaves the controller, and the earth link is all earth and
    touches nothing else.
  * The PSU is fed only through the fuse: AC_L_PSU is exactly F1-2, RV1-1
    (the MOV) and U1-1, and U1-2 is on AC_N.
  * U1 supplies the 5 V feeds to the CYD (J8) and the module's RY-VCC (J11).
  * Mains and SELV only meet across U1 (the isolated PSU).

Usage: check_invariants.py NETLIST.xml BOARD.kicad_pcb   (stdlib only)
"""

import re
import sys
import xml.etree.ElementTree as ET

failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


def load_netlist(path):
    """{net_name: {(ref, pin)}} with the leading '/' of sheet-local labels removed."""
    nets = {}
    for net in ET.parse(path).getroot().iter("net"):
        name = net.get("name").lstrip("/")
        nets[name] = {(n.get("ref"), n.get("pin")) for n in net.iter("node")}
    return nets


def load_board_copper(path):
    """Net names that own any track, arc, via or zone on the board."""
    text = open(path, encoding="utf-8").read()
    numbered = dict(re.findall(r'^\t\(net (\d+) "([^"]*)"\)', text, re.M))
    used = set()
    for kind in ("segment", "arc", "via", "zone"):
        for block in re.findall(r"^\t\(%s\b.*?^\t\)" % kind, text, re.M | re.S):
            m = re.search(r'\(net "([^"]*)"\)', block) or re.search(r'\(net_name "([^"]*)"\)', block)
            if m:
                used.add(m.group(1).lstrip("/"))
                continue
            m = re.search(r"\(net (\d+)\)", block)
            if m:
                used.add(numbered.get(m.group(1), "").lstrip("/"))
    return used


def net_of(nets, ref, pin):
    for name, nodes in nets.items():
        if (ref, pin) in nodes:
            return name
    return None


def refs(nodes):
    return {r for r, _ in nodes}


def main(netlist_path, board_path):
    nets = load_netlist(netlist_path)
    copper = load_board_copper(board_path)
    # The checks below read the netlist, but prove the board parser still
    # sees the routed copper it must see, so a KiCad file-format change
    # cannot quietly hollow out the board side of the check.
    for n in ("AC_L", "AC_N", "AC_OUT_HTG", "AC_OUT_HW", "+5V", "GND"):
        check(n in copper, f"board parser found no copper on {n} - has the .kicad_pcb format changed?")
    mains = {n for n in nets if n.startswith("AC_")}

    # Permanent live: J1 L, the PSU fuse, both HAND throws, COM1 and COM2.
    L = nets.get("AC_L", set())
    for node, what in [(("J1", "1"), "J1 L"), (("F1", "1"), "F1 (PSU fuse)"),
                       (("J4", "3"), "heating HAND throw (J4-3)"), (("J5", "2"), "hot water HAND throw (J5-2)"),
                       (("J9", "1"), "COM1 link terminal (J9-1)"), (("J10", "1"), "COM2 link terminal (J10-1)")]:
        check(node in L, f"AC_L (permanent live) is missing {what}")

    # Module NO links -> AUTO throw only.
    check(nets.get("AC_NO_HTG") == {("J9", "2"), ("J4", "2")},
          "AC_NO_HTG must be exactly NO1 (J9-2) + heating AUTO (J4-2)")
    check(nets.get("AC_NO_HW") == {("J10", "2"), ("J5", "1")},
          "AC_NO_HW must be exactly NO2 (J10-2) + hot water AUTO (J5-1)")

    # Outputs: pole = output terminal = lamp, and nothing else, so OFF means off.
    check(nets.get("AC_OUT_HTG") == {("J2", "2"), ("J4", "1"), ("J6", "2")},
          "AC_OUT_HTG must be exactly terminal 4 (J2-2), the heating pole (J4-1) and the heating lamp (J6-2)")
    check(nets.get("AC_OUT_HW") == {("J2", "1"), ("J5", "3"), ("J6", "3")},
          "AC_OUT_HW must be exactly terminal 3 (J2-1), the hot water pole (J5-3) and the hot water lamp (J6-3)")

    # Neutral stays inside: PSU, MOV, mains-in terminal and the two lamp neutrals only.
    N = nets.get("AC_N", set())
    check(refs(N) <= {"J1", "U1", "RV1", "J6"}, f"AC_N reaches {sorted(refs(N) - {'J1', 'U1', 'RV1', 'J6'})}")
    check({("J1", "2"), ("J6", "1"), ("J6", "4")} <= N, "AC_N must reach J1 N and both lamp neutrals (J6-1, J6-4)")
    check(not (refs(N) & {"J2", "J4", "J5", "J9", "J10"}),
          "a neutral must never reach an output, toggle or module link terminal")

    # Earth link: all three J3 positions are earth, and earth is only J3.
    check(nets.get("AC_PE") == {("J3", "1"), ("J3", "2"), ("J3", "3")},
          "AC_PE must be exactly J3-1, J3-2 and J3-3")
    for name, nodes in sorted(nets.items()):
        if name != "AC_PE" and "J3" in refs(nodes):
            check(False, f"{name} reaches the earth link J3 - only AC_PE may")

    # PSU feed: U1 takes live only through F1, with the MOV across its input.
    check(nets.get("AC_L_PSU") == {("F1", "2"), ("RV1", "1"), ("U1", "1")},
          "AC_L_PSU must be exactly F1-2, RV1-1 and U1-1 (PSU fed only through the fuse)")
    check(net_of(nets, "U1", "2") == "AC_N", "U1-2 must be on AC_N")

    # SELV: U1 feeds the CYD (J8) and the module's RY-VCC/GND (J11).
    check(net_of(nets, "U1", "4") == "+5V" and net_of(nets, "U1", "3") == "GND", "U1 must supply +5V/GND")
    for j, what in (("J8", "CYD 5 V feed"), ("J11", "relay module RY-VCC/GND feed")):
        check(net_of(nets, j, "1") == "+5V" and net_of(nets, j, "2") == "GND",
              f"{j} ({what}) must be 1 = +5V, 2 = GND")

    # Mains and SELV only meet across the isolated PSU.
    by_ref = {}
    for name, nodes in nets.items():
        for r, _ in nodes:
            by_ref.setdefault(r, set()).add(name in mains)
    for r, kinds in sorted(by_ref.items()):
        if kinds == {True, False}:
            check(r == "U1", f"{r} has both mains and SELV pins - only U1 may")

    if failures:
        print("check_invariants: FAILED", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print(f"check_invariants: OK ({len(nets)} nets, {len(copper)} nets with copper)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
