"""orca-workbench --macro FILE PROJECT [--apply], and who has a project open."""

import glob
import json
import os
import subprocess
import sys

import pytest

from orca_workbench.core import calc_state, coords, macro_cli, open_projects
from orca_workbench.core.project import (Molecule, PlannedCalc, Project, load_project,
                                         save_project)
from test_macro import PEROXIDE, WATER

ADD = '''
mol = project.add_molecule("a.xyz", charge=0)
opt = mol.add_calc("OPT fast (r2SCAN-3c)", constraints=[("B", 1, 2, 1.5)])
opt.derive("DEFAULT FREQ (B3LYP)")
project.molecule("old").change(charge=1)
print("hello")
'''


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(run(source, **kw) -> (exit code, output), project file)"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    root = str(tmp_path / "p")
    coords.write_xyz(os.path.join(root, "a.xyz"), PEROXIDE)
    coords.write_xyz(os.path.join(root, "XYZ_INI", "old.xyz"), WATER, {"charge": 0})
    path = save_project(Project(molecules=[Molecule(
        name="old", filename="old", generated=True, xyz_path="XYZ_INI/old.xyz")]),
        os.path.join(root, "p.orcast"))

    def run(source, **kw):
        macro, said = os.path.join(root, "m.py"), []
        with open(macro, "w") as f:
            f.write(source)
        code = macro_cli.run(macro, path, say=said.append, **kw)
        return code, "\n".join(said)
    return run, path


def _files(path):
    root = os.path.dirname(path)
    return {f: open(f, "rb").read() for f in glob.glob(os.path.join(root, "**", "*"),
                                                       recursive=True)
            if os.path.isfile(f) and not f.endswith("m.py")}


def test_preview_changes_nothing(world):
    run, path = world
    before = _files(path)
    code, text = run(ADD)
    assert code == 0 and _files(path) == before
    assert text.startswith("1 molecule and 2 calculations added, 1 molecule changed.")
    assert "\n  new molecule      a    charge 0, multiplicity 1, 4 atoms\n" in text
    assert "hello" in text and "Add --apply to write it into the project." in text


def test_apply_writes_the_project_and_a_copy_of_the_old_one(world):
    run, path = world
    before = _files(path)
    code, text = run(ADD, apply=True)
    assert code == 0 and "Nothing has been submitted" in text
    p = load_project(path)
    assert [m.filename for m in p.molecules] == ["old", "a"] and p.molecules[0].charge == 1
    assert [c.parent_id for c in p.planned_calcs] == [None, p.planned_calcs[0].id]
    assert coords.read_xyz(os.path.join(p.root(), "XYZ_INI", "old.xyz"))[1]["charge"] == 1
    assert len(coords.read_xyz(os.path.join(p.root(), "XYZ_INI", "a.xyz"))[0]) == 4
    copies = glob.glob(os.path.join(p.root(), "p_*_before_macro.orcast"))
    assert len(copies) == 1 and open(copies[0], "rb").read() == before[path]
    code, text = run(ADD, apply=True)               # once more: nothing to do, no copy
    assert code == 0 and text.startswith("Nothing would change.")
    assert len(glob.glob(os.path.join(p.root(), "p_*_before_macro.orcast"))) == 1


def test_paths_as_they_are_typed(world, monkeypatch):
    """Relative to the folder one is in, while the macro runs in its own."""
    run, path = world
    monkeypatch.chdir(os.path.dirname(os.path.dirname(path)))
    os.makedirs("m")
    with open("m/m.py", "w") as f:
        f.write("print(project.folder)\nprint(len(project.molecule('old').atoms))\n"
                "project.add_molecule(project.folder + '/a.xyz', charge=0)")
    said = []
    assert macro_cli.run("m/m.py", os.path.join("p", "p.orcast"), say=said.append) == 0
    assert said[0].endswith("{}\n3".format(os.path.dirname(os.path.realpath(path))))


def test_errors(world):
    run, path = world
    before = _files(path)
    code, text = run(ADD + 'project.recipe("x")\n', apply=True)
    assert code == 1 and _files(path) == before
    assert 'error: nothing has changed. Line 7: There is no recipe "x".' in text
    assert "until then:\nhello" in text
    assert macro_cli.run("no.py", path, say=lambda t: None) == 2


def test_not_into_a_project_that_is_open(world):
    run, path = world
    marker = open_projects.Marker()
    marker.set(path)
    assert open_projects.where_open(path) == "process {}".format(os.getpid())
    assert not open_projects.where_open(path + "x")
    before = _files(path)
    code, text = run(ADD, apply=True)
    assert code == 2 and "is open in Orcastrator" in text and _files(path) == before
    code, text = run(ADD)
    assert code == 0 and "run the macro there with Macro > Run macro" in text
    marker.set(None)
    assert not open_projects.where_open(path) and not os.listdir(open_projects._folder())


def test_leftovers_of_a_process_that_is_gone(world):
    _run, path = world
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    marker = open_projects.Marker()
    marker.set(path)
    with open(marker._path) as f:
        entry = json.load(f)
    with open(marker._path, "w") as f:
        json.dump(dict(entry, pid=child.pid), f)
    del child                                       # Windows keeps the number until then
    assert open_projects.where_open(path) == "" and not os.path.exists(marker._path)
    marker.set(None)
    marker.set(path)
    with open(marker._path, "w") as f:
        json.dump(dict(entry, host="elsewhere", pid=1), f)
    assert "on elsewhere; if that one is gone, delete" in open_projects.where_open(path)


def test_the_app_says_what_it_has_open(gui, tmp_path):
    path = os.path.join(gui.project.root(), "named.orcast")
    save_project(gui.project, path)
    gui.app._update_title()
    assert open_projects.where_open(path)
    gui.app.root.destroy()
    assert not open_projects.where_open(path)


def test_the_command_itself(world):
    _run, path = world
    macro = os.path.join(os.path.dirname(path), "m.py")
    with open(macro, "w") as f:
        f.write("print(len(project.recipes))")
    out = subprocess.run([sys.executable, "-m", "orca_workbench", "--macro", macro, path],
                         capture_output=True, text=True, cwd=os.path.dirname(
                             os.path.dirname(os.path.abspath(__file__))))
    assert out.returncode == 0 and out.stdout.startswith("Nothing would change."), out
    out = subprocess.run([sys.executable, "-m", "orca_workbench", "--macro", macro],
                         capture_output=True, text=True, cwd=os.path.dirname(
                             os.path.dirname(os.path.abspath(__file__))))
    assert out.returncode == 2 and "needs the macro and the project file" in out.stdout


def test_states_from_the_disk(tmp_path):
    """The same words as in the table, without a window."""
    p = Project(path=str(tmp_path / "p.orcast"))
    ends = {"fine": "****ORCA TERMINATED NORMALLY****\n", "bad": "ORCA finished by error "
            "termination in SCF\n", "cut": "SCF ITERATIONS\n"}
    for cid, job, text in (("new", None, None), ("built", None, None), ("fine", "1", "fine"),
                           ("bad", "2", "bad"), ("cut", "3", "cut"), ("gone", "4", None),
                           ("queued", "5", None), ("local", "local", "cut")):
        c = PlannedCalc(id=cid, molecule_filename="m", recipe_name="r", job_id=job,
                        exported=cid != "new", rundir="calcs/" + cid)
        p.planned_calcs.append(c)
        if text:
            folder = tmp_path / "calcs" / cid
            folder.mkdir(parents=True)
            (folder / "m-{}.out".format(job)).write_text(ends[text])
    words = dict(new="planned", built="built", fine="finished", bad="failed", cut="stopped",
                 gone="stopped", queued="running", local="stopped")
    assert calc_state.states(p, {"5": "PENDING"}) == words
    assert calc_state.states(p, {"5": "PENDING"}, True) == dict(words, local="running")
    assert calc_state.states(p)["cut"] == "running"         # nobody asked the queue
