"""The project as plain text for an AI agent (Macro > Copy project summary), and the guide
that goes with it (Macro > Copy guide for AI agents, orca-workbench --ai-guide).

The summary reads the project through the commands of a macro, so it says what a macro
would see, in the same words. It is kept short: what is left out is named, with the way
to get it. Of the settings only cores and memory per core go in.
"""

import os
import re
from collections import Counter

from orca_workbench import APP_NAME, __version__
from orca_workbench.core import macro
from orca_workbench.core import species
from orca_workbench.core import transform

MOST_ROWS = 60          # molecules, calculations and recipes that are listed
MOST_ATOMS = 400        # in the lists of atoms, all together
MOST_OF_A_COMMENT = 60


def ai_guide():
    # type: () -> str
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "ai_guide.md")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _row(*cells):
    return " | ".join(str(c) for c in cells if c not in (None, ""))


def _cut(text):
    """The beginning of a comment, on one line and without e-mail addresses."""
    text = re.sub(r"\S+@\S+\.\S+", "(address)", " ".join(str(text).split()))
    return text if len(text) <= MOST_OF_A_COMMENT else text[:MOST_OF_A_COMMENT] + "..."


def _counts(words):
    return ", ".join("{} {}".format(n, w) for w, n in Counter(words).most_common())


def _short(calc):
    return "{} ({})".format(calc.recipe, calc.category)


def _extras(calc):
    out = []
    if calc.orbitals:
        out.append("with its orbitals")
    for name in ("constraints", "scans"):
        if getattr(calc, name):
            out.append("{} {}".format(name, [tuple(
                int(v) if isinstance(v, float) and v == int(v) else v for v in item)
                for item in getattr(calc, name)]))
    if calc.keywords:
        out.append('keywords "{}"'.format(calc.keywords))
    if calc.condition:
        out.append("condition {} of {}".format(calc.condition[0], _short(calc.condition[1])))
    return "; ".join(out)


def _atoms(mol):
    """Numbers, elements, coordinates and neighbours, one line for each atom."""
    atoms = mol.atoms
    near = {i: [] for i in range(len(atoms))}
    for i, j in sorted(transform.bonds([a[0] for a in atoms], [a[1:4] for a in atoms])):
        near[i].append(j)
        near[j].append(i)
    return ["{:>4} {:<2} {:9.4f} {:9.4f} {:9.4f}  {}".format(
        i, a[0], a[1], a[2], a[3], " ".join(str(n) for n in sorted(near[i])))
        for i, a in enumerate(atoms)]


def _first(items, wanted=()):
    """At most MOST_ROWS of them, those in `wanted` first in line; (items, left out)."""
    items = [i for i in items if i in wanted] + [i for i in items if i not in wanted]
    return items[:MOST_ROWS], max(0, len(items) - MOST_ROWS)


def summary(project, recipes, states, selected=(), cores=0, maxcore=0):
    # type: (object, list, dict, object, int, int) -> str
    """`selected`: file names of the molecules whose atoms go in."""
    p = macro.Project(macro.Session(project, recipes, states))
    chosen = [m for m in p.molecules if m.name in set(selected)]
    out = ["# {} project{}".format(APP_NAME, " " + os.path.basename(project.path)
                                   if project.path else ", not saved yet"),
           "Folder: {}".format(p.folder),
           "Summary by {} {}. How to work on it: `orca-workbench --ai-guide`, or Macro > Copy "
           "guide for AI agents.".format(APP_NAME, __version__)]
    set_to = (["{} cores".format(cores)] if cores else []) + \
        (["{} MB memory per core".format(maxcore)] if maxcore else [])
    if set_to:
        out.append("Every job gets {}, whatever its recipe says.".format(" and ".join(set_to)))

    rows, more = _first(p.molecules, chosen)
    out += ["", "## {} molecules".format(len(p.molecules)),
            "name | charge | multiplicity | atoms | notes"]
    for m in rows:
        atoms = m.atoms
        notes = [t for t, yes in (("locked", m.locked), ("no geometry yet", not atoms),
                                  (_cut(m.comment), m.comment)) if yes]
        out.append(_row(m.name, "not known" if m.charge is None else m.charge, m.multiplicity,
                        "{} ({})".format(len(atoms), species.formula(atoms)) if atoms else 0,
                        "; ".join(notes)))
    if more:
        out.append("... and {} more. All of them, in a macro: for m in project.molecules: "
                   "print(m.name, m.charge, len(m.atoms))".format(more))

    calcs = p.calculations
    rows, more = _first(calcs, [c for m in chosen for c in m.calculations])
    out += ["", "## {} calculations{}".format(len(calcs), ": " + _counts(
        c.state for c in calcs) if calcs else "")]
    if calcs:
        out += ["Categories: " + _counts(c.category for c in calcs).replace(", ", "; "),
                "molecule | recipe | category | state | starts from | more"]
    for c in rows:
        source = c.starts_from
        out.append(_row(c.molecule.name, c.recipe, c.category, c.state,
                        _short(source) if source else "the molecule", _extras(c)))
    if more:
        out.append("... and {} more. All of them, in a macro: for c in project.calculations: "
                   "print(c.molecule.name, c.recipe, c.category, c.state)".format(more))

    used = Counter(c.recipe for c in calcs)
    ordered = sorted(p.recipes, key=lambda r: -used[r.name])
    out += ["", "## {} recipes (those in use first)".format(len(ordered)),
            "name | type | method and variant | calculations"]
    out += [_row(r.name, r.type, " ".join(filter(None, (r.method, r.variant))),
                 used[r.name] or "") for r in ordered[:MOST_ROWS]]
    if len(ordered) > MOST_ROWS:
        out.append("... and {} more. All of them, in a macro: for r in project.recipes: "
                   "print(r.name, r.type)".format(len(ordered) - MOST_ROWS))
    missing = sorted(set(used) - {r.name for r in ordered})
    if missing:
        out.append("Used, but not there any more: " + ", ".join(missing))

    out += ["", "## Atoms of the selected molecules",
            "number, element, x, y, z in Angstrom, and the numbers of the atoms it is bonded to "
            "(judged by distance). Numbers start at 0, as in ORCA."]
    left, n = [], 0
    for m in chosen:
        lines = _atoms(m) or ["(no geometry yet)"]
        n += len(lines)
        if n > MOST_ATOMS and n > len(lines):
            left.append(m.name)
            continue
        out += ["", "### {}".format(m.name)] + lines
    if left:
        out += ["", "Left out, to keep this short: {}.".format(", ".join(left))]
    if not chosen:
        out += ["", "No molecule was selected."]
    out.append("For others: select them in the table and copy the summary again, or in a macro: "
               'print(*project.molecule("NAME").atoms, sep="\\n")')
    return "\n".join(out) + "\n"
