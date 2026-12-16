"""Adding many calculations at once: several molecules times several recipes, each
optionally with a follow-up that starts from its optimised geometry.

`plan()` lists what would be added. What exists already (the same molecule, recipe
and category, so the same run folder) is marked and left out, unless the user asks
for it: then it goes into a category of its own, because two calculations must not
share a folder (core/run_folders.py). `create()` makes the calculations.
"""

from typing import Callable, Dict, List, Optional

from orca_workbench.core import run_folders
from orca_workbench.core.project import PlannedCalc, new_calc_id


def is_opt(recipe):
    # type: (object) -> bool
    """Whether a calculation with this recipe leaves an optimised geometry."""
    return (getattr(recipe, "calctype", None) or "").upper().startswith("OPT")


class Entry(object):
    """One row of the plan."""

    def __init__(self, molecule, recipe, category, parent=None, orbitals=False, after=None):
        self.molecule, self.recipe, self.category = molecule, recipe, category
        self.parent = parent            # the Entry or PlannedCalc its geometry comes from
        self.orbitals = orbitals        # start from the parent's orbitals as well
        self.existing = None            # type: Optional[PlannedCalc]
        self.wanted = True
        self.possible = True            # False: what it would follow is not added
        self.calc = None                # type: Optional[PlannedCalc]
        root = parent.key if isinstance(parent, Entry) else getattr(parent, "id", None)
        self.key = (molecule.filename, recipe.name, root, after)


def plan(project, get_recipe, starts, recipes, category=None, follow_up=None,
         orbitals=False, follow_orbitals=False, choice=None):
    # type: (object, Callable, list, list, Optional[str], object, bool, bool, Optional[Dict]) -> List[Entry]
    """What would be added, the follow-ups last.

    starts      [(Molecule, None or the PlannedCalc whose geometry is taken), ...]
    category    None: that of the calculation it starts from
    follow_up   a recipe to run after each optimisation, or None
    choice      {Entry.key: bool}, rows the user has ticked or unticked
    """
    choice = choice or {}
    taken = {}
    for c in project.planned_calcs:
        mol, recipe = project.molecule_by_filename(c.molecule_filename), get_recipe(c.recipe_name)
        folder = (c.rundir if c.job_id else None) or (
            run_folders.target_folder(c, mol, recipe) if mol and recipe else None)
        if folder:
            taken.setdefault(run_folders.key(folder), c)

    def folder_key(entry, category):
        return run_folders.key(run_folders.folder(entry.molecule.filename, category, entry.recipe))

    def settle(entry):
        there = taken.get(folder_key(entry, entry.category))
        entry.existing = there if isinstance(there, PlannedCalc) else None
        entry.wanted = entry.possible and choice.get(entry.key, entry.existing is None)
        if entry.wanted:
            entry.category = run_folders.free_category(
                entry.category, lambda cat: folder_key(entry, cat) in taken)
            taken[folder_key(entry, entry.category)] = entry
        return entry

    first = [settle(Entry(mol, r, category or (parent.category if parent else "gen"),
                          parent=parent, orbitals=orbitals and parent is not None))
             for mol, parent in starts for r in recipes]
    later = []
    for e in first if follow_up is not None else ():
        if not is_opt(e.recipe):
            continue
        source = e if e.wanted else e.existing
        f = Entry(e.molecule, follow_up, (source or e).category, parent=source,
                  orbitals=follow_orbitals, after=e.recipe.name)
        f.possible = source is not None
        later.append(settle(f))
    return first + later


def create(entries):
    # type: (List[Entry]) -> List[PlannedCalc]
    """The calculations of the wanted rows, in order, not yet in the project."""
    out = []
    for e in entries:
        if not e.wanted:
            continue
        parent = e.parent.calc if isinstance(e.parent, Entry) else e.parent
        link = "parent:" + parent.id if parent is not None else None
        e.calc = PlannedCalc(
            id=new_calc_id(), molecule_filename=e.molecule.filename, recipe_name=e.recipe.name,
            category=e.category, geometry_source=link or "initial",
            parent_id=parent.id if parent is not None else None,
            orbital_source=link if e.orbitals else None)
        out.append(e.calc)
    return out


def count(entries):
    # type: (List[Entry]) -> str
    """"12 calculations: 6 OPT, 6 FREQ" for those that would be added."""
    kinds, n = [], {}
    for e in entries:
        if e.wanted:
            kind = e.recipe.calctype or "?"
            if kind not in n:
                kinds.append(kind)
            n[kind] = n.get(kind, 0) + 1
    total = sum(n.values())
    if not total:
        return "nothing"
    return "{} calculation{}: {}".format(total, "" if total == 1 else "s", ", ".join(
        "{} {}".format(n[k], k) for k in kinds))
