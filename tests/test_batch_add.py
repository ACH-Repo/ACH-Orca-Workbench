"""Adding many calculations at once (core/batch_add.py, ui/add_dialog.py)."""

import pytest

from orca_workbench.core import batch_add
from orca_workbench.core.inputs import Recipe
from orca_workbench.core.project import Molecule, PlannedCalc, Project


def recipe(name, kind):
    return Recipe(name=name, calctype=kind, method_label="HF", variant=name, template="x")


OPT, OPT2, FREQ, NMR = (recipe("opt", "OPT"), recipe("opt2", "OPT"), recipe("freq", "FREQ"),
                        recipe("nmr", "NMR"))
ALL = {r.name: r for r in (OPT, OPT2, FREQ, NMR)}


@pytest.fixture
def project():
    p = Project(path="p.orcast")
    p.molecules = [Molecule(name=n, filename=n) for n in ("a", "b", "c")]
    return p


def plan(project, recipes, mols=None, parents=(), **kw):
    starts = [(project.molecule_by_filename(p.molecule_filename), p) for p in parents] or \
        [(m, None) for m in (mols if mols is not None else project.molecules)]
    return batch_add.plan(project, ALL.get, starts, recipes, **kw)


def rows(entries):
    return [(e.molecule.filename, e.recipe.name, e.category) for e in entries if e.wanted]


def test_molecules_times_recipes_with_a_follow_up(project):
    entries = plan(project, [OPT, NMR], category="config", follow_up=FREQ, follow_orbitals=True)
    assert len(entries) == 9                        # no follow-up for the NMR
    assert batch_add.count(entries) == "9 calculations: 3 OPT, 3 NMR, 3 FREQ"
    calcs = batch_add.create(entries)
    by = {(c.molecule_filename, c.recipe_name): c for c in calcs}
    for m in "abc":
        opt, freq = by[m, "opt"], by[m, "freq"]
        assert (opt.geometry_source, opt.parent_id, opt.category) == ("initial", None, "config")
        assert freq.geometry_source == freq.orbital_source == "parent:" + opt.id
        assert freq.parent_id == opt.id and freq.category == "config"
        assert calcs.index(opt) < calcs.index(freq)


def test_existing_ones_are_left_out_and_followed(project):
    have = PlannedCalc(id="x", molecule_filename="a", recipe_name="opt", category="gen")
    project.planned_calcs = [have]
    entries = plan(project, [OPT], category="gen", follow_up=FREQ)
    assert rows(entries) == [("b", "opt", "gen"), ("c", "opt", "gen"), ("a", "freq", "gen"),
                             ("b", "freq", "gen"), ("c", "freq", "gen")]
    assert entries[0].existing is have
    freq_a = batch_add.create(entries)[2]
    assert freq_a.parent_id == "x"                  # the OPT that is there already
    # everything once more: nothing to add
    project.planned_calcs += batch_add.create(plan(project, [OPT], category="gen",
                                                   follow_up=FREQ))
    again = plan(project, [OPT], category="gen", follow_up=FREQ)
    assert rows(again) == [] and batch_add.count(again) == "nothing"


def test_asked_for_again_it_gets_a_category_of_its_own(project):
    project.planned_calcs = [PlannedCalc(id="x", molecule_filename="a", recipe_name="opt"),
                             PlannedCalc(id="y", molecule_filename="a", recipe_name="freq")]
    a = project.molecules[:1]
    key = plan(project, [OPT], a)[0].key
    entries = plan(project, [OPT], a, follow_up=FREQ, choice={key: True})
    assert rows(entries) == [("a", "opt", "gen_2"), ("a", "freq", "gen_2")]
    # without its OPT there is no follow-up
    entries = plan(project, [OPT], project.molecules[1:2], follow_up=FREQ,
                   choice={("b", "opt", None, None): False})
    assert rows(entries) == [] and not entries[1].possible


def test_results_of_a_renamed_molecule_count(project):
    """Where the files are is what matters."""
    project.planned_calcs = [PlannedCalc(
        id="x", molecule_filename="old", recipe_name="opt", job_id="4", exported=True,
        rundir="calcs/a/gen/OPT/HF/opt")]
    assert rows(plan(project, [OPT], project.molecules[:1])) == []


def test_from_several_calculations_of_one_molecule(project):
    p1 = PlannedCalc(id="p1", molecule_filename="a", recipe_name="opt", category="x")
    p2 = PlannedCalc(id="p2", molecule_filename="a", recipe_name="opt2", category="x")
    project.planned_calcs = [p1, p2]
    entries = plan(project, [FREQ], parents=[p1, p2], orbitals=True)
    # both would be calcs/a/x/FREQ/...: the second one gets another category
    assert rows(entries) == [("a", "freq", "x"), ("a", "freq", "x_2")]
    calcs = batch_add.create(entries)
    assert [c.parent_id for c in calcs] == ["p1", "p2"]
    assert calcs[1].orbital_source == "parent:p2"


def test_two_opt_recipes_and_one_follow_up(project):
    entries = plan(project, [OPT, OPT2], project.molecules[:1], follow_up=FREQ)
    assert rows(entries)[2:] == [("a", "freq", "gen"), ("a", "freq", "gen_2")]
    assert len({e.key for e in entries}) == 4
