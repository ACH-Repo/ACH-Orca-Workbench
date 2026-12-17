"""How imported structures are named, and where they say they come from."""

from orca_workbench.core import structures


def test_imported_stem_single_keeps_basename():
    assert structures.imported_stem("input_file", 0, False) == "input_file"


def test_imported_stem_multi_encodes_conformer():
    assert structures.imported_stem("input_file", 0, True) == "input_file_conf0"
    assert structures.imported_stem("input_file", 3, True) == "input_file_conf3"


def test_imported_comment_single_and_multi():
    assert structures.imported_comment("input_file.sdf", 0, False) == "imported from input_file.sdf"
    assert (structures.imported_comment("input_file.sdf", 2, True)
            == "imported from input_file.sdf (conformer 2)")
