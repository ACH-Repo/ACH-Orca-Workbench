"""Where to find the geometry of a calculation, for another one that starts from it.

An optimisation writes it: <molecule>.xyz in its run folder. A FREQ, an SP or an
NMR job writes none (checked with ORCA 6.0.1). It leaves the geometry it was given,
so that one is taken: the coordinates in its input or the file its input reads, or,
before it is built, what it is going to start from. One function for the app, the
SLURM chain and the headless run.
"""

import os
import re

from orca_workbench.core import inputs, run_folders
from orca_workbench.core.coords import read_xyz

# Jobs that calculate something at one geometry and keep it. Any other kind is taken
# to write a geometry of its own.
_KEEP = ("SP", "FREQ", "NUMFREQ", "NMR", "EPR", "TDDFT", "ENGRAD")
_OPT_KEYWORD = re.compile(r"(?im)^[ \t]*!(?:[^#\n]*[ \t])?\S*OPT(?:TS|H)?(?=[ \t\r#]|$)")
_XYZFILE = re.compile(r"(?im)^[ \t]*\*[ \t]*xyzfile[ \t]+[+-]?\d+[ \t]+\d+[ \t]+(\S.*?)[ \t]*$")


def keeps_geometry(recipe):
    # type: (object) -> bool
    """Whether a run of this recipe ends at the geometry it started from."""
    return ((getattr(recipe, "calctype", None) or "").upper() in _KEEP
            and not _OPT_KEYWORD.search(getattr(recipe, "template", None) or ""))


def find(project, parent, get_recipe):
    # type: (object, object, object) -> object
    """Absolute path of an .xyz, or of an .inp that holds the coordinates. The file
    may not be there yet. None if nothing is known."""
    root, seen = project.root(), set()

    def at(*parts):
        return os.path.abspath(os.path.join(root, *parts))

    calc = parent
    while calc is not None and calc.id not in seen:
        seen.add(calc.id)
        mol = project.molecule_by_filename(calc.molecule_filename)
        recipe = get_recipe(calc.recipe_name)
        folder = calc.rundir or (
            run_folders.target_folder(calc, mol, recipe) if mol and recipe else None)
        own = at(folder, calc.molecule_filename + ".xyz") if folder else None
        if recipe is None or not keeps_geometry(recipe) or (own and os.path.isfile(own)):
            return own
        if folder and (calc.exported or calc.job_id):
            given = _given(at(calc.inp_path or os.path.join(
                folder, calc.molecule_filename + ".inp")))
            if given:
                return given
        source = calc.geometry_source or "initial"
        if source.startswith("file:"):
            return at(source[len("file:"):])
        if not source.startswith("parent:"):
            return at(mol.xyz_path) if mol and mol.xyz_path else None
        calc = project.calc_by_id(source[len("parent:"):])
    return None


def _given(inp):
    """The file with the coordinates this input uses, if it is there."""
    try:
        with open(inp, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    named = _XYZFILE.search(text)
    if named:
        path = os.path.join(os.path.dirname(inp), named.group(1).strip('"'))
        return os.path.abspath(path) if os.path.isfile(path) else None
    try:
        return inp if inputs.extract_atoms_from_inp(text) else None
    except ValueError:
        return None


def read(path):
    # type: (str) -> list
    """The atoms in a file found by find()."""
    if path.endswith(".inp"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return inputs.extract_atoms_from_inp(f.read())
    return read_xyz(path)[0]
