"""Whose results a run folder holds, and which calculations must not write there.

The run folder of a calculation follows from its molecule, category and recipe
(calcs/<molecule>/<category>/<type>/<method>/<variant>), so two calculations with
the same three share one. The second one would replace the input of the first when
it is built, and its .gbw, .hess and .xyz when its job copies them back.

`check()` is asked before anything is built, submitted or run. The app then asks
the user; the headless run leaves those calculations out. No Tk and no SLURM here:
what the caller knows about states comes in as functions.
"""

import os
import re
from typing import Callable, List, NamedTuple, Optional, Tuple

from orca_workbench.core import inputs as inputs_mod
from orca_workbench.core import orca_parser

RESULTS = "results"     # the folder holds a finished calculation
ACTIVE = "active"       # a job of another calculation is queued or running there
TWICE = "twice"         # an earlier one of the same batch writes there too


class Held(NamedTuple):
    """A calculation that would write over something."""
    calc: object
    kind: str
    folder: str
    other: Optional[object]     # the calculation it would write over, if known
    files: Tuple[str, ...]      # the finished outputs (RESULTS)


def folder(molecule, category, recipe):
    # type: (str, str, object) -> str
    """calcs/<molecule>/<category>/<type>/<method>[/<variant>]. Every part is made
    safe: a space in it breaks the #SBATCH --output line and the cd/cp lines."""
    parts = [molecule, category] + list(recipe.path_parts())
    return "/".join(["calcs"] + [inputs_mod.safe_path_component(p) for p in parts])


def target_folder(calc, mol, recipe):
    # type: (object, object, object) -> str
    """The folder `calc` is built into, relative to the project."""
    return folder(mol.filename, calc.category, recipe)


def key(folder):
    # type: (str) -> str
    """The same for every spelling of one folder (Windows does not tell apart
    calcs/A and calcs/a)."""
    return os.path.normcase(os.path.normpath(folder))


# <name>-<job number>.out (SLURM) and <name>-local.out (run on this computer). Not
# the outputs of ORCA's own side calculations, <name>_atom83.out.
_JOB_OUT = re.compile(r"-(\d+|local)\.out$")


def finished_outputs(folder_abs, name, only_this=False, read=None):
    # type: (str, str, bool, Optional[Callable]) -> Tuple[str, ...]
    """File names of the ORCA outputs in the folder that ended normally. `name` is
    the molecule's: <name>.out is what ORCA run by hand leaves. A run folder belongs
    to one molecule; in any other folder, `only_this` looks at outputs of `name`."""
    read = read or orca_parser.read_tail
    try:
        names = sorted(os.listdir(folder_abs))
    except OSError:
        return ()
    return tuple(
        n for n in names
        if (n == name + ".out" or _JOB_OUT.search(n))
        and (not only_this or n.startswith((name + ".", name + "-")))
        and orca_parser.ended_normally(read(os.path.join(folder_abs, n))))


def check(calcs, everyone, folder_of, is_active, finished_in, allowed=None):
    # type: (list, list, Callable, Callable, Callable, Optional[Callable]) -> Tuple[list, List[Held]]
    """Split `calcs`, which are about to be built, submitted or run in this order,
    into (those that replace nothing, [Held, ...]).

    everyone          all calculations of the project
    folder_of(calc)   its run folder, or None if that is not known
    is_active(calc)   its job is queued or running
    finished_in(folder, calc)   names of finished outputs there
    allowed(calc)     names of outputs the user has already agreed to replace
    """
    free, held, taken, users = [], [], {}, {}
    for o in everyone:
        its = o.rundir or folder_of(o)
        if its:
            users.setdefault(key(its), []).append(o)
    for c in calcs:
        its = folder_of(c)
        if not its:
            free.append(c)
            continue
        others = [o for o in users.get(key(its), ()) if o is not c]
        running = [o for o in others if is_active(o)]
        if running:
            held.append(Held(c, ACTIVE, its, running[0], ()))
            continue
        first = taken.setdefault(key(its), c)
        if first is not c:
            held.append(Held(c, TWICE, its, first, ()))
            continue
        files = finished_in(its, c)
        if files and not set(files) <= set(allowed(c) if allowed else ()):
            owner = next((o for o in others if o.job_id), c if c.job_id else None)
            held.append(Held(c, RESULTS, its, owner, tuple(files)))
            continue
        free.append(c)
    return free, held


def shared(everyone, folder_of):
    # type: (list, Callable) -> dict
    """{calc id: the calculation whose folder it would write into}, for those that
    have not been submitted. Of several that are all still planned, the first one
    keeps the folder."""
    owners, out = {}, {}
    for c in everyone:
        if c.job_id:
            owners.setdefault(key(c.rundir or folder_of(c) or c.id), c)
    for c in everyone:
        its = None if c.job_id else folder_of(c)
        if its:
            have = owners.setdefault(key(its), c)
            if have is not c:
                out[c.id] = have
    return out


def free_category(category, taken):
    # type: (str, Callable) -> str
    """`category`, or `category_2`, `category_3`, ... : the first for which
    `taken(category)` is false."""
    i, out = 2, category
    while taken(out):
        out = "{}_{}".format(category, i)
        i += 1
    return out


def why(held, name):
    # type: (Held, Callable) -> str
    """One line for the log. `name(calc)` is how the caller calls a calculation."""
    if held.kind == ACTIVE:
        return "a job of {} is still using its folder {}".format(name(held.other), held.folder)
    if held.kind == TWICE:
        return "it has the same folder as {}: {}".format(name(held.other), held.folder)
    return "its folder {} holds finished results ({})".format(held.folder, ", ".join(held.files))
