"""Failure report: everything on record about calculations that did not finish.

Christian, 2026-12-14, after a power outage on the cluster: "Let's just do the
failure log first. Then I can run it, send you the results and maybe we will
have a better view of what is actually sensible to do here." So this module
only COLLECTS and FORMATS. It changes nothing and suggests no fix. Per calc:

* SLURM's accounting record (`sacct`): the final state (NODE_FAIL, TIMEOUT,
  OUT_OF_MEMORY, CANCELLED, FAILED, ...), exit code, run time against the
  limit, start and end, node, and the same for each job step.
* The ORCA .out: size and last write, how far it got (optimisation cycles,
  relaxed-scan steps, finished SCFs, iterations of the last SCF), ORCA's error
  lines and its last lines. Also ZERO BYTES: a node or file server that goes
  down mid-write can leave a run of NUL bytes where text was never written,
  and some editors refuse such a file.
* The SLURM .err (stderr: MPI and slurmstepd messages): its last lines.
* What is in the run folder, newest first, and whether orbitals (.gbw) and a
  trajectory are there: that decides whether a calc could be resumed.
* The input's method line and parallel settings (%pal, %maxcore).

UI-free: reads files and runs `sacct` (both replaceable in tests).
"""

import os
import re
import socket
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from orca_workbench.core import orca_parser, procs

SACCT_FIELDS = ("JobID", "JobName", "State", "ExitCode", "Elapsed", "Timelimit",
                "Start", "End", "NodeList", "MaxRSS", "ReqMem")
SACCT_TIMEOUT_S = 60
TAIL_BYTES = 256 * 1024     # the part of an .out searched for error lines
TAIL_LINES = 30             # last lines of an .out shown verbatim
ERR_TAIL_LINES = 20         # last lines of an .err shown verbatim
MAX_ERROR_LINES = 40
MAX_FOLDER_FILES = 25
CHUNK = 1 << 20             # whole-file scan in 1 MB pieces

# Counted over the WHOLE .out (the tail alone would undercount a long run).
_COUNTED = (("opt_cycles", b"GEOMETRY OPTIMIZATION CYCLE"),
            ("opt_converged", b"THE OPTIMIZATION HAS CONVERGED"),
            ("scan_steps", b"RELAXED SURFACE SCAN STEP"),
            ("final_energies", b"FINAL SINGLE POINT ENERGY"),
            ("terminated_normally", b"ORCA TERMINATED NORMALLY"))
_OVERLAP = max(len(p) for _, p in _COUNTED)

# A relaxed-scan step's banner and the coordinate it sets, e.g.
#   *               RELAXED SURFACE SCAN STEP   3               *
#   *                                                           *
#   *           Angle (  0,   1,   2)  : 125.00000000           *
_SCAN_STEP = re.compile(
    rb"RELAXED SURFACE SCAN STEP\s+(\d+)[^\n]*\n[^\n]*\n\s*\*\s*([^*\n]*?)\s*\*")
_KEEP = 512     # bytes carried from one chunk to the next: a whole scan banner fits

# Input lines that define a scan or a constraint, e.g. "A 0 1 2 = 115, 160, 10".
_SCAN_LINE = re.compile(r"^\{?\s*[badBAD]\s+\d+(\s+\d+)*\s*(=|[cC]\b)")

# Lines worth showing from the end of an .out: ORCA's own error wording, and
# what MPI / the system print when a process dies. Over-inclusive on purpose:
# the reader decides, and only the tail is searched.
_ERROR_LINE = re.compile(
    r"(ORCA finished by error|error termination|aborting the run|TERMINATED ABNORMALLY|"
    r"NOT CONVERGED|\berror\b|segmentation|bus error|\bkilled\b|\bsignal\b|"
    r"out of memory|\boom\b|MPI_ABORT|mpirun|prterun|\bORTE\b|cannot|could not|"
    r"no space left|i/o error|input/output error|stale file handle)",
    re.IGNORECASE)
_NUL_RUN = re.compile("\x00+")

# Files in a run folder that a resume could use.
_RESUME_FILES = ((".gbw", "orbitals (.gbw)"), ("_trj.xyz", "trajectory (_trj.xyz)"),
                 (".hess", "Hessian (.hess)"), (".opt", "optimiser state (.opt)"),
                 (".engrad", "gradient (.engrad)"))


class CalcInfo(object):
    """What the app knows about one calculation; no file access needed."""

    def __init__(self, label, job_id, app_state, rundir_abs, molecule=None,
                 out_path=None, err_path=None, inp_path=None, extra=None, details=True):
        # type: (str, str, str, str, Optional[str], Optional[str], Optional[str], Optional[str], Optional[List[Tuple[str, str]]], bool) -> None
        self.label = label                # e.g. "FREQ pb_syn_anion"
        self.job_id = job_id or ""
        self.app_state = app_state        # the State column's text
        self.rundir_abs = rundir_abs
        self.molecule = molecule          # file stem of <mol>.gbw, <mol>_trj.xyz ...
        self.out_path = out_path
        self.err_path = err_path
        self.inp_path = inp_path
        self.extra = list(extra or [])    # (name, value) lines, e.g. the geometry spec
        # False: one line in the overview only, no files read (a finished or
        # never-submitted calc in the status report).
        self.details = details


# ----------------------------------------------------------------- formatting

def human_size(n):
    # type: (Optional[int]) -> str
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("{:.0f} {}" if unit == "B" else "{:.1f} {}").format(size, unit)
        size /= 1024.0
    return "{} B".format(n)


def fmt_time(ts):
    # type: (Optional[float]) -> str
    if ts is None:
        return "?"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _decode(data):
    # type: (bytes) -> str
    """Bytes to text, with each run of zero bytes shown as a visible marker."""
    text = data.decode("utf-8", errors="replace")
    return _NUL_RUN.sub(lambda m: "<{} zero bytes>".format(len(m.group(0))), text)


def _last_lines(text, n):
    # type: (str, int) -> List[str]
    lines = [ln.rstrip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    return lines[-n:]


# --------------------------------------------------------------------- sacct

def parse_sacct(text):
    # type: (str) -> Dict[str, Dict]
    """`sacct -n -P -o <SACCT_FIELDS>` output to {job_id: {"job": rec or None,
    "steps": {step_name: rec}}}; a rec is a dict keyed by SACCT_FIELDS."""
    out = {}   # type: Dict[str, Dict]
    for line in (text or "").splitlines():
        parts = line.split("|")
        if len(parts) < len(SACCT_FIELDS):
            continue
        rec = dict(zip(SACCT_FIELDS, (p.strip() for p in parts)))
        m = re.match(r"(\d+)", rec["JobID"])
        if not m:
            continue
        entry = out.setdefault(m.group(1), {"job": None, "steps": {}})
        _, dot, step = rec["JobID"].partition(".")
        if dot:
            entry["steps"][step] = rec
        else:
            entry["job"] = rec
    return out


def query_sacct(job_ids, run=None):
    # type: (List[str], object) -> Tuple[Dict[str, Dict], Optional[str]]
    """One `sacct` call for all numeric job ids. Returns (records, problem);
    problem is None when sacct answered cleanly."""
    ids = sorted({str(j) for j in job_ids if j and str(j).isdigit()}, key=int)
    if not ids:
        return {}, None
    cmd = ["sacct", "-n", "-P", "-j", ",".join(ids), "-o", ",".join(SACCT_FIELDS)]
    try:
        res = (run or subprocess.run)(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      universal_newlines=True, timeout=SACCT_TIMEOUT_S,
                                      **procs.hidden())
    except FileNotFoundError:
        return {}, "sacct is not available here (not on the cluster?)"
    except subprocess.TimeoutExpired:
        return {}, "sacct did not answer within {} s".format(SACCT_TIMEOUT_S)
    except Exception as e:
        return {}, "sacct could not be run: {}".format(e)
    records = parse_sacct(res.stdout)
    if res.returncode != 0:
        return records, "sacct exited with {}: {}".format(
            res.returncode, (res.stderr or "").strip()[:300] or "(no message)")
    return records, None


# --------------------------------------------------------------------- files

def scan_out(path):
    # type: (Optional[str]) -> Dict
    """Facts about an ORCA .out: size, last write, zero bytes, progress counts
    over the whole file, and the tail as text (zero-byte runs marked)."""
    facts = {"path": path, "exists": False}   # type: Dict
    if not path:
        return facts
    try:
        st = os.stat(path)
    except OSError:
        return facts
    facts.update(exists=True, size=st.st_size, mtime=st.st_mtime)
    counts = dict((k, 0) for k, _ in _COUNTED)
    last_step = None
    nul = 0
    first_nul = None
    offset = 0
    prev = b""
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                n = chunk.count(b"\0")
                if n and first_nul is None:
                    first_nul = offset + chunk.index(b"\0")
                nul += n
                joined = prev + chunk
                for key, pat in _COUNTED:
                    # occurrences wholly inside `prev` were counted last time
                    counts[key] += joined.count(pat) - prev.count(pat)
                m = None
                for m in _SCAN_STEP.finditer(joined):
                    pass                # the last banner; one seen again in `prev` is the same
                if m is not None:
                    last_step = (int(m.group(1)), m.group(2).decode("ascii", "replace"))
                prev = joined[-_KEEP:]
                offset += len(chunk)
            f.seek(max(0, offset - TAIL_BYTES))
            tail = f.read()
    except OSError as e:
        facts["read_error"] = str(e)
        return facts
    facts["nul_bytes"] = nul
    facts["first_nul"] = first_nul
    facts["trailing_nul"] = len(tail) - len(tail.rstrip(b"\0"))
    facts["counts"] = counts
    facts["last_scan_step"] = last_step
    text = _decode(tail)
    if offset > TAIL_BYTES:
        text = text.split("\n", 1)[-1]      # drop the cut first line
    parsed = orca_parser.parse_orca_output(text.replace("\x00", ""))
    facts["last_scf_iterations"] = len(parsed.get("scf_iterations") or [])
    facts["has_error"] = parsed.get("has_error", False)
    facts["error_lines"] = _error_lines(text)
    facts["tail"] = _last_lines(text, TAIL_LINES)
    facts["last_geometry"] = last_geometry(text.replace("\x00", ""))
    return facts


_ATOM_ROW = re.compile(r"^\s*[A-Z][a-z]?\s+-?\d+\.\d+\s+-?\d+\.\d+\s+-?\d+\.\d+\s*$")


def last_geometry(text):
    # type: (str) -> Optional[Dict]
    """The last "CARTESIAN COORDINATES (ANGSTROEM)" block in `text`: how many
    atoms it lists and whether it is whole (a blank line follows it), i.e.
    whether a restart could take its geometry from the .out. None if absent."""
    at = text.rfind("CARTESIAN COORDINATES (ANGSTROEM)")
    if at < 0:
        return None
    # Past the header and its dashes. The last piece is whatever follows the
    # final newline: the file ends there, so it cannot be the closing blank line.
    lines = text[at:].split("\n")[2:-1]
    atoms = 0
    for ln in lines:
        if _ATOM_ROW.match(ln):
            atoms += 1
            continue
        return {"atoms": atoms, "complete": atoms > 0 and not ln.strip()}
    return {"atoms": atoms, "complete": False}  # the file ends inside the block


def _error_lines(text):
    # type: (str) -> List[str]
    """Lines matching _ERROR_LINE, each with the line before it, in file order."""
    lines = text.splitlines()
    keep = []   # type: List[int]
    for i, ln in enumerate(lines):
        if _ERROR_LINE.search(ln):
            for j in (i - 1, i):
                if j >= 0 and j not in keep and lines[j].strip():
                    keep.append(j)
    return [lines[j].rstrip() for j in sorted(keep)][-MAX_ERROR_LINES:]


def scan_err(path):
    # type: (Optional[str]) -> Dict
    facts = {"path": path, "exists": False}   # type: Dict
    if not path:
        return facts
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            if st.st_size > TAIL_BYTES:
                f.seek(-TAIL_BYTES, os.SEEK_END)
            data = f.read()
    except OSError:
        return facts
    facts.update(exists=True, size=st.st_size, mtime=st.st_mtime,
                 tail=_last_lines(_decode(data), ERR_TAIL_LINES))
    return facts


def count_xyz_frames(path):
    # type: (str) -> Optional[int]
    """Frames in a multi-frame .xyz (atom count from the first line)."""
    try:
        with open(path, "rb") as f:
            first = f.readline()
            n_atoms = int(first.split()[0])
            lines = 1 + sum(chunk.count(b"\n") for chunk in iter(lambda: f.read(CHUNK), b""))
    except (OSError, ValueError, IndexError):
        return None
    return lines // (n_atoms + 2) if n_atoms > 0 else None


def list_folder(rundir_abs):
    # type: (Optional[str]) -> Optional[List[Tuple[str, int, float]]]
    """(name, size, mtime) of the files in the run folder, newest first, or
    None when the folder cannot be read."""
    if not rundir_abs:
        return None
    try:
        names = os.listdir(rundir_abs)
    except OSError:
        return None
    out = []
    for name in names:
        p = os.path.join(rundir_abs, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p):
            out.append((name, st.st_size, st.st_mtime))
    out.sort(key=lambda t: t[2], reverse=True)
    return out


def input_settings(inp_path):
    # type: (Optional[str]) -> List[str]
    """The method line(s) and parallel/memory settings of an ORCA input."""
    if not inp_path:
        return []
    try:
        with open(inp_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    keep = []
    for ln in lines:
        s = ln.strip()
        low = s.lower()
        if s.startswith("!") or "nprocs" in low or "maxcore" in low or low.startswith("%pal"):
            keep.append(s)
        elif low.startswith("scan") or _SCAN_LINE.match(s):
            keep.append(s)                    # what a scan restart has to change
    return keep[:12]


# -------------------------------------------------------------------- report

def _sacct_line(rec):
    # type: (Dict) -> str
    return "{}, exit {}, ran {} of {}, {} -> {}, node {}".format(
        rec.get("State") or "?", rec.get("ExitCode") or "?", rec.get("Elapsed") or "?",
        rec.get("Timelimit") or "?", rec.get("Start") or "?", rec.get("End") or "?",
        rec.get("NodeList") or "?")


def _range(values, fmt=str):
    vals = sorted(v for v in values if v not in (None, "", "Unknown", "None"))
    if not vals:
        return "-"
    if vals[0] == vals[-1]:
        return fmt(vals[0])
    return "{} ... {}".format(fmt(vals[0]), fmt(vals[-1]))


def _tally(values):
    # type: (List[str]) -> str
    counts = {}   # type: Dict[str, int]
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return ", ".join("{} x{}".format(k, n) for k, n in
                     sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) or "-"


def collect(calcs, run=None, progress=None):
    # type: (List[CalcInfo], object, object) -> Tuple[List[Dict], Dict, Optional[str]]
    """Read everything for each calc. `progress(i, label)` is called before
    each calc and may return True to stop early. Returns (per-calc facts,
    sacct records, sacct problem)."""
    records, problem = query_sacct([c.job_id for c in calcs], run=run)
    facts = []
    i = 0
    for c in calcs:
        if not c.details:
            facts.append({"calc": c})         # one overview line, no files read
            continue
        if progress is not None and progress(i, c.label):
            break
        i += 1
        folder = list_folder(c.rundir_abs)
        resume = []
        if folder is not None and c.molecule:
            names = {n: (size, mt) for n, size, mt in folder}
            for suffix, what in _RESUME_FILES:
                name = c.molecule + suffix
                if name in names:
                    note = human_size(names[name][0])
                    if suffix == "_trj.xyz":
                        frames = count_xyz_frames(os.path.join(c.rundir_abs, name))
                        if frames is not None:
                            note = "{} frames, {}".format(frames, note)
                    resume.append((what, note))
        facts.append({
            "calc": c,
            "out": scan_out(c.out_path),
            "err": scan_err(c.err_path),
            "folder": folder,
            "resume": resume,
            "input": input_settings(c.inp_path),
        })
    return facts, records, problem


def build_report(facts, records, problem, project_path=None, app_version="?",
                 host=None, now=None, title="failure report"):
    # type: (List[Dict], Dict, Optional[str], Optional[str], str, Optional[str], Optional[float], str) -> str
    """The report as plain text. Calcs collected with details=False get their
    overview line only."""
    host = host or socket.gethostname()
    detailed = [f for f in facts if f["calc"].details]
    L = []
    L.append("Orcastrator {} - {}".format(app_version, title))
    L.append("generated {} on {}".format(fmt_time(now if now is not None else time.time()), host))
    L.append("project: {}".format(project_path or "(unsaved)"))
    if len(detailed) == len(facts):
        L.append("calculations in this report: {}".format(len(facts)))
    else:
        L.append("calculations in this report: {}, {} of them in detail (submitted, "
                 "not finished)".format(len(facts), len(detailed)))
    if problem:
        L.append("SLURM accounting: {}".format(problem))
    L.append("")

    jobs = [records.get(f["calc"].job_id, {}).get("job") for f in facts]
    L.append("== Overview ==")
    L.append("state in the app:   {}".format(_tally([f["calc"].app_state for f in facts])))
    L.append("SLURM state:        {}".format(
        _tally([(j or {}).get("State") or "(no record)" for j in jobs])))
    L.append("SLURM start:        {}".format(_range([(j or {}).get("Start") for j in jobs])))
    L.append("SLURM end:          {}".format(_range([(j or {}).get("End") for j in jobs])))
    L.append(".out last written:  {}".format(
        _range([f["out"].get("mtime") for f in detailed], fmt_time)))
    L.append("nodes:              {}".format(
        ", ".join(sorted({(j or {}).get("NodeList") for j in jobs} - {None, ""})) or "-"))
    with_nul = [f for f in detailed if f["out"].get("nul_bytes")]
    L.append(".out with zero bytes: {} of {}".format(len(with_nul), len(detailed)))
    no_out = [f for f in detailed if not f["out"].get("exists")]
    if no_out:
        L.append("no .out at all:     {}".format(len(no_out)))
    L.append("")

    L.append("== One line per calculation ==")
    width = max([len(f["calc"].label) for f in facts] + [10])
    for f, j in zip(facts, jobs):
        c, out = f["calc"], f.get("out", {})
        if not c.details:
            o = "-"
        elif out.get("exists"):
            o = ".out {}, written {}".format(human_size(out.get("size")), fmt_time(out.get("mtime")))
            if out.get("nul_bytes"):
                o += ", {} zero bytes".format(out["nul_bytes"])
        else:
            o = "no .out"
        L.append("{}  {:>9}  {}  | SLURM {} {} end {} | {}".format(
            c.label.ljust(width), c.job_id or "-", c.app_state,
            (j or {}).get("State") or "(no record)", (j or {}).get("ExitCode") or "",
            (j or {}).get("End") or "?", o))
    L.append("")

    for f in detailed:
        L.extend(_calc_section(f, records.get(f["calc"].job_id)))
        L.append("")
    return "\n".join(L).rstrip() + "\n"


def _progress_text(out):
    # type: (Dict) -> str
    """How far the .out got; counts that are zero for every calc type (opt
    cycles, scan steps) are left out when zero."""
    k = out["counts"]
    parts = []
    if k["opt_cycles"]:
        parts.append("{} optimisation cycle(s)".format(k["opt_cycles"]))
    if k["scan_steps"]:
        parts.append("{} relaxed-scan step(s) started".format(k["scan_steps"]))
    if k.get("opt_converged"):
        parts.append("{} converged optimisation(s)".format(k["opt_converged"]))
    parts.append("{} finished SCF(s)".format(k["final_energies"]))
    if out.get("last_scf_iterations"):
        parts.append("the last SCF printed {} iteration(s)".format(out["last_scf_iterations"]))
    parts.append("ORCA TERMINATED NORMALLY: {}".format("yes" if k["terminated_normally"] else "no"))
    return "; ".join(parts)


def _restart_facts(out):
    # type: (Dict) -> List[str]
    """What in the .out a restart could start from."""
    L = []
    step = out.get("last_scan_step")
    if step:
        done = out["counts"].get("opt_converged", 0)
        L.append("scan: step {} ({}) was the last to start; {} scan point(s) "
                 "converged".format(step[0], step[1] or "?", done))
    geo = out.get("last_geometry")
    if geo is None:
        L.append("last geometry in the .out: none in the last {} KB".format(TAIL_BYTES // 1024))
    else:
        L.append("last geometry in the .out: {} atoms, {}".format(
            geo["atoms"], "complete" if geo["complete"] else "CUT OFF"))
    return L


def _calc_section(f, rec):
    # type: (Dict, Optional[Dict]) -> List[str]
    c, out, err = f["calc"], f["out"], f["err"]
    L = ["== {} (job {}) ==".format(c.label, c.job_id or "-")]
    L.append("state in the app: {}".format(c.app_state))
    L.append("run folder: {}".format(c.rundir_abs or "-"))
    for name, value in c.extra:
        L.append("{}: {}".format(name, value))
    if rec and rec.get("job"):
        L.append("SLURM: " + _sacct_line(rec["job"]))
        if rec["job"].get("ReqMem"):
            L.append("  memory requested: {}".format(rec["job"]["ReqMem"]))
    elif c.job_id.isdigit():
        L.append("SLURM: no accounting record for this job")
    for step, srec in sorted((rec or {}).get("steps", {}).items()):
        L.append("  step {}: {}, exit {}, ran {}, MaxRSS {}".format(
            step, srec.get("State") or "?", srec.get("ExitCode") or "?",
            srec.get("Elapsed") or "?", srec.get("MaxRSS") or "-"))
    if f["input"]:
        L.append("input: " + "  |  ".join(f["input"]))

    if not out.get("exists"):
        L.append(".out: none found{}".format(
            " ({})".format(out["path"]) if out.get("path") else ""))
    elif out.get("read_error"):
        L.append(".out: {} could not be read: {}".format(out["path"], out["read_error"]))
    else:
        L.append(".out: {}, {}, last written {}".format(
            os.path.basename(out["path"]), human_size(out["size"]), fmt_time(out["mtime"])))
        L.append("  progress: " + _progress_text(out))
        L.extend("  " + ln for ln in _restart_facts(out))
        if out["nul_bytes"]:
            size = out["size"] or 1
            L.append("  ZERO BYTES: {} in the file, the first at byte {} ({:.0f}% into it)"
                     "{}".format(out["nul_bytes"], out["first_nul"],
                                 100.0 * out["first_nul"] / size,
                                 "; the file ends with {} of them".format(out["trailing_nul"])
                                 if out["trailing_nul"] else ""))
        else:
            L.append("  zero bytes: none")
        if out["error_lines"]:
            L.append("  lines that look like errors (last {} KB of the file):".format(
                TAIL_BYTES // 1024))
            L.extend("    | " + ln for ln in out["error_lines"])
        else:
            L.append("  lines that look like errors: none in the last {} KB".format(
                TAIL_BYTES // 1024))
        L.append("  last {} lines:".format(len(out["tail"])))
        L.extend("    | " + ln for ln in out["tail"])

    if err.get("exists"):
        L.append(".err: {}, {}, last written {}".format(
            os.path.basename(err["path"]), human_size(err["size"]), fmt_time(err["mtime"])))
        if err["tail"]:
            L.append("  last {} lines:".format(len(err["tail"])))
            L.extend("    | " + ln for ln in err["tail"])
        else:
            L.append("  (empty)")
    else:
        L.append(".err: none found")

    folder = f["folder"]
    if folder is None:
        L.append("run folder: cannot be read")
    else:
        L.append("files that a resume could use: {}".format(
            "; ".join("{}: {}".format(w, n) for w, n in f["resume"]) or "none"))
        L.append("run folder, newest first ({} file(s)):".format(len(folder)))
        for name, size, mtime in folder[:MAX_FOLDER_FILES]:
            L.append("    {}  {:>9}  {}".format(fmt_time(mtime), human_size(size), name))
        if len(folder) > MAX_FOLDER_FILES:
            L.append("    ... and {} more".format(len(folder) - MAX_FOLDER_FILES))
    return L
