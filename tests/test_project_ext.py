"""Project save files are `<name>.orcast` since 1.7.0 (the rename to Orcastrator);
projects saved as `<name>.json` by ORCA Workbench <= 1.6 must still open, save,
run headlessly and archive exactly as before.

Run:  python -m pytest tests/test_project_ext.py -q
"""

import glob
import json
import os
import tarfile

import pytest

from orca_workbench.core import archive
from orca_workbench.core import coords as coords_mod
from orca_workbench.core import project as P
from orca_workbench.core import project_runner as pr
from orca_workbench.core import provenance
from orca_workbench.core.project import (Molecule, PlannedCalc, Project, load_project,
                                         new_calc_id, save_project)

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------ name helpers

def test_extension_constants():
    assert P.PROJECT_EXT == ".orcast"
    assert P.LEGACY_PROJECT_EXT == ".json"
    assert P.TEMPSAVE_NAME == "tempsave.orcast"
    assert "tempsave.json" in P.LEGACY_TEMPSAVE_NAMES


@pytest.mark.parametrize("given, expected", [
    ("run", "run.orcast"),
    ("run.orcast", "run.orcast"),
    ("run.ORCAST", "run.ORCAST"),
    ("run.json", "run.json"),            # a legacy name typed on purpose is kept
    ("run.v2", "run.v2.orcast"),         # a dot in the name is not an extension of ours
    (os.path.join("a.b", "run"), os.path.join("a.b", "run.orcast")),
])
def test_with_project_ext(given, expected):
    assert P.with_project_ext(given) == expected


def test_is_legacy_project_path():
    assert P.is_legacy_project_path("x/run.json")
    assert P.is_legacy_project_path("RUN.JSON")
    assert not P.is_legacy_project_path("run.orcast")
    assert not P.is_legacy_project_path(None)
    assert not P.is_legacy_project_path("")


def test_open_dialog_lists_both_save_dialog_only_orcast():
    open_types = P.project_filetypes()
    patterns = " ".join(p for _label, p in open_types)
    assert "*.orcast" in open_types[0][1] and "*.json" in open_types[0][1]  # default
    assert "*.*" in patterns
    save_types = P.project_filetypes(for_save=True)
    assert save_types == [("Orcastrator project", "*.orcast")]


def test_is_tempsave_path():
    assert P.is_tempsave_path(os.path.join("w", "tempsave.orcast"))
    assert P.is_tempsave_path(os.path.join("w", "tempsave.json"))    # legacy
    assert not P.is_tempsave_path(os.path.join("w", "my_tempsave.orcast"))
    assert not P.is_tempsave_path(os.path.join("w", "run.orcast"))
    assert not P.is_tempsave_path(None)


def test_find_tempsave_prefers_current_name(tmp_path):
    assert P.find_tempsave(str(tmp_path)) is None
    (tmp_path / "tempsave.json").write_text("{}")
    assert P.find_tempsave(str(tmp_path)) == str(tmp_path / "tempsave.json")
    (tmp_path / "tempsave.orcast").write_text("{}")
    assert P.find_tempsave(str(tmp_path)) == str(tmp_path / "tempsave.orcast")


# ----------------------------------------------------------------- save and load

def _water(path):
    proj = Project(path=str(path))
    proj.molecules.append(Molecule(name="water", filename="000", smiles="O"))
    return proj


def test_orcast_round_trip_is_plain_json(tmp_path):
    target = tmp_path / "study.orcast"
    save_project(_water(target))
    with open(str(target), encoding="utf-8") as f:
        data = json.load(f)                          # same JSON as before the rename
    assert data["molecules"][0]["name"] == "water"
    back = load_project(str(target))
    assert back.path == str(target)
    assert [m.filename for m in back.molecules] == ["000"]
    assert not glob.glob(str(tmp_path / ".project_*"))   # atomic write left no temp


def test_legacy_json_opens_and_saves_in_place(tmp_path):
    old = tmp_path / "old_study.json"
    old.write_text(json.dumps({"molecules": [{"name": "water", "filename": "000"}],
                               "planned_calcs": []}))
    proj = load_project(str(old))
    assert proj.molecules[0].name == "water"
    proj.molecules[0].comment = "edited"
    save_project(proj)                               # File > Save keeps the file it came from
    assert proj.path == str(old)
    assert not (tmp_path / "old_study.orcast").exists()
    assert load_project(str(old)).molecules[0].comment == "edited"
    # File > Save as offers <stem>.orcast; saving there converts it
    new = P.with_project_ext(os.path.splitext(str(old))[0])
    save_project(proj, new)
    assert new.endswith("old_study.orcast") and proj.path == new
    assert load_project(new).molecules[0].comment == "edited"
    assert old.exists()                              # the old file is left as it was


def test_bundled_example_projects_are_orcast():
    ex = os.path.join(_REPO, "examples", "gateway_tests")
    assert not glob.glob(os.path.join(ex, "*.json"))
    found = sorted(glob.glob(os.path.join(ex, "*.orcast")))
    assert len(found) >= 5
    for path in found:
        proj = load_project(path)
        assert proj.molecules, path


# -------------------------------------------------- headless paths, both suffixes

_RECIPE = {
    "name": "TEST OPT", "calctype": "OPT", "method_label": "HF_STO-3G",
    "variant": "t", "template": "! HF STO-3G Opt\n%pal nprocs 2\nend\n\n!!##COORDS_SEC##!!\n",
}


def _runnable_project(tmp_path, ext):
    rdir = tmp_path / "recipes"
    rdir.mkdir()
    (rdir / "test_opt.json").write_text(json.dumps(_RECIPE))   # recipes stay .json
    (tmp_path / "XYZ_INI").mkdir()
    coords_mod.write_xyz(str(tmp_path / "XYZ_INI" / "000.xyz"),
                         [("O", 0.0, 0.0, 0.1), ("H", 0.95, 0.0, -0.2),
                          ("H", -0.3, 0.93, -0.25)], {"name": "water"})
    proj = Project(path=str(tmp_path / ("study" + ext)))
    proj.recipe_dirs = [str(rdir)]
    proj.molecules.append(Molecule(name="water", filename="000", charge=0, multiplicity=1,
                                   generated=True, gen_status="ok",
                                   xyz_path="XYZ_INI/000.xyz"))
    proj.planned_calcs.append(PlannedCalc(id=new_calc_id(), molecule_filename="000",
                                          recipe_name="TEST OPT", category="gen",
                                          geometry_source="initial"))
    save_project(proj)
    return proj.path


@pytest.mark.parametrize("ext", [".orcast", ".json"])
def test_execute_project_file_runs_either_suffix(tmp_path, monkeypatch, ext):
    path = _runnable_project(tmp_path, ext)
    import subprocess

    def fake_run(cmd, cwd=None, stdout=None, stderr=None):
        if stdout is not None:
            stdout.write("**** ORCA TERMINATED NORMALLY ****\n")
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(subprocess, "run", fake_run)
    msg = pr.execute_project_file(path, force="local", log=lambda m: None, expand=False)
    assert not msg.startswith("error"), msg
    # run dirs / job ids are saved back into the SAME file, suffix unchanged
    back = load_project(path)
    assert back.planned_calcs[0].job_id == "local" and back.planned_calcs[0].rundir
    assert sorted(os.path.basename(p) for p in glob.glob(str(tmp_path / "study.*"))) \
        == ["study" + ext]


@pytest.mark.parametrize("ext", [".orcast", ".json"])
def test_archive_project_file_packs_either_suffix(tmp_path, ext):
    path = _runnable_project(tmp_path, ext)
    msg = archive.archive_project_file(path, include_figures=False, log=lambda m: None)
    assert not msg.startswith("error"), msg
    out = tmp_path / "study_export.tar.gz"                  # <stem>_export.<fmt>
    assert out.is_file()
    with tarfile.open(str(out)) as tf:
        names = tf.getnames()
    assert any(n.endswith("study" + ext) for n in names)


# -------------------------------------------------------- .inp provenance header

def test_new_inputs_carry_the_new_name():
    block = provenance.format_block({"molecule": "000", "charge": 0, "mult": 1,
                                     "recipe": "R", "calctype": "OPT",
                                     "category": "gen", "geometry_source": "initial"},
                                    created="2026-12-11T00:00:00")
    assert block.startswith("# >>> Orcastrator provenance (auto-generated) >>>")
    assert "# <<< Orcastrator provenance <<<" in block
    assert "Workbench" not in block


def test_inputs_built_before_the_rename_still_parse_and_strip():
    old = ("# >>> ORCA Workbench provenance (auto-generated) >>>\n"
           "# OWB molecule: 000\n"
           "# OWB charge: -1\n"
           "# OWB mult: 2\n"
           "# OWB created: 2026-06-01T10:00:00  tool: orca-workbench 1.6.0\n"
           "# <<< ORCA Workbench provenance <<<\n"
           "\n"
           "# recipe comment\n"
           "! HF STO-3G\n")
    info = provenance.parse_block(old)
    assert info == {"molecule": "000", "charge": -1, "mult": 2}
    assert provenance.strip_block(old) == "# recipe comment\n! HF STO-3G\n"
