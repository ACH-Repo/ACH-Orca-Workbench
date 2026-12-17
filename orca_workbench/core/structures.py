"""Structures from files as molecules of a project: one way for the import, for pasted
coordinates and for macros. Nothing here writes to disk or opens a window.
"""

import os
import re
from typing import List, Optional

from orca_workbench.core import coords as coords_mod
from orca_workbench.core import species as species_mod
from orca_workbench.core.project import Molecule

XYZ_DIR = "XYZ_INI"         # where the structures of a project lie


def imported_stem(base, idx, multi):
    # type: (str, int, bool) -> str
    """Filename stem for an imported structure. A multi-record source encodes the
    conformer index (genuine identity); a single-structure source keeps the clean
    basename. (Any residual collision is then handled by the _2/_3 deduper.)"""
    return "{}_conf{}".format(base, idx) if multi else base


def imported_comment(base_name, idx, multi):
    # type: (str, int, bool) -> str
    """Provenance note stamped into an imported molecule's Comment (and .xyz
    metadata) so it's traceable back to its source file even when the filename is
    a deduped basename."""
    suffix = " (conformer {})".format(idx) if multi else ""
    return "imported from {}{}".format(base_name, suffix)


def safe_stem(name):
    # type: (str) -> str
    """`name` without what would disturb in a path or a job script."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip(".") or "mol"


class Found(object):
    """A structure read from a file or the clipboard, not yet a molecule."""

    def __init__(self, atoms, meta, comment, stem, origin, label, source=None):
        self.atoms = atoms
        self.comment = comment              # the comment line of the .xyz as it stands there
        # The JSON string of the comment line, or what plain text there says.
        said = species_mod.read_comment(comment)
        plain = comment.strip() and not comment.strip().startswith("{")
        self.charge_from_text = bool(plain and "charge" in said)
        if plain and said.get("smiles") and not species_mod.smiles_describes(
                said["smiles"], atoms):
            del said["smiles"]              # MoloM leaves formal charges out of it
        self.info = dict(said)
        self.info.update(meta or {})
        if plain:
            self.info.setdefault("file_comment", comment.strip())
        self.stem = stem                    # wanted file name; None = the next number
        self.origin = origin                # goes into the molecule's comment
        self.label = label                  # what to call it in a question
        self.source = source


def found_in(path, structs, indices=None):
    # type: (str, list, Optional[list]) -> List[Found]
    """`structs` is what coords.read_structures(path) gave. A structure without atoms
    has an empty `atoms`."""
    base_name, multi = os.path.basename(path), len(structs) > 1
    base = safe_stem(os.path.splitext(base_name)[0])
    comments = []
    if path.lower().endswith(".xyz"):
        try:
            comments = coords_mod.read_xyz_comments(path)
        except OSError:
            pass
    return [Found(structs[i][0], structs[i][1], comments[i] if i < len(comments) else "",
                  stem=imported_stem(base, i, multi), origin=imported_comment(base_name, i, multi),
                  source=path, label=base_name + (" #{}".format(i) if multi else ""))
            for i in (range(len(structs)) if indices is None else indices)]


def unique_filename(project, base):
    # type: (object, str) -> str
    """A molecule filename not already used in the project (base, base_2, ...), nor
    one that differs only in capital letters: that is the same file on Windows."""
    taken = {m.filename.lower() for m in project.molecules}
    fname, i = base, 2
    while fname.lower() in taken:
        fname = "{}_{}".format(base, i)
        i += 1
    return fname


def new_molecule(found, filename, charge, multiplicity, comment=None):
    # type: (Found, str, Optional[int], int, Optional[str]) -> Molecule
    """The molecule for a structure, not yet in the project. `charge` None: nobody
    knows it."""
    info = found.info
    # If the stored name is just the SMILES (common for structures the app
    # generated from SMILES), don't echo it in the Name column; the SMILES
    # still shows in its own column.
    name = info.get("name")
    if name and name == info.get("smiles"):
        name = None
    return Molecule(
        name=str(name or filename),
        filename=filename,
        smiles=info.get("smiles"),
        gen_smiles=info.get("gen_smiles"),
        charge=charge if charge is not None else 0,
        multiplicity=multiplicity,
        charge_unknown=charge is None,
        # Where it came from, unless the file has a comment of its own.
        comment=comment if comment is not None else str(info.get("comment") or found.origin),
        generated=True,
        gen_status="ok",
        method="imported",
        coords_locked=True,   # the imported .xyz is the original: SMILES
                              # generation must not overwrite it
        xyz_path="{}/{}.xyz".format(XYZ_DIR, filename))


def file_data(found, mol):
    # type: (Found, Molecule) -> bytes
    """What goes into the molecule's own .xyz."""
    meta = dict(found.info)
    meta.pop("charge", None)
    meta.pop("multiplicity", None)
    meta.update(mol.xyz_metadata())
    return coords_mod.xyz_bytes(found.atoms, meta)


def in_place(found, root, mol):
    # type: (Found, str, Molecule) -> bool
    """Whether the file that was read is already the molecule's own (a project started
    in the folder whose XYZ_INI it is). It stays as it is then."""
    def key(path):
        return os.path.normcase(os.path.abspath(path))
    return bool(found.source) and key(os.path.join(root, mol.xyz_path)) == key(found.source)


def outdate_inputs(project, mol):
    # type: (object, Molecule) -> int
    """The charge, multiplicity or geometry of `mol` is another one now, so inputs that
    were built but not submitted no longer fit: they have to be built again. Returns how
    many there are."""
    n = 0
    for c in project.planned_calcs:
        if c.molecule_filename == mol.filename and c.exported and not c.job_id:
            c.exported = False
            n += 1
    return n
