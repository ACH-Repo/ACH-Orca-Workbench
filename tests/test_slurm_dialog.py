"""Settings > SLURM submit script, and Overwrite for the open project only."""

import os

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import config, slurm
from orca_workbench.core.project import load_project, save_project
from orca_workbench.ui import tooltip
from orca_workbench.ui.slurm_dialog import ProjectScript
from test_windows import add_calc, add_molecule

LINE = "#SBATCH --exclude=cstd01-010\n"


def buttons(window):
    return {b["text"]: b for b in window.bar.winfo_children()}


def labels(window):
    return [w["text"] for w in window.winfo_children() if w.winfo_class() == "TLabel"]


def put_line(window):
    window.text.insert("2.0", LINE)


def test_overwrite_is_for_this_project_only(gui):
    add_molecule(gui)
    calc = add_calc(gui, "a")
    gui.calculations._build_calcs([calc])
    assert calc.exported
    general = gui.app.on_edit_slurm_template()
    assert len(labels(general)) == 1 and len(labels(general)[0]) < 160
    own = buttons(general)["Overwrite"].invoke() and gui.windows(ProjectScript)[0]
    assert own.title() == "SLURM submit script for test.orcast only"
    assert own.get() == slurm.load_template()
    put_line(own)
    buttons(own)["Save"].invoke()
    assert not own.winfo_exists() and not general.winfo_exists()
    assert LINE in gui.project.slurm_template
    assert not config.get(slurm.CONFIG_KEY) and LINE not in slurm.load_template()
    assert gui.app.status_var.get() == ("This project now uses its own SLURM script. "
                                        "1 calculation has to be built again.")
    gui.calculations._build_calcs([calc])
    with open(os.path.join(gui.folder, calc.slurm_path)) as f:
        assert LINE in f.read()
    assert "+ " + LINE in gui.calculations.log.get("1.0", "end")
    path = gui.project.path
    save_project(gui.project)
    assert LINE in load_project(path).slurm_template

    general = gui.app.on_edit_slurm_template()          # and back to the general one
    assert "has its own" in labels(general)[1] and LINE not in general.get()
    own = general.on_overwrite()
    assert LINE in own.get()
    buttons(own)["Reset to general script"].invoke()
    buttons(own)["Save"].invoke()
    assert gui.project.slurm_template == "" and not calc.exported


def test_an_edit_in_the_first_window_goes_along(gui):
    general = gui.app.on_edit_slurm_template()
    put_line(general)
    own = general.on_overwrite()
    assert LINE in own.get()
    buttons(own)["Cancel"].invoke()
    assert general.winfo_exists() and LINE in general.get() and not gui.project.slurm_template
    general.on_overwrite().save()
    assert LINE in gui.project.slurm_template and not config.get(slurm.CONFIG_KEY)
    assert not general.winfo_exists()

    general = gui.app.on_edit_slurm_template()      # now it has one: the edit is another one
    general.text.insert("2.0", "#SBATCH --account=x\n")
    own = general.on_overwrite()
    assert "account" not in own.get()
    own.save()
    assert general.winfo_exists() and "account" in general.get()
    general.save()
    assert "account" in config.get(slurm.CONFIG_KEY) and "account" not in gui.project.slurm_template


def test_missing_placeholders_are_asked_about(gui):
    gui.boxes.answers["askyesno"] = False
    own = gui.app.on_edit_slurm_template().on_overwrite()
    own.put("nothing\n")
    own.save()
    assert own.winfo_exists() and "!!##CORES##!!" in gui.boxes.text()
    assert not gui.project.slurm_template
    own.close()


def test_its_hover_text_shows_with_tooltips_off(gui, monkeypatch):
    made = []
    monkeypatch.setattr(tooltip.Tooltip, "_show", lambda self: made.append(self.text))
    general = gui.app.on_edit_slurm_template()
    tooltip.set_enabled(False)
    try:
        for b in buttons(general).values():
            b.event_generate("<Enter>")
        gui.pump(lambda: made, 3)
    finally:
        tooltip.set_enabled(True)
    assert made == ["Change SLURM settings for this project file only."]
