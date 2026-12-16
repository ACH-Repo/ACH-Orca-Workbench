"""Asking for the charge of structures whose file does not give one.

An .xyz file has no field for it. Where the comment line and the SMILES say
nothing either, the charge used to become 0 without a word; now the user sees
which structures are meant and fills it in, once for all of them if they like.
A row left empty stays marked as unknown and is not built.
"""

import tkinter as tk
from tkinter import ttk
from typing import List, Optional, Tuple

from orca_workbench.core import species
from orca_workbench.ui.modal import ScrollArea, make_modal


# One line of the table is eight widgets, so a window with hundreds of them takes
# seconds to open. The rest can still be given one common charge, or comes next.
MOST = 60


def _whole(text):
    # type: (str) -> Optional[int]
    """'-3', '+2', '3-' and '2+' as a number, else None."""
    t = (text or "").strip().replace(" ", "")
    if t[-1:] in "+-" and t[:-1].isdigit():
        t = t[-1] + t[:-1]
    try:
        return int(t)
    except ValueError:
        return None


class _Row(object):
    def __init__(self, table, r, entry, name_width):
        self.atoms = entry["atoms"]
        self.mult_by_hand = entry.get("multiplicity") is not None
        self._setting = False
        for c, (text, width) in enumerate(((entry["name"], name_width),
                                           (species.formula(self.atoms), 18))):
            ttk.Label(table, text=text, width=width, anchor=tk.W).grid(
                row=r, column=c, sticky=tk.W, padx=4, pady=2)
        note = (entry.get("note") or "").strip()
        ttk.Label(table, text=note[:44] + ("..." if len(note) > 44 else ""), width=40,
                  anchor=tk.W).grid(
            row=r, column=2, sticky=tk.W, padx=4)
        q, m = entry.get("charge"), entry.get("multiplicity")
        self.charge = tk.StringVar(value="" if q is None else str(q))
        self.mult = tk.StringVar(value="" if m is None else str(m))
        self.charge_entry = ttk.Entry(table, textvariable=self.charge, width=6)
        self.charge_entry.grid(row=r, column=3, padx=4)
        self.mult_entry = ttk.Entry(table, textvariable=self.mult, width=6)
        self.mult_entry.grid(row=r, column=4, padx=4)
        self.verdict = tk.StringVar()
        ttk.Label(table, textvariable=self.verdict, width=34, anchor=tk.W).grid(
            row=r, column=5, sticky=tk.W, padx=4)
        self.charge.trace_add("write", lambda *_: self._charge_typed())
        self.mult.trace_add("write", lambda *_: self._mult_typed())
        self._charge_typed()      # a charge that is given brings its multiplicity

    def _charge_typed(self):
        q = _whole(self.charge.get())
        if q is not None and not self.mult_by_hand:
            self._setting = True
            self.mult.set(str(species.lowest_multiplicity(self.atoms, q)))
            self._setting = False
        self.judge()

    def _mult_typed(self):
        if not self._setting:
            self.mult_by_hand = bool(self.mult.get().strip())
        self.judge()

    def judge(self):
        q, m = _whole(self.charge.get()), _whole(self.mult.get())
        if q is None:
            self.verdict.set("" if not self.charge.get().strip() else "not a whole number")
            return
        n = species.electrons(self.atoms, q)
        if n is None:
            self.verdict.set("")
        elif m is None or m < 1:
            self.verdict.set("{} electrons: which multiplicity?".format(n))
        elif not species.multiplicity_fits(self.atoms, q, m):
            self.verdict.set("{} electrons: needs an {} multiplicity".format(
                n, "odd" if n % 2 == 0 else "even"))
        else:
            self.verdict.set("{} electrons: fits".format(n))

    def value(self):
        # type: () -> Tuple[Optional[int], int]
        q, m = _whole(self.charge.get()), _whole(self.mult.get())
        if q is None:
            return None, 1
        return q, m if m and m > 0 else species.lowest_multiplicity(self.atoms, q)


class ChargeDialog(tk.Toplevel):
    """`entries`: dicts with name, atoms, and optionally note (e.g. the comment
    line of the file), charge, multiplicity. `result` is a list of
    (charge or None, multiplicity), or None if the window was closed without
    an answer."""

    def __init__(self, parent, entries, title, text, later="Decide later"):
        super().__init__(parent)
        self.title(title)
        self.result = None   # type: Optional[List[Tuple[Optional[int], int]]]
        ttk.Label(self, text=text, justify=tk.LEFT, wraplength=760).pack(
            side=tk.TOP, fill=tk.X, padx=14, pady=(12, 8))

        buttons = ttk.Frame(self)
        buttons.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=(8, 12))
        ttk.Button(buttons, text=later, command=self.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        self.ok_button = ttk.Button(buttons, text="OK", command=self.ok)
        self.ok_button.pack(side=tk.RIGHT)

        self.unlisted = entries[MOST:]
        self.unlisted_charge = None   # type: Optional[int]
        if self.unlisted:
            ttk.Label(self, style="Attention.TLabel", justify=tk.LEFT, wraplength=760, text=(
                "The table lists the first {} of {} molecules. \"Fill in\" below sets the charge "
                "of all {}. Otherwise open this window again for the next ones.".format(
                    MOST, len(entries), len(entries)))).pack(
                side=tk.TOP, fill=tk.X, padx=14, pady=(0, 8))
            entries = entries[:MOST]

        self.same = tk.StringVar()
        if len(entries) > 1:
            same = ttk.Frame(self)
            same.pack(side=tk.BOTTOM, fill=tk.X, padx=14)
            ttk.Label(same, text="The same charge for all:").pack(side=tk.LEFT)
            e = ttk.Entry(same, textvariable=self.same, width=6)
            e.pack(side=tk.LEFT, padx=6)
            e.bind("<Return>", lambda _e: (self.fill_all(), "break")[1])
            ttk.Button(same, text="Fill in", command=self.fill_all).pack(side=tk.LEFT)

        area = ScrollArea(self)
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=14)
        table = area.inner
        for c, head in enumerate(("Molecule", "Formula", "Comment in the file", "Charge",
                                  "Multiplicity", "")):
            ttk.Label(table, text=head, font=("TkDefaultFont", 9, "bold")).grid(
                row=0, column=c, sticky=tk.W, padx=4, pady=(0, 4))
        name_width = max(12, min(44, max(len(e["name"]) for e in entries) + 1))
        self.rows = [_Row(table, r + 1, e, name_width) for r, e in enumerate(entries)]
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self.ok())
        first = self.rows[0].charge_entry
        first.focus_set()
        first.select_range(0, tk.END)
        make_modal(self, parent)

    def fill_all(self):
        self.unlisted_charge = _whole(self.same.get())
        for row in self.rows:
            row.charge.set(self.same.get().strip())

    def ok(self):
        bad = [r for r in self.rows if r.charge.get().strip() and _whole(r.charge.get()) is None]
        if bad:
            bad[0].charge_entry.focus_set()
            return
        q = self.unlisted_charge
        self.result = [r.value() for r in self.rows] + [
            (None, 1) if q is None else (q, species.lowest_multiplicity(e["atoms"], q))
            for e in self.unlisted]
        self.destroy()


def ask_charges(parent, entries, title, text, later="Decide later"):
    # type: (tk.Misc, list, str, str, str) -> List[Tuple[Optional[int], int]]
    """Show the window and wait. Always one pair per entry; a charge of None
    means it is still unknown."""
    dialog = ChargeDialog(parent, entries, title, text, later)
    dialog.wait_window()
    return dialog.result if dialog.result is not None else [(None, 1)] * len(entries)
