"""Reading job outputs several at a time (calculations_tab.run_in_threads):
on the cluster's shared filesystem each file is mostly waiting, so the waits
must overlap. Offline: the "filesystem" is a sleep.

Run:  python -m pytest tests/test_read_outputs.py -q
"""

import threading
import time

from orca_workbench.ui.calculations_tab import READ_WORKERS, run_in_threads


def test_every_item_is_handled():
    seen = []
    lock = threading.Lock()

    def handle(i):
        with lock:
            seen.append(i)
    assert run_in_threads(handle, range(20)) == 20
    assert sorted(seen) == list(range(20))


def test_waits_overlap():
    t0 = time.time()
    run_in_threads(lambda i: time.sleep(0.2), range(READ_WORKERS))
    assert time.time() - t0 < 0.2 * READ_WORKERS / 2      # one after another: 1.6 s


def test_a_failing_item_does_not_stop_the_rest():
    done = []

    def handle(i):
        if i == 3:
            raise OSError("stale file handle")
        done.append(i)
    run_in_threads(handle, range(6))
    assert sorted(done) == [0, 1, 2, 4, 5]


def test_one_item_or_one_worker_runs_here():
    names = []
    run_in_threads(lambda i: names.append(threading.current_thread().name), [1])
    run_in_threads(lambda i: names.append(threading.current_thread().name), [1, 2], workers=1)
    assert set(names) == {threading.current_thread().name}
    assert run_in_threads(lambda i: None, []) == 0


def test_opening_reads_each_submitted_output_once_and_says_so(monkeypatch):
    from types import SimpleNamespace as NS
    from orca_workbench.core import procs
    from orca_workbench.ui.calculations_tab import CalculationsTab
    notes = []
    monkeypatch.setattr(procs, "note", notes.append)
    calcs = [NS(id="a", job_id="101", rundir="calcs/a"),
             NS(id="b", job_id="", rundir=""),            # never submitted
             NS(id="c", job_id="103", rundir="calcs/c")]
    read = []
    tab = NS(app=NS(project=NS(planned_calcs=calcs)),
             _parse_out=lambda c: read.append(c.id))
    CalculationsTab.prefetch_outputs(tab, note=True)
    assert sorted(read) == ["a", "c"]
    assert notes[0].startswith("reading 2 job output(s), {} at a time".format(READ_WORKERS))
    assert notes[1].startswith("read 2 job output(s) in ")
    notes[:] = []
    CalculationsTab.prefetch_outputs(NS(app=NS(project=NS(planned_calcs=[calcs[1]])),
                                        _parse_out=None), note=True)
    assert notes == []                                    # nothing submitted: no lines
