"""What has become of a calculation, from its record, its output and the queue.

The Calculations tab shows this; a macro sees the same in one word.
"""

import os

from orca_workbench.core import orca_parser
from orca_workbench.core import slurm_runtime
from orca_workbench.core.local_runner import CANCELLED, LOCAL_JOB, QUEUED, RUNNING

# The tag of a row in the table -> the word for it in macros and in the project summary.
WORDS = {"notbuilt": "planned", "built": "built", "running": "running", "done": "finished",
         "error": "failed", "interrupted": "stopped"}


def own_state(calc, parse, queue=None, local=None):
    # type: (object, object, object, object) -> tuple
    """(label, tag, done, active). done = finished OK; active = queued/running.

    parse   parse(calc): what orca_parser makes of its output; None without an output
    queue   {job id: state} of squeue; None: it was not asked
    local   local(calc id): the state in the runner of this app; None: there is none"""
    if not calc.exported:
        return ("planned", "notbuilt", False, False)
    if not calc.job_id:
        return ("built, not submitted", "built", False, False)
    # Local-run jobs: only THIS app's runner can have one running. If the
    # runner isn't tracking it as live, it can't still be running (local jobs
    # die with the app) — so an incomplete .out means it was interrupted.
    if calc.job_id == LOCAL_JOB:
        if local is not None:
            st = local(calc.id)
            if st == QUEUED:
                return ("local: queued", "running", False, True)
            if st == RUNNING:
                return ("local: running", "running", False, True)
            if st == CANCELLED:
                return ("local: cancelled", "interrupted", False, False)
        parsed = parse(calc)
        if parsed is None:
            return ("interrupted — no output (local run was lost)", "interrupted", False, False)
        if parsed.get("has_error"):
            return ("error in output", "error", False, False)
        if parsed.get("terminated_normally"):
            return ("done — terminated normally", "done", True, False)
        return ("interrupted — local run stopped before finishing",
                "interrupted", False, False)
    # Cluster job (numeric id). squeue is the source of truth for "running".
    sq = queue
    if sq and calc.job_id in sq:
        return ("queue: {}".format(sq[calc.job_id]), "running", False, True)
    parsed = parse(calc)
    if parsed is not None:
        if parsed.get("has_error"):
            return ("error in output", "error", False, False)
        if parsed.get("terminated_normally"):
            return ("done — terminated normally", "done", True, False)
        # .out exists but incomplete. If we've actually queried squeue and the
        # job isn't there, it left the queue without finishing = interrupted.
        if sq is not None:
            return ("interrupted — job left the queue before finishing",
                    "interrupted", False, False)
        return ("running — {}".format(orca_parser.short_status(parsed)), "running", False, True)
    # No .out. If squeue was queried and the job is gone, it never produced
    # output = interrupted; otherwise it's freshly submitted.
    if sq is not None:
        return ("interrupted — job not in queue, no output", "interrupted", False, False)
    return ("submitted (job {})".format(calc.job_id), "running", False, True)


def states(project, queue=None, window_open=False):
    # type: (object, object, bool) -> dict
    """{calculation id: word}, read from the disk. `queue`: what squeue says (None: it was
    not asked). `window_open`: the app runs, and only it knows which jobs on this computer
    are still running, so those without an end count as running."""
    def parse(calc):
        path = slurm_runtime.find_output_file(
            os.path.join(project.root(), calc.rundir), calc.molecule_filename, calc.job_id,
            replaced=calc.replaced_job_ids()) if calc.job_id and calc.rundir else None
        if not path or not os.path.isfile(path):
            return None
        try:
            return orca_parser.parse_orca_output(orca_parser.read_tail(path))
        except OSError:
            return None
    out = {}
    for c in project.planned_calcs:
        word = WORDS[own_state(c, parse, queue)[1]]
        if window_open and word == "stopped" and c.job_id == LOCAL_JOB:
            word = "running"
        out[c.id] = word
    return out
