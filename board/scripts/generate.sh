#!/usr/bin/env bash
# Regenerate the heating-controller KiCad project from tools/generate.py
# (the design source), in place, then re-save the schematic in the current
# KiCad format.
#
# It expects KiCad 10's Nix wrapper script as `kicad-cli` on PATH, plus
# python3 with numpy. The original ran it inside a Nix `pcb` devShell that is
# not included in this snapshot.
#
# generate.py and tools/autoroute.py are deterministic (uuid5 ids, seeded
# KIIDs, a deterministic router), so the original project's CI ran this over
# the committed files and failed if it changed any of them.
#
# generate.py imports KiCad's `pcbnew` module, which lives in KiCad's own
# site-packages rather than the devShell's python3; take its PYTHONPATH and
# library locations from the kicad-cli wrapper script.
set -euo pipefail
cd "$(dirname "$0")/.."

wrapper="$(command -v kicad-cli)" || { echo "kicad-cli not found: put KiCad 10 on PATH" >&2; exit 1; }
eval "$(grep -E '^export (PYTHONPATH|KICAD[0-9]+_[A-Z_]+_DIR|NIX_KICAD[0-9]+_STOCK_DATA_PATH)=' "$wrapper")"

KICAD_CONFIG_HOME="$(mktemp -d)"
export KICAD_CONFIG_HOME
trap 'rm -rf "$KICAD_CONFIG_HOME"' EXIT

# selftest.py proves generate.py's layout and PSU-feed checks still fail on
# injected faults, so a check that stopped checking fails CI here.
python3 tools/selftest.py
python3 tools/generate.py
kicad-cli sch upgrade --force heating-controller.kicad_sch
