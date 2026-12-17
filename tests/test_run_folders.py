"""No finished result is replaced unasked (core/run_folders.py and its users)."""

import os
import subprocess

import pytest

from orca_workbench.core import headless, run_folders, slurm_runtime
from orca_workbench.core import project_runner as pr
from orca_workbench.core.project import PlannedCalc, save_project

from test_project_runner import _RECIPE, _RECIPE_SP, _project

GOOD = "lots of text\n                             ****ORCA TERMINATED NORMALLY****\n"
BAD = "ORCA finished by error termination in SCF\n"


def put(folder, name, text):
    os.makedirs(str(folder), exist_ok=True)
    with open(os.path.join(str(folder), name), "w", encoding="utf-8") as fh:
        fh.write(text)


def read(folder, name):
    with open(os.path.join(str(folder), name), encoding="utf-8") as fh:
        return fh.read()


def calc(cid, mol="000", category="gen", **kw):
    return PlannedCalc(id=cid, molecule_filename=mol, recipe_name=kw.pop("recipe", "R"),
                       category=category, **kw)


# ------------------------------------------------------------------------ core

def test_only_outputs_that_ended_normally_count(tmp_path):
    put(tmp_path, "000-12.out", GOOD)
    put(tmp_path, "000-13.out", BAD)
    put(tmp_path, "000_atom83.out", GOOD)        # ORCA's own, for an atom of the guess
    put(tmp_path, "000.inp", GOOD)
    assert run_folders.finished_outputs(str(tmp_path), "000") == ("000-12.out",)
    put(tmp_path, "000.out", GOOD)
    put(tmp_path, "renamed-14.out", GOOD)        # the molecule had another name then
    assert run_folders.finished_outputs(str(tmp_path), "000") == (
        "000-12.out", "000.out", "renamed-14.out")
    assert run_folders.finished_outputs(str(tmp_path), "000", only_this=True) == (
        "000-12.out", "000.out")
    assert run_folders.finished_outputs(str(tmp_path / "nothing"), "000") == ()


def split(calcs, everyone=None, active=(), finished=None, allowed=None):
    free, held = run_folders.check(
        calcs, everyone or calcs, folder_of=lambda c: "calcs/{}/{}".format(
            c.molecule_filename, c.category),
        is_active=lambda c: c.id in active,
        finished_in=lambda folder, c: (finished or {}).get(folder, ()),
        allowed=allowed)
    return [c.id for c in free], [(h.calc.id, h.kind, h.other.id if h.other else None)
                                  for h in held]


def test_what_may_go_ahead_and_what_not():
    a, b = calc("a"), calc("b", "001")
    assert split([a, b]) == (["a", "b"], [])
    # results in the folder, whoever made them
    assert split([a, b], finished={"calcs/000/gen": ("x.out",)}) == (
        ["b"], [("a", "results", None)])
    done = calc("done", job_id="7", rundir="calcs/000/gen")
    assert split([a], [a, done], finished={"calcs/000/gen": ("x.out",)}) == (
        [], [("a", "results", "done")])
    # agreed to, but only to the files that were named
    assert split([a], finished={"calcs/000/gen": ("x.out",)},
                 allowed=lambda c: ("x.out",)) == (["a"], [])
    assert split([a], finished={"calcs/000/gen": ("x.out", "y.out")},
                 allowed=lambda c: ("x.out",))[0] == []
    # a job that still runs there comes first, and cannot be agreed to
    assert split([a], [a, done], active=("done",), finished={"calcs/000/gen": ("x.out",)},
                 allowed=lambda c: ("x.out",)) == ([], [("a", "active", "done")])
    # two of one batch
    assert split([a, calc("a2"), b]) == (["a", "b"], [("a2", "twice", "a")])


def test_which_planned_ones_share_a_folder():
    folder = lambda c: "calcs/{}/{}".format(c.molecule_filename, c.category)
    first, second, other = calc("1"), calc("2"), calc("3", "001")
    assert run_folders.shared([first, second, other], folder) == {"2": first}
    done = calc("9", job_id="5", rundir="calcs/000/gen")
    assert run_folders.shared([first, second, done], folder) == {"1": done, "2": done}
    # renamed since it was submitted: what counts is where its files are
    moved = calc("9", "xyz", job_id="5", rundir="calcs/000/gen")
    assert run_folders.shared([first, moved], folder) == {"1": moved}


def test_next_free_category():
    assert run_folders.free_category("gen", lambda c: False) == "gen"
    assert run_folders.free_category("gen", lambda c: c in ("gen", "gen_2")) == "gen_3"


# -------------------------------------------------------------------- headless

@pytest.fixture
def two_steps(tmp_path):
    """A project with a finished OPT and a SP that has not run."""
    proj = _project(tmp_path, [_RECIPE, _RECIPE_SP])
    folder = "calcs/000/gen/OPT/HF_STO-3G/t"
    opt = calc("opt", recipe="TEST OPT", exported=True, job_id="41", rundir=folder)
    sp = calc("sp", recipe="TEST SP", geometry_source="parent:opt", parent_id="opt")
    proj.planned_calcs += [opt, sp]
    put(tmp_path / folder, "000-41.out", GOOD)
    put(tmp_path / folder, "000.inp", "! the old input\n")
    put(tmp_path / folder, "000.xyz", "1\nE -1.0\nO 0.0 0.0 0.5\n")
    save_project(proj)
    return proj


def fake_orca(monkeypatch):
    ran = []

    def run(cmd, cwd=None, stdout=None, stderr=None):
        ran.append(os.path.relpath(cwd).replace("\\", "/").split("calcs/")[-1])
        stdout.write(GOOD)

        class P(object):
            returncode = 0
        return P()
    monkeypatch.setattr(subprocess, "run", run)
    return ran


def test_headless_run_leaves_finished_ones_alone(two_steps, tmp_path, monkeypatch):
    ran, log = fake_orca(monkeypatch), []
    summary = pr.ProjectRunner(two_steps, log=log.append).execute(force="local")
    assert [r.split("/")[2] for r in ran] == ["SP"]
    assert summary["launched"] == 1 and summary["skipped"] == 1
    assert read(tmp_path / "calcs/000/gen/OPT/HF_STO-3G/t", "000.inp") == "! the old input\n"
    assert any("LEFT OUT 000 / TEST OPT" in m and "000-41.out" in m for m in log)
    # the follow-up starts from the finished geometry
    assert "0.5" in read(tmp_path / "calcs/000/gen/SP/HF_STO-3G/t", "000.inp")


def test_headless_run_again_does_nothing(two_steps, monkeypatch):
    ran = fake_orca(monkeypatch)
    pr.ProjectRunner(two_steps, log=lambda m: None).execute(force="local")
    del ran[:]
    log = []
    assert pr.execute_project_file(two_steps.path, force="local", log=log.append).startswith(
        "nothing to do")
    assert ran == []


def test_headless_submission_waits_for_a_job_that_is_queued(two_steps, tmp_path, monkeypatch):
    os.remove(str(tmp_path / "calcs/000/gen/OPT/HF_STO-3G/t/000-41.out"))
    sent = []
    monkeypatch.setattr(pr.slurm_runtime, "query_states", lambda *a, **k: {"41": "RUNNING"})
    monkeypatch.setattr(pr.slurm_runtime, "submit", lambda path, root, dependency=None: (
        sent.append((path, dependency)) or "99", None))
    pr.ProjectRunner(two_steps, log=lambda m: None).execute(force="slurm")
    assert len(sent) == 1 and "/SP/" in sent[0][0] and "41" in str(sent[0][1])
    assert read(tmp_path / "calcs/000/gen/OPT/HF_STO-3G/t", "000.inp") == "! the old input\n"


def test_headless_run_checks_the_condition_of_a_finished_source(two_steps, monkeypatch):
    """Freshly computed sources are judged by the job itself; one that was finished
    before this run has to be judged here, or the calc would run in spite of it."""
    ran = fake_orca(monkeypatch)
    two_steps.planned_calcs[1].gate = {"source": "opt", "predicate": "no_imaginary_freqs"}
    summary = pr.ProjectRunner(two_steps, log=lambda m: None).execute(force="local")
    assert ran == [] and summary["skipped"] == 2


def test_single_input_is_not_run_over_its_result(tmp_path, monkeypatch):
    ran = fake_orca(monkeypatch)
    put(tmp_path, "water.inp", "! HF STO-3G\n* xyz 0 1\nO 0.0 0.0 0.0\n*\n")
    put(tmp_path, "other-3.out", GOOD)
    assert headless.run_infile(str(tmp_path / "water.inp"), force="local").startswith("ran")
    again = headless.run_infile(str(tmp_path / "water.inp"), force="local")
    assert again.startswith("error") and "water.out" in again
    assert len(ran) == 1


# -------------------------------------------------------------- the real window

@pytest.fixture
def shared_folder(gui, monkeypatch):
    """A finished OPT, and a second calculation with the same molecule, recipe and
    category. `gui.answers`: what is clicked in the question window, in turn."""
    from orca_workbench.ui import results_dialog
    from test_windows import add_calc, add_molecule
    add_molecule(gui)
    done = add_calc(gui, "done")
    gui.calculations._build_calcs([done])
    done.job_id = "41"
    put(os.path.join(gui.folder, done.rundir), "000-41.out", GOOD)
    put(os.path.join(gui.folder, done.rundir), "000.gbw", "orbitals")
    gui.again = add_calc(gui, "again")
    gui.done = done
    gui.inp = os.path.join(gui.folder, done.rundir, "000.inp")
    put(os.path.dirname(gui.inp), "000.inp", "! the old input\n")
    gui.answers, gui.asked = [], []

    def ask(parent, held, n_total, verb, name_of):
        gui.asked.append((verb, [h.calc.id for h in held]))
        return gui.answers.pop(0)
    monkeypatch.setattr(results_dialog, "ask", ask)
    gui.sent = []
    monkeypatch.setattr(slurm_runtime, "sbatch_available", lambda: True)
    monkeypatch.setattr(slurm_runtime, "query_name_map", lambda *a, **k: {})
    monkeypatch.setattr(slurm_runtime, "submit", lambda path, root, dependency=None: (
        gui.sent.append(path) or str(100 + len(gui.sent)), None))
    gui.boxes.answer = True
    return gui


def old_input(gui):
    return read(gui.folder, os.path.relpath(gui.inp, gui.folder)) == "! the old input\n"


def test_table_shows_who_shares_a_folder(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    assert tab.tree.item("again", "tags") == ("check",)
    assert "needs another category" in tab.tree.item("again", "values")
    assert "done" in tab.tree.item("done", "tags")
    assert "1 calculation (orange)" in tab.notices.text("shared")
    tab._separate_shared()
    assert gui.again.category == "gen_2"
    assert tab.notices.text("shared") is None
    assert tab.tree.item("again", "tags") == ("notbuilt",)
    gui.app.on_undo()
    assert gui.again.category == "gen" and tab.notices.text("shared")


def test_status_says_what_it_waits_for(shared_folder):
    """The same recipe again, from the geometry of the first: orange, because both use one
    folder, but the text speaks of what comes next."""
    gui, tab = shared_folder, shared_folder.calculations
    first = add_calc_like(gui, "first", "other")
    second = add_calc_like(gui, "second", "other", parent="first")
    tab.refresh()
    assert tab.tree.item("second", "tags") == ("check",)
    assert "awaiting OPT 000" in tab.tree.item("second", "values")
    second.category = "free"
    tab.refresh()
    assert tab.tree.item("second", "tags") == ("waiting",)
    assert "awaiting OPT 000" in tab.tree.item("second", "values")
    assert first.category == "other"


def add_calc_like(gui, name, category, parent=None):
    from test_windows import add_calc
    calc = add_calc(gui, name)
    calc.category = category
    if parent:
        calc.geometry_source, calc.parent_id = "parent:" + parent, parent
    return calc


def test_build_asks_before_it_replaces(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    gui.answers = ["leave"]
    assert tab._build_calcs([gui.again]) == 0
    assert gui.asked == [("build", ["again"])] and old_input(gui)
    assert "1 left out" in gui.app.status_var.get()
    gui.answers = [None]                      # Cancel
    assert tab._build_calcs([gui.again]) == 0 and old_input(gui)
    gui.answers = ["replace"]
    assert tab._build_calcs([gui.again]) == 1 and not old_input(gui)
    # Submit does not ask a second time for the same files
    tab.tree.selection_set("again")
    tab.on_submit()
    assert len(gui.asked) == 3 and len(gui.sent) == 1


def test_the_script_of_a_build_knows_what_may_be_replaced(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    gui.answers = ["replace"]
    tab._build_calcs([gui.again])
    script = open(os.path.join(gui.project.root(), "submit_all.sh")).read()
    line = [ln for ln in script.splitlines() if ln.startswith("submit calcs/")]
    assert len(line) == 1 and line[0].endswith(" 000 000-41.out")


def test_build_of_everything_passes_over_finished_ones(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    tab.tree.selection_set(())
    tab.on_build()
    assert gui.asked == [] and old_input(gui) and gui.done.job_id == "41"
    assert "2 left out" in gui.app.status_var.get()


def test_submit_asks_for_what_was_built_earlier(shared_folder):
    """Built before this version, or before the app was restarted."""
    gui, tab = shared_folder, shared_folder.calculations
    gui.answers = ["replace"]
    tab._build_calcs([gui.again])
    tab._may_replace.clear()
    gui.answers = ["leave", "replace"]
    tab.tree.selection_set("again")
    tab.on_submit()
    assert gui.asked[-1] == ("submit", ["again"]) and gui.sent == []
    tab.on_submit()
    assert len(gui.sent) == 1


def test_unattended_and_pipeline_ask_too(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    gui.answers = ["leave", "leave", "replace"]
    tab.submit_unattended(["again", "done"])
    assert gui.sent == [] and old_input(gui)
    tab.start_pipeline(["again", "done"])
    assert gui.sent == [] and old_input(gui)
    tab.submit_unattended(["again", "done"])
    assert len(gui.sent) == 1 and not old_input(gui)
    assert [v for v, _ids in gui.asked] == ["submit", "run", "submit"]


def test_nothing_is_written_behind_a_running_job(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    tab._squeue_states = {"41": "RUNNING"}
    assert tab._build_calcs([gui.again]) == 0
    assert gui.asked == [] and old_input(gui)       # no question: it is never right


def test_the_function_that_writes_refuses_by_itself(shared_folder):
    gui, tab = shared_folder, shared_folder.calculations
    from orca_workbench.core import slurm as slurm_mod
    mol = gui.project.molecules[0]
    with pytest.raises(ValueError, match="finished results"):
        tab._build_one(gui.again, mol, gui.app.get_recipe(gui.again.recipe_name),
                       slurm_mod.load_template())
    assert old_input(gui)


def test_question_window(shared_folder):
    from orca_workbench.core.run_folders import Held
    from orca_workbench.ui.results_dialog import ResultsDialog
    gui, tab = shared_folder, shared_folder.calculations
    held = [Held(gui.again, "results", "calcs/000/gen/OPT", gui.done, ("000-41.out",))]
    for press, answer in ((lambda d: d.event_generate("<Escape>"), None),
                          (lambda d: d._done("leave"), "leave")):
        d = ResultsDialog(tab, held, 1, "build", tab._name_of)
        gui.update()
        press(d)
        gui.update()
        assert not d.winfo_exists() or answer is None
        if d.winfo_exists():
            d.destroy()
        assert d.answer == answer
