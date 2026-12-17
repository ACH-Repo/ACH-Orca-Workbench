"""The editable SLURM template: a per-machine config override wins over the
packaged default, an explicit path always wins, and required placeholders are
detectable for a save-time warning.

Run:  python -m pytest tests/test_slurm_template.py -q
"""

import json

import pytest

from orca_workbench.core import slurm, config
from orca_workbench.core.project import PlannedCalc, Project, load_project, save_project


def test_explicit_path_wins(tmp_path):
    p = tmp_path / "t.sh"
    p.write_text("EXPLICIT !!##RUNDIR##!!\n", encoding="utf-8")
    assert "EXPLICIT" in slurm.load_template(str(p))


def test_config_override_preferred(monkeypatch):
    monkeypatch.setattr(config, "get",
                        lambda k, d=None: "MY TEMPLATE !!##CORES##!!\n" if k == slurm.CONFIG_KEY else d)
    assert "MY TEMPLATE" in slurm.load_template()


def test_default_used_when_no_override(monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, d=None: "")
    t = slurm.load_template()
    assert "#SBATCH --partition" in t          # the packaged default


def test_default_template_text_has_partition():
    assert "--partition=" in slurm.default_template_text()


def test_missing_required_placeholders():
    assert slurm.missing_required_placeholders("nothing here") == list(slurm.REQUIRED_PLACEHOLDERS)
    full = "x !!##CORES##!! y !!##RUNDIR##!! z !!##INPFILE##!!"
    assert slurm.missing_required_placeholders(full) == []


# --- what the packaged job script does (1.7.0) ---

def test_the_job_script_tells_slurm_how_orca_ended():
    t = slurm.default_template_text()
    assert "ORCA_STATUS=$?" in t
    assert "ORCA TERMINATED NORMALLY" in t                  # an exit 0 after an error
    assert t.rstrip().endswith("exit ${ORCA_STATUS}")


def test_the_job_script_leaves_orca_scratch_files_on_the_node():
    t = slurm.default_template_text()
    assert "${LOCAL_COMPUTE_DIRECTORY}/*.tmp.*" in t


def test_the_packaged_script_has_every_fix():
    assert slurm.missing_fixes(slurm.default_template_text()) == []
    assert slurm.override_missing_fixes(get=lambda k, d=None: "") == []


def test_an_own_script_saved_from_an_older_version_is_pointed_out():
    old = ("#SBATCH --partition=short\n!!##CORES##!! !!##RUNDIR##!! !!##INPFILE##!!\n"
           "  rm --force *.tmp\nwait\n")
    missing = slurm.override_missing_fixes(get=lambda k, d=None: old)
    assert len(missing) == 2
    assert "afterok" in missing[0] and "scratch" in missing[1]


def test_rendering_keeps_the_exit_status_lines():
    out = slurm.render_slurm(slurm.default_template_text(), inp_filename="m.inp",
                             rundir="calcs/m", jobname="m", cores=4, usermail="")
    assert "exit ${ORCA_STATUS}" in out and "!!##" not in out


def test_building_with_an_outdated_own_script_says_so_once(monkeypatch):
    from types import SimpleNamespace
    from orca_workbench.ui import calculations_tab as ct
    monkeypatch.setattr(ct.slurm_mod, "override_missing_fixes", lambda: ["fix A", "fix B"])
    shown = []
    monkeypatch.setattr(ct.messagebox, "showwarning", lambda *a, **k: shown.append(a))
    logged = []
    stub = SimpleNamespace(_log=logged.append, app=SimpleNamespace(project=Project()))
    ct.CalculationsTab._note_template_fixes(stub)
    ct.CalculationsTab._note_template_fixes(stub)
    assert len(shown) == 1                                   # the window once
    assert sum("fix A" in ln for ln in logged) == 2          # the log every build


# --- a script for one project only ---

MINE = slurm.default_template_text().replace(
    "#SBATCH --mem=60G\n", "#SBATCH --mem=60G\n#SBATCH --exclude=cstd01-010\n")


@pytest.fixture
def general(monkeypatch):
    """The general script of the user: general["text"], empty for the packaged one."""
    has = {"text": ""}
    monkeypatch.setattr(config, "get",
                        lambda k, d=None: has["text"] if k == slurm.CONFIG_KEY else d)
    return has


def test_the_script_of_a_project_wins_for_that_project_only(general):
    general["text"] = "GENERAL\n"
    assert slurm.load_template(project=Project(slurm_template=MINE)) == MINE
    assert slurm.load_template(project=Project()) == slurm.load_template() == "GENERAL\n"


def test_it_is_saved_in_the_project_file(tmp_path):
    path = str(tmp_path / "a.orcast")
    save_project(Project(slurm_template=MINE), path)
    assert load_project(path).slurm_template == MINE
    save_project(Project(), path)
    with open(path, encoding="utf-8") as f:
        assert "slurm_template" not in json.load(f)      # a project without one looks as before


def test_a_new_script_means_building_again(general):
    calcs = [PlannedCalc(id=i, molecule_filename="m", recipe_name="r", exported=built, job_id=job)
             for i, built, job in (("built", True, None), ("sent", True, "41"),
                                   ("new", False, None))]
    p = Project(planned_calcs=calcs)
    assert slurm.set_project_template(p, slurm.default_template_text()) is None
    assert slurm.set_project_template(p, MINE) == 1 and p.slurm_template == MINE
    assert [c.exported for c in calcs] == [False, True, False]
    assert slurm.set_project_template(p, MINE + "\n") is None
    assert slurm.set_project_template(p, slurm.default_template_text()) == 0
    assert p.slurm_template == ""


def test_the_log_says_how_it_differs(general):
    assert slurm.project_template_notes(Project()) == []
    notes = slurm.project_template_notes(Project(slurm_template=MINE))
    assert len(notes) == 2 and notes[0].endswith("Compared with the general one:")
    assert notes[1] == "  + #SBATCH --exclude=cstd01-010"
    notes = slurm.project_template_notes(Project(slurm_template="short\n"), most=3)
    assert "more lines" in notes[4] and "2 fixes" in notes[5] and "afterok" in notes[6]


def test_a_headless_run_uses_it(general, monkeypatch, tmp_path):
    from orca_workbench.core import project_runner
    runner = project_runner.ProjectRunner.__new__(project_runner.ProjectRunner)
    runner.project, runner._jobs, logged = Project(slurm_template=MINE), {}, []
    runner.log = logged.append
    asked = []
    monkeypatch.setattr(project_runner.slurm_mod, "load_template",
                        lambda path=None, project=None: asked.append(project) or MINE)
    runner._execute_slurm([], 0)
    assert asked[0] is runner.project and "its own SLURM script" in logged[0]
