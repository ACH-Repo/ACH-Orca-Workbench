"""Running a macro in a process of its own.

The macro gets a copy of the project and gives back a changed copy. Being a process of
its own it cannot hold up or crash the window, it can be stopped, and nothing it does to
its copy reaches the project: core/macro_changes.py shows the difference first.

That protects the project in memory, not the computer. A macro is an ordinary Python
program with the rights of the user, and code in it that writes or deletes files does so
at once. The save file, the structures and the results are such files.

    python -m orca_workbench.core.macro_run IN.json OUT.json
"""

import ast
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from orca_workbench.core import procs
from orca_workbench.core.inputs import Recipe
from orca_workbench.core.macro_changes import Changes, NotAllowed
from orca_workbench.core.project import Project

MOST_OUTPUT = 200000        # characters of print() that are kept


def read_source(path):
    # type: (str) -> str
    """The text of a macro file. ValueError with a sentence if it cannot be read."""
    import tokenize
    try:
        with tokenize.open(path) as f:          # respects a "coding" line and a BOM
            return f.read()
    except (OSError, SyntaxError, UnicodeDecodeError) as e:
        raise ValueError("{} could not be read: {}".format(os.path.basename(path), e))


def uses_project(source):
    # type: (str) -> bool
    """Whether the text has anything to do with `project`. Without it, it is some other
    Python script. One that cannot be read counts as a macro: running it names the line."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return True
    return any(isinstance(n, ast.Name) and n.id == "project" for n in ast.walk(tree))


NOT_A_MACRO = ('This file never uses "project", so it is an ordinary Python script and not a '
               'macro. It cannot change this project, but it can change files.')


def example():
    # type: () -> str
    """What "New macro..." starts with."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "example_macro.txt")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def fingerprint(project):
    # type: (Project) -> str
    """Equal as long as nothing in the project changes that a macro sees."""
    return json.dumps(project.to_dict(), sort_keys=True)


class Result(object):
    """What came of a macro: `changes`, or `error`
    ({"line", "code", "text", "details"}), and what it printed."""

    def __init__(self, output="", notes=(), error=None, changes=None):
        self.output, self.notes = output, list(notes)
        self.error, self.changes = error, changes

    def message(self):
        """The error as one text: "Line 12: there is no recipe ..."."""
        e = self.error or {}
        where = "Line {}: ".format(e["line"]) if e.get("line") else ""
        code = "\n    {}".format(e["code"]) if e.get("code") else ""
        return where + e.get("text", "") + code


def _failed(text, output="", details=""):
    return Result(output=output, error={"line": None, "code": "", "text": text,
                                        "details": details})


class Run(object):
    """A running macro. `poll()` gives None, or the Result once it has finished."""

    def __init__(self, source, path, project, recipes, states=None, python=None):
        self._project = Project.from_dict(json.loads(fingerprint(project)), path=project.path)
        self._types = {r.name: r.calctype for r in recipes}
        self.fingerprint = fingerprint(project)
        self._result = None
        self._dir = tempfile.mkdtemp(prefix="orcastrator_macro_")
        task = {"source": source, "path": os.path.abspath(path), "project": project.to_dict(),
                # The macro runs in its own folder, where a relative path means another file.
                "project_path": os.path.join(os.path.abspath(project.root()), os.path.basename(
                    project.path or "project")), "states": states or {},
                "recipes": [r.to_dict() for r in recipes]}
        with open(self._file("in.json"), "w", encoding="utf-8") as f:
            json.dump(task, f)
        package = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("MOLOM_") and k != procs.LOG_ENV}
        env["PYTHONPATH"] = os.pathsep.join(
            [package] + [p for p in [env.get("PYTHONPATH")] if p])
        env["PYTHONIOENCODING"] = "utf-8"
        self._console = open(self._file("console.txt"), "wb")
        try:
            # Started in the empty folder, so that no file lying about is imported.
            self._process = subprocess.Popen(
                [python or sys.executable, "-B", "-m", "orca_workbench.core.macro_run",
                 self._file("in.json"), self._file("out.json")],
                cwd=self._dir, env=env, stdin=subprocess.DEVNULL, stdout=self._console,
                stderr=subprocess.STDOUT, **procs.hidden())
        except OSError as e:
            self._process = None
            self._end(_failed("The macro could not be started: {}".format(e)))

    def _file(self, name):
        return os.path.join(self._dir, name)

    def poll(self):
        if self._result is None and self._process.poll() is not None:
            self._end(self._read())
        return self._result

    def wait(self):
        while self.poll() is None:
            time.sleep(0.02)
        return self._result

    def stop(self):
        if self._result is None:
            self._process.kill()
            self._process.wait()
            self._end(_failed("The macro was stopped."))

    def _end(self, result):
        self._console.close()
        shutil.rmtree(self._dir, ignore_errors=True)
        self._result = result

    def _read(self):
        try:
            with open(self._file("out.json"), "r", encoding="utf-8") as f:
                back = json.load(f)
        except (OSError, ValueError):
            with open(self._file("console.txt"), "r", encoding="utf-8", errors="replace") as f:
                said = f.read()[-MOST_OUTPUT:]
            return _failed("The macro ended without an answer (exit code {}).".format(
                self._process.returncode), output=said)
        if back["error"]:
            return Result(back["output"], error=back["error"])
        try:
            changes = Changes(
                self._project, Project.from_dict(back["project"], path=self._project.path),
                {p: base64.b64decode(d) for p, d in back["files"].items()}, self._types.get)
        except NotAllowed as e:
            return _failed("The macro did something to its copy that macros are not meant for, "
                           "so nothing is taken over: {}.".format(e), back["output"])
        return Result(back["output"], back["notes"], changes=changes)


def main(argv):
    """In the process of its own."""
    from orca_workbench.core import macro
    with open(argv[0], "r", encoding="utf-8") as f:
        task = json.load(f)
    project = Project.from_dict(task["project"], path=task["project_path"])
    folder = os.path.dirname(task["path"])
    session = macro.Session(project, [Recipe.from_dict(r) for r in task["recipes"]],
                            task["states"], folder)
    os.chdir(folder)
    sys.path[0] = folder            # as if the file had been started by itself
    sys.argv = [task["path"]]
    back = macro.run(task["source"], task["path"], session)
    output = back["output"]
    if len(output) > MOST_OUTPUT:
        output = output[:MOST_OUTPUT] + "\n(... and more)\n"
    with open(argv[1], "w", encoding="utf-8") as f:
        json.dump({"output": output, "error": back["error"], "notes": session.notes(),
                   "project": project.to_dict(),
                   "files": {p: base64.b64encode(d).decode("ascii")
                             for p, d in session.files.items()}}, f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
