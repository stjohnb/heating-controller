#!/usr/bin/env python3
"""Prove generate.py's own checks still catch the faults they exist for.

check_layout() and check_psu_feed() only ever see the committed layout,
where they pass; a check that silently stopped checking would look the
same. This injects each fault into generate's PARTS (through BY_REF, whose
dicts PARTS shares), asserts the check then fails, and restores it.

Imports generate, so it needs KiCad's Python like generate.py does; run by
scripts/generate.sh before generating, so CI fails before writing anything.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate as g  # noqa: E402


def must_fail(what, check, expect, ref, key, sub, value):
    """Set BY_REF[ref][key] (or its [sub] entry) to value, run check, expect a
    SystemExit whose message contains `expect` (so the injected fault, not
    some other condition, is what tripped it)."""
    p = g.BY_REF[ref]
    target = p[key] if sub is not None else p
    name = sub if sub is not None else key
    had, old = name in target, target.get(name)
    target[name] = value
    try:
        check()
    except SystemExit as e:
        if expect not in str(e.code):
            sys.exit(f"selftest: {check.__name__}() failed on {what}, but not with {expect!r}:\n{e.code}")
        return
    finally:
        if had:
            target[name] = old
        else:
            del target[name]
    sys.exit(f"selftest: {check.__name__}() did not fail on {what}")


def must_fail_attr(what, check, expect, attr, value):
    """Like must_fail, for a module-level constant of generate."""
    old = getattr(g, attr)
    setattr(g, attr, value)
    try:
        check()
    except SystemExit as e:
        if expect not in str(e.code):
            sys.exit(f"selftest: {check.__name__}() failed on {what}, but not with {expect!r}:\n{e.code}")
        return
    finally:
        setattr(g, attr, old)
    sys.exit(f"selftest: {check.__name__}() did not fail on {what}")


def main():
    g.check_layout()
    g.check_psu_feed()
    j11_pin2 = g.BY_REF["J11"]["pos"][0] - 3.5
    must_fail("TP2 1.0 mm left of J11 pin 2", g.check_layout, "TP2 (",
              "TP2", "pos", None, (j11_pin2 - 1.0, g.BY_REF["TP2"]["pos"][1], 0))
    must_fail("J3 inside the module's SELV end", g.check_layout, "J3 (mains) is within",
              "J3", "pos", None, (g.module_selv_halo()[0] + 1, 12.5, 270))
    must_fail_attr("back silk reaching H5/H6", g.check_layout, "back silk ends at",
                   "BACK_TEXT_Y0", g.BACK_TEXT_Y0 + 20.0)
    must_fail_attr("back warning triangle too close to H7/H8", g.check_layout,
                   "back warning triangle apex", "BACK_TRIANGLE_Y", g.BACK_TRIANGLE_Y - 2.0)
    must_fail_attr("a back silk line reaching U1's DC pads", g.check_layout,
                   "reaches U1's DC pads", "BACK_TEXT_Y0", g.BACK_TEXT_Y0 - 8.0)
    must_fail("U1-1 on AC_L (fuse bypassed)", g.check_psu_feed, "AC_L_PSU must be",
              "U1", "pins", "1", "AC_L")
    must_fail("RV1-1 on AC_L (MOV before the fuse)", g.check_psu_feed, "AC_L_PSU must be",
              "RV1", "pins", "1", "AC_L")
    must_fail("an extra AC_L_PSU pin (J1-1)", g.check_psu_feed, "AC_L_PSU must be",
              "J1", "pins", "1", "AC_L_PSU")
    must_fail("U1-2 on AC_L", g.check_psu_feed, "U1-2 must be",
              "U1", "pins", "2", "AC_L")
    # The faults are restored: both checks pass again.
    g.check_layout()
    g.check_psu_feed()
    print("selftest: OK")


if __name__ == "__main__":
    main()
