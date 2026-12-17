"""Where a calculation that starts from another one finds its geometry: an OPT writes
it, every other job leaves the one it was given (core/parent_geometry.py)."""

import os

import pytest

from orca_workbench.core import coords, parent_geometry
from orca_workbench.core import project_runner as pr
from orca_workbench.core.inputs import Recipe
from orca_workbench.core.project import Molecule, PlannedCalc, Project

START = [("O", 0.0, 0.0, 0.1), ("H", 0.95, 0.0, -0.2), ("H", -0.3, 0.93, -0.25)]
OPTIMISED = [("O", 0.0, 0.0, 0.2), ("H", 0.97, 0.0, -0.2), ("H", -0.3, 0.95, -0.25)]


def recipe(kind, line=None):
    return Recipe(kind, kind, "HF_STO-3G",
                  "! HF STO-3G {}\n\n!!##COORDS_SEC##!!\n".format(line or ""))


@pytest.fixture
def runner(tmp_path):
    coords.write_xyz(str(tmp_path / "XYZ_INI" / "000.xyz"), START)
    project = Project(path=str(tmp_path / "p.orcast"))
    project.molecules.append(Molecule(name="w", filename="000", generated=True,
                                      xyz_path="XYZ_INI/000.xyz"))
    r = pr.ProjectRunner(project, log=lambda m: None)
    r._recipe_by_name = {k: recipe(k, o) for k, o in
                         (("OPT", "Opt"), ("FREQ", "Freq"), ("SP", None), ("NMR", "NMR"))}

    def add(kind, parent=None):
        c = PlannedCalc(id=kind.lower(), molecule_filename="000", recipe_name=kind,
                        geometry_source="parent:" + parent.id if parent else "initial",
                        parent_id=parent.id if parent else None)
        project.planned_calcs.append(c)
        return c

    def build(c):
        mol = project.molecules[0]
        c.rundir, _ = r._write_inp(c, mol, r.recipe(c.recipe_name))
        c.exported = True
        return os.path.abspath(os.path.join(project.root(), c.rundir))
    r.add, r.build, r.where = add, build, lambda c: r._parent_xyz(c, project.molecules[0])
    return r


def test_which_jobs_keep_their_geometry():
    keeps = parent_geometry.keeps_geometry
    assert [keeps(recipe(k)) for k in ("SP", "FREQ", "NMR", "EPR", "TDDFT")] == [True] * 5
    assert not keeps(recipe("OPT", "Opt"))
    assert not keeps(recipe("OPTFREQ", "Opt Freq"))
    assert not keeps(recipe("FREQ", "TightOpt Freq"))       # named FREQ, but it optimises
    assert not keeps(recipe("SOMETHING"))                   # unknown: as if it wrote one


def test_an_opt_writes_its_geometry(runner):
    opt = runner.add("OPT")
    assert runner.where(opt) == os.path.join(
        runner.root, "calcs", "000", "gen", "OPT", "HF_STO-3G", "000.xyz")


def test_a_freq_passes_on_the_geometry_of_its_opt(runner):
    opt = runner.add("OPT")
    freq = runner.add("FREQ", opt)
    assert runner.where(freq) == runner.where(opt)          # nothing built yet
    folder = runner.build(opt)
    coords.write_xyz(os.path.join(folder, "000.xyz"), OPTIMISED)
    folder = runner.build(freq)                             # coordinates are in its input
    assert runner.where(freq) == os.path.join(folder, "000.inp")
    assert parent_geometry.read(runner.where(freq)) == OPTIMISED


def test_a_single_point_passes_on_what_it_was_calculated_at(runner):
    sp = runner.add("SP")
    nmr = runner.add("NMR", sp)
    assert runner.where(sp) == os.path.join(runner.root, "XYZ_INI", "000.xyz")
    runner.build(sp)
    coords.write_xyz(os.path.join(runner.root, "XYZ_INI", "000.xyz"), OPTIMISED)
    assert runner._embed_atoms(nmr, runner.project.molecules[0]) == START


def test_a_job_that_wrote_a_geometry_after_all(runner):
    sp = runner.add("SP")
    folder = runner.build(sp)
    coords.write_xyz(os.path.join(folder, "000.xyz"), OPTIMISED)
    assert runner.where(sp) == os.path.join(folder, "000.xyz")


def test_two_that_point_at_each_other(runner):
    a, b = runner.add("SP"), runner.add("NMR")
    a.geometry_source, b.geometry_source = "parent:nmr", "parent:sp"
    assert runner.where(a) is None


def test_a_chain_of_three_on_the_cluster(runner, monkeypatch):
    """The NMR waits for the FREQ and reads the geometry that the OPT writes."""
    opt = runner.add("OPT")
    freq = runner.add("FREQ", opt)
    nmr = runner.add("NMR", freq)
    sent = []
    monkeypatch.setattr(pr.slurm_runtime, "submit", lambda p, root, dependency=None: (
        sent.append(dependency) or (str(len(sent)), None)))
    runner._jobs = {}
    runner._execute_slurm([opt, freq, nmr], 0)
    assert sent == [None, "afterok:1", "afterok:2"]
    with open(os.path.join(runner.root, nmr.rundir, "000.inp"), encoding="utf-8") as f:
        assert "* xyzfile 0 1 " + runner.where(opt) in f.read()
