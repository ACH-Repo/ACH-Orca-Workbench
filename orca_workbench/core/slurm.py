"""Generate SLURM submit scripts from a template.

The template lives in data/slurm_template.sh next to the package. It contains
placeholder strings of the form `!!##NAME##!!` that get string-substituted.

The template includes a `stdbuf -oL -eL` wrapper around the ORCA call so that
ORCA's stdout (which is what SLURM streams into the .out file on the shared
filesystem) is line-buffered. Without that, progress only appears in big
chunks — which is the most common explanation for "I can't see the file
updating during the run".
"""

import difflib
import os
import re
import shlex
from typing import Optional


DEFAULT_TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "slurm_template.sh",
)


_PLACEHOLDERS = ("CORES", "JOBID", "RUNDIR", "INPFILE", "USERMAIL", "PREAMBLE")

# Placeholders a usable template MUST keep, so a hand-edited one that drops them
# can be flagged before jobs are built with a broken script.
REQUIRED_PLACEHOLDERS = ("CORES", "RUNDIR", "INPFILE")

# The general script of the user (partition, mem, walltime, account, …) lives in the
# user config, not in project files, so a shared/published project carries no queue names
# of one site. Empty/unset = use the packaged default below. A project can have a script
# of its own (Project.slurm_template), if the user asks for that.
CONFIG_KEY = "slurm_template"


def default_template_text():
    # type: () -> str
    """The packaged default SLURM template (data/slurm_template.sh)."""
    with open(DEFAULT_TEMPLATE_PATH, "r", encoding="utf-8") as f:
        return f.read()


def load_template(path=None, project=None):
    # type: (Optional[str], object) -> str
    """The effective SLURM template: that of the file `path` (tests), else the one
    `project` has for itself, else the user's general one from the config, else the
    packaged default. Whatever builds a job of a project must pass the project."""
    if path:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    if project is not None and project.slurm_template.strip():
        return project.slurm_template
    try:
        from orca_workbench.core import config as config_mod
        override = config_mod.get(CONFIG_KEY)
        if override and str(override).strip():
            return override
    except Exception:
        pass
    return default_template_text()


def set_project_template(project, text):
    # type: (object, str) -> Optional[int]
    """Give `project` a script of its own; the general one, or an empty text, takes it away.
    Returns None if that changes nothing, else how many calculations were built with the
    script from before and not submitted: they have to be built again."""
    if not text.strip() or text.strip() == load_template().strip():
        text = ""
    if text.strip() == project.slurm_template.strip():
        return None
    project.slurm_template = text
    n = 0
    for c in project.planned_calcs:
        if c.exported and not c.job_id:
            c.exported = False
            n += 1
    return n


def project_template_notes(project, most=8):
    # type: (object, int) -> list
    """Lines for the log if the project has a script of its own: how it differs from the
    general one, and which fixes it lacks. So that an exclusion is not forgotten."""
    if not project.slurm_template.strip():
        return []
    where = "Settings > SLURM submit script > Overwrite"
    old, new = load_template().splitlines(), project.slurm_template.splitlines()
    changed = [ln for ln in difflib.unified_diff(old, new, lineterm="", n=0)
               if ln[:1] in "+-" and ln[1:].strip() and ln[:3] not in ("+++", "---")]
    out = ["NOTE this project has its own SLURM script ({}). {}".format(
        where, "Compared with the general one:" if changed else
        "It is the same as the general one.")]
    out += ["  {} {}".format(ln[0], ln[1:]) for ln in changed[:most]]
    if len(changed) > most:
        out.append("  ... and {} more lines".format(len(changed) - most))
    missing = missing_fixes(project.slurm_template)
    if missing:
        out.append("  It lacks {} of the packaged script:".format(
            "a fix" if len(missing) == 1 else "{} fixes".format(len(missing))))
        out += ["  - " + why for why in missing]
    return out


def missing_required_placeholders(text):
    # type: (str) -> list
    """Required placeholders absent from `text` — for warning on a bad hand-edit."""
    return [p for p in REQUIRED_PLACEHOLDERS if "!!##{}##!!".format(p) not in (text or "")]


# Fixes in the packaged template that a user's own template, saved from an older
# one, lacks: (text that marks the fix, what the fix does). A saved template is
# never changed behind the user's back, so the app can only point at these.
TEMPLATE_FIXES = (
    ("ORCA_STATUS",
     "tells SLURM when ORCA failed (1.7.0): without it SLURM calls a crashed ORCA "
     "COMPLETED and a job waiting on it (afterok) starts from a half-finished result"),
    ("*.tmp.*",
     "leaves ORCA's scratch files on the node (1.7.0): without it a failed job copies "
     "gigabytes of *.tmp.0 files back to the run folder"),
)


def missing_fixes(text):
    # type: (str) -> list
    """What `text` lacks of TEMPLATE_FIXES, as the descriptions."""
    return [why for mark, why in TEMPLATE_FIXES if mark not in (text or "")]


def override_missing_fixes(get=None):
    # type: (object) -> list
    """For a user's own saved template: the packaged fixes it lacks. [] when the
    packaged template is in use (it has them all)."""
    try:
        if get is None:
            from orca_workbench.core import config as config_mod
            get = config_mod.get
        override = get(CONFIG_KEY)
    except Exception:
        return []
    if not override or not str(override).strip():
        return []
    return missing_fixes(override)


def render_slurm(template, inp_filename, rundir, jobname, cores, usermail, preamble=""):
    # type: (str, str, str, str, int, str, str) -> str
    """Fill in the slurm template. `rundir` should be the path relative
    to wherever the user will run sbatch from (typically the project root).
    `preamble` is an optional shell snippet injected before any work (e.g. a
    workflow condition guard for unattended dependency chains).
    """
    out = template
    out = out.replace("!!##INPFILE##!!", inp_filename)
    out = out.replace("!!##RUNDIR##!!", rundir.replace("\\", "/"))
    out = out.replace("!!##JOBID##!!", _sanitize_jobname(jobname))
    out = out.replace("!!##CORES##!!", str(cores))
    if usermail and usermail.strip():
        out = out.replace("!!##USERMAIL##!!", usermail.strip())
    else:
        # No email set: drop the mail directives entirely. Leaving a blank
        # `--mail-user=` with `--mail-type=ALL` makes SLURM fall back to mailing
        # the submitting user's cluster account — i.e. an unwanted default.
        out = "\n".join(
            ln for ln in out.split("\n")
            if not ln.lstrip().startswith(("#SBATCH --mail-user", "#SBATCH --mail-type"))
        )
    # Older templates may not have the PREAMBLE marker; only replace if present.
    out = out.replace("!!##PREAMBLE##!!", preamble or "")
    return out


def gate_guard(predicate, source_out_path):
    # type: (str, str) -> str
    """A pure-shell snippet that, run inside a SLURM job before any work, tests a
    workflow Condition predicate against the feeding job's output file and
    `exit 0`s (skipping this calculation) if it isn't met. Pure grep/awk so it
    needs nothing beyond a normal shell on the compute node.

    Predicates mirror core.workflow: terminated_ok, no_imaginary_freqs,
    has_imaginary_freqs. An unrecognised predicate passes (no gate)."""
    src = source_out_path.replace('"', '\\"')
    lines = [
        "# ---- workflow condition gate ----",
        'GATE_SRC="{}"'.format(src),
        'echo "Workflow gate: checking \'{}\' on $GATE_SRC"'.format(predicate),
    ]
    if predicate == "terminated_ok":
        lines.append(
            'if grep -q "ORCA TERMINATED NORMALLY" "$GATE_SRC"; then PASS=1; else PASS=0; fi')
    elif predicate in ("no_imaginary_freqs", "has_imaginary_freqs"):
        # Count negative (imaginary) modes in the VIBRATIONAL FREQUENCIES block.
        # Lines look like "   6:      -512.30 cm**-1"; the zero trans/rot modes
        # are 0.00 and don't count.
        lines.append(
            "NIMAG=$(awk '/VIBRATIONAL FREQUENCIES/{b=1;next} "
            "b && /NORMAL MODES/{b=0} "
            "b && /cm\\*\\*-1/{v=$2+0; if(v<-0.01)n++} "
            "END{print n+0}' \"$GATE_SRC\")")
        lines.append('echo "Workflow gate: $NIMAG imaginary mode(s)."')
        if predicate == "no_imaginary_freqs":
            lines.append('if [ "${NIMAG:-1}" -eq 0 ]; then PASS=1; else PASS=0; fi')
        else:
            lines.append('if [ "${NIMAG:-0}" -gt 0 ]; then PASS=1; else PASS=0; fi')
    else:
        lines.append("PASS=1")
    lines += [
        'if [ "$PASS" != "1" ]; then',
        '  echo "Workflow condition ({}) not met -> skipping this calculation."'.format(predicate),
        "  exit 0",
        "fi",
        'echo "Workflow condition ({}) satisfied; proceeding."'.format(predicate),
    ]
    return "\n".join(lines)


# submit_all.sh. The same rule as run_folders.finished_outputs: <name>.out and
# <name>-<job number>.out (or -local.out), not the outputs of ORCA's side calculations.
_SUBMIT_ALL = r"""#!/bin/bash
# Generated by Orcastrator. Run it from the folder of the project:
#     ./submit_all.sh
# A folder that holds a finished result is skipped, because the new job would
# write over it. To submit every calculation all the same:
#     ./submit_all.sh --replace
set -e

replace=no
case "${1:-}" in
  "") ;;
  --replace) replace=yes ;;
  *) echo "Unknown option $1. There is only --replace: submit all the same where a result is finished." >&2
     exit 2 ;;
esac
sent=0
skipped=0

# submit SCRIPT FOLDER MOLECULE [OUTPUT THAT MAY BE REPLACED]...
submit() {
  local script="$1" folder="$2" molecule="$3" f name
  shift 3
  if [ "$replace" = no ]; then
    for f in "$folder"/*.out; do
      name="${f##*/}"
      [ "$name" = "$molecule.out" ] || [[ "$name" =~ -([0-9]+|local)\.out$ ]] || continue
      [[ " $* " == *" $name "* ]] && continue
      if tail -c 262144 "$f" | grep -aEq "[*]{4}[[:space:]]*ORCA TERMINATED NORMALLY"; then
        echo "SKIPPED $folder: $name is a finished result."
        skipped=$((skipped + 1))
        return 0
      fi
    done
  fi
  sbatch "$script"
  sent=$((sent + 1))
}

@@JOBS@@

echo "$sent submitted, $skipped skipped."
if [ "$skipped" -gt 0 ]; then
  echo "To submit the skipped ones too, and lose their results: ./submit_all.sh --replace"
fi
"""


def submit_all_script(jobs):
    # type: (list) -> str
    """A script that submits each of `jobs`: (its .slurm, the molecule's name, names of
    finished outputs that the user has agreed to replace), paths as sbatch takes them."""
    lines = []
    for script, molecule, agreed in jobs:
        script = script.replace("\\", "/")
        lines.append(" ".join(["submit"] + [shlex.quote(a) for a in (
            [script, os.path.dirname(script), molecule] + list(agreed))]))
    return _SUBMIT_ALL.replace("@@JOBS@@", "\n".join(lines))


_JOBNAME_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _sanitize_jobname(name):
    # type: (str) -> str
    cleaned = _JOBNAME_SAFE.sub("_", name).strip("_")
    return cleaned or "orca_job"


def remaining_placeholders(text):
    # type: (str) -> list
    """Return any !!##NAME##!! markers still in the rendered text — useful
    for catching typos before files leave the app."""
    return re.findall(r"!!##([A-Z_]+)##!!", text)
