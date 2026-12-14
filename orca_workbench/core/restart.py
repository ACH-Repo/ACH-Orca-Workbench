"""Restarting a calculation that stopped (a power cut, a node failure) from
what its ORCA output still holds.

Why the output: the job script (`data/slurm_template.sh`) runs ORCA in the
node's own /scratch and copies the files back to the run folder only when the
job ends. A power cut ends the job without that copy, so the orbitals (.gbw),
the trajectory and the scan files are lost. The .out, which SLURM writes to the
run folder as ORCA goes, survives. From it:

- an optimisation restarts from the last complete geometry it printed;
- a relaxed surface scan over one coordinate keeps the points that converged
  and continues from the step that was running, over the rest of its range,
  from the last geometry printed;
- anything that never started an optimisation (a FREQ, an SP, NMR) starts
  again from the beginning with the same input.

UI-free: the functions take the .out's text (`read_out`) and the calc's scan
with its values already resolved to numbers.
"""

import re
from typing import Dict, List, Optional, Tuple

GEOM_HEADER = "CARTESIAN COORDINATES (ANGSTROEM)"
OPT_CYCLE = "GEOMETRY OPTIMIZATION CYCLE"
CONVERGED = "THE OPTIMIZATION HAS CONVERGED"
# The scan banner and the coordinate it sets, e.g.
#   *               RELAXED SURFACE SCAN STEP   3               *
#   *                                                           *
#   *           Angle (  0,   1,   2)  : 125.00000000           *
_STEP = re.compile(r"RELAXED SURFACE SCAN STEP\s+(\d+)[^\n]*\n[^\n]*\n\s*\*\s*([^*\n]*?)\s*\*")
_VALUE = re.compile(r":\s*(-?\d+(?:\.\d+)?)\s*$")
_ENERGY = re.compile(r"FINAL SINGLE POINT ENERGY\s+(-?\d+\.\d+)")
_ATOM_ROW = re.compile(r"^\s*([A-Z][a-z]?)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s*$")
_BLOCK_WINDOW = 400000      # bytes after a geometry header; far more than any molecule
TOLERANCE = 1e-3            # how closely a banner must match the planned scan value

Atom = Tuple[str, float, float, float]


def read_out(path):
    # type: (str) -> str
    """The whole .out as text, zero bytes (left where a crash lost the text)
    removed."""
    with open(path, "rb") as f:
        data = f.read()
    return data.replace(b"\0", b"").decode("utf-8", "replace")


def last_geometry(text):
    # type: (str) -> Optional[Tuple[List[Atom], bool]]
    """The last COMPLETE "CARTESIAN COORDINATES (ANGSTROEM)" block: (atoms,
    whether a later block was cut off and skipped). None if there is none."""
    end = len(text)
    skipped = False
    while True:
        at = text.rfind(GEOM_HEADER, 0, end)
        if at < 0:
            return None
        lines = text[at:at + _BLOCK_WINDOW].split("\n")
        if at + _BLOCK_WINDOW >= len(text):
            lines = lines[:-1]      # what follows the last newline: the file ends there
        atoms = []                  # type: List[Atom]
        for ln in lines[2:]:        # past the header and its dashes
            m = _ATOM_ROW.match(ln)
            if m:
                atoms.append((m.group(1), float(m.group(2)), float(m.group(3)),
                              float(m.group(4))))
                continue
            if atoms and not ln.strip():
                return atoms, skipped
            break
        skipped = True
        end = at


def scan_steps(text):
    # type: (str) -> List[Dict]
    """Every relaxed-scan step the .out started, in order: its number, the
    banner's coordinate text and value, whether its optimisation converged,
    and its last energy (at the converged geometry, if it converged)."""
    found = list(_STEP.finditer(text))
    steps = []
    for i, m in enumerate(found):
        seg_end = found[i + 1].start() if i + 1 < len(found) else len(text)
        seg = text[m.end():seg_end]
        label = m.group(2).strip()
        vm = _VALUE.search(label)
        energies = _ENERGY.findall(seg)
        steps.append({"step": int(m.group(1)), "label": label,
                      "value": float(vm.group(1)) if vm else None,
                      "converged": CONVERGED in seg,
                      "energy": float(energies[-1]) if energies else None})
    return steps


def planned_values(scan):
    # type: (Dict) -> List[float]
    """The coordinate values ORCA visits for `scan` (start, end, steps), as in
    'A 0 1 2 = 115, 160, 10' -> 115, 120, ..., 160."""
    start, end, n = float(scan["start"]), float(scan["end"]), int(scan["steps"])
    if n <= 1:
        return [start]
    return [start + i * (end - start) / (n - 1) for i in range(n)]


def _same_value(a, b, ctype):
    d = abs(a - b)
    if ctype in ("A", "D"):
        d = min(d, abs(360.0 - d))      # 180 and -180 are the same dihedral
    return d <= TOLERANCE


class Plan(object):
    """What restarting one calc means.

    kind: "geometry" (an optimisation, from its last geometry), "scan" (a scan,
    continued), "scratch" (from the beginning) or "skip" (`reason` says why).
    """

    def __init__(self, kind, lines, atoms=None, scans=None, constraints=None,
                 kept=None, reason=""):
        self.kind = kind
        self.lines = list(lines)            # plain sentences for the confirmation
        self.atoms = atoms                  # the geometry to start from
        self.scans = scans                  # the new scans (kind "scan")
        self.constraints = constraints      # the new constraints (kind "scan")
        self.kept = list(kept or [])        # [(value, energy)] of converged scan points
        self.reason = reason


def plan_restart(text, spec):
    # type: (str, Optional[Dict]) -> Plan
    """Decide how to restart from `text` (the .out). `spec` is the calc's
    geometry spec with every value already a number (geomspec._resolve), or
    None."""
    spec = spec or {}
    scans = [s for s in (spec.get("scans") or []) if s]
    constraints = list(spec.get("constraints") or [])
    cycles = text.count(OPT_CYCLE)
    if not cycles:
        return Plan("scratch", ["no optimisation cycle in the .out: starts again from "
                                "the beginning with the same input"])
    geo = last_geometry(text)
    if geo is None:
        return Plan("scratch", ["{} optimisation cycle(s), but no complete geometry in "
                                "the .out: starts again from the beginning".format(cycles)])
    atoms, skipped = geo
    where = "the last complete geometry in the .out ({} atoms, {} optimisation cycle(s) " \
            "run{})".format(len(atoms), cycles,
                            "; a later one was cut off" if skipped else "")
    steps = scan_steps(text)
    if not scans:
        if steps:
            return Plan("skip", [], reason="the .out is a relaxed scan, but the calc has no "
                                           "scan settings to continue")
        return Plan("geometry", ["optimisation restarts from " + where], atoms=atoms)
    if len(scans) > 1:
        return Plan("skip", [], reason="a scan over {} coordinates cannot be continued yet; "
                                       "Build and Submit start it again from the "
                                       "beginning".format(len(scans)))
    scan = scans[0]
    values = planned_values(scan)
    for st in steps:
        n = st["step"]
        if n > len(values) or st["value"] is None or \
                not _same_value(st["value"], values[n - 1], scan.get("type")):
            return Plan("skip", [], reason="scan step {} in the .out is at {}, but the calc's "
                                           "scan puts it at {:g}: were its settings changed "
                                           "after it ran?".format(n, st["label"] or "?",
                                                                  values[min(n, len(values)) - 1]))
    kept = [(st["value"], st["energy"]) for st in steps
            if st["converged"] and st["energy"] is not None]
    last = steps[-1]["step"] if steps else 0
    nxt = last + 1 if steps and steps[-1]["converged"] else max(last, 1)
    lines = []
    lost = [st["step"] for st in steps if st["step"] < nxt and not st["converged"]]
    if lost:
        lines.append("step(s) {} did not converge: left out".format(
            ", ".join(str(n) for n in lost)))
    if nxt > len(values):
        return Plan("skip", [], reason="all {} scan points converged: nothing left to "
                                       "run".format(len(values)))
    rest = values[nxt - 1:]
    new_scan = dict(scan)
    new_constraints = list(constraints)
    if len(rest) == 1:
        # One point left: a constrained optimisation, not a one-point scan.
        new_scans = []
        new_constraints.append({"type": scan["type"], "atoms": list(scan.get("atoms") or []),
                                "value": rest[0]})
        todo = "the last point, {:g}, as a constrained optimisation".format(rest[0])
    else:
        new_scan.update(start=rest[0], end=values[-1], steps=len(rest))
        new_scans = [new_scan]
        todo = "steps {}-{} ({:g} to {:g}, {} points)".format(
            nxt, len(values), rest[0], values[-1], len(rest))
    lines.insert(0, "scan keeps {} converged point(s) and runs {} from {}".format(
        len(kept), todo, where))
    return Plan("scan", lines, atoms=atoms, scans=new_scans, constraints=new_constraints,
                kept=kept)


def joined_scan_points(history, current):
    # type: (Optional[List[Dict]], List[Dict]) -> List[Dict]
    """A scan's whole profile: the points kept at each restart (oldest first),
    then `current` ([{coordinate, energy}], from the latest .out)."""
    points = []
    for entry in history or []:
        for value, energy in entry.get("kept_points") or []:
            points.append({"coordinate": value, "energy": energy})
    return points + list(current or [])
