"""orca-workbench --macro FILE.py PROJECT.orcast [--apply]: a macro without a window.

Prints the same preview as the window and changes nothing. With --apply the project file
is written as well, after a copy of it has been put beside it. Nothing is submitted.
"""

import datetime
import os
import shutil

from orca_workbench.core import calc_state
from orca_workbench.core import coords
from orca_workbench.core import inputs
from orca_workbench.core import macro_run
from orca_workbench.core import open_projects
from orca_workbench.core import slurm_runtime
from orca_workbench.core.project import load_project, save_project
from orca_workbench.core.project_runner import _resolve_recipe_dirs


def preview(result):
    # type: (macro_run.Result) -> str
    """The preview as text."""
    changes = result.changes
    out = [changes.headline() + "."] + result.notes
    rows = changes.rows()
    if rows:
        widths = [max(len(r[i]) for r in rows) for i in (0, 1)]
        out += [""] + ["  {:<{}}  {:<{}}  {}".format(r[0], widths[0], r[1], widths[1], r[2])
                       for r in rows]
    if result.output.strip():
        out += ["", "What the macro printed:", result.output.rstrip("\n")]
    return "\n".join(out)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _backup(path):
    # type: (str) -> str
    """A copy beside the project file, under a name that is not there yet."""
    stem, ext = os.path.splitext(path)
    name = "{}_{:%Y-%m-%d_%H%M%S}_before_macro".format(stem, datetime.datetime.now())
    copy, i = name + ext, 2
    while os.path.exists(copy):
        copy, i = "{}_{}{}".format(name, i, ext), i + 1
    shutil.copy2(path, copy)
    return copy


def run(macro, project_path, apply=False, say=print):
    # type: (str, str, bool, object) -> int
    """Returns the exit code: 0 done, 1 the macro or the writing failed, 2 not even tried."""
    for path, what in ((macro, "macro"), (project_path, "project")):
        if not os.path.isfile(path):
            say("error: there is no {} {}".format(what, path))
            return 2
    try:
        content = _read(project_path)
        project = load_project(project_path)
        source = macro_run.read_source(macro)
    except Exception as e:
        say("error: {}".format(e))
        return 2
    open_by = open_projects.where_open(project_path)
    if apply and open_by:
        say("error: {} is open in Orcastrator ({}). Close it there, or run the macro there with "
            "Macro > Run macro... . Nothing has changed.".format(
                os.path.basename(project_path), open_by))
        return 2
    recipes = inputs.load_recipes_from_dirs(_resolve_recipe_dirs(project))
    queue = slurm_runtime.query_states() if any(
        c.job_id for c in project.planned_calcs) else None
    process = macro_run.Run(source, macro, project, recipes,
                            calc_state.states(project, queue, bool(open_by)))
    try:
        result = process.wait()
    finally:
        process.stop()
    if result.error:
        say("error: nothing has changed. {}".format(result.message()))
        if result.error["details"]:
            say(result.error["details"])
        if result.output.strip():
            say("\nWhat the macro printed until then:\n" + result.output.rstrip("\n"))
        return 1
    say(preview(result))
    if not macro_run.uses_project(source):
        say("\n" + macro_run.NOT_A_MACRO)
    if result.changes.empty:
        return 0
    if not apply:
        say("\nThis is a preview, nothing has changed. {}".format(
            "The project is open in Orcastrator: run the macro there with Macro > Run macro... ."
            if open_by else "Add --apply to write it into the project."))
        return 0
    try:
        if _read(project_path) != content or open_projects.where_open(project_path):
            say("\nerror: the project file was changed or opened in the meantime. Nothing has "
                "changed, run the macro again.")
            return 1
        copy = _backup(project_path)
        result.changes.write_files(project.root())
        touched = result.changes.put_into(project)
        save_project(project, project_path)
    except OSError as e:
        say("\nerror: the project file has not been changed: {}".format(e))
        return 1
    for mol in touched:
        try:        # the comment line of the .xyz says what the project says
            coords.set_xyz_comment(os.path.join(project.root(), mol.xyz_path or ""),
                                   mol.xyz_metadata())
        except OSError:
            pass
    say("\nWritten into {}. The project as it was before: {}\nNothing has been submitted: open "
        "the project in Orcastrator for that.".format(project_path, copy))
    return 0
