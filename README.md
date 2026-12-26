# heating-controller

Code accompanying the post
[Building a Touchscreen Heating Controller](https://www.bstjohn.net/blog/heating-controller/):
an ESP32 touchscreen that replaced a Danfoss FP720 heating programmer.

This is a one-off snapshot, taken on 2026-12-24. The repository is archived and
not maintained, and the files are hand-picked from larger private projects, so
nothing here is a complete configuration to install.

## Safety

**This switches 230 V mains. It is a record of one build, not instructions.**
Nobody qualified for mains work has reviewed the board. My own build notes ask
for a sign-off before the board is connected to the mains, and I skipped it
twice: on 2026-11-05, when I powered the board from the mains on the bench with
nothing connected to its outputs, and on 2026-11-08, when I installed it. Both
are recorded as deviations. As of the snapshot these are still outstanding:

- the sign-off itself
- the installed OFF check: that the boiler stops and the pipes cool with both
  channels switched off. The tank coil also started warming about three minutes
  before the first recorded relay switch-on, which this check should explain
- the HAND position of each toggle, tested as installed
- what happens if the firmware hangs while powered
- the acceptance checks for the touchscreen interface

Do not build or wire anything from these files without someone competent to
check it.

## What is here

- `board/` — the carrier PCB, a KiCad 10 project. `tools/generate.py` is the
  design source: it writes the schematic, the board and the libraries, using the
  router in `tools/autoroute.py`. `heating-controller.kicad_dru` holds the mains
  clearance rules, `tools/check_invariants.py` checks the circuit against an
  exported netlist, and `tools/selftest.py` checks the generator's own checks.
- `esphome/heating.yaml` — the ESPHome firmware, including the touch interface
  and the one-hour boost. It keeps a copy of the schedule and runs it when Home
  Assistant is unreachable.
- `home-assistant/` — the heating schedule, boost and away-mode parts of my Home
  Assistant configuration, including the sensors that export the schedule to the
  controller, plus the dashboard card that draws the day's schedule.
- `enclosure/` — the OpenSCAD source for the faceplate and the back box.

## What is assumed or missing

- The board tools need KiCad 10 with its stock libraries and its `pcbnew` Python
  module, plus `numpy`. `board/scripts/generate.sh` reads its paths from the Nix
  package's `kicad-cli` wrapper; the Nix development shell it ran in is not
  included, and neither are the CI workflow and the fabrication scripts.
- Every `!secret` name in `heating.yaml` is a placeholder for a value you supply.
- The schedules themselves are not here. They live in Home Assistant's own
  storage, managed by the
  [Scheduler](https://github.com/nielsfaber/scheduler-component) integration.
- The Home Assistant files are excerpts. They refer to helpers, automations and
  sensors that are not included, such as those for radiator demand, towel drying
  and the hot water tank.

## What was changed

Hostnames, room names, internal references and some comments were edited. Two
credential settings in `heating.yaml` were also changed to use separate
`!secret` names. The board's back silkscreen names this repository and the
schematic's title block names me, where the originals name the private project.
I have not regenerated the board or compiled the firmware since those edits.
