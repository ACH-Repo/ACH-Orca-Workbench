"""The right-click menu's spectrum entries: a kind the selection cannot plot is
left out, except IR, which stays (greyed) because it is so common.

Run:  python -m pytest tests/test_spectrum_menu.py -q
"""

from orca_workbench.ui.calculations_tab import spectrum_menu_entries


def test_nothing_finished_shows_only_a_greyed_ir():
    assert spectrum_menu_entries({}) == [
        ("Plot IR spectrum  (select finished FREQ)", "IR", False)]


def test_only_what_can_be_plotted_is_offered():
    got = spectrum_menu_entries({"IR": 0, "NMR": 2, "UV-Vis": 0, "EPR": 0, "ENDOR": 0})
    assert got == [("Plot IR spectrum  (select finished FREQ)", "IR", False),
                   ("Plot NMR spectrum (2 selected)", "NMR", True)]


def test_epr_brings_endor_and_keeps_the_menu_order():
    got = spectrum_menu_entries({"IR": 1, "UV-Vis": 3, "EPR": 1, "ENDOR": 1})
    assert [(k, on) for _, k, on in got] == [
        ("IR", True), ("UV-Vis", True), ("EPR", True), ("ENDOR", True)]
    assert got[1][0] == "Plot UV-Vis spectrum (3 selected)"
