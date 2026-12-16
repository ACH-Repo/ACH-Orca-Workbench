"""The app's real windows, opened and used (hidden; see conftest.gui)."""

import os

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import coords as coords_mod
from orca_workbench.core import slurm_runtime
from orca_workbench.core.project import Molecule, PlannedCalc

WATER = [("O", 0.0, 0.0, 0.117), ("H", 0.0, 0.757, -0.469), ("H", 0.0, -0.757, -0.469)]


def add_molecule(gui, name="000", atoms=WATER, meta=None, **kw):
    rel = "XYZ_INI/{}.xyz".format(name)
    coords_mod.write_xyz(os.path.join(gui.folder, rel), atoms, meta)
    kw.setdefault("gen_status", "ok")
    mol = Molecule(name=name, filename=name, generated=True, xyz_path=rel, **kw)
    gui.project.molecules.append(mol)
    return mol


def opt_recipe(gui):
    for r in gui.app.recipes:
        if (r.calctype or "").upper() == "OPT":
            return r.name
    raise AssertionError("no OPT recipe in the library")


def add_calc(gui, calc_id="c1", mol="000", **kw):
    calc = PlannedCalc(id=calc_id, molecule_filename=mol,
                       recipe_name=kw.pop("recipe", None) or opt_recipe(gui), **kw)
    gui.project.planned_calcs.append(calc)
    gui.app.refresh_all_tabs()
    return calc


def test_constraints_window_opens_and_saves(gui):
    from orca_workbench.ui.geomspec_dialog import GeomSpecDialog
    add_molecule(gui)
    calc = add_calc(gui)
    gui.calculations._edit_geom_specs([calc])         # NameError before 1.8.0
    gui.update()
    windows = gui.windows(GeomSpecDialog)
    assert len(windows) == 1
    d = windows[0]
    d._add_row()
    d._rows[-1]["type_var"].set("A: angle (3)")
    d._rows[-1]["atoms_var"].set("1 0 2")
    d._rows[-1]["value_var"].set("110")
    d._save()
    gui.update()
    assert calc.geom_spec["constraints"] == [{"type": "A", "atoms": [1, 0, 2], "value": 110.0}]
    assert not gui.windows(GeomSpecDialog)


def test_unattended_submit_counts_submitted_jobs_once(gui, monkeypatch):
    """With a submission delay set, every submitted job was also counted as skipped."""
    from orca_workbench.core import config as config_mod
    add_molecule(gui)
    add_molecule(gui, "001")
    add_calc(gui, "c1", "000")
    add_calc(gui, "c2", "001")
    config_mod.set_value("submit_delay_ms", 1)
    jobs = []
    monkeypatch.setattr(slurm_runtime, "sbatch_available", lambda: True)
    monkeypatch.setattr(slurm_runtime, "query_name_map", lambda *a, **k: {})
    monkeypatch.setattr(slurm_runtime, "submit",
                        lambda p, root, dependency=None: (str(100 + (jobs.append(p) or len(jobs))),
                                                          None))
    gui.calculations.submit_unattended(["c1", "c2"])
    assert len(jobs) == 2
    assert "2 submitted, 0 skipped" in gui.app.status_var.get()


# ------------------------------------------------------------- errors are shown

@pytest.fixture
def reporter(gui):
    """The app's own error handler, instead of the one that fails the test."""
    rep = gui.app.error_reporter
    gui.root.report_callback_exception = rep.report
    return rep


def broken():
    raise NameError("name 'extprog_mod' is not defined")


def test_error_in_a_button_is_logged_and_shown(gui, reporter, tmp_path):
    from tkinter import ttk
    from orca_workbench.ui.error_window import ErrorWindow
    b = ttk.Button(gui.root, text="x", command=broken)
    b.invoke()
    gui.update()
    (w,) = gui.windows(ErrorWindow)
    assert "NameError: name 'extprog_mod' is not defined" in w.what_var.get()
    log = (tmp_path / "home" / ".orca_workbench.log").read_text(encoding="utf-8")
    assert "an action failed" in log and "Traceback" in log and "extprog_mod" in log

    b.invoke()                       # more errors go into the open window
    gui.update()
    assert gui.windows(ErrorWindow) == [w]
    assert "1 more error " in w.place_var.get()

    w.quiet_var.set(True)
    w.destroy()
    b.invoke()
    gui.update()
    assert gui.windows(ErrorWindow) == []      # asked not to see it again
    assert (tmp_path / "home" / ".orca_workbench.log").read_text(
        encoding="utf-8").count("an action failed") == 3


def test_error_window_names_our_code(gui, reporter):
    from orca_workbench.ui.error_window import ErrorWindow
    gui.root.after(0, lambda: gui.calculations._calc_file(None, "x"))
    assert gui.pump(lambda: gui.windows(ErrorWindow), 3)
    (w,) = gui.windows(ErrorWindow)
    assert "_calc_file (calculations_tab.py, line" in w.place_var.get()
    w.destroy()


def test_error_in_a_thread_is_shown(gui, reporter):
    import threading
    from orca_workbench.ui.error_window import ErrorWindow

    def look(tries=100):
        if gui.windows(ErrorWindow) or not tries:
            gui.root.quit()
        else:
            gui.root.after(50, lambda: look(tries - 1))
    gui.root.after(0, lambda: threading.Thread(target=broken).start())
    gui.root.after(50, look)
    gui.root.mainloop()
    (w,) = gui.windows(ErrorWindow)
    assert "broken" in w.box.get("1.0", "end")
    w.destroy()


def test_save_stays_in_reach_with_many_constraints(gui, monkeypatch):
    """The window grew with every row until its buttons were below the screen."""
    from orca_workbench.ui import modal
    from orca_workbench.ui.geomspec_dialog import GeomSpecDialog
    monkeypatch.setattr(modal, "room_for", lambda w: (0, 0, 1200, 700))
    d = GeomSpecDialog(gui.root, [("000", [tuple(a[:4]) for a in WATER], None)], lambda s: None)
    gui.update()
    small = d.winfo_reqheight()
    d._add_row("B", "0 1", "")
    gui.update()
    assert d.winfo_reqheight() > small or small > 640       # grows while there is room
    for _ in range(25):
        d._add_row("B", "0 1", "")
    gui.update()
    assert d.winfo_reqheight() <= 700
    d.destroy()
