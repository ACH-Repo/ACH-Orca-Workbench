"""Settings > SLURM submit script, and Overwrite for the open project only."""

import os

import pytest

pytest.importorskip("tkinter")

from orca_workbench.core import config, slurm
from orca_workbench.core.project import load_project
from orca_workbench.ui import tooltip
from orca_workbench.ui.slurm_dialog import NOT_SAVED, ProjectScript
from test_windows import add_calc, add_molecule

LINE = "#SBATCH --exclude=cstd01-010\n"


def buttons(window):
    return {b["text"]: b for b in window.bar.winfo_children()}


def labels(window):
    """The texts at the top, without the line that says whether it is saved."""
    return [w["text"] for w in window.winfo_children()
            if w.winfo_class() == "TLabel" and w is not window.state_line]


def said(window):
    return str(window.state_line["text"]), str(window.state_line["style"])


def put_line(window):
    window.text.insert("2.0", LINE)
    window.update()                 # Tk reports the change as an event


def test_overwrite_is_for_this_project_only(gui):
    add_molecule(gui)
    calc = add_calc(gui, "a")
    gui.calculations._build_calcs([calc])
    assert calc.exported
    general = gui.app.on_edit_slurm_template()
    assert len(labels(general)) == 1 and len(labels(general)[0]) < 160
    assert said(general)[0] == "This is the script in use."
    own = buttons(general)["Overwrite"].invoke() and gui.windows(ProjectScript)[0]
    assert own.title() == "SLURM submit script for test.orcast only"
    assert own.get() == slurm.load_template()
    assert "uses the general script" in said(own)[0] and own.save_button.instate(["disabled"])

    put_line(own)                   # changed: orange line, button on, mark in the title
    assert said(own) == (NOT_SAVED, "Attention.TLabel")
    assert own.save_button.instate(["!disabled"]) and own.title().endswith("(not saved)")
    buttons(own)["Save changes"].invoke()
    assert own.winfo_exists() and general.winfo_exists()        # stays open and says so
    text, style = said(own)
    assert text.startswith("Saved in test.orcast at ") and style == "Done.TLabel"
    assert text.endswith("1 calculation has to be built again.")
    assert own.save_button.instate(["disabled"]) and not own.title().endswith("(not saved)")
    assert LINE in load_project(gui.project.path).slurm_template      # in the file already
    assert not config.get(slurm.CONFIG_KEY) and LINE not in slurm.load_template()
    assert gui.app.status_var.get().startswith("This project now uses its own SLURM script. "
                                               "1 calculation has to be built again.")
    asked = len(gui.boxes.seen)
    buttons(own)["Close"].invoke()
    assert not own.winfo_exists() and not general.winfo_exists()
    assert len(gui.boxes.seen) == asked                     # nothing unsaved, nothing asked
    gui.calculations._build_calcs([calc])
    with open(os.path.join(gui.folder, calc.slurm_path)) as f:
        assert LINE in f.read()
    assert "+ " + LINE in gui.calculations.log.get("1.0", "end")

    general = gui.app.on_edit_slurm_template()          # and back to the general one
    assert "has its own" in labels(general)[1] and LINE not in general.get()
    own = general.on_overwrite()
    assert LINE in own.get() and said(own)[0] == "This is the script of this project."
    buttons(own)["Reset to general script"].invoke()
    assert said(own)[0] == NOT_SAVED
    buttons(own)["Save changes"].invoke()
    assert gui.project.slurm_template == "" and not calc.exported
    assert "uses the general script" in said(own)[0]
    assert not load_project(gui.project.path).slurm_template
    own.close()


def test_close_asks_before_it_drops_an_edit(gui):
    general = gui.app.on_edit_slurm_template()
    put_line(general)
    gui.boxes.answers["askyesnocancel"] = None          # Cancel: stay
    general.close()
    assert general.winfo_exists() and LINE in general.get()
    assert gui.boxes.seen[-1][:2] == ("askyesnocancel", "Not saved")
    gui.boxes.answers["askyesnocancel"] = True          # Yes: save, then close
    general.close()
    assert not general.winfo_exists() and LINE in config.get(slurm.CONFIG_KEY)

    general = gui.app.on_edit_slurm_template()
    general.put(slurm.default_template_text())
    general.save()                                      # Save changes keeps it open
    text, style = said(general)
    assert general.winfo_exists() and text.startswith("Saved at ") and style == "Done.TLabel"
    assert not config.get(slurm.CONFIG_KEY)
    put_line(general)
    gui.boxes.answers["askyesnocancel"] = False         # No: drop it
    general.close()
    assert not general.winfo_exists() and not config.get(slurm.CONFIG_KEY)


def test_an_edit_in_the_first_window_goes_along(gui):
    general = gui.app.on_edit_slurm_template()
    put_line(general)
    own = general.on_overwrite()
    assert LINE in own.get() and said(own)[0] == NOT_SAVED    # saved nowhere yet
    gui.boxes.answers["askyesnocancel"] = False               # Close, and drop it here
    buttons(own)["Close"].invoke()
    assert general.winfo_exists() and LINE in general.get() and not gui.project.slurm_template
    own = general.on_overwrite()
    own.save()
    assert LINE in gui.project.slurm_template and not config.get(slurm.CONFIG_KEY)
    own.close()                     # the edit below went into the project: both close
    assert not general.winfo_exists()

    general = gui.app.on_edit_slurm_template()      # now it has one: the edit is another one
    general.text.insert("2.0", "#SBATCH --account=x\n")
    own = general.on_overwrite()
    assert "account" not in own.get() and not own.changed()
    own.close()
    assert general.winfo_exists() and "account" in general.get()
    general.save()
    assert "account" in config.get(slurm.CONFIG_KEY) and "account" not in gui.project.slurm_template
    assert "that have no script of their own" in said(general)[0]
    general.close()
    assert not general.winfo_exists()


def test_a_project_without_a_file_is_told_so(gui):
    gui.project.path = None
    own = gui.app.on_edit_slurm_template().on_overwrite()
    put_line(own)
    own.save()
    text, style = said(own)
    assert "has no file yet" in text and style == "Attention.TLabel"
    assert LINE in gui.project.slurm_template
    own.close()


def test_missing_placeholders_are_asked_about(gui):
    gui.boxes.answers["askyesno"] = False
    own = gui.app.on_edit_slurm_template().on_overwrite()
    own.put("nothing\n")
    own.save()
    assert own.winfo_exists() and "!!##CORES##!!" in gui.boxes.text()
    assert not gui.project.slurm_template and said(own)[0] == NOT_SAVED
    gui.boxes.answers["askyesnocancel"] = False
    own.close()
    assert not own.winfo_exists()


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
