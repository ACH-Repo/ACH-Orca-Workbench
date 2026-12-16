"""What goes along when a project is saved in another folder.

The project file names its files relative to the folder it is in, so without them
the saved project would point at nothing: the structures (XYZ_INI, TRANSFORM), the
starting geometries of single calculations, the pictures of the Workflow tab and
the project's own recipes. The results in calcs/ stay: they can be many gigabytes,
and running jobs write there. Nothing in the old folder is changed.
"""

import filecmp
import os
import shutil
from typing import List, NamedTuple

from orca_workbench.core import inputs as inputs_mod


class Plan(NamedTuple):
    structures: List[str]       # relative paths, with /
    others: List[str]
    missing: List[str]          # named by the project, but not there
    in_the_way: List[str]       # other files of the same name at the new place


def _inside(path):
    return bool(path) and not os.path.isabs(path) and not path.startswith("..")


def plan(project, old_root, new_root):
    # type: (object, str, str) -> Plan
    """Which files have to be copied. Empty if both folders are the same."""
    if _same(old_root, new_root):
        return Plan([], [], [], [])
    structures = [m.xyz_path for m in project.molecules]
    others = [c.geometry_source[len("file:"):] for c in project.planned_calcs
              if c.geometry_source.startswith("file:")]
    others += [(n.get("config") or {}).get("path")
               for n in ((project.workflow or {}).get("nodes") or []) if n.get("type") == "image"]
    if inputs_mod.PROJECT_RECIPES in project.recipe_dirs:
        folder = os.path.join(old_root, inputs_mod.PROJECT_RECIPES)
        if os.path.isdir(folder):
            others += ["{}/{}".format(inputs_mod.PROJECT_RECIPES, n)
                       for n in sorted(os.listdir(folder)) if n.endswith(".json")]
    out, seen = Plan([], [], [], []), set()
    for wanted, group in ((structures, out.structures), (others, out.others)):
        for rel in wanted:
            rel = (rel or "").replace("\\", "/")
            if not _inside(rel) or rel in seen:
                continue
            seen.add(rel)
            src, dst = os.path.join(old_root, rel), os.path.join(new_root, rel)
            if not os.path.isfile(src):
                out.missing.append(rel)
                continue
            group.append(rel)
            if os.path.exists(dst) and not (
                    os.path.isfile(dst) and filecmp.cmp(src, dst, shallow=False)):
                out.in_the_way.append(rel)
    return out


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def copy(files, old_root, new_root):
    # type: (List[str], str, str) -> List[str]
    """Copy them. Returns what went wrong, one line per file."""
    errors = []
    for rel in files:
        dst = os.path.join(new_root, rel)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(old_root, rel), dst)
        except OSError as e:
            errors.append("{}: {}".format(rel, e))
    return errors


def summary(p, project, old_root):
    # type: (Plan, object, str) -> str
    """For the status line: what came along and what did not."""
    came = []
    if p.structures:
        came.append(_count(len(p.structures), "structure"))
    if p.others:
        came.append(_count(len(p.others), "other file"))
    text = "Copied along: {}.".format(" and ".join(came)) if came else ""
    if p.missing:
        text += " {} not there: {}{}.".format(
            _count(len(p.missing), "file") + (" was" if len(p.missing) == 1 else " were"),
            p.missing[0], ", ..." if len(p.missing) > 1 else "")
    n = sum(1 for c in project.planned_calcs if c.rundir)
    if n:
        text += " Not copied: the inputs and results of {}, still in {}.".format(
            _count(n, "calculation"), os.path.join(old_root, "calcs"))
    return text.strip()


def _count(n, what):
    return "{} {}{}".format(n, what, "" if n == 1 else "s")
