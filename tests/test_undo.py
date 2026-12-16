"""core/undo.py: one history for the rows of three tabs, and what it refuses."""

import os

import pytest

from orca_workbench.core import undo as undo_mod
from orca_workbench.core.project import Molecule, PlannedCalc, Project
from orca_workbench.core.undo import History


@pytest.fixture
def project(tmp_path):
    p = Project(path=str(tmp_path / "p.orcast"))
    for i, name in enumerate(("water", "acetate", "dabco")):
        p.molecules.append(Molecule(name=name, filename="{:03d}".format(i)))
    p.planned_calcs = [PlannedCalc(id="a", molecule_filename="000", recipe_name="OPT"),
                       PlannedCalc(id="b", molecule_filename="000", recipe_name="FREQ",
                                   parent_id="a", geometry_source="parent:a"),
                       PlannedCalc(id="c", molecule_filename="001", recipe_name="OPT")]
    return p


@pytest.fixture
def history(project):
    return History(project)


def names(project):
    return [m.filename for m in project.molecules]


def ids(project):
    return [c.id for c in project.planned_calcs]


def xyz(*z, **kw):
    return "{}\n{}\n".format(len(z), kw.get("comment", "")) + "".join(
        "O 0.0 0.0 {}\n".format(v) for v in z)


# ------------------------------------------------------------- ordinary steps

def test_an_edit_goes_back_and_forth(project, history):
    with history.step("change of the charge of '000'", "molecules"):
        project.molecules[0].charge = -1
        project.molecules[0].multiplicity = 2
    assert history.undo_label == "change of the charge of '000'" and history.redo_label is None
    out = history.undo()
    assert out.done and out.rows == ["000"] and "change of the charge" in out.text
    assert (project.molecules[0].charge, project.molecules[0].multiplicity) == (0, 1)
    assert history.redo().done and project.molecules[0].charge == -1
    assert history.undo().done and not history.undo().done
    assert history.undo().text == "Nothing to undo."


def test_a_removed_row_comes_back_in_its_place_with_its_calculations(project, history):
    water, opt = project.molecules[0], project.planned_calcs[0]
    with history.step("removal of 1 molecule", "molecules"):
        project.molecules = project.molecules[1:]
        project.planned_calcs = project.planned_calcs[2:]
    out = history.undo()
    assert out.done and out.rows == ["000"]
    assert names(project) == ["000", "001", "002"] and ids(project) == ["a", "b", "c"]
    assert project.molecules[0] is water and project.planned_calcs[0] is opt
    history.redo()
    assert names(project) == ["001", "002"] and ids(project) == ["c"]


def test_an_added_row_goes_and_comes_back(project, history):
    with history.step("new molecule '003'", "molecules"):
        project.molecules.append(Molecule(name="x", filename="003"))
    assert history.undo().done and names(project) == ["000", "001", "002"]
    assert history.redo().rows == ["003"]


def test_a_changed_dict_is_not_the_same_dict(project, history):
    """geom_spec and gate are changed in place in some places."""
    calc = project.planned_calcs[0]
    calc.gate = {"source": "c", "predicate": "ok"}
    with history.step("x", "calculations"):
        calc.gate["source"] = "b"
    history.undo()
    assert calc.gate["source"] == "c"
    calc.gate["source"] = "touched later"
    assert not history.redo().done          # not as the undo left it


def test_an_action_that_changed_nothing_leaves_no_step(project, history):
    with history.step("x", "molecules"):
        pass
    assert history.undo_label is None


def test_a_step_inside_a_step_belongs_to_the_outer_one(project, history):
    with history.step("outer", "molecules"):
        with history.step("inner", "calculations"):
            project.molecules[0].charge = 1
        project.molecules[1].charge = 1
    assert history.undo_label == "outer"
    history.undo()
    assert [m.charge for m in project.molecules] == [0, 0, 0]


def test_an_error_inside_still_records_what_happened(project, history):
    with pytest.raises(RuntimeError):
        with history.step("half done", "molecules"):
            project.molecules[0].charge = 1
            raise RuntimeError
    history.undo()
    assert project.molecules[0].charge == 0


def test_a_new_step_ends_redo_and_the_history_is_limited(project, history):
    for q in range(undo_mod.LIMIT + 5):
        with history.step("q", "molecules"):
            project.molecules[0].charge = q + 1
    history.undo()
    with history.step("other", "molecules"):
        project.molecules[1].charge = 1
    assert history.redo_label is None
    n = 0
    while history.undo().done:
        n += 1
    assert n == undo_mod.LIMIT and project.molecules[0].charge == 5


# --------------------------------------------------------------------- typing

def typed(history, record, field, values, key="k"):
    for v in values:
        with history.step("typing", "molecules", key=key):
            setattr(record, field, v)


def test_typing_into_one_field_is_one_step(project, history):
    typed(history, project.molecules[0], "name", ["w", "wa", "wat"])
    typed(history, project.molecules[0], "comment", ["c"], key="other")
    history.undo()
    assert project.molecules[0].name == "wat"
    history.undo()
    assert project.molecules[0].name == "water" and history.undo_label is None


def test_a_pause_starts_a_new_step(project, history, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(undo_mod.time, "time", lambda: now[0])
    typed(history, project.molecules[0], "name", ["a"])
    now[0] += undo_mod.TYPING_SECONDS + 1
    typed(history, project.molecules[0], "name", ["ab"])
    history.undo()
    assert project.molecules[0].name == "a"


def test_typing_back_to_the_start_leaves_nothing(project, history):
    typed(history, project.molecules[0], "name", ["wate", "water"])
    assert history.undo_label is None


def test_typing_after_an_undo_is_a_new_step(project, history):
    typed(history, project.molecules[0], "name", ["a", "b"])
    typed(history, project.molecules[0], "comment", ["c"], key="other")
    history.undo()
    typed(history, project.molecules[0], "name", ["z"])
    history.undo()
    assert project.molecules[0].name == "b"


# ------------------------------------------------------------- what is refused

def test_a_job_started_while_a_window_was_open_keeps_its_number(project, history):
    """The pipeline goes on submitting while a step waits for an answer."""
    calc = project.planned_calcs[0]
    with history.step("window", "recipes"):
        calc.job_id = "5"
    assert history.undo_label is None
    with history.step("window", "calculations"):
        calc.job_id, calc.category = "6", "x"
    out = history.undo()
    assert not out.done and "submitted (job 6)" in out.text
    assert (calc.job_id, calc.category) == ("6", "x")


def test_a_submitted_calculation_is_left_alone(project, history):
    with history.step("new calculation", "calculations"):
        project.planned_calcs.append(PlannedCalc(id="d", molecule_filename="002",
                                                 recipe_name="OPT"))
    with history.step("recipe", "calculations"):
        project.planned_calcs[3].recipe_name = "SP"
    project.planned_calcs[3].job_id = "4711"
    out = history.undo()
    assert not out.done and "4711" in out.text and "new calculation" in out.text
    assert project.planned_calcs[3].recipe_name == "SP"
    assert not history.undo().done and ids(project) == ["a", "b", "c", "d"]
    assert history.undo_label is None       # refused for good, so not offered again


def test_a_local_run_counts_as_well(project, history):
    with history.step("recipe", "calculations"):
        project.planned_calcs[0].recipe_name = "SP"
    project.planned_calcs[0].job_id = "local"
    assert "has been run since" in history.undo().text


def test_an_edit_made_after_the_job_can_be_taken_back(project, history):
    """It only ever touched the row."""
    project.planned_calcs[0].job_id = "4711"
    with history.step("category", "calculations"):
        project.planned_calcs[0].category = "oops"
    assert history.undo().done and project.planned_calcs[0].category == "gen"


def test_build_does_not_stand_in_the_way_but_has_to_be_repeated(project, history):
    calc = project.planned_calcs[0]
    with history.step("recipe", "calculations"):
        calc.recipe_name = "SP"
    calc.exported, calc.inp_path, calc.rundir = True, "calcs/a.inp", "calcs"
    assert history.undo().done
    assert calc.recipe_name == "OPT" and not calc.exported


def test_undoing_the_edit_of_a_built_calculation_leaves_it_built(project, history):
    calc = project.planned_calcs[0]
    calc.exported, calc.inp_path = True, "calcs/a.inp"
    with history.step("recipe", "calculations"):
        calc.recipe_name, calc.exported = "SP", False
    history.undo()
    assert calc.exported and calc.inp_path == "calcs/a.inp"


def test_a_row_changed_by_something_else_is_not_run_over(project, history):
    with history.step("name", "molecules"):
        project.molecules[0].name = "x"
    project.molecules[0].name = "from elsewhere"
    assert not history.undo().done and project.molecules[0].name == "from elsewhere"


def test_no_calculation_loses_its_molecule_or_parent(project, history):
    with history.step("new molecule", "molecules"):
        project.molecules.append(Molecule(name="x", filename="003"))
    project.planned_calcs.append(PlannedCalc(id="d", molecule_filename="003", recipe_name="OPT"))
    out = history.undo()
    assert not out.done and "needs the molecule '003'" in out.text
    with history.step("new calculation", "calculations"):
        project.planned_calcs.append(PlannedCalc(id="e", molecule_filename="000",
                                                 recipe_name="OPT"))
    project.planned_calcs.append(PlannedCalc(id="f", molecule_filename="000", recipe_name="SP",
                                             parent_id="e"))
    assert "starts from its geometry" in history.undo().text


def test_a_name_that_is_taken_again_is_not_given_twice(project, history):
    with history.step("removal", "molecules"):
        del project.molecules[2]
    project.molecules.append(Molecule(name="other", filename="002"))
    out = history.undo()
    assert not out.done and "another molecule '002'" in out.text
    assert len(project.molecules) == 3


def test_a_molecule_with_submitted_calculations_keeps_its_name(project, history):
    with history.step("file name", "molecules"):
        project.molecules[1].filename = "acetate"
        project.planned_calcs[2].molecule_filename = "acetate"
    project.planned_calcs[2].job_id = "1"
    assert not history.undo().done and project.molecules[1].filename == "acetate"


def test_a_busy_molecule_can_be_undone_later(project, history):
    with history.step("new molecule", "molecules"):
        project.molecules.append(Molecule(name="x", filename="003"))
    history.busy = lambda m: "'003' is open in MoloM" if m.filename == "003" else None
    out = history.undo()
    assert not out.done and "open in MoloM" in out.text
    history.busy = lambda m: None
    assert history.undo().done


def test_rows_that_came_in_between_stay_where_they_are(project, history):
    with history.step("new order", "molecules"):
        m = project.molecules
        project.molecules = [m[2], m[0], m[1]]
    project.molecules.insert(2, Molecule(name="x", filename="new"))     # behind 000
    history.undo()
    assert names(project) == ["000", "new", "001", "002"]


def test_a_row_removed_for_good_does_not_come_back_with_an_older_step(project, history):
    with history.step("new order", "calculations"):
        project.planned_calcs = project.planned_calcs[::-1]
    project.planned_calcs = [c for c in project.planned_calcs if c.id != "c"]   # DECONSTRUCT
    history.note("The run folders are deleted and cannot be brought back.")
    out = history.undo()
    assert not out.done and "cannot be brought back" in out.text and "new order" in out.text
    assert history.undo().done and ids(project) == ["a", "b"]


def test_another_project_or_folder_starts_an_empty_history(project, history, tmp_path):
    with history.step("x", "molecules"):
        project.molecules[0].charge = 1
    project.path = str(tmp_path / "elsewhere" / "p.orcast")
    assert history.undo().text == "Nothing to undo." and project.molecules[0].charge == 1


# ---------------------------------------------------------------------- files

def test_a_geometry_goes_back_with_its_file(project, history, tmp_path):
    path = tmp_path / "XYZ_INI" / "000.xyz"
    path.parent.mkdir()
    path.write_text(xyz(0))
    with history.step("geometry", "molecules"):
        history.file(str(path))
        path.write_text(xyz(0, 1))
        project.molecules[0].method = "edited"
    path.write_text(xyz(0, 1, comment="the comment line follows the record"))
    assert history.undo().done and path.read_text() == xyz(0)
    assert history.redo().done and path.read_text() == xyz(0, 1)


def test_a_file_changed_outside_is_not_overwritten(project, history, tmp_path):
    path = tmp_path / "000.xyz"
    path.write_text(xyz(0))
    with history.step("geometry", "molecules"):
        history.file(str(path))
        path.write_text(xyz(0, 1))
        project.molecules[0].method = "edited"
    path.write_text(xyz(5))
    out = history.undo()
    assert not out.done and "000.xyz has been changed since" in out.text
    assert path.read_text() == xyz(5) and project.molecules[0].method == "edited"


def test_an_undone_import_leaves_its_file_and_redo_finds_it(project, history, tmp_path):
    path = tmp_path / "003.xyz"
    with history.step("import", "molecules"):
        history.file(str(path))
        path.write_text(xyz(0))
        project.molecules.append(Molecule(name="x", filename="003"))
    assert history.undo().done and path.read_text() == xyz(0)
    path.unlink()
    assert history.redo().done and path.read_text() == xyz(0)


def test_a_made_or_deleted_recipe_file_goes_and_comes_back(project, history, tmp_path):
    path = tmp_path / "new.json"
    with history.step("new recipe", "recipes") as step:
        history.file(str(path), gone=True)
        path.write_text("{}")
        step.rows.append(str(path))
    assert history.undo().done and not path.exists()
    assert history.redo().rows == [str(path)] and path.read_text() == "{}"
    with history.step("deletion", "recipes"):
        history.file(str(path), gone=True)
        path.unlink()
    assert history.undo().done and path.exists()


def test_recipe_folders_follow(project, history):
    with history.step("recipes", "recipes"):
        project.recipe_dirs = ["<builtin>", "recipes"]
        project.molecules[0].comment = "x"
    history.undo()
    assert project.recipe_dirs == []


def rename(history, pairs):
    """What renumbering does: everything aside, then into place."""
    for old, new in pairs:
        history.move(old, new)
        os.replace(old, old + ".t")
    for old, new in pairs:
        os.replace(old + ".t", new)


def test_swapped_files_are_swapped_back_and_the_one_in_the_way_returns(project, history,
                                                                       tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a.xyz", "b.xyz", "c.xyz"))
    for path, z in ((a, 1), (b, 2), (c, 3)):            # c belongs to a removed molecule
        with open(path, "w") as fh:
            fh.write(xyz(z))

    def content():
        return [open(p).read() if os.path.exists(p) else None for p in (a, b, c)]
    with history.step("new order", "molecules"):
        rename(history, [(a, b), (b, c)])
        project.molecules[0].name = "x"
    assert content() == [None, xyz(1), xyz(2)]
    assert history.undo().done and content() == [xyz(1), xyz(2), xyz(3)]
    assert history.redo().done and content() == [None, xyz(1), xyz(2)]


def test_nothing_is_changed_when_a_file_cannot_be_moved(project, history, tmp_path, monkeypatch):
    a, b = str(tmp_path / "a.xyz"), str(tmp_path / "b.xyz")
    for path, z in ((a, 1), (b, 2)):
        with open(path, "w") as fh:
            fh.write(xyz(z))
    with history.step("new order", "molecules"):
        rename(history, [(a, b), (b, a)])
        project.molecules[0].name = "x"
    real, calls = os.replace, []

    def failing(x, y):
        calls.append(y)
        if len(calls) == 4:
            raise OSError("no more room")
        real(x, y)
    monkeypatch.setattr(undo_mod.os, "replace", failing)
    out = history.undo()
    assert not out.done and "no more room" in out.text
    assert open(a).read() == xyz(2) and open(b).read() == xyz(1)
    assert project.molecules[0].name == "x"
    monkeypatch.setattr(undo_mod.os, "replace", real)
    assert history.undo().done and open(a).read() == xyz(1)
