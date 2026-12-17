"""submit_all.sh, run with a real bash and a stand-in for sbatch."""

import os
import shutil
import subprocess

import pytest

from orca_workbench.core import slurm

DONE = "x" * 300000 + "\n                             ****ORCA TERMINATED NORMALLY****\n" + "\n" * 400


def _bash():
    """Not the bash.exe of Windows itself, which starts a Linux of its own."""
    git = r"C:\Program Files\Git\bin\bash.exe"
    found = git if os.path.isfile(git) else shutil.which("bash")
    return found if found and "system32" not in found.lower() else None


pytestmark = pytest.mark.skipif(_bash() is None, reason="needs bash")


@pytest.fixture
def jobs(tmp_path):
    """Seven built calculations, each with other things in its folder."""
    files = {"new": {}, "done": {"m-41.out": DONE}, "by_hand": {"m.out": DONE},
             "here": {"m-local.out": DONE}, "stopped": {"m-42.out": "SCF\n" * 5000},
             "agreed": {"m-43.out": DONE}, "side": {"m_atom83.out": DONE}}
    out = []
    for name, outs in files.items():
        folder = tmp_path / "calcs" / name
        folder.mkdir(parents=True)
        (folder / "m.slurm").write_text("#!/bin/bash\n")
        for f, text in outs.items():
            (folder / f).write_text(text)
        out.append(("calcs\\{}\\m.slurm".format(name) if name == "new" else
                    "calcs/{}/m.slurm".format(name), "m",
                    ("m-43.out",) if name == "agreed" else ()))
    for name, text in (("submit_all.sh", slurm.submit_all_script(out)),
                       ("sbatch", '#!/bin/bash\necho "Submitted batch job for $1"\n')):
        with open(str(tmp_path / name), "w", newline="\n") as fh:
            fh.write(text)
    os.chmod(str(tmp_path / "sbatch"), 0o755)

    def run(*args):
        p = subprocess.run([_bash(), "-c", 'PATH="$PWD:$PATH" bash submit_all.sh "$@"', "x"]
                           + list(args), cwd=str(tmp_path), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        sent = [ln.split("/")[1] for ln in p.stdout.splitlines() if ln.startswith("Submitted")]
        return p.returncode, sent, p.stdout
    return run


def test_folders_with_finished_results_are_skipped(jobs):
    code, sent, text = jobs()
    assert code == 0 and sent == ["new", "stopped", "agreed", "side"]
    assert "SKIPPED calcs/done: m-41.out is a finished result." in text
    assert "SKIPPED calcs/by_hand" in text and "SKIPPED calcs/here" in text
    assert "4 submitted, 3 skipped." in text and "./submit_all.sh --replace" in text


def test_all_the_same(jobs):
    code, sent, text = jobs("--replace")
    assert code == 0 and len(sent) == 7 and "7 submitted, 0 skipped." in text


def test_an_unknown_option_submits_nothing(jobs):
    code, sent, text = jobs("--all")
    assert code == 2 and not sent and "--replace" in text
