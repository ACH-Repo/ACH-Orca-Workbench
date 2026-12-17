# Orcastrator (called ORCA Workbench up to 1.6.0; the command and the import
# package still carry the old name: `orca-workbench`, `orca_workbench`).
#
# Two commands run this file: `orca-workbench` (`_cli`, a console program for
# the command-line flags) and `orca-workbench-gui` (`_gui`, the windowed one a
# shortcut points at: no console window beside the app; see core/procs.py).
#
# Setup on Lido (one-time):
#   1. Copy the whole orca_workbench source tree into a stable location, e.g.
#         /work/<your_id>/hacks/orca_workbench
#      (the parent of this orca_workbench/ package — the dir holding pyproject.toml).
#   2. module load python                          # gives Python 3.9.x
#   3. pip install --user -e /work/<your_id>/hacks/orca_workbench
#      The -e (editable) flag means pip just registers the source — when you
#      edit a .py file in your work dir, the next launch picks it up. No
#      reinstall needed for changes.
#   4. Add ~/.local/bin to your PATH if it's not already (most setups already
#      do this — check `echo $PATH`).
#
# Now you can launch from anywhere with:
#         orca-workbench
#
# Alternative if you'd rather not pip-install: drop a line in your ~/.bashrc:
#         alias orca-workbench='module load python && python -m orca_workbench'
# and run `python -m orca_workbench` from a directory that contains the
# orca_workbench/ folder.
#
# MobaXterm automatically forwards X11, so the Tkinter window appears on
# your Windows desktop. Close the SSH session to close the app; any SLURM
# jobs already submitted keep running because SLURM owns them.

import os
import sys


def _print_usage():
    print("Usage: orca-workbench [PROJECT.orcast] [--diagnose | --check-backends | --help]")
    print("       Orcastrator (formerly ORCA Workbench). Without arguments, launches the")
    print("       GUI with an empty project.")
    print("       orca-workbench-gui [PROJECT.orcast] starts the window with no console")
    print("       beside it (on Linux: detached, so the terminal can be closed); its")
    print("       messages go to ~/.orca_workbench.log. Use orca-workbench for the")
    print("       command-line options below.")
    print()
    print("  --version, -V       Print the version, install location, python, and the")
    print("                      ORCA executable this install resolves — then exit. Use")
    print("                      it to confirm the command is wired to the current code.")
    print("  PROJECT.orcast      Open this project file on startup. A project saved by")
    print("                      ORCA Workbench <= 1.6 (PROJECT.json) opens the same way.")
    print("  --diagnose, -d      Launch with live self-diagnostics ON. Times each tab")
    print("                      build / project load / tab switch as you use the app,")
    print("                      and writes a perf .log to your home dir on quit — use")
    print("                      this to diagnose slow X-forwarded gateway sessions.")
    print("                      Also prints the coordinate-backend probe at startup.")
    print("                      (Equivalent: set ORCA_WORKBENCH_DIAG=1.)")
    print("  --check-backends    Probe RDKit/OpenBabel and exit, no GUI. Use this if")
    print("                      Generate XYZ fails, to see whether the backends work.")
    print("  --run FILE.inp      Headless, no GUI: on a SLURM login node, submit FILE.inp")
    print("                      as a proper batch job (node-local scratch + copy-back);")
    print("                      on a plain machine, run it locally (orca FILE > FILE.out).")
    print("  --execute_project PROJECT.orcast")
    print("                      Headless, no GUI: EXPAND the project's Workflow graph")
    print("                      (materialising any Transform/Combine geometries), then build")
    print("                      every resulting calc and submit them as a SLURM dependency")
    print("                      chain (login node) or run them locally in order (plain")
    print("                      machine). Design the project in the GUI, copy project.orcast +")
    print("                      XYZ_INI/ to the cluster, then run this - no Generate step")
    print("                      needed (it also generates any missing geometries from")
    print("                      SMILES). Add --local or --slurm to force the mode,")
    print("                      --confirm to list the plan and prompt before running, or")
    print("                      --no-expand to run only already-generated calcs.")
    print("  --macro FILE.py PROJECT.orcast")
    print("                      Show what a macro would change in the project, without")
    print("                      changing it. With --apply the project file is written as")
    print("                      well, after a copy has been put beside it; that needs the")
    print("                      project to be closed in Orcastrator. Nothing is submitted.")
    print("  --ai-guide          Print the guide to projects and macros for AI agents.")
    print("  --archive_export PROJECT.orcast")
    print("                      Headless, no GUI: bundle the project (project.orcast +")
    print("                      calcs/ + XYZ_INI/ + TRANSFORM/) into one archive, first")
    print("                      generating all plots into FIGS_EXPORT/. Options:")
    print("                        --out PATH          archive path (default <proj>_export.<fmt>)")
    print("                        --archive-format F  tar.gz (default) | zip | tar | tar.bz2 |")
    print("                                            tar.xz | 7z | rar   (7z/rar need --archiver)")
    print("                        --fig-format F      svg (default) | png | pdf | jpg | tiff")
    print("                        --no-figs           skip figure generation")
    print("                        --stack-offset F    stacked-plot offset (default 0.5)")
    print("                        --archiver PATH     7-Zip/WinRAR exe (only for 7z/rar)")
    print("                        --keep-heavy        keep .gbw/scratch (default: excluded")
    print("                                            for a much smaller/faster archive)")
    print("                        --compression C     normal (default) | fast | store")
    print("  --simple, --gateway_mode")
    print("                      Lightweight mode: load only the core pipeline tabs")
    print("                      (Molecules/Recipes/Calculations/Report), build them")
    print("                      on first click, skip Workflow, and disable")
    print("                      tooltips. For slow/high-latency X-forwarded sessions")
    print("                      (e.g. over a VPN). (Equivalent: ORCA_WORKBENCH_SIMPLE=1.)")
    print("  --help, -h          Show this message.")


def _cli():
    from orca_workbench.core import procs
    if procs.in_log_mode():
        procs.arm_crash_log()
        procs.note("process {} running {} {}".format(
            os.getpid(), sys.executable, " ".join(sys.argv[1:])))
    if "--help" in sys.argv or "-h" in sys.argv:
        _print_usage()
        sys.exit(0)
    # Version + install location + the ORCA exe this install will actually invoke.
    # If `orca-workbench --version` prints this and exits (rather than launching the
    # GUI), you're on a build new enough to HAVE --version -- so it confirms the
    # command is wired to the current code, and shows exactly which orca is used.
    if "--version" in sys.argv or "-V" in sys.argv:
        import orca_workbench
        print("{} {}  (command: orca-workbench)".format(
            getattr(orca_workbench, "APP_NAME", "Orcastrator"),
            getattr(orca_workbench, "__version__", "?")))
        print("  package : {}".format(os.path.dirname(os.path.abspath(orca_workbench.__file__))))
        print("  python  : {}".format(sys.executable))
        try:
            from orca_workbench.core import config as _cfg
            from orca_workbench.core.local_runner import resolve_orca_exe
            raw = _cfg.get("orca_path", "") or ""
            print("  orca_path (config)  : {}".format(raw or "(not set)"))
            print("  orca_path (resolved): {}".format(
                resolve_orca_exe(raw) if raw else "(not set)"))
        except Exception as e:
            print("  orca_path: (could not read: {})".format(e))
        sys.exit(0)
    # Headless backend probe — kept separate so it works even without a display.
    if "--check-backends" in sys.argv:
        from orca_workbench.core.coords import diagnose_backends
        print(diagnose_backends())
        sys.exit(0)

    # Headless single-job run/submit — no display needed (like --check-backends).
    if "--run" in sys.argv:
        idx = sys.argv.index("--run")
        if idx + 1 >= len(sys.argv) or sys.argv[idx + 1].startswith("-"):
            print("error: --run needs a path to a .inp file")
            sys.exit(2)
        from orca_workbench.core.headless import run_infile
        msg = run_infile(sys.argv[idx + 1])
        print(msg)
        # Non-zero on any failure: bad input, failed submit, or a non-zero ORCA
        # exit (so `--run` is scriptable like a bare `orca my.inp`).
        ok = not (msg.startswith("error") or "failed" in msg or "(exit " in msg)
        sys.exit(0 if ok else 1)

    # Headless whole-project build + run/submit — no display needed.
    if "--execute_project" in sys.argv:
        idx = sys.argv.index("--execute_project")
        if idx + 1 >= len(sys.argv) or sys.argv[idx + 1].startswith("-"):
            print("error: --execute_project needs a path to a project file "
                  "(.orcast, or a legacy .json)")
            sys.exit(2)
        force = "local" if "--local" in sys.argv else ("slurm" if "--slurm" in sys.argv else None)

        def _tty_confirm(calcs, mode):
            try:
                ans = input("\nProceed with {} calc(s) in {} mode? [y/N] ".format(
                    len(calcs), mode))
            except EOFError:
                print("(no input available — cancelling)")
                return False
            return ans.strip().lower() in ("y", "yes")

        from orca_workbench.core.project_runner import execute_project_file
        msg = execute_project_file(sys.argv[idx + 1], force=force,
                                   expand="--no-expand" not in sys.argv,
                                   confirm=_tty_confirm if "--confirm" in sys.argv else None)
        print(msg)
        sys.exit(1 if msg.startswith("error") else 0)

    if "--ai-guide" in sys.argv:
        from orca_workbench.core.project_summary import ai_guide
        sys.stdout.write(ai_guide())
        sys.exit(0)

    if "--macro" in sys.argv:
        paths = [a for a in sys.argv[1:] if not a.startswith("-")]
        if len(paths) != 2:
            print("error: --macro needs the macro and the project file: "
                  "orca-workbench --macro FILE.py PROJECT.orcast [--apply]")
            sys.exit(2)
        from orca_workbench.core import macro_cli
        sys.exit(macro_cli.run(paths[0], paths[1], apply="--apply" in sys.argv))

    # Headless project archive/export — no display needed.
    if "--archive_export" in sys.argv:
        idx = sys.argv.index("--archive_export")
        if idx + 1 >= len(sys.argv) or sys.argv[idx + 1].startswith("-"):
            print("error: --archive_export needs a path to a project file "
                  "(.orcast, or a legacy .json)")
            sys.exit(2)

        def _opt(flag, default=None):
            if flag in sys.argv:
                j = sys.argv.index(flag)
                if j + 1 < len(sys.argv):
                    return sys.argv[j + 1]
            return default

        _levels = {"normal": 6, "fast": 1, "store": 0}
        _clvl = _opt("--compression", "normal").lower()
        from orca_workbench.core.archive import archive_project_file
        msg = archive_project_file(
            sys.argv[idx + 1],
            out=_opt("--out"),
            fmt=_opt("--archive-format", "tar.gz"),
            include_figures="--no-figs" not in sys.argv,
            img_format=_opt("--fig-format", "svg"),
            offset_frac=float(_opt("--stack-offset", "0.5")),
            external_tool=_opt("--archiver"),
            keep_heavy="--keep-heavy" in sys.argv,
            compresslevel=_levels.get(_clvl, 6))
        print(msg)
        sys.exit(1 if msg.startswith("error") else 0)

    # Live diagnostics mode: instrument the GUI and write a perf log on quit.
    diag_on = ("--diagnose" in sys.argv or "-d" in sys.argv
               or os.environ.get("ORCA_WORKBENCH_DIAG", "") not in ("", "0"))
    if diag_on:
        from orca_workbench.core import diagnostics
        diagnostics.enable()
        try:  # show the coordinate-backend probe up front (old --diagnose info)
            from orca_workbench.core.coords import diagnose_backends
            print(diagnose_backends())
        except Exception:
            pass
        print("\n[diagnostics] live mode ON — a perf .log is written to your home "
              "dir on quit.\n")
        sys.stdout.flush()

    # Lightweight / gateway mode: load only the core feature tier.
    if ("--simple" in sys.argv or "--gateway_mode" in sys.argv
            or os.environ.get("ORCA_WORKBENCH_SIMPLE", "") not in ("", "0")):
        from orca_workbench.core import features
        features.set_max_tier(features.CORE)

    # First non-flag argument is treated as a project file to open.
    project_path = None
    for arg in sys.argv[1:]:
        if not arg.startswith("-"):
            project_path = arg
            break
    from orca_workbench.ui.app import main
    main(project_path)


# Flags that do their work in the terminal and exit; `_gui` never detaches them.
_HEADLESS_FLAGS = ("--help", "-h", "--version", "-V", "--check-backends", "--run",
                   "--execute_project", "--archive_export", "--macro", "--ai-guide")


def _gui():
    """`orca-workbench-gui`: the app without a console window beside it.

    Windows runs this under pythonw (no console): output and errors go to the
    log, and a start-up failure is shown in a message box instead of
    vanishing. Linux/macOS have no console-less programs, so the window is
    started in a session of its own and the prompt comes back - the terminal
    can be closed. Headless flags are passed straight to `_cli`."""
    from orca_workbench.core import procs
    argv = sys.argv[1:]
    headless = any(a in _HEADLESS_FLAGS for a in argv)
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY")
                                                 or os.environ.get("WAYLAND_DISPLAY")):
        headless = True    # no window can open: run here so the error is seen
    if sys.platform != "win32" and not headless:
        try:
            child = procs.start_detached([sys.executable, "-m", "orca_workbench"] + argv)
        except OSError as e:
            print("error: could not start the window: {}".format(e))
            sys.exit(1)
        print("Orcastrator is starting in its own window (pid {}). This terminal "
              "can be closed; messages go to {}".format(child.pid, procs.log_path()))
        print("If no window appears, `tail ~/.orca_workbench.log` shows how far it got.")
        sys.exit(0)
    log = procs.give_output_a_home(argv)
    try:
        _cli()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        traceback.print_exc()          # into the log when there is no console
        if log:
            _tell_startup_failure(log)
        sys.exit(1)


def _tell_startup_failure(log):
    """No console to read: say in a window that the app could not start."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Orcastrator could not start",
                             "Orcastrator stopped with an error.\n\n"
                             "The details are in:\n{}".format(log))
        root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    # `pythonw -m orca_workbench` (Windows, no console) is `orca-workbench-gui`
    # by another road: give it the log too. With a console, or as the detached
    # child `_gui` starts on Linux (its output already goes to the log), `_cli`.
    if sys.stdout is None or sys.stderr is None:
        _gui()
    else:
        _cli()
