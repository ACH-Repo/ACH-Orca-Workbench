"""A molecule that is open in a 3D editor, and the strip that says so.

`Trips` belongs to the Molecules tab. `begin` launches the editor on the
molecule's .xyz; from then on the file is looked at every 0.6 s and a save in
the editor is taken over by itself (`core/geometry_edit.py` decides what it
means). There is no window to click through: the strip above the table says
which molecule is open where, then what came back, and asks for a charge when
the old one cannot be right any more.

Several molecules can be open at once, each with a line of its own.
"""

import os
import time
import tkinter as tk
from tkinter import ttk
from typing import List, Optional

from orca_workbench.core import coords as coords_mod
from orca_workbench.core import geometry_edit
from orca_workbench.core import molom_link
from orca_workbench.core import roundtrip as roundtrip_mod
from orca_workbench.core import undo as undo_mod
from orca_workbench.ui import starting as starting_mod
from orca_workbench.ui.notice import NoticeLine

POLL_MS = 600
# Some programs are started through a launcher that ends at once. Then the end
# of the process we know says nothing, and the file is watched until the line
# is closed. (MoloM's launcher stays until MoloM is closed.)
LAUNCHER_SECONDS = 5.0


class Trip(object):
    def __init__(self, mol, path, child, editor, edit, project, why_drawn=""):
        self.mol = mol
        self.why_drawn = why_drawn      # e.g. that the SMILES gave no coordinates
        self.path = path
        self.child = child
        self.editor = editor            # its name, e.g. "MoloM"
        self.edit = edit                # core.geometry_edit.GeometryEdit
        self.project = project
        self.watch = roundtrip_mod.WatchedXyz(path)
        self.started = time.time()
        self.saves = 0
        self.open = True                # still watching the file
        self.detached = False           # the launcher ended, the program may not have
        self.outcome = None             # type: Optional[geometry_edit.Outcome]
        self.went_back = False          # the last save was undone here
        # What the file held before the editor's next save, for Ctrl+Z.
        self.content = undo_mod.read_bytes(path)
        # What the file's comment line held besides our own entries, such as the
        # comment it was imported with. MoloM does not write it back.
        self.file_info = {k: v for k, v in edit.file_said.items()
                          if k not in coords_mod.XYZ_KEYS}


class TripLine(NoticeLine):
    """One line of the strip."""

    def __init__(self, parent, trips, trip):
        super().__init__(parent)
        self._trips, self.trip = trips, trip
        self.charge_button = ttk.Button(self.buttons, text="Set charge...",
                                        command=lambda: trips.tab.ask_charge(trip.mol))
        self.close_button = ttk.Button(self.buttons, text="Close",
                                       command=lambda: trips.dismiss(trip))
        self.close_button.pack(side=tk.RIGHT)
        self.update_text()

    def update_text(self):
        trip, name = self.trip, self.trip.mol.filename
        out = trip.outcome
        if trip.went_back:
            kind = "open"
            text = "'{}' is back to its earlier geometry. {} still shows the newer one; saving " \
                   "there brings it back.".format(name, trip.editor)
        elif out is None:
            kind = "open"
            how = "Press Ctrl+S there" if trip.editor == "MoloM" else \
                "Save there over the same file"
            text = "'{}' is open in {}. {}, and the new geometry appears here by itself.".format(
                name, trip.editor, how)
            if trip.edit.drawn:
                text = "'{}' has no geometry yet. Draw it in {}. {}, and it appears here by " \
                       "itself.".format(name, trip.editor, how)
                if trip.why_drawn:
                    text += " (" + trip.why_drawn + ")"
        else:
            kind = "look" if out.attention else ("good" if out.changed else "open")
            text = "'{}': {}".format(name, out.text)
        self.text.set(text)
        self.paint(kind)
        if out is not None and out.needs_charge and not trip.went_back:
            self.charge_button.pack(side=tk.RIGHT, padx=(0, 4), after=self.close_button)
        else:
            self.charge_button.pack_forget()

    def flash(self):
        """The molecule was opened again although it is open already."""
        bg = self.label.cget("background")
        self.label.configure(background="#ffffff")
        self.after(180, lambda: self.winfo_exists() and self.label.configure(background=bg))


class Trips(object):
    def __init__(self, tab, strip):
        self.tab = tab
        self.app = tab.app
        self.strip = strip              # an empty frame; packed while there are lines
        self.trips = []                 # type: List[Trip]
        self._lines = {}                # Trip -> TripLine
        self._after = None

    # ------------------------------------------------------------ starting

    def begin(self, mol, path, program, why_drawn=""):
        # type: (object, str, str, str) -> Trip
        """Open `path` in `program` for editing. Raises if it cannot be launched."""
        path = os.path.abspath(path)
        for old in list(self.trips):
            if old.mol is mol or not (old.open or (old.outcome and old.outcome.attention)):
                self.close(old)
        atoms, comment = [], ""
        found = coords_mod.read_complete_xyz(path)
        if found:
            atoms, comment = found
        if atoms:
            # The editor is told the charge the record has now, not the one from
            # when the file was written.
            try:
                coords_mod.set_xyz_comment(path, mol.xyz_metadata())
                comment = coords_mod.read_xyz_comments(path)[0]
            except (OSError, IndexError):
                pass
        child = starting_mod.start(self.app, [program, path],
                                   env=molom_link.roundtrip_env(path), label=mol.filename)
        editor = roundtrip_mod.friendly_name(program)
        edit = geometry_edit.GeometryEdit(mol, atoms, comment,
                                          calcs=self.app.project.planned_calcs, editor=editor)
        trip = Trip(mol, path, child, editor, edit, self.app.project, why_drawn)
        self.trips.append(trip)
        self._lines[trip] = TripLine(self.strip, self, trip)
        self._show(trip)
        if self._after is None:
            self._after = self.tab.after(POLL_MS, self._poll)
        return trip

    def of(self, mol):
        # type: (object) -> Optional[Trip]
        for t in self.trips:
            if t.mol is mol and t.open:
                return t
        return None

    def running(self, mol):
        # type: (object) -> bool
        """Is it open in an editor right now, as far as that can be known?"""
        t = self.of(mol)
        return t is not None and self._runs(t)

    @staticmethod
    def _runs(trip):
        return trip.open and not trip.detached and trip.child.poll() is None

    @property
    def any_open(self):
        # type: () -> bool
        return any(t.open for t in self.trips)

    def wrote(self, path):
        # type: (str) -> None
        """The app itself changed the comment line of `path`."""
        for t in self.trips:
            if os.path.normcase(os.path.abspath(t.path)) == \
                    os.path.normcase(os.path.abspath(path)):
                t.watch.mark_known()
                t.content = undo_mod.read_bytes(t.path)

    def went_back(self, mol):
        # type: (object) -> None
        """Ctrl+Z or Ctrl+Y changed `mol`, and perhaps its file. An editor that is
        still open shows another geometry than the record now."""
        for trip in list(self.trips):
            if trip.mol is not mol:
                continue
            if not trip.open:
                self.close(trip)        # its line speaks of a state that is gone
                continue
            now = undo_mod.read_bytes(trip.path)
            if now != trip.content:
                found = coords_mod.read_complete_xyz(trip.path)
                trip.edit.went_back(found[0] if found else [])
                trip.went_back = True
                self._lines[trip].update_text()
            self.wrote(trip.path)

    def flash(self, mol):
        t = self.of(mol)
        if t in self._lines:
            self._show(t)
            self._lines[t].flash()

    # ------------------------------------------------------------ watching

    def _poll(self):
        self._after = None
        try:
            for trip in list(self.trips):
                if trip.open:
                    self._look_at(trip)
        finally:
            # Also after an error (which the error window shows): the next save,
            # or another molecule's, must not go unnoticed because of it.
            if self.any_open:
                self._after = self.tab.after(POLL_MS, self._poll)

    def _look_at(self, trip):
        if trip.project is not self.app.project or \
                not any(m is trip.mol for m in self.app.project.molecules):
            self.close(trip)            # another project, or the row was removed
            return
        running = trip.detached or trip.child.poll() is None
        found = trip.watch.poll()
        if found is None and not running:
            # A save right before the program ended needs the second look that
            # WatchedXyz takes.
            found = trip.watch.poll()
        if found is not None:
            self._take(trip, *found)
        if not running:
            self._ended(trip)

    def _take(self, trip, atoms, comment):
        mol = trip.mol
        with self.app.history.step("new geometry of '{}' from {}".format(
                mol.filename, trip.editor), "molecules"):
            self.app.history.file(trip.path, before=trip.content)
            trip.outcome = trip.edit.take(atoms, comment)
            trip.saves += 1
            trip.went_back = False
            if trip.outcome.changed:
                if atoms and not mol.xyz_path:
                    mol.xyz_path = os.path.relpath(
                        trip.path, self.app.project.root()).replace("\\", "/")
                self.tab.geometry_changed(mol, trip.file_info)
        trip.content = undo_mod.read_bytes(trip.path)
        self._lines[trip].update_text()
        self._show(trip)
        self.app.set_status("'{}': {}".format(trip.mol.filename, trip.outcome.text))

    def _ended(self, trip):
        if trip.editor != "MoloM" and trip.child.poll() == 0 and not trip.saves \
                and time.time() - trip.started < LAUNCHER_SECONDS:
            trip.detached = True
            return
        trip.open = False
        if trip.outcome is None or not trip.outcome.changed:
            # Nothing came back: an ordinary way to change one's mind.
            name = trip.mol.filename
            self.close(trip)
            self.app.set_status("{} was closed without a new geometry for '{}'.".format(
                trip.editor, name))

    def charge_given(self, mol):
        # type: (object) -> None
        """The charge of `mol` was entered, wherever that was: its line no longer
        asks for it."""
        if mol.charge_unknown:
            return                      # only the multiplicity, so far
        for trip in self.trips:
            out = trip.outcome
            if trip.mol is mol and out is not None and out.needs_charge:
                out.needs_charge = False
                out.attention = bool(mol.outdated_smiles)
                out.text = "Charge {}, multiplicity {}.{}".format(
                    mol.charge, mol.multiplicity,
                    " New SMILES: {}.".format(mol.smiles) if mol.smiles else "")
                self._lines[trip].update_text()

    # ------------------------------------------------------------ closing

    def dismiss(self, trip):
        """The Close button. While the editor still runs, only the line goes: what
        is saved there later must not be missed, and brings the line back."""
        if self._runs(trip):
            self._lines[trip].pack_forget()
            self._arrange()
        else:
            self.close(trip)

    def _show(self, trip):
        line = self._lines[trip]
        if not line.winfo_manager():
            line.pack(side=tk.TOP, fill=tk.X, pady=1)
        self._arrange()

    def close(self, trip):
        trip.open = False
        if trip in self.trips:
            self.trips.remove(trip)
        line = self._lines.pop(trip, None)
        if line is not None:
            line.destroy()
        if trip.edit.drawn and not trip.mol.xyz_path:
            self._drop_empty_file(trip.path)
        self._arrange()

    @staticmethod
    def _drop_empty_file(path):
        """The empty file that was made for a drawing that never came."""
        found = coords_mod.read_complete_xyz(path)
        if found is not None and not found[0]:
            try:
                os.remove(path)
            except OSError:
                pass

    def _arrange(self):
        if any(line.winfo_manager() for line in self._lines.values()):
            if not self.strip.winfo_manager():
                self.strip.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(0, 2),
                                before=self.tab.paned)
        else:
            self.strip.pack_forget()

    def stop(self):
        if self._after is not None:
            try:
                self.tab.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
