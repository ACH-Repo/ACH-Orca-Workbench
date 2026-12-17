"""Main application window for Orcastrator.

Holds the current Project object and the recipe library, owns the four tabs,
and provides File menu operations (New / Open / Save / Save As) plus a status
bar at the bottom.
"""

import os
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import List, Optional

from orca_workbench import APP_NAME, FORMER_NAME, __version__
from orca_workbench.core import config as config_mod
from orca_workbench.core import diagnostics as diag
from orca_workbench.core import procs
from orca_workbench.core import features
from orca_workbench.core import theme as theme_mod
from orca_workbench.core import undo as undo_mod
from orca_workbench.core import inputs as inputs_mod
from orca_workbench.core import move_project
from orca_workbench.core import open_projects
from orca_workbench.core import start_folder
from orca_workbench.core.inputs import Recipe
from orca_workbench.core.project import (
    LEGACY_PROJECT_EXT, PROJECT_EXT, TEMPSAVE_NAME, Molecule, Project, find_tempsave,
    is_legacy_project_path, is_tempsave_path, load_project, project_filetypes,
    save_project, with_project_ext)
from orca_workbench.ui import error_window
from orca_workbench.ui import extprog
from orca_workbench.ui import starting as starting_mod
from orca_workbench.ui import help_window
from orca_workbench.ui.macro_menu import MacroMenu
from orca_workbench.ui import tooltip as tooltip_mod
from orca_workbench.ui.modal import make_modal
from orca_workbench.ui import shortcuts as shortcuts_mod
from orca_workbench.ui.shortcuts import bind_mousewheel, install_global_text_shortcuts
from orca_workbench.ui.tooltip import tip


DEFAULT_RECIPE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "recipes",
)

# Portable stand-in for the packaged default recipe folder inside a project's
# recipe_dirs list. Its absolute path is machine-specific (it lives inside the
# installed package), so we persist this sentinel instead and resolve it to
# DEFAULT_RECIPE_DIR at load time — keeping the project file shareable.
DEFAULT_RECIPE_SENTINEL = "<builtin>"

# Auto-created scratch project for a session started without a project file, so
# unsaved work (and a freshly imported orphan project) is never lost to a crash
# or an accidental close. Lives in the launch directory; superseded by Save As.
# Its name (TEMPSAVE_NAME, "tempsave.orcast") and the legacy "tempsave.json" are
# defined in core/project.py.


def _maximize(root):
    # type: (tk.Tk) -> None
    """Maximise the main window, trying the most reliable mechanism per platform
    and degrading gracefully (the geometry() fallback in __init__ stays if all fail)."""
    try:
        root.state("zoomed")           # Windows / some Linux WMs
        return
    except tk.TclError:
        pass
    try:
        root.attributes("-zoomed", True)   # many X11 window managers
        return
    except tk.TclError:
        pass
    try:
        root.update_idletasks()
        root.geometry("{}x{}+0+0".format(root.winfo_screenwidth(), root.winfo_screenheight()))
    except tk.TclError:
        pass


# One sentence on what each tab is for, shown on the tab itself.
_TAB_TIPS = {
    "Molecules": "The structures to calculate: import, draw or look them up, and set charge and "
                 "multiplicity.",
    "Recipes": "ORCA input templates: method, basis set and settings that a calculation uses.",
    "Calculations": "Which molecule is calculated with which recipe. Build, submit and follow "
                    "the jobs here.",
    "Report": "Collect the results of finished calculations in a JSON or CSV file.",
    "Workflow": "Draw a chain of steps, e.g. optimize, then frequencies, and make all its "
                "calculations at once.",
}


class App(object):
    def __init__(self, root, project_path=None):
        # type: (tk.Tk, Optional[str]) -> None
        self.root = root
        diag.attach_root(root)
        root.title(APP_NAME)
        # An error inside a button, menu entry or key press: log + window.
        self.error_reporter = error_window.install(root)
        root.geometry("1100x720")          # fallback size if maximising fails
        _maximize(root)

        # Ctrl+Z for the rows of Molecules, Recipes and Calculations. Before the
        # first project, because every change of project empties it.
        # Says to others that this project is open here, see core/open_projects.py.
        self._open_marker = open_projects.Marker()
        root.bind("<Destroy>", lambda e: self._open_marker.set(None) if e.widget is root else None,
                  add="+")
        self.history = undo_mod.History(Project())
        self.history.busy = self._undo_busy
        self.molecules_tab = None
        self.project = Project()
        self.recipes = []  # type: List[Recipe]
        self.recipe_dir = DEFAULT_RECIPE_DIR          # primary dir (where new recipes save)
        self.recipe_dirs = [DEFAULT_RECIPE_DIR]       # ordered, resolved dirs the tab shows
        self._dirty = False
        # Email lives in per-user config (~/.orca_workbench.json), NOT in project
        # files — so a shared/published project never carries someone's address.
        self.usermail = config_mod.get("usermail", "") or ""
        # Autosave preference (per-user). Debounced; only fires once a project
        # has been given a path via Save/Save As.
        self.autosave_enabled = bool(config_mod.get("autosave", True))
        self._autosave_after_id = None
        self._said = ""                 # the last message of the status line
        # Tooltips on/off (per-user). Apply before any tab builds its tips.
        # Simple/gateway mode forces them off — hover tooltips spawn a Toplevel
        # (extra X round-trips), which we avoid on a high-latency link.
        tooltip_mod.set_enabled(bool(config_mod.get("tooltips", True))
                                and not features.is_simple())

        from orca_workbench.ui import theming
        theming.style_notes(ttk.Style(self.root))    # a skin sets its own later

        with diag.timed("startup:total"):
            self._build_menu()
            with diag.timed("startup:build_layout"):
                self._build_layout()
            # App-wide Ctrl+A (select all) in every entry/text widget.
            install_global_text_shortcuts(self.root)
            shortcuts_mod.on_nothing_left = self._field_has_none
            with diag.timed("startup:reload_recipes"):
                self.reload_recipes()
            with diag.timed("startup:refresh_all_tabs"):
                self.refresh_all_tabs()
            self._update_title()
            with diag.timed("startup:apply_skin"):
                self._apply_startup_skin()
        # Now that the UI exists, snapshot display/latency info for the log.
        diag.capture_environment()
        if diag.is_enabled():
            diag.set_status_callback(self.set_status)

        if project_path:
            procs.note("opening project {}".format(os.path.abspath(project_path)))
            self._open_project_path(project_path)
            procs.note("project open")
        else:
            self._init_tempsave()

        # Claim the keyboard at launch. On some window managers (and over
        # ThinLinc/X) a freshly-mapped maximized window — especially after a
        # startup messagebox like the tempsave-resume prompt — has mouse focus
        # but NOT keyboard focus, so arrow / Shift+arrow keys don't reach the
        # tables until the user alt-tabs out and back. Forcing focus once after
        # the window is mapped fixes that without the alt-tab dance.
        self.root.after(80, self._grab_initial_focus)

    @property
    def project(self):
        # type: () -> Project
        return self._project

    @project.setter
    def project(self, project):
        self._project = project
        self.history.reset(project)
        for tab in (self.molecules_tab, self.__dict__.get("calculations_tab")):
            if tab is not None:
                tab.notices.clear()      # they speak of the old one

    def _grab_initial_focus(self):
        try:
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _init_tempsave(self):
        """No project file was opened: bind the session to an autosaving
        tempsave.orcast in the launch dir so unsaved work survives a crash/close.
        If one already exists (a prior unsaved session, or the tempsave.json an
        ORCA Workbench <= 1.6 session left), offer to resume it."""
        path = os.path.abspath(os.path.join(os.getcwd(), TEMPSAVE_NAME))
        found = find_tempsave(os.getcwd())
        if found:
            procs.note("asking: resume the unsaved session {}?".format(found))
            if messagebox.askyesno(
                    "Resume previous session?",
                    "An unsaved session was found in this folder:\n{}\n\n"
                    "Resume it?\n\n(No = start a new project; this file will be "
                    "replaced.)".format(found)):
                self._open_project_path(found)
                if found != path and self.project.path and \
                        os.path.abspath(self.project.path) == found:
                    self._adopt_tempsave(found, path)
                return
        self.project = Project(path=path)
        try:
            save_project(self.project)
        except Exception as e:
            self.set_status("Could not create {}: {}".format(TEMPSAVE_NAME, e))
            return
        if found and found != path:
            self._remove_quietly(found)   # the legacy scratch file the user declined
        self.refresh_all_tabs()
        self.mark_clean()
        self.set_status("Autosaving to {} - use File > Save As for a permanent "
                        "project.".format(path))

    def _adopt_tempsave(self, old, new):
        # type: (str, str) -> None
        """A resumed legacy scratch file (tempsave.json) carries on as
        tempsave.orcast: write it under the new name, then drop the old one,
        so the next launch finds one scratch file, not two."""
        try:
            save_project(self.project, new)
        except Exception as e:
            self.set_status("Resumed {}, but could not move it to {}: {}".format(
                os.path.basename(old), TEMPSAVE_NAME, e))
            return
        self._remove_quietly(old)
        self._update_title()
        self.set_status("Resumed the unsaved session (now autosaving to {}).".format(
            TEMPSAVE_NAME))

    @staticmethod
    def _remove_quietly(path):
        # type: (str) -> None
        try:
            os.remove(path)
        except OSError:
            pass

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label="New project", command=self.on_new, accelerator="Ctrl+N")
        filemenu.add_command(label="Open project...", command=self.on_open, accelerator="Ctrl+O")
        filemenu.add_command(label="Save", command=self.on_save, accelerator="Ctrl+S")
        filemenu.add_command(label="Save as...", command=self.on_save_as, accelerator="Ctrl+Shift+S")
        filemenu.add_command(label="Archive Export...", command=self.on_archive_export)
        filemenu.add_separator()
        self.autosave_var = tk.BooleanVar(value=self.autosave_enabled)
        filemenu.add_checkbutton(label="Autosave", variable=self.autosave_var,
                                 command=self._on_autosave_toggle)
        filemenu.add_separator()
        filemenu.add_command(label="Quit", command=self.on_quit)
        menubar.add_cascade(label="File", menu=filemenu)

        # The entries say what would be undone; they are filled in when the menu opens.
        self._edit_menu = tk.Menu(menubar, tearoff=0, postcommand=self._fill_edit_menu)
        self._edit_menu.add_command(label="Undo", command=self.on_undo, accelerator="Ctrl+Z")
        self._edit_menu.add_command(label="Redo", command=self.on_redo, accelerator="Ctrl+Y")
        menubar.add_cascade(label="Edit", menu=self._edit_menu)

        # (No top-level Recipes menu — its Reload / Add folder / Manage folders all
        # live as buttons on the Recipes tab now.)

        # Settings — external-program paths live in one abstract dialog so the menu
        # doesn't grow a line per program; ORCA stays separate (it's not an editor).
        setmenu = tk.Menu(menubar, tearoff=0)
        setmenu.add_command(label="External programs...", command=self._on_external_programs)
        setmenu.add_command(label="ORCA executable...",
                            command=lambda: self._set_program("orca_path", "the ORCA executable",
                                "Path to orca / orca.exe — used by 'Run locally' to run jobs on this machine."))
        setmenu.add_command(label="molden module name...", command=self._set_molden_module)
        setmenu.add_command(label="UI scale (for small remote displays)...",
                            command=self._set_ui_scale)
        setmenu.add_separator()
        setmenu.add_command(label="Default cores per job...", command=self._set_default_cores)
        setmenu.add_command(label="Default memory per core (MB)...",
                            command=self._set_default_maxcore)
        setmenu.add_separator()
        setmenu.add_command(label="SLURM submission delay...", command=self._set_submit_delay)
        setmenu.add_command(label="SLURM submit script (template)...",
                            command=self.on_edit_slurm_template)
        setmenu.add_separator()
        setmenu.add_command(label="Keyboard shortcuts...", command=self.on_edit_keybindings)
        menubar.add_cascade(label="Settings", menu=setmenu)

        self.macro_menu = MacroMenu(self, menubar)
        menubar.add_cascade(label="Macro", menu=self.macro_menu)

        helpmenu = tk.Menu(menubar, tearoff=0)
        helpmenu.add_command(label="Tables and keys...",
                             command=lambda: help_window.show_tables_and_keys(self.root))
        helpmenu.add_command(label="Node graphs...",
                             command=lambda: help_window.show_node_graphs(self.root))
        helpmenu.add_separator()
        helpmenu.add_command(label="Check coordinate backends...", command=self.on_diagnose)
        if diag.is_enabled():
            # Only shown in --diagnose mode: dump a perf log without quitting.
            helpmenu.add_command(label="Save diagnostics log now...", command=self._on_save_diag_log)
        helpmenu.add_separator()
        helpmenu.add_command(label="About", command=self.on_about)
        menubar.add_cascade(label="Help", menu=helpmenu)

        self.root.config(menu=menubar)
        self._install_global_shortcuts()   # app-wide keys, via the rebindable keymap
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit)

    def _install_global_shortcuts(self):
        """Register the app-wide shortcut actions and bind them from the keymap."""
        self._global_actions = {
            "app.new_project": self.on_new,
            "app.open_project": self.on_open,
            "app.save_project": self.on_save,
            "app.save_as": self.on_save_as,
            "app.add_by_name": self._add_by_name_shortcut,
            "app.import_files": self._import_files_shortcut,
            "app.refresh": self._on_f5,
        }
        # These look at where the key was pressed: in a text field it is the field's.
        self._key_actions = {"app.undo": lambda e: self._undo_key(e, self.on_undo),
                             "app.redo": lambda e: self._undo_key(e, self.on_redo)}
        self._bound_global = {}   # action_id -> [sequences currently bound]
        self.apply_global_keymap()

    def apply_global_keymap(self):
        """(Re)bind the app-wide shortcuts from the current keymap — called at startup
        and whenever the Keyboard-shortcuts dialog changes one, so rebinds apply live."""
        from orca_workbench.core import keymap
        actions = {aid: (lambda e, c=cb: c()) for aid, cb in self._global_actions.items()}
        actions.update(self._key_actions)
        for aid, cb in actions.items():
            for old in self._bound_global.get(aid, []):
                try:
                    self.root.unbind_all(old)
                except tk.TclError:
                    pass
            bound = []
            variants = keymap.sequence_variants(keymap.sequence(aid))
            if aid == "app.redo" and not keymap.is_overridden(aid):
                variants += keymap.sequence_variants("<Control-Shift-Z>")   # the other habit
            for seq in variants:
                self.root.bind_all(seq, cb)
                bound.append(seq)
            self._bound_global[aid] = bound

    def on_edit_keybindings(self):
        from orca_workbench.ui.keybindings import KeybindingsDialog
        KeybindingsDialog(self.root, on_change=self.apply_global_keymap)

    def on_open_styles(self):
        """Open the Styles (skin picker) dialog — single instance, non-modal so
        the app stays usable while trying skins on."""
        win = getattr(self, "_styles_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
                    return
            except tk.TclError:
                pass
        from orca_workbench.ui.styles_tab import StylesTab
        win = tk.Toplevel(self.root)
        win.title("Styles")
        win.geometry("900x660")
        win.minsize(620, 420)
        # transient => the tool window stays ABOVE the (maximized) main window
        # instead of disappearing behind it where it couldn't be alt-tabbed back.
        win.transient(self.root)
        StylesTab(win, self).pack(fill=tk.BOTH, expand=True)
        win.lift()
        win.focus_force()
        self._styles_win = win

    def _apply_startup_skin(self):
        """Apply the saved skin at launch. Styling is off in --simple mode, and
        the default skin is a deliberate no-op (the app stays pixel-identical to
        the unthemed native look until the user actively picks a coloured skin)."""
        self._current_skin = theme_mod.DEFAULT_SKIN_ID
        if features.is_simple():
            return
        try:
            from orca_workbench.ui import theming
            theming.init(self.root)          # capture native theme + managed colours
        except Exception:
            return
        skin = theme_mod.active_skin_id()
        if skin != theme_mod.DEFAULT_SKIN_ID:
            self.apply_skin(skin)

    def apply_skin(self, skin_id):
        # type: (str) -> None
        """Repaint the whole app in `skin_id` and remember the choice. Called by
        the Styles tab (and at startup for a non-default saved skin)."""
        from orca_workbench.ui import theming
        try:
            theming.apply_skin(self.root, skin_id)
        except Exception as e:
            self.set_status("Could not apply skin: {}".format(e))
            return
        self._current_skin = skin_id
        theme_mod.set_active_skin_id(skin_id)
        # The node-graph canvas paints itself (not ttk), so tell it to re-read
        # the skin's node palette and redraw.
        wt = getattr(self, "workflow_tab", None)
        if wt is not None and hasattr(wt, "apply_theme"):
            try:
                wt.apply_theme()
            except Exception:
                pass
        self.set_status("Applied the '{}' skin.".format(theme_mod.get_skin(skin_id)["label"]))

    def _build_layout(self):
        toolbar = ttk.Frame(self.root)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        email_label = ttk.Label(toolbar, text="User email (SLURM --mail-user):")
        email_label.pack(side=tk.LEFT, padx=(8, 4), pady=4)
        self.email_var = tk.StringVar(value=self.usermail)
        email_entry = ttk.Entry(toolbar, textvariable=self.email_var, width=40)
        email_entry.pack(side=tk.LEFT, padx=4, pady=4)
        self.email_var.trace_add("write", lambda *_: self._on_email_change())
        _email_tip = ("SLURM sends mail to this address when a job starts, ends or fails. It "
                      "is kept in your own settings, not in the project.")
        tip(email_label, _email_tip)
        tip(email_entry, _email_tip)

        # Far right of the toolbar row: Styles (appearance) then tooltips on/off.
        # Styles lives HERE, not in the notebook — it's not part of the fundamental
        # pipeline (Molecules → … → Workflow), so it sits off to the right.
        # (ttk can't right-align a single notebook tab, hence a toolbar button.)
        if not features.is_simple():
            styles_btn = ttk.Button(toolbar, text="Styles...", command=self.on_open_styles)
            styles_btn.pack(side=tk.RIGHT, padx=(4, 10), pady=4)
            tip(styles_btn, "Change the colours of the whole app.")
        self.tooltips_var = tk.BooleanVar(value=tooltip_mod.is_enabled())
        tt_cb = ttk.Checkbutton(toolbar, text="Show tooltips", variable=self.tooltips_var,
                                command=self._on_tooltips_toggle)
        tt_cb.pack(side=tk.RIGHT, padx=(4, 10), pady=4)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        # Make the main tab labels larger/bolder — they're the primary navigation
        # and otherwise look small next to the in-tab buttons.
        try:
            import tkinter.font as tkfont
            base = tkfont.nametofont("TkDefaultFont").actual("size")
            ttk.Style(self.root).configure(
                "TNotebook.Tab", padding=[14, 7],
                font=("TkDefaultFont", abs(base) + 3, "bold"))
        except Exception:
            pass

        from orca_workbench.ui.molecules_tab import MoleculesTab

        # Tab attributes default to None; each becomes a real widget when built —
        # eagerly below, or lazily on first selection (see _materialize_lazy_tab).
        self.molecules_tab = None     # type: Optional[ttk.Frame]
        self.recipes_tab = None       # type: Optional[ttk.Frame]
        self.calculations_tab = None  # type: Optional[ttk.Frame]
        self.report_tab = None        # type: Optional[ttk.Frame]
        self.workflow_tab = None      # type: Optional[ttk.Frame]
        # placeholder -> spec to materialise the real tab on first selection.
        self._lazy_tabs = {}  # type: dict

        # Molecules is the default/active tab, so it's always built eagerly.
        with diag.timed("build:molecules"):
            self.molecules_tab = MoleculesTab(self.notebook, self)
        self.notebook.add(self.molecules_tab, text="Molecules")

        if features.is_simple():
            # Gateway/--simple mode: defer the rest of the pipeline tabs (built on
            # first click) and skip the heavy Workflow tool entirely.
            # Over a high-latency X link this cuts the cold start to one tab's
            # worth of widgets. The default (full) path below is unchanged.
            self._add_lazy_tab("recipes_tab", "Recipes", None,
                               "orca_workbench.ui.recipes_tab", "RecipesTab")
            self._add_lazy_tab("calculations_tab", "Calculations", None,
                               "orca_workbench.ui.calculations_tab", "CalculationsTab")
            self._add_lazy_tab("report_tab", "Report", None,
                               "orca_workbench.ui.report_tab", "ReportTab")
        else:
            from orca_workbench.ui.recipes_tab import RecipesTab
            from orca_workbench.ui.calculations_tab import CalculationsTab
            from orca_workbench.ui.report_tab import ReportTab
            with diag.timed("build:recipes"):
                self.recipes_tab = RecipesTab(self.notebook, self)
            with diag.timed("build:calculations"):
                self.calculations_tab = CalculationsTab(self.notebook, self)
            with diag.timed("build:report"):
                self.report_tab = ReportTab(self.notebook, self)
            self.notebook.add(self.recipes_tab, text="Recipes")
            self.notebook.add(self.calculations_tab, text="Calculations")
            self.notebook.add(self.report_tab, text="Report")
            # ...then the special, colour-swatched tools at the end (outside the
            # normal chronology), built lazily on first selection. ttk tabs can't
            # take a background colour directly, so a small colour-block image is
            # the reliable cross-theme way to mark them.
            self._wf_swatch = tk.PhotoImage(width=13, height=13)
            self._wf_swatch.put("#9b7ad6", to=(0, 0, 13, 13))
            self._add_lazy_tab("workflow_tab", " Workflow", self._wf_swatch,
                               "orca_workbench.ui.workflow_tab", "WorkflowTab")

        tooltip_mod.tip_tabs(self.notebook, _TAB_TIPS)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        # Ctrl+PageDown / Ctrl+PageUp cycle the major tabs right / left (the
        # convention in browsers, editors, and most notebooks). Bound app-wide.
        self.root.bind_all("<Control-Next>", lambda e: self._cycle_tab(1))
        self.root.bind_all("<Control-Prior>", lambda e: self._cycle_tab(-1))

        self.status_var = tk.StringVar(value="Ready.")
        status_row = ttk.Frame(self.root, relief=tk.SUNKEN, borderwidth=1)
        # Before the notebook, so that a small window squeezes the tabs, not this.
        status_row.pack(side=tk.BOTTOM, fill=tk.X, before=self.notebook)
        ttk.Label(status_row, textvariable=self.status_var, anchor=tk.W).pack(
            side=tk.LEFT, fill=tk.X, expand=True)
        # "Starting MoloM ..." with a moving bar, left of the status text.
        self.start_sign = starting_mod.StartSign(status_row)

    def _add_lazy_tab(self, attr, text, image, module_name, class_name):
        # type: (str, str, tk.PhotoImage, str, str) -> None
        """Add a permanent placeholder Frame to the notebook; the real tab is
        built *inside* this placeholder on first selection (see
        _materialize_lazy_tab). Cuts startup widget churn — especially over
        X-forwarded Tk where every widget is a round-trip.

        The placeholder stays the notebook tab for the app's whole life; we only
        ever pack the real tab into it. We deliberately do NOT forget/insert
        notebook tabs at selection time: forgetting the currently-selected tab
        makes ttk auto-select a neighbour, which re-fires <<NotebookTabChanged>>
        re-entrantly and corrupts the tab list (the cause of the earlier
        'Slave index out of bounds' crash that made these tabs vanish)."""
        placeholder = ttk.Frame(self.notebook)
        if image is not None:
            self.notebook.add(placeholder, text=text, image=image, compound="left")
        else:
            self.notebook.add(placeholder, text=text)
        self._lazy_tabs[str(placeholder)] = {
            "attr": attr, "module": module_name, "class": class_name,
            "placeholder": placeholder, "real": None,
        }

    def _ensure_tab(self, attr):
        # type: (str) -> Optional[ttk.Frame]
        """Return the real tab for `attr`, building it now if it's still a lazy
        placeholder (simple mode). Does NOT change the selected tab — used by code
        paths that need a tab object without the user having opened it (F5,
        reconcile-after-load)."""
        existing = getattr(self, attr, None)
        if existing is not None:
            return existing
        for path, spec in self._lazy_tabs.items():
            if spec["attr"] == attr:
                return self._materialize_lazy_tab(path)
        return None

    def _add_by_name_shortcut(self):
        """Ctrl+Shift+N: jump to the Molecules tab and open 'Add by name'."""
        tab = self._ensure_tab("molecules_tab")
        if tab is None:
            return
        try:
            self.notebook.select(tab)
        except Exception:
            pass
        if hasattr(tab, "on_add_by_name"):
            tab.on_add_by_name()

    def _import_files_shortcut(self):
        """Ctrl+I: jump to the Molecules tab and open the Import files dialog."""
        tab = self._ensure_tab("molecules_tab")
        if tab is None:
            return
        try:
            self.notebook.select(tab)
        except Exception:
            pass
        if hasattr(tab, "on_import_files"):
            tab.on_import_files()

    def _select_tab(self, attr):
        # type: (str) -> Optional[ttk.Frame]
        """Switch the notebook to the tab for `attr`, materialising it if lazy.
        For a lazy tab the notebook pane is the placeholder, so we select that
        (which fires <<NotebookTabChanged>> and builds the real tab)."""
        for spec in self._lazy_tabs.values():
            if spec["attr"] == attr:
                self.notebook.select(spec["placeholder"])
                return getattr(self, attr, None)
        w = getattr(self, attr, None)
        if w is not None:
            self.notebook.select(w)
        return w

    def _materialize_lazy_tab(self, placeholder_path):
        # type: (str) -> Optional[ttk.Frame]
        """Build (once) the real tab inside its placeholder and return it.
        Idempotent: subsequent calls return the already-built tab."""
        spec = self._lazy_tabs.get(placeholder_path)
        if spec is None:
            return None
        if spec["real"] is not None:
            return spec["real"]
        import importlib
        cls = getattr(importlib.import_module(spec["module"]), spec["class"])
        with diag.timed("build:" + spec["attr"]):
            real = cls(spec["placeholder"], self)   # parented INSIDE the placeholder
            real.pack(fill=tk.BOTH, expand=True)
        spec["real"] = real
        setattr(self, spec["attr"], real)        # e.g. self.workflow_tab -> real
        # A tab built after a coloured skin was applied needs its (freshly created)
        # classic tk widgets recoloured too — re-run the applier over the new subtree.
        if getattr(self, "_current_skin", theme_mod.DEFAULT_SKIN_ID) != theme_mod.DEFAULT_SKIN_ID:
            try:
                from orca_workbench.ui import theming
                theming.apply_skin(self.root, self._current_skin)
            except Exception:
                pass
        return real

    def _cycle_tab(self, step):
        """Move the major-tab selection by `step` (wrapping). Ctrl+PageDown = +1
        (right), Ctrl+PageUp = -1 (left)."""
        try:
            tabs = self.notebook.tabs()
            if not tabs:
                return "break"
            cur = self.notebook.select()
            i = tabs.index(cur) if cur in tabs else 0
            self.notebook.select(tabs[(i + step) % len(tabs)])
        except Exception:
            pass
        return "break"

    def _on_tab_changed(self, _event):
        sel = self.notebook.select()
        try:
            name = self.notebook.tab(sel, "text").strip() or "?"
        except Exception:
            name = "?"
        with diag.timed("tabswitch:" + name):
            spec = self._lazy_tabs.get(sel)
            if spec is not None:
                # Selecting the placeholder: build the real tab into it on first
                # visit (no tab add/remove, so no re-entrant tab-changed event).
                tab = self._materialize_lazy_tab(sel)
            else:
                tab = self.notebook.nametowidget(sel)
            if tab is not None and hasattr(tab, "refresh"):
                tab.refresh()

    def _on_email_change(self):
        # Email is a per-user setting, persisted to ~/.orca_workbench.json — never
        # the project file. No project dirty flag, no autosave trigger.
        val = self.email_var.get()
        if val != self.usermail:
            self.usermail = val
            config_mod.set_value("usermail", val)

    def _on_f5(self):
        # F5 = refresh status of the current tab. On the Workflow tab, refresh the
        # graph in place (no tab switch); otherwise refresh (and show) the
        # Calculations tab. _select_tab builds it if it's still a lazy placeholder.
        if self.current_tab() == "workflow_tab":
            self._ensure_tab("workflow_tab").on_refresh_status()
            return
        self._select_tab("calculations_tab")
        ct = getattr(self, "calculations_tab", None)
        if ct is not None and hasattr(ct, "on_refresh_status"):
            ct.on_refresh_status()

    def _set_program(self, config_key, friendly, description):
        path = extprog.prompt_for_program(self.root, config_key,
                                          "Set {}".format(friendly), description)
        self.set_status("Set {} to: {}".format(friendly, path) if path
                        else "{} unset.".format(friendly))

    def _on_external_programs(self):
        extprog.edit_external_programs(self.root)
        self.set_status("External program paths saved.")

    def _set_submit_delay(self):
        from tkinter import simpledialog
        cur = config_mod.get("submit_delay_ms", 100)
        try:
            cur = int(cur)
        except (TypeError, ValueError):
            cur = 100
        val = simpledialog.askinteger(
            "SLURM submission delay",
            "Delay between sbatch submissions, in milliseconds.\n\n"
            "Submitting hundreds of jobs back-to-back can trip the scheduler's "
            "submission rate limit and silently drop some. A small delay (≈100 ms) "
            "avoids that. Set 0 to disable (only on a quiet controller).",
            initialvalue=cur, minvalue=0, maxvalue=60000, parent=self.root)
        if val is not None:
            config_mod.set_value("submit_delay_ms", int(val))
            self.set_status("SLURM submission delay set to {} ms.".format(int(val)))

    def on_edit_slurm_template(self):
        """Edit the per-machine SLURM submit-script template (partition, mem,
        walltime, …). Stored in config, applied to every job that's built."""
        from orca_workbench.core import slurm as slurm_mod
        dlg = _SlurmTemplateDialog(self.root, slurm_mod)
        if dlg.saved:
            self.set_status("SLURM submit template updated — applies to newly built jobs.")

    def _set_ui_scale(self):
        from tkinter import simpledialog
        cur = 1.0
        try:
            cur = float(config_mod.get("ui_scale", 1.0))
        except (TypeError, ValueError):
            pass
        val = simpledialog.askfloat(
            "UI scale",
            "Multiplier for all widget/font sizes (0.5–4.0).\n\n"
            "Bump this above 1.0 if everything looks too small over ThinLinc / a "
            "remote desktop that reports a low screen DPI. 1.0 = automatic.\n\n"
            "Takes effect on the next launch.",
            initialvalue=cur, minvalue=0.5, maxvalue=4.0, parent=self.root)
        if val is not None:
            config_mod.set_value("ui_scale", round(val, 2))
            self.set_status("UI scale set to {}× — restart to apply.".format(round(val, 2)))

    def _set_molden_module(self):
        from tkinter import simpledialog
        cur = config_mod.get("molden_module", "molden") or "molden"
        val = simpledialog.askstring(
            "molden module", "Module name to load for molden on the gateway "
            "(`module load <name>`):", initialvalue=cur, parent=self.root)
        if val is not None:
            config_mod.set_value("molden_module", val.strip() or "molden")
            self.set_status("molden module set to '{}'.".format(val.strip() or "molden"))

    def _on_tooltips_toggle(self):
        enabled = bool(self.tooltips_var.get())
        tooltip_mod.set_enabled(enabled)
        config_mod.set_value("tooltips", enabled)
        self.set_status("Tooltips on." if enabled else "Tooltips off.")

    def _on_autosave_toggle(self):
        self.autosave_enabled = bool(self.autosave_var.get())
        config_mod.set_value("autosave", self.autosave_enabled)
        if self.autosave_enabled:
            self.set_status("Autosave on.")
        else:
            self.set_status("Autosave off — remember to Save (Ctrl+S).")

    def mark_dirty(self):
        self._dirty = True
        self._update_title()
        self._schedule_autosave()

    def mark_clean(self):
        self._dirty = False
        self._update_title()

    def _schedule_autosave(self):
        """Debounced autosave: only for a project that already has a path, and
        only when enabled. Coalesces rapid edits into one write ~1.5s later."""
        if not self.autosave_enabled or not self.project.path:
            return
        if self._autosave_after_id is not None:
            try:
                self.root.after_cancel(self._autosave_after_id)
            except Exception:
                pass
        self._autosave_after_id = self.root.after(1500, self._do_autosave)

    def _do_autosave(self):
        self._autosave_after_id = None
        if not self.autosave_enabled or not self.project.path or not self._dirty:
            return
        try:
            save_project(self.project)
        except Exception as e:
            self.set_status("Autosave failed: {}".format(e))
            return
        self.mark_clean()
        # Beside the last message, not in its place: that may have been the only
        # word on what Ctrl+Z just did.
        saved = "autosaved {} at {}".format(
            os.path.basename(self.project.path), time.strftime("%H:%M:%S"))
        self.status_var.set("{}   [{}]".format(self._said, saved) if self._said
                            else saved[0].upper() + saved[1:])

    def _update_title(self):
        # Full absolute path (not just the basename) so it's always clear WHICH file /
        # which directory this session is bound to — catches "launched in the wrong dir".
        name = os.path.abspath(self.project.path) if self.project.path else "(unsaved project)"
        self._open_marker.set(self.project.path)
        star = "*" if self._dirty else ""
        mode = "  [simple mode]" if features.is_simple() else ""
        self.root.title("{} {} - {}{}{}".format(APP_NAME, __version__, name, star, mode))

    def set_status(self, msg):
        # type: (str) -> None
        self._said = msg
        self.status_var.set(msg)

    def refresh_all_tabs(self):
        for tab_name in ("molecules_tab", "recipes_tab", "workflow_tab",
                         "calculations_tab", "report_tab"):
            tab = getattr(self, tab_name, None)
            if tab is not None and hasattr(tab, "refresh"):
                tab.refresh()

    # -------------------------------------------------------- undo and redo

    def current_tab(self):
        # type: () -> str
        """The name of the tab in front, as in `_select_tab`: "molecules_tab", ..."""
        sel = self.notebook.select()
        if sel in self._lazy_tabs:
            return self._lazy_tabs[sel]["attr"]
        for attr in ("molecules_tab", "recipes_tab", "calculations_tab", "report_tab"):
            if str(getattr(self, attr, None)) == sel:
                return attr
        return ""

    def on_undo(self):
        """Edit > Undo. The node graph has a history of its own."""
        if self.current_tab() == "workflow_tab":
            self._ensure_tab("workflow_tab").on_undo()
        else:
            self._travel(self.history.undo)

    def on_redo(self):
        if self.current_tab() == "workflow_tab":
            self._ensure_tab("workflow_tab").on_redo()
        else:
            self._travel(self.history.redo)

    def _undo_key(self, event, go):
        """Ctrl+Z or Ctrl+Y anywhere. Not in a text field, which has its own undo,
        nor in another window."""
        path = str(event.widget)
        try:
            kind = self.root.tk.call("winfo", "class", path)
            window = str(self.root.tk.call("winfo", "toplevel", path))
        except tk.TclError:
            return None
        if window != str(self.root) or self.current_tab() == "report_tab":
            return None
        if kind in ("Entry", "TEntry", "Text", "Spinbox", "TSpinbox"):
            return None
        if kind == "TCombobox" and str(self.root.tk.call(path, "cget", "-state")) != "readonly":
            return None
        go()
        return "break"

    def _field_has_none(self, word):
        """Ctrl+Z in a text field with nothing (more) to undo. It does not go on to
        the rows by itself: the cursor is in a field right after Add, and a key too
        many should not take out a molecule."""
        rows = self.history.undo_label if word == "Undo" else self.history.redo_label
        text = "Nothing to {} in this field.".format(word.lower())
        if rows:
            text += " For '{}' use Edit > {}.".format(rows, word)
        self.set_status(text)

    def _travel(self, go):
        for tab in (self.recipes_tab, self.molecules_tab):
            if tab is not None:
                tab.settle()            # what is typed but not yet taken over
        out = go()
        if out.done:
            self.mark_dirty()
            self._show_step(out)
        self.set_status(out.text)

    def _show_step(self, out):
        """Draw what an undone or redone step changed, in the tab it belongs to."""
        step = out.step
        if step.tab == "recipes" or step.recipe_dirs is not None:
            self.reload_recipes()       # draws all tabs
        else:
            self.refresh_all_tabs()
        if self.current_tab() != step.tab + "_tab":
            self._select_tab(step.tab + "_tab")
        for tab in (self.molecules_tab, self.recipes_tab, self.calculations_tab):
            if tab is not None:
                tab.after_undo(out)

    def _undo_busy(self, record):
        # type: (object) -> Optional[str]
        tab = self.molecules_tab if isinstance(record, Molecule) else self.calculations_tab
        return tab.busy(record) if tab is not None else None

    def _fill_edit_menu(self):
        graph = self.current_tab() == "workflow_tab"
        for i, (word, label) in enumerate((("Undo", self.history.undo_label),
                                           ("Redo", self.history.redo_label))):
            text = "{} (node graph)".format(word) if graph else \
                "{} {}".format(word, label) if label else word
            self._edit_menu.entryconfigure(
                i, label=text, state=tk.NORMAL if graph or label is not None else tk.DISABLED)

    def _resolve_recipe_dir(self, d):
        # type: (str) -> str
        """Resolve one recipe_dirs entry to an absolute path: the <builtin>
        sentinel → the packaged default; a relative path → vs the project root;
        an absolute path is returned as-is."""
        if d == DEFAULT_RECIPE_SENTINEL:
            return DEFAULT_RECIPE_DIR
        if d and not os.path.isabs(d) and self.project.path:
            return os.path.join(self.project.root(), d)
        return d

    def add_recipe_dir(self, path):
        # type: (str) -> None
        """Add a folder to the recipe folders of this project, unless it is one of
        them already. `path` may be relative to the project, as it then stands in
        its list."""
        def same(d):
            return os.path.normcase(os.path.abspath(self._resolve_recipe_dir(d)))
        dirs = list(self.project.recipe_dirs) or [DEFAULT_RECIPE_SENTINEL]
        if same(path) in [same(d) for d in dirs]:
            return
        self.project.recipe_dirs = dirs + [path]
        self.mark_dirty()
        self.reload_recipes()
        self.set_status("Recipe folder added to this project: {}".format(path))

    def reload_recipes(self):
        # Resolve the ordered list of recipe folders (the project's list, or just
        # the built-in default when none are set). The first folder is the
        # primary — where New/Duplicate save new recipes.
        raw = list(self.project.recipe_dirs) or [DEFAULT_RECIPE_SENTINEL]
        resolved = []
        for d in raw:
            rd = self._resolve_recipe_dir(d)
            if rd and rd not in resolved:
                resolved.append(rd)
        self.recipe_dirs = resolved
        self.recipe_dir = resolved[0] if resolved else DEFAULT_RECIPE_DIR
        self.recipes = inputs_mod.load_recipes_from_dirs(resolved)
        self.set_status("Loaded {} recipes from {} folder(s)".format(
            len(self.recipes), len(resolved)))
        if hasattr(self, "recipes_tab"):
            self.refresh_all_tabs()

    def get_recipe(self, name):
        # type: (str) -> Optional[Recipe]
        for r in self.recipes:
            if r.name == name:
                return r
        return None

    def on_new(self):
        if not self._confirm_discard():
            return
        with diag.timed("project:new"):
            # Bind the new project to a tempsave in the launch dir so autosave
            # covers it immediately (no "forgot to Save" data loss).
            self.project = Project(path=os.path.abspath(
                os.path.join(os.getcwd(), TEMPSAVE_NAME)))
            try:
                save_project(self.project)
            except Exception:
                pass
            # Email is per-user config, not per-project — leave the field as-is.
            self.reload_recipes()
            self.refresh_all_tabs()
        self.mark_clean()
        self.set_status("New project (autosaving to {}).".format(TEMPSAVE_NAME))

    def on_open(self):
        if not self._confirm_discard():
            return
        path = filedialog.askopenfilename(
            title="Open project",
            filetypes=project_filetypes(),
        )
        if not path:
            return
        self._open_project_path(path)

    def _open_project_path(self, path):
        # type: (str) -> None
        """Load a project from a path (used by File>Open and the CLI arg)."""
        try:
            self.project = load_project(path)
        except Exception as e:
            procs.note("could not open {}: {}".format(path, e))
            messagebox.showerror("Open failed", "Could not open {}:\n{}".format(path, e))
            return
        procs.note("project read: {} molecule(s), {} calc(s); updating the tabs".format(
            len(self.project.molecules), len(self.project.planned_calcs)))
        # One-time migration: if this is an older project that still carries a
        # usermail and the user hasn't set one in config yet, adopt it (then it
        # lives in config from now on, out of project files).
        if getattr(self.project, "usermail", "") and not self.usermail:
            self.usermail = self.project.usermail
            config_mod.set_value("usermail", self.usermail)
            self.email_var.set(self.usermail)
        with diag.timed("project:open"):
            # Every submitted calc's .out, read several at a time before any
            # tab asks for one (on the gateway these reads are the slow part).
            try:
                ct = self._ensure_tab("calculations_tab")
                if ct is not None:
                    ct.prefetch_outputs(note=True)
            except Exception:
                pass
            procs.note("reading recipes")
            self.reload_recipes()
            procs.note("filling the tabs")
            self.refresh_all_tabs()
            # Re-evaluate job status so calcs left 'running' at last close are shown
            # as interrupted (local jobs and cluster jobs gone from the queue).
            # _ensure_tab builds the Calculations tab if it's still lazy (simple mode).
            procs.note("checking job states (squeue)")
            try:
                self._ensure_tab("calculations_tab").reconcile_after_load()
            except Exception:
                pass
            # Refresh the Workflow view too, so node status + per-node result/plot
            # buttons appear straight away when reopening a project (no manual click).
            procs.note("updating the workflow view")
            try:
                wt = getattr(self, "workflow_tab", None)
                if wt is not None:
                    wt.on_refresh_status()
            except Exception:
                pass
        self.mark_clean()
        if is_legacy_project_path(path) and not is_tempsave_path(path):
            self.set_status("Opened {} - an older {} project; File > Save as... stores "
                            "it as {}.".format(path, LEGACY_PROJECT_EXT, PROJECT_EXT))
        else:
            self.set_status("Opened {}".format(path))

    def _set_default_cores(self):
        from tkinter import simpledialog
        cur = int(config_mod.get("default_cores", 0) or 0)
        n = simpledialog.askinteger(
            "Default cores per job",
            "CPU cores for every built job — overrides each recipe's %pal nprocs, and the "
            "SLURM core count follows it. Set it once here instead of editing every recipe."
            "\n\n0 = leave each recipe's own value.",
            parent=self.root, initialvalue=cur, minvalue=0, maxvalue=1024)
        if n is None:
            return
        config_mod.set_value("default_cores", int(n))
        self.set_status("Default cores per job: {}.".format(n if n else "use recipe's own"))

    def _set_default_maxcore(self):
        from tkinter import simpledialog
        cur = int(config_mod.get("default_maxcore_mb", 0) or 0)
        n = simpledialog.askinteger(
            "Default memory per core (MB)",
            "ORCA %maxcore (memory per core, in MB) for every built job — overrides each "
            "recipe. Set your RAM budget once here.\n\n0 = leave each recipe's own value.\n\n"
            "Note: this is ORCA's memory. The SLURM --mem line lives in the submit script "
            "(Settings > SLURM submit script).",
            parent=self.root, initialvalue=cur, minvalue=0, maxvalue=1024000)
        if n is None:
            return
        config_mod.set_value("default_maxcore_mb", int(n))
        self.set_status("Default memory per core: {}.".format(
            "{} MB".format(n) if n else "use recipe's own"))

    def _on_tempsave(self):
        # type: () -> bool
        """True if the project only lives in the scratch autosave (tempsave.orcast, or
        a legacy tempsave.json), not a project the user has ever named. Such 'saves'
        are clobbered by the next New."""
        return is_tempsave_path(self.project.path)

    def on_save(self):
        # A project that only lives in the scratch tempsave has never been given a real
        # name, so "Save" prompts for one (Save As) instead of silently persisting to
        # scratch — which a later New/Open would overwrite. Autosave keeps using
        # save_project() directly, so the scratch copy still updates in the background.
        if not self.project.path or self._on_tempsave():
            return self.on_save_as()
        try:
            save_project(self.project)
        except Exception as e:
            messagebox.showerror("Save failed", str(e))
            return False
        self.mark_clean()
        self.set_status("Saved {}".format(self.project.path))
        return True

    def on_save_as(self):
        prev = self.project.path
        where = {}
        if prev and not is_tempsave_path(prev):
            # Offer the same folder and name with the .orcast extension, so an
            # opened legacy .json project converts with one Enter.
            where = {"initialdir": os.path.dirname(os.path.abspath(prev)),
                     "initialfile": os.path.splitext(os.path.basename(prev))[0] + PROJECT_EXT}
        chosen = filedialog.asksaveasfilename(
            title="Save project as",
            defaultextension=PROJECT_EXT,
            filetypes=project_filetypes(for_save=True),
            **where)
        if not chosen:
            return False
        # Tk adds the default extension only when the typed name has none; a name
        # like "run.v2" would otherwise be saved without one.
        path = with_project_ext(chosen)
        if path != chosen and os.path.exists(path) and not messagebox.askyesno(
                "Replace file?", "{} already exists.\n\nReplace it?".format(path)):
            return False
        old_root = self.project.root()
        new_root = os.path.dirname(os.path.abspath(path))
        along = move_project.plan(self.project, old_root, new_root)
        if along.in_the_way and not messagebox.askyesno(
                "Replace files?",
                "{} already holds other files with the names this project needs, for example "
                "{}. They probably belong to another project.\n\nReplace {} file(s)?".format(
                    new_root, along.in_the_way[0], len(along.in_the_way))):
            return False
        try:
            save_project(self.project, path)
        except Exception as e:
            messagebox.showerror("Save failed", str(e))
            return False
        errors = move_project.copy(along.structures + along.others, old_root, new_root)
        if inputs_mod.PROJECT_RECIPES in self.project.recipe_dirs:
            self.reload_recipes()
        # If we were autosaving to a scratch tempsave, it's now superseded — remove it
        # so it doesn't linger and re-prompt on the next launch in this folder.
        if (is_tempsave_path(prev)
                and os.path.abspath(prev) != os.path.abspath(path)):
            self._remove_quietly(prev)
        self.mark_clean()
        note = ""
        if (is_legacy_project_path(prev) and not is_tempsave_path(prev)
                and not is_legacy_project_path(path)):
            note = " (the old {} is left as it was)".format(os.path.basename(prev))
        if not self._same_folder(old_root, new_root):
            note += ". " + move_project.summary(along, self.project, old_root)
            self.refresh_all_tabs()     # the results are looked for in the new folder
        self.set_status("Saved {}{}".format(path, note))
        if errors:
            messagebox.showerror("Not everything was copied",
                                 "The project was saved, but {} file(s) could not be copied:"
                                 "\n\n{}".format(len(errors), "\n".join(errors[:10])))
        return True

    @staticmethod
    def _same_folder(a, b):
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))

    def on_archive_export(self):
        """Bundle the whole project (+ generated figures) into one tar/zip."""
        # Persist first so the archive captures the current state (project.orcast +
        # its folders on disk are what get packed).
        if self._dirty and self.project.path:
            self.on_save()
        from orca_workbench.ui.archive_dialog import ArchiveExportDialog
        ArchiveExportDialog(self.root, self)

    def on_add_recipe_dir(self):
        """Append a recipe directory to the project (recipes accumulate across
        folders; the tab groups them with dividers)."""
        path = filedialog.askdirectory(title="Add recipe directory")
        if not path:
            return
        dirs = list(self.project.recipe_dirs)
        if not dirs:
            # Seed with the built-in default (portable sentinel) so the new folder
            # is APPENDED to what's already shown rather than replacing it.
            dirs = [DEFAULT_RECIPE_SENTINEL]
        if any(self._resolve_recipe_dir(d) == path for d in dirs):
            self.set_status("That recipe directory is already in the list.")
            return
        dirs.append(path)
        with self.history.step("new recipe folder", "recipes"):
            self.project.recipe_dirs = dirs
        self.mark_dirty()
        self.reload_recipes()
        self.set_status("Added recipe directory: {}".format(path))

    def on_manage_recipe_dirs(self):
        """Open the dialog to remove / reorder recipe folders or set the primary."""
        # Ensure there's an explicit list to manage (seed from the current view).
        before = list(self.project.recipe_dirs)
        if not self.project.recipe_dirs:
            self.project.recipe_dirs = [DEFAULT_RECIPE_SENTINEL]
        dlg = _RecipeDirsDialog(self.root, self)
        if dlg.changed:
            after, self.project.recipe_dirs = self.project.recipe_dirs, before
            with self.history.step("change of the recipe folders", "recipes"):
                self.project.recipe_dirs = after
            self.mark_dirty()
            self.reload_recipes()

    def on_about(self):
        messagebox.showinfo(
            "About {}".format(APP_NAME),
            "{} {}\n(formerly {})\n\n"
            "Composer for ORCA quantum chemistry calculations on SLURM.\n"
            "Runs on the cluster login node (shown over ThinLinc or X-forwarding),\n"
            "or on a PC with a local ORCA.\n\n"
            "Projects are saved as {} files; older {} projects still open."
            .format(APP_NAME, __version__, FORMER_NAME, PROJECT_EXT, LEGACY_PROJECT_EXT),
        )

    def on_diagnose(self):
        from orca_workbench.core.coords import diagnose_backends
        text = diagnose_backends()
        top = tk.Toplevel(self.root)
        top.title("Coordinate backends diagnostic")
        top.geometry("700x420")
        top.transient(self.root)
        info = tk.Text(top, wrap="word", font=("Courier", 9))
        info.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=8)
        info.insert("1.0", text)
        info.configure(state=tk.DISABLED)
        btns = ttk.Frame(top)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 8))
        ttk.Button(btns, text="Close", command=top.destroy).pack(side=tk.RIGHT)
        from orca_workbench.ui.modal import fit_to_content
        fit_to_content(top)

    def on_quit(self):
        if not self._confirm_discard():
            return
        if diag.is_enabled():
            # Measure teardown too (the "5 s to quit" symptom is pure widget
            # destruction = X round-trips), then write the log before we exit.
            with diag.timed("quit:destroy"):
                self.root.destroy()
            path = diag.write_log()
            if path:
                sys.stdout.write("\nDiagnostics log written to: {}\n".format(path))
                sys.stdout.flush()
        else:
            self.root.destroy()

    def _on_save_diag_log(self):
        path = diag.write_log()
        self.set_status("Diagnostics log saved: {}".format(path) if path
                        else "Could not write diagnostics log.")

    def _has_unsaved_work(self):
        # type: () -> bool
        """Work that would be lost by New/Open. The dirty flag alone isn't enough:
        autosave-to-tempsave clears it, yet scratch tempsave is not a real save — if
        molecules/calcs only live there, discarding still loses them."""
        if self._dirty:
            return True
        if self._on_tempsave() and (self.project.molecules or self.project.planned_calcs):
            return True
        return False

    def _confirm_discard(self):
        # type: () -> bool
        if not self._has_unsaved_work():
            return True
        result = messagebox.askyesnocancel(
            "Unsaved changes",
            "You have changes that aren't saved to a named project file yet.\n"
            "Save them to a project before continuing?",
        )
        if result is None:
            return False        # Cancel — abort New/Open
        if result:
            # Yes — save first. For a scratch/unnamed project this routes to Save As, so
            # the work lands in a named file the following New/Open won't overwrite. If
            # the user cancels that dialog, on_save returns False and we abort.
            return self.on_save()
        return True             # No — discard and continue


# Orcastrator's own taskbar identity on Windows (the panels' pattern: "ACH." +
# the app's name). Without it Windows files the window under its process,
# pythonw.exe, and borrows the icon of any shortcut that starts that same
# pythonw.exe - on Christian's PC, Triplot's (2026-12-14).
WINDOWS_APP_ID = "ACH." + APP_NAME


def _set_windows_taskbar_id(platform=None, shell32=None):
    # type: (Optional[str], object) -> bool
    """Name this process's taskbar identity before any window exists. Returns
    whether it was set; a no-op off Windows."""
    if (platform or sys.platform) != "win32":
        return False
    try:
        if shell32 is None:
            import ctypes
            shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
        return True
    except Exception:
        return False


def _enable_windows_dpi_awareness():
    """On Windows, declare the process DPI-aware *before* the Tk window exists.

    Otherwise, on a scaled display (125 % / 150 % …) Windows bitmap-stretches the
    whole window, while matplotlib's TkAgg backend *also* renders the figure at
    the Tk scaling factor — so embedded plots get scaled twice and appear drawn
    at two sizes, one ghosted behind the other. Making the process DPI-aware
    stops the OS double-scaling so the plot is drawn once, crisply. No-op off
    Windows (the cluster's X11 path doesn't have this problem)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        # PROCESS_SYSTEM_DPI_AWARE = 1 (enough to stop the double-scaling).
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _RecipeDirsDialog(tk.Toplevel):
    """Manage the project's ordered recipe folders: remove, reorder, set primary.

    Edits `app.project.recipe_dirs` in place and sets self.changed=True if anything
    changed (the caller then marks dirty + reloads). The <builtin> sentinel shows
    as '(built-in default)'; the top entry is the primary where new recipes save."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.changed = False
        self._dirs = list(app.project.recipe_dirs)
        self.title("Manage recipe directories")

        ttk.Label(self, text="Recipe folders, in order. The top one is the primary "
                  "(new recipes are saved there).",
                  wraplength=440, justify=tk.LEFT).pack(
                      side=tk.TOP, fill=tk.X, padx=12, pady=(12, 6))

        body = ttk.Frame(self)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12, pady=4)
        self.listbox = tk.Listbox(body, height=8, width=64, exportselection=False)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.LEFT, fill=tk.Y)

        side = ttk.Frame(body)
        side.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        ttk.Button(side, text="Set primary", command=self._set_primary).pack(fill=tk.X, pady=2)
        ttk.Button(side, text="Move up", command=lambda: self._move(-1)).pack(fill=tk.X, pady=2)
        ttk.Button(side, text="Move down", command=lambda: self._move(1)).pack(fill=tk.X, pady=2)
        ttk.Button(side, text="Remove", command=self._remove).pack(fill=tk.X, pady=2)

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Close", command=self.destroy).pack(side=tk.RIGHT, padx=4)

        self._render()
        make_modal(self, parent)
        self.wait_window()

    def _label(self, d):
        return "(built-in default)" if d == DEFAULT_RECIPE_SENTINEL else d

    def _render(self, select=0):
        self.listbox.delete(0, tk.END)
        for i, d in enumerate(self._dirs):
            tag = "  [primary]" if i == 0 else ""
            self.listbox.insert(tk.END, self._label(d) + tag)
        if self._dirs:
            sel = max(0, min(select, len(self._dirs) - 1))
            self.listbox.selection_set(sel)
            self.listbox.activate(sel)

    def _sel(self):
        cur = self.listbox.curselection()
        return cur[0] if cur else None

    def _commit(self, new_sel):
        self.app.project.recipe_dirs = list(self._dirs)
        self.changed = True
        self._render(new_sel)

    def _set_primary(self):
        i = self._sel()
        if i is None or i == 0:
            return
        self._dirs.insert(0, self._dirs.pop(i))
        self._commit(0)

    def _move(self, delta):
        i = self._sel()
        if i is None:
            return
        j = i + delta
        if 0 <= j < len(self._dirs):
            self._dirs[i], self._dirs[j] = self._dirs[j], self._dirs[i]
            self._commit(j)

    def _remove(self):
        i = self._sel()
        if i is None:
            return
        if len(self._dirs) == 1:
            messagebox.showinfo("Keep at least one",
                                "At least one recipe folder must remain.", parent=self)
            return
        del self._dirs[i]
        self._commit(min(i, len(self._dirs) - 1))


class _SlurmTemplateDialog(tk.Toplevel):
    """Edit the SLURM submit-script template. Saved per-machine in the user config
    (never in project files), so changing the partition / memory / walltime here
    applies to every job built afterward. Empty-relative-to-default tracks the
    packaged template, so a later app update's improvements still flow through."""

    def __init__(self, parent, slurm_mod):
        super().__init__(parent)
        self.slurm = slurm_mod
        self.saved = False
        self.title("SLURM submit script template")
        self.geometry("760x560")

        ttk.Label(self, text="The SLURM submit script used for every job. Edit the #SBATCH "
                  "directives — partition, --mem, --time, account, … (e.g. change "
                  "--partition=long to your queue). The !!##CORES##!! / !!##RUNDIR##!! / "
                  "!!##INPFILE##!! / !!##JOBID##!! / !!##USERMAIL##!! / !!##PREAMBLE##!! "
                  "placeholders are filled per job — keep them. Stored per-machine in your "
                  "config, not in project files.", wraplength=720, justify=tk.LEFT,
                  foreground="#444").pack(anchor=tk.W, padx=10, pady=(10, 6))
        missing = slurm_mod.missing_fixes(slurm_mod.load_template())
        if missing:      # only a saved own script can lack them
            ttk.Label(self, text="This is your own saved script, and it lacks fixes of the "
                      "packaged one:\n" + "\n".join("- " + w for w in missing) +
                      "\nPress 'Reset to packaged default' and put your own changes back in.",
                      wraplength=720, justify=tk.LEFT,
                      foreground="#a33").pack(anchor=tk.W, padx=10, pady=(0, 6))

        frame = ttk.Frame(self)
        frame.pack(fill=tk.BOTH, expand=True, padx=10)
        self.text = tk.Text(frame, wrap="none", font=("Courier", 10), undo=True)
        ys = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.text.yview)
        xs = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.text.insert("1.0", slurm_mod.load_template())

        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, padx=10, pady=8)
        ttk.Button(bar, text="Reset to packaged default", command=self._reset).pack(side=tk.LEFT)
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(bar, text="Save", command=self._save).pack(side=tk.RIGHT, padx=4)

        make_modal(self, parent)
        self.wait_window()

    def _reset(self):
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", self.slurm.default_template_text())

    def _save(self):
        txt = self.text.get("1.0", tk.END).rstrip("\n") + "\n"
        missing = self.slurm.missing_required_placeholders(txt)
        if missing and not messagebox.askyesno(
                "Missing placeholders",
                "The template is missing required placeholder(s): {}.\n\nJobs built from it "
                "will be broken. Save anyway?".format(
                    ", ".join("!!##{}##!!".format(m) for m in missing)),
                parent=self):
            return
        # If it matches the packaged default, store nothing so it keeps tracking
        # the package (future updates flow through); otherwise store the override.
        if txt.strip() == self.slurm.default_template_text().strip():
            config_mod.set_value(self.slurm.CONFIG_KEY, "")
        else:
            config_mod.set_value(self.slurm.CONFIG_KEY, txt)
        self.saved = True
        self.destroy()


def _apply_ui_scaling(root):
    """Pick a Tk scaling factor that matplotlib and Tk agree on, so fonts are a
    sensible size and embedded figures render once at the right size.

    A user override (config `ui_scale`, or env `ORCA_WORKBENCH_UI_SCALE`) MULTIPLIES
    the auto-picked factor — handy on ThinLinc/remote desktops that report a low
    DPI so everything comes out small (set e.g. 1.3 to enlarge everything)."""
    try:
        if sys.platform == "win32":
            # Now that we're DPI-aware, scale by the real display density. An
            # 84-dpi reference sits between "too small" (dpi/96) and the
            # strictly-correct but oversized point size (dpi/72) — comfortable on
            # a 150 % display (~1.7×). Embedded matplotlib figures are decoupled
            # from this (their device pixel ratio is pinned to 1.0), so it only
            # affects widget/font size, not plot rendering.
            dpi = float(root.winfo_fpixels("1i")) or 96.0
            scaling = min(2.1, max(1.0, dpi / 84.0))
        else:
            scaling = 1.2
        scaling *= _ui_scale_override()
        root.tk.call("tk", "scaling", scaling)
        # Also scale the named fonts by the override, since `tk scaling` alone
        # doesn't resize fonts whose size is given in points on some X servers.
        mult = _ui_scale_override()
        if abs(mult - 1.0) > 0.01:
            _scale_named_fonts(root, mult)
        # Keep Treeview rows tall enough for the (now scaled) font.
        import tkinter.font as tkfont
        fnt = tkfont.nametofont("TkDefaultFont")
        ttk.Style(root).configure("Treeview",
                                  rowheight=int(fnt.metrics("linespace") * 1.35) + 2)
    except tk.TclError:
        pass


def _ui_scale_override():
    # type: () -> float
    """User UI-scale multiplier (>0). config `ui_scale`, or the env var; 1.0 off."""
    val = os.environ.get("ORCA_WORKBENCH_UI_SCALE") or config_mod.get("ui_scale", 1.0)
    try:
        f = float(val)
        return f if 0.5 <= f <= 4.0 else 1.0
    except (TypeError, ValueError):
        return 1.0


def _scale_named_fonts(root, mult):
    """Multiply every standard Tk named font's size by `mult` (once, at startup)."""
    import tkinter.font as tkfont
    for name in ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
                 "TkHeadingFont", "TkTooltipFont", "TkIconFont", "TkSmallCaptionFont"):
        try:
            f = tkfont.nametofont(name)
            size = f.actual("size")
            if size:   # points (>0) or pixels (<0) — scale the magnitude, keep sign
                f.configure(size=int(round(size * mult)) if size > 0
                            else -int(round(-size * mult)))
        except tk.TclError:
            pass


def main(project_path=None):
    # type: (Optional[str]) -> None
    _enable_windows_dpi_awareness()
    _set_windows_taskbar_id()
    procs.note("connecting to the display {}".format(os.environ.get("DISPLAY", "")))
    if project_path:
        project_path = os.path.abspath(project_path)
    folder = start_folder.settle()
    if folder:
        procs.note("nothing can be kept in the folder it was started in, so working in "
                   "{}".format(folder))
    root = tk.Tk()
    _apply_ui_scaling(root)
    procs.note("building the window")
    App(root, project_path=project_path)
    root.after(0, lambda: procs.note("window is up, waiting for input"))
    root.mainloop()
    procs.note("window closed")


if __name__ == "__main__":
    main()
