"""Table rows as text for the clipboard, and back.

Ctrl+C on a table puts plain text on the clipboard whose first line says what it
is. Ctrl+V looks for that line before anything else, so copied rows are never
mistaken for a SMILES list or an .xyz. Because it is the ordinary clipboard, it
works between two open Orcastrators, and whatever is copied later wins.

    # Orcastrator copy: 2 molecules (paste them into a Molecules table)
    {"format": 1, "items": [...], "kind": "molecules"}

A molecule brings its .xyz along as it stands on disk, digit by digit.
"""

import json
import re
from typing import List, Optional, Tuple

from orca_workbench.core.project import Molecule

MARK = "# Orcastrator copy:"
FORMAT = 1
_WHERE = {"molecules": "a Molecules table", "recipes": "a Recipes table",
          "calculations": "the Calculations table"}

# What a copied molecule takes along, besides its coordinates. Not its lock (a
# copy is made to be changed) and not its file name (that is given anew).
_FIELDS = ("name", "smiles", "gen_smiles", "charge", "multiplicity", "comment", "method",
           "coords_locked", "charge_unknown", "outdated_smiles", "gen_status", "gen_error")


def to_text(kind, items, **more):
    # type: (str, list, **object) -> str
    what = kind[:-1] if len(items) == 1 else kind
    data = dict(more, format=FORMAT, kind=kind, items=items)
    return "{} {} {} (paste {} into {})\n{}\n".format(
        MARK, len(items), what, "it" if len(items) == 1 else "them", _WHERE[kind],
        json.dumps(data, sort_keys=True))


def from_text(text):
    # type: (str) -> Optional[dict]
    """The copied rows, as {"kind", "items", ...}. None if `text` is something
    else. ValueError if it starts like copied rows but cannot be read."""
    text = (text or "").lstrip("﻿ \t\r\n")
    if not text.startswith(MARK):
        return None
    try:
        data = json.loads(text.split("\n", 1)[1])
        if data["kind"] not in _WHERE or not isinstance(data["items"], list):
            raise KeyError("kind")
    except (IndexError, KeyError, TypeError, ValueError):
        raise ValueError("The copied rows on the clipboard are incomplete. Please copy them "
                         "again.")
    if data.get("format", 0) > FORMAT:
        raise ValueError("These rows were copied from a newer Orcastrator, which this one "
                         "cannot read.")
    return data


def molecule_item(mol, xyz):
    # type: (Molecule, Optional[str]) -> dict
    """`xyz` is the text of its .xyz file, None if it has none."""
    item = {name: getattr(mol, name) for name in _FIELDS}
    item["filename"] = mol.filename
    item["xyz"] = xyz
    return item


def molecule_from(item, filename, names):
    # type: (dict, str, set) -> Molecule
    """A new molecule from a copied one, under `filename`. `names` are the names
    in use. Without coordinates it is pending, whatever it was before."""
    known = {k: item[k] for k in _FIELDS if k in item}
    name = known.pop("name", "") or ""
    if not name or name == item.get("filename"):
        name = filename                 # it never had a name of its own
    else:
        name = copy_name(name, names)
    mol = Molecule(name=name, filename=filename, **known)
    if item.get("xyz"):
        mol.generated, mol.gen_status, mol.gen_error = True, "ok", None
    else:
        mol.generated, mol.coords_locked = False, False
        if mol.gen_status == "ok":
            mol.gen_status = "pending"
    return mol


def copy_name(name, used):
    # type: (str, set) -> str
    """`name` if it is free, else "name (copy)", "name (copy 2)", ..."""
    if name not in used:
        return name
    base = re.sub(r" \(copy(?: \d+)?\)$", "", name)
    candidate, i = "{} (copy)".format(base), 2
    while candidate in used:
        candidate, i = "{} (copy {})".format(base, i), i + 1
    return candidate


def copy_filename(filename, used):
    # type: (str, set) -> str
    """A free file name for a copy: 007 -> the number after the highest one,
    water -> water_2, water_2 -> water_3."""
    if filename.isdigit():
        highest = max([int(n) for n in used if n.isdigit()] or [-1])
        return "{:0{}d}".format(highest + 1, max(3, len(filename)))
    if filename and filename not in used:
        return filename
    m = re.match(r"^(.+)_(\d{1,3})$", filename or "mol")
    base, i = (m.group(1), int(m.group(2)) + 1) if m else (filename or "mol", 2)
    while "{}_{}".format(base, i) in used:
        i += 1
    return "{}_{}".format(base, i)


def split(data, kind):
    # type: (Optional[dict], str) -> Tuple[List[dict], str]
    """(items, "") if the clipboard holds rows of this table, else ([], where
    they belong) or ([], "")."""
    if data is None:
        return [], ""
    if data["kind"] == kind:
        return data["items"], ""
    n = len(data["items"])
    return [], "The clipboard holds {} copied {}. Paste {} into {}.".format(
        n, data["kind"][:-1] if n == 1 else data["kind"], "it" if n == 1 else "them",
        _WHERE[data["kind"]])
