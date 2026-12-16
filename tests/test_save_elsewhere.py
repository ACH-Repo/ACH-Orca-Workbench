"""Save as into another folder takes along what the project needs, and F5."""

import os

import pytest

from orca_workbench.core import move_project
from orca_workbench.core.project import Project, load_project
from orca_workbench.core.workflow import Workflow

from test_run_folders import put, read


def files(folder):
    return sorted(os.path.relpath(os.path.join(d, n), str(folder)).replace("\\", "/")
                  for d, _dirs, names in os.walk(str(folder)) for n in names)


@pytest.fixture
def project(gui, tmp_path):
    from test_windows import add_calc, add_molecule
    add_molecule(gui)
    add_molecule(gui, "001")
    done = add_calc(gui, "done")
    gui.calculations._build_calcs([done])
    done.job_id = "41"
    put(os.path.join(gui.folder, done.rundir), "000-41.out", "x")
    restart = done.rundir + "/000.restart1.xyz"
    put(os.path.join(gui.folder, done.rundir), "000.restart1.xyz", "geometry")
    add_calc(gui, "again", "001", geometry_source="file:" + restart)
    put(os.path.join(gui.folder, "WORKFLOW_IMG"), "img_1.png", "picture")
    wf = Workflow()
    wf.add_node("image", 0, 0, {"path": "WORKFLOW_IMG/img_1.png"})
    gui.project.workflow = wf.to_dict()
    put(os.path.join(gui.folder, "recipes"), "mine.json", "{}")
    gui.project.recipe_dirs = ["<builtin>", "recipes"]
    gui.new = tmp_path / "elsewhere"
    gui.new.mkdir()
    gui.restart = restart
    return gui


def save_as(gui, monkeypatch, path):
    from orca_workbench.ui import app as app_mod
    monkeypatch.setattr(app_mod.filedialog, "asksaveasfilename", lambda **k: str(path))
    return gui.app.on_save_as()


def test_what_the_project_needs_comes_along(project, monkeypatch):
    gui = project
    before = files(gui.folder)
    assert save_as(gui, monkeypatch, gui.new / "copy.orcast")
    assert files(gui.new) == sorted([
        "copy.orcast", "XYZ_INI/000.xyz", "XYZ_INI/001.xyz", gui.restart,
        "WORKFLOW_IMG/img_1.png", "recipes/mine.json"])
    # nothing is taken away from the old folder but the autosave that it replaces
    assert set(before) - set(files(gui.folder)) <= {"tempsave.orcast"}
    status = gui.app.status_var.get()
    assert "2 structures and 3 other files" in status
    assert "Not copied: the inputs and results of 1 calculation" in status
    assert os.path.join(gui.folder, "calcs") in status
    assert not gui.boxes.seen
    # and every structure is where the saved project says
    new = load_project(str(gui.new / "copy.orcast"))
    assert all(os.path.isfile(os.path.join(new.root(), m.xyz_path)) for m in new.molecules)


def test_files_of_another_project_are_not_replaced_unasked(project, monkeypatch):
    gui = project
    put(gui.new / "XYZ_INI", "000.xyz", "a different molecule")
    old_path = gui.project.path
    gui.boxes.answers["askyesno"] = False
    assert not save_as(gui, monkeypatch, gui.new / "copy.orcast")
    assert "XYZ_INI/000.xyz" in gui.boxes.text()
    assert files(gui.new) == ["XYZ_INI/000.xyz"] and gui.project.path == old_path
    gui.boxes.answers["askyesno"] = True
    assert save_as(gui, monkeypatch, gui.new / "copy.orcast")
    assert read(gui.new / "XYZ_INI", "000.xyz") != "a different molecule"


def test_same_folder_copies_nothing(project, monkeypatch):
    gui = project
    before = set(files(gui.folder))
    assert save_as(gui, monkeypatch, os.path.join(gui.folder, "other_name.orcast"))
    assert set(files(gui.folder)) - before == {"other_name.orcast"}
    assert "opied" not in gui.app.status_var.get()


def test_missing_and_outside_files(tmp_path):
    from orca_workbench.core.project import Molecule
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    proj = Project(path=str(old / "p.orcast"))
    for name, path in (("a", "XYZ_INI/a.xyz"), ("b", str(tmp_path / "b.xyz")), ("c", None),
                       ("d", "../d.xyz")):
        proj.molecules.append(Molecule(name=name, filename=name, xyz_path=path))
    p = move_project.plan(proj, str(old), str(new))
    assert p == ([], [], ["XYZ_INI/a.xyz"], [])
    assert "1 file was not there: XYZ_INI/a.xyz" in move_project.summary(p, proj, str(old))


def test_f5_stays_on_the_workflow_tab(gui, monkeypatch):
    gui.app._select_tab("workflow_tab")
    gui.update()
    calls = []
    monkeypatch.setattr(gui.app.workflow_tab, "on_refresh_status", lambda: calls.append(1))
    gui.app._on_f5()
    gui.update()
    assert calls == [1] and gui.app.current_tab() == "workflow_tab"
    gui.app._select_tab("molecules_tab")
    gui.update()
    gui.app._on_f5()
    assert gui.app.current_tab() == "calculations_tab"


# ------------------------------------------------- the view of the node graph

@pytest.fixture
def canvas(gui):
    """The Workflow tab, shown (a hidden canvas has no size), at 800 x 600."""
    gui.root.deiconify()
    gui.app._select_tab("workflow_tab")
    gui.update()
    tab = gui.app.workflow_tab
    tab.canvas.winfo_width = lambda: 800
    tab.canvas.winfo_height = lambda: 600
    return tab


def seen(tab, nodes=None):
    """Whether all of `nodes` (default: all) lie on the canvas."""
    for n in nodes or tab.wf.nodes:
        x, y, w, h = tab._node_rect(n)
        left, top = tab._w2s(x, y)
        right, bottom = tab._w2s(x + w, y + h)
        if left < 0 or top < 0 or right > 800 or bottom > 600:
            return False
    return True


def test_adding_nodes_zooms_out_only_when_needed(canvas):
    from orca_workbench.ui.workflow_tab import READABLE_ZOOM
    tab = canvas
    zooms = []
    for ntype in ("molecules", "optimize", "frequencies", "property", "report", "optimize",
                  "frequencies", "report", "molecules", "optimize"):
        before = (tab._zoom, tab._ox, tab._oy)
        fitted = len(tab.wf.nodes) > 0 and seen(tab)
        tab._add_node(ntype)
        zooms.append(tab._zoom)
        new = tab.wf.nodes[-1]
        assert seen(tab, [new])
        if tab._zoom > READABLE_ZOOM:
            assert seen(tab)
        if fitted and tab._zoom == before[0] and len(zooms) < 3:
            assert (tab._ox, tab._oy) == before[1:]         # it was all there already
    assert zooms[0] == zooms[1] == 1.0
    assert zooms == sorted(zooms, reverse=True)             # only ever out
    assert zooms[-1] == READABLE_ZOOM and not seen(tab)     # then it scrolls
    tab._fit_all()
    assert seen(tab) and tab._zoom < READABLE_ZOOM


def test_a_smaller_zoom_of_the_user_is_kept(canvas):
    tab = canvas
    tab._add_node("molecules")
    tab._zoom = 0.4
    tab._add_node("optimize")
    assert tab._zoom == 0.4 and seen(tab)


def test_fit_all_is_not_larger_than_normal(canvas):
    tab = canvas
    tab._fit_all()                                          # nothing there: no error
    tab._add_node("molecules")
    tab._ox = 5000
    tab._fit_all()
    assert tab._zoom == 1.0 and seen(tab)
