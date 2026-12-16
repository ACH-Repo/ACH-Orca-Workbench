"""Fixtures for tests that open the app's real windows.

`gui` starts the whole app, hidden, with a home folder of its own (so the
user's `~/.orca_workbench.json` and log are neither read nor written), no
SLURM, and message boxes that answer by themselves and are recorded. Any error
inside a button, menu entry or `after` call fails the test. Without a display
the tests that use it are skipped.

Nothing of this appears on the screen of whoever runs the tests: on Windows all
windows are opened on a desktop of their own (`own_desktop.py`). Nor does it touch
what they have copied: the windows have a clipboard of their own (`own_clipboard.py`).
"""

import os

import pytest

import own_clipboard
import own_desktop

# Before anything can make a window in this thread.
OUT_OF_SIGHT = own_desktop.move_here()
try:
    own_clipboard.install()
except ImportError:
    pass                # no tkinter: the tests with windows are skipped


class Boxes(object):
    """Stand-in for tkinter.messagebox: records each box, answers from `answers`."""

    DEFAULTS = {"showinfo": "ok", "showwarning": "ok", "showerror": "ok",
                "askyesno": True, "askokcancel": True, "askyesnocancel": True,
                "askquestion": "yes", "askretrycancel": False}

    def __init__(self):
        self.seen = []
        self.answers = dict(self.DEFAULTS)

    def install(self, monkeypatch, messagebox):
        for kind in self.DEFAULTS:
            monkeypatch.setattr(messagebox, kind, self._make(kind))

    def _make(self, kind):
        def box(title="", message="", **_kw):
            self.seen.append((kind, title, str(message)))
            return self.answers[kind]
        return box

    def text(self):
        return "\n".join("{}: {}: {}".format(*b) for b in self.seen)


class Gui(object):
    def __init__(self, root, app, boxes, folder, errors):
        self.root, self.app, self.boxes = root, app, boxes
        self.folder, self.errors = folder, errors

    @property
    def project(self):
        return self.app.project

    @property
    def molecules(self):
        return self.app._ensure_tab("molecules_tab")

    @property
    def calculations(self):
        return self.app._ensure_tab("calculations_tab")

    def update(self):
        self.root.update()

    def pump(self, condition, seconds=10.0):
        """Run the event loop until `condition()` holds. Returns whether it did."""
        import time
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            if condition():
                return True
            time.sleep(0.02)
        return False

    def windows(self, cls):
        """Every open window of class `cls`, anywhere below the main window."""
        out, todo = [], [self.root]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            if isinstance(w, cls):
                out.append(w)
        return out


def _new_tk(tk):
    """A Tk root. Never on the user's screen. Opening many in one process sometimes fails on Windows with
    "couldn't read file ... .tcl"; the next try works."""
    import time
    if not OUT_OF_SIGHT:
        pytest.skip("no desktop of its own for the windows; set {}=1 to run this test on "
                    "the screen".format(own_desktop.SHOW))
    for attempt in range(6):
        try:
            return tk.Tk()
        except tk.TclError as e:
            if "display" in str(e).lower():
                pytest.skip("no display: {}".format(e))
            error = e
            time.sleep(0.2)
    raise error


@pytest.fixture
def gui(monkeypatch, tmp_path):
    tk = pytest.importorskip("tkinter")
    from tkinter import filedialog, messagebox
    home = tmp_path / "home"
    folder = tmp_path / "project"
    home.mkdir()
    folder.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ORCA_WORKBENCH_LOG", raising=False)
    monkeypatch.delenv("ORCA_WORKBENCH_UI_SCALE", raising=False)
    monkeypatch.chdir(folder)
    from orca_workbench.core import config as config_mod
    from orca_workbench.core import slurm_runtime
    from orca_workbench.core.project import Project, save_project
    monkeypatch.setattr(config_mod, "_cache", None)
    assert config_mod.config_path().startswith(str(home))
    monkeypatch.setattr(slurm_runtime, "query_states", lambda *a, **k: {})
    own_clipboard.TEXT[:] = []
    boxes = Boxes()
    boxes.install(monkeypatch, messagebox)
    for name in ("askopenfilename", "askopenfilenames", "askdirectory", "asksaveasfilename"):
        monkeypatch.setattr(filedialog, name, lambda **k: "")

    root = _new_tk(tk)
    root.withdraw()
    from orca_workbench.ui import app as app_mod
    monkeypatch.setattr(app_mod, "_maximize", lambda r: None)
    path = os.path.join(str(folder), "test.orcast")
    save_project(Project(), path)
    app = app_mod.App(root, project_path=path)
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    root.withdraw()
    root.update()
    g = Gui(root, app, boxes, str(folder), errors)
    yield g
    try:
        for _ in range(3):
            root.update()
        root.destroy()
    except tk.TclError:
        pass
    if errors:
        import traceback
        pytest.fail("errors inside the window:\n" + "\n".join(
            "".join(traceback.format_exception(*e)) for e in errors))
