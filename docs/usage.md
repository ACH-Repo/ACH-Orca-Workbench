# Using Orcastrator

Orcastrator is organised as a row of tabs that follow the natural order of a
calculation — draw a molecule, pick a level of theory, run it, read the results.

## The tabs

| Tab | What it does |
|-----|--------------|
| **Molecules** | Build 3D structures from SMILES (auto charge/multiplicity, optional "coord-gen SMILES" metal-swap trick), paste a whole list from ChemDraw, see a 2D depiction, double-click to edit the geometry in MoloM or Avogadro (molden on the gateway: view only). |
| **Recipes** | A searchable, sortable, favouritable library of ORCA input templates. A recipe = calc type (OPT/FREQ/NMR/…) + method label + optional variant + the template text. |
| **Calculations** | The job lifecycle in one place: **add** calculations for many molecules and recipes at once, with follow-ups that start from the optimised geometry, edit one or several together, build `.inp`/`.slurm`, submit via `sbatch` (or **Run locally** on a PC), refresh status via `squeue` (F5), double-click for a live plot. Right-click a finished FREQ/NMR for a simulated spectrum. |
| **Report** | Pick finished calculations and extractors (energy, geometry, trajectory, frequencies + IR, NMR shieldings, thermochemistry, dipole, HOMO–LUMO) and write a `<name>.json` + flat `<name>.csv` summary. |
| **Benchmark** | A bulk generator: fan a set of molecules out across many theory levels in a couple of clicks. |
| **Workflow** | A visual node-graph pipeline editor: wire `Molecules → Optimize → Frequencies → Condition → Property → Report`, then **Run pipeline** to build, launch, and advance each step automatically — including conditional branches. |

!!! note "Benchmark and Workflow are still evolving"
    Both work, but they are the least settled parts of the app and may change
    substantially in future versions. Treat them as conveniences, not a stable
    API.

The colours of the table rows, the mouse and the keys are explained in the app
under **Help > Tables and keys**.

## Editing a geometry in MoloM or Avogadro

Set the program once under **Settings > External programs > 3D editor**. Then
double-click a molecule in the Molecules tab.

1. "Starting MoloM for 000 ..." with a moving bar appears at the lower left until
   the program has its window. A blue line above the table says which molecule
   is open.
2. Change the geometry and save with Ctrl+S in the editor. Orcastrator looks at
   the file about twice a second and takes the new geometry over. You can save
   as often as you like; nothing has to be confirmed.
3. The line then says what changed, for example "8 atoms (before: 11). New
   SMILES: CC."

**What happens to the SMILES.** It is read off the new geometry. Where that is
not possible, the old SMILES is marked as outdated: the table shows
"(outdated) CCC", the field is empty, and it is not used for anything.
**Use it anyway** puts it back. Reading a SMILES off a geometry is not possible
for complexes of metals, for a geometry with an odd number of electrons at the
charge that is set (a hydrogen too few, for example), and for a few groups such
as two nitro groups in one molecule or perchlorate.

**What happens to the charge.** It stays as it is, because MoloM does not write
it into the file. If charge and multiplicity no longer fit the number of
electrons, the line and the form say so, and **Set charge...** asks for them.

**A molecule without coordinates** opens too, so that you can draw it. If it has
a SMILES, the coordinates are made from that first.

**Only looking** at a geometry: right-click > **View geometry only (3D)**. A
double-click does the same for a locked molecule, and where the configured
program cannot edit or none is configured (on the gateway: molden).

While a molecule is open in an editor, moving rows does not renumber the files.
Calculations that were built before keep the old geometry until you build them
again, and constraints refer to atom numbers that may have changed; the line
names both cases.

## Where the charge comes from

When you add a structure, its charge is taken from the first of these that
gives one:

1. the file: the JSON string in the comment line of an `.xyz`
   (`{"charge": -3, "multiplicity": 1}`), the same in plain words
   (`... (charge -3, outer ligands bare)`), or the formal charges in a `.mol`
   or `.sdf`;
2. the SMILES, if the file has one that describes exactly these atoms;
3. you. If a single structure has no charge, a window asks for it. If several
   have none, they are imported without a question: their rows are yellow, and a
   line above the table says how many there are. **Set charges...** in that line
   opens one window for all of them, where one charge can be filled in for all at
   once. The line and the colour go away when the charges are set.

A molecule without a charge has a **?** in column Q and its calculations are not
built, neither in the app nor by `--execute_project`. Before, such a molecule got
the charge 0 without a word.

Charge and multiplicity can be changed in the form at any time. The form points
out a multiplicity that does not fit the number of electrons, but lets you keep
it. The JSON string in the project's `.xyz` file follows what you enter.

## Copying rows

**Molecules.** Ctrl+C copies the selected rows, Ctrl+V adds them again at the end
of the table, here or in another Orcastrator window. A copy has an `.xyz` file of
its own and takes the geometry, charge, multiplicity, SMILES and comment along. It
is not locked, also if the original is, and it has no calculations. Text from
other programs (a list of SMILES, an `.xyz` file) is pasted with Ctrl+V as before:
whatever was copied last counts.

**Recipes.** Ctrl+V puts copied recipes into the folder `recipes` beside the
project file and adds that folder to the project's recipe folders. They belong to
this project, go along with **Save as** into another folder and into an archive,
and stay when Orcastrator is updated. In a project that has not been saved yet the
folder is beside `tempsave.orcast`, i.e. where the program was started.

**Calculations.** Ctrl+C and Ctrl+V add a follow-up to each copied calculation. The
new rows are selected, so that their recipe can be chosen on the right.

## Adding calculations

**Add...** on the Calculations tab opens one window for everything.

1. Choose the molecules on the left. What is selected on the Molecules or the
   Calculations tab is chosen already; with nothing selected it is all of them.
2. Choose one or more recipes on the right, or type a part of the name: the first
   hit is chosen. Every molecule gets every recipe.
3. Optional: a category, and under **After each OPT** a recipe that then starts from
   the geometry of that optimisation, for example a FREQ.
4. The list shows what will be added. Press Enter, or **Add**.

What exists already (same molecule, recipe and category) has no tick and is left
out. If you tick it, the new one gets a category of its own, because two
calculations cannot share a run folder. With **then set constraints or a scan** the
constraints window opens for the new optimisations right after that. The last choice
of recipe, category and follow-up is remembered.

**Derive...** is the same window with the selected calculations as the start. An
optimisation passes on its final geometry. A FREQ, NMR job or single point writes
no geometry, so it passes on the one it was calculated at.

## Editing calculations, one or several

The section on the right of the Calculations tab has everything that belongs to a
calculation: molecule, recipe, category, where the geometry and the orbitals come
from, constraints and scans, extra keywords, and a condition ("Run only if").

With several rows selected it changes all of them. A field says **(different)** if
they differ. Only what you change is written, and one Ctrl+Z takes it back.
Finished, queued and running calculations are never changed; a line at the top says
how many were left out. One that stopped with an error can be changed. The change
counts when it is built again.

**Constraints / scan...** also works for several optimisations. The atoms are the
same for all of them. The value is the same too, unless you tick **one each**: then
a table has one field per calculation, with the present value in grey beside it. A
column copied from a spreadsheet can be pasted into it. The window warns if the
atom numbers belong to other elements in some of the molecules.

On the **Molecules** tab, charge, multiplicity and comment can be changed for
several rows in the same way. Locked molecules are left out.

## Results are not replaced without a question

Two calculations with the same molecule, recipe and category would write into the
same folder. The second one is orange, its status says "needs another category", and the
line above the table offers to give it one. If building or submitting would replace a finished result, a
window names the folders and asks. Its first button leaves those calculations out.
`submit_all.sh`, started by hand, skips folders that hold a finished result and says so;
`./submit_all.sh --replace` submits them all the same.
`--execute_project` and `--run` never replace a finished result. They say what they
left out.

## Saving a project in another folder

**Save as** takes the structures, the project's own recipes and other files that the
project refers to along. The folder `calcs` with the inputs and results stays where
it is, because it can be very large. The line at the bottom says what was copied and
what was not. The calculations are therefore shown as interrupted in the copy. Copy
the folder `calcs` yourself if you need the results there. Nothing is changed or
deleted in the old folder.

## Importing calculations

**Import calcs...** reads a folder with ORCA inputs. Constraints, scans and extra
keywords are taken from the input. A FREQ whose input reads the geometry file of an
OPT is linked to that OPT again. Recipes in a folder `recipes` beside the
calculations are copied into the project's own recipe folder.

## Undo and redo

Ctrl+Z undoes and Ctrl+Y (or Ctrl+Shift+Z) redoes the last 100 things done to the
rows of Molecules, Recipes and Calculations: adding, importing, pasting, removing,
editing, moving, locking, new coordinates, a geometry saved in MoloM, constraints,
parents, what Workflow generated, a macro, deleted recipe files. The three tabs share one
history, because removing a molecule also removes its calculations; the program
goes to the tab where the change was. The **Edit** menu names the next step, and the
line at the bottom says what was undone.

- **Jobs are not undone.** Submitting, running and DECONSTRUCT cannot be taken back.
  The first Ctrl+Z after one of them says so, the next one goes on with what was
  before. A row whose calculation was submitted or run since is left as it is.
- **Result files are not touched.** The `.xyz` file of an undone import stays in
  `XYZ_INI`, as it does after Remove.
- If a file was changed by another program since, the step is not undone, and the
  line at the bottom says why.
- A calculation that was built stays built only if its input still fits; otherwise
  it has to be built again.
- In a text field, Ctrl+Z undoes the typing in that field. The node graph on the
  Workflow tab has an undo of its own.
- The history is emptied when another project is opened, when the project is saved
  in another folder, and when the program is closed.

## Macros

A macro is a short Python file that does what you would otherwise click: it adds
molecules and calculations, or changes planned ones. You can write one yourself
(**Macro > New macro...** starts from a commented example) or let an AI agent write it.
This one adds two clusters, each with an optimization at a held angle and its
frequencies:

```python
for angle in (130, 135):
    mol = project.add_molecule("cluster_A%d.xyz" % angle, charge=-3)
    opt = mol.add_calc("DEFAULT OPT (B3LYP)", category="config",
                       constraints=[("A", 0, 1, 2, angle)])
    opt.derive("DEFAULT FREQ (B3LYP)")
```

1. **Macro > Run macro...** and choose the file. Its text is shown before it runs.
2. **Run** shows what would change, row by row, and what the macro printed. The project
   has not changed yet.
3. **Apply** takes it over, as one step: one Ctrl+Z takes all of it back. **Cancel**
   leaves everything as it is.

Building and submitting remain your own clicks; a macro has no command for them, and
none to delete anything. The rules are those of the windows: finished, queued and running
calculations are not changed, locked molecules stay, and what is there already is not
added twice, so you can run a macro again after a correction. An error changes nothing,
and the message names the line.

**Run only macros you trust.** The preview protects the project that is open in the
window, not the files on your computer. A macro is a Python program: if its code writes or
deletes files, that happens as soon as it runs, and neither Cancel nor Ctrl+Z brings them
back. Your save file, the structures and the results are such files. That is why the text
of the macro is shown first. Read it, or let an AI agent check it.

A file that never uses `project` is some other Python script and not a macro. The window
says so before you run it.

All commands are in the [guide for AI agents](https://github.com/ACH-Repo/ACH-Orca-Workbench/blob/main/orca_workbench/data/ai_guide.md),
which people can read as well (`orca-workbench --ai-guide` prints it).

Without a window, `orca-workbench --macro FILE.py PROJECT.orcast` prints the same preview
and changes nothing. With `--apply` it writes the project file, puts a copy of the old
one beside it, and refuses while the project is open in Orcastrator. Nothing is submitted.

### Working with an AI agent

1. Select the molecules the agent has to know atom by atom, for example to set
   constraints.
2. **Macro > Copy project summary**, and paste it into the chat. It lists the folder, the
   molecules, calculations and recipes, and the numbered atoms of the selected molecules.
   Your settings are not in it, except cores and memory per core.
3. **Macro > Copy guide for AI agents**, and paste that too. An agent that works in a
   terminal can call `orca-workbench --ai-guide` instead.
4. Say what you want. The agent writes a macro; you run it as above and check the
   preview.

Both texts go to whatever service you paste them into. The summary contains folder names
and the comments of your molecules.

## When a metal complex gets no coordinates

RDKit does not know every metal. Enter the SMILES with a metal it knows, often
Mg, under **Coord-gen SMILES** and press **Generate XYZ**. Then open the molecule
in the 3D editor and put the real metal back. The optimisation corrects the bond
lengths.

## When something goes wrong in the app

An error in a button or a menu entry is shown in a window, with the details to
copy, and written to `~/.orca_workbench.log`. Before, `orca-workbench-gui` did
nothing visible in that case.

## When calculations fail

**Status report...** (Calculations tab, under Detect jobs) reports on every
calculation in the project. Each calc gets one line with its state here and in
SLURM. Each submitted calc that has not finished (queued, running,
interrupted, error) also gets the full section described below. Finished and
never-submitted calcs get their line only, so the report stays readable.

Right-click in the Calculations tab and choose **Failure report (N failed)...**
for the failed calcs among the selected rows, or **Failure report for all N
failed calcs...** for the whole project. A calc counts as failed when it was
submitted and stopped without finishing: its state reads "error in output" or
"interrupted". The report changes nothing. It gathers, for each calc:

- SLURM's record of the job (`sacct`): its final state (for example NODE_FAIL,
  TIMEOUT, OUT_OF_MEMORY, CANCELLED), exit code, run time, start, end and node;
- how far the ORCA output got, ORCA's own error lines and the output's last
  lines;
- **zero bytes** in the output: a crashed node or file server can leave a run
  of them where text was never written, and some text editors then refuse to
  open the file;
- the last lines of the job's `.err` file;
- what is in the run folder, and whether orbitals (`.gbw`) or a trajectory
  are there;
- what a restart could start from in the output itself: how many
  optimisations (for a relaxed scan: scan points) converged, which scan step
  was running and at which coordinate value, and whether the last geometry
  printed near the end is complete. The input's scan and constraint lines are
  listed too.

The default job script runs ORCA in the node's own `/scratch` and copies the
files back to the run folder when the job ends. A power cut or node failure
ends the job without that copy, so the orbitals, trajectories and scan files
are usually lost. The output, which is written to the run folder as ORCA
goes, is then the only record of how far the calculation got.

Since 1.7.0 the job script also tells SLURM how ORCA ended. Before, a job
whose ORCA crashed still counted as COMPLETED, so a job waiting on it (a
FREQ submitted with `afterok` on its OPT) started from a half-optimised
geometry. Now the crashed job is FAILED and the waiting job stays in the
queue (reason `DependencyNeverSatisfied`) until you cancel it. ORCA's
scratch files (`*.tmp`, `*.tmp.0`, ...) are left on the node instead of
being copied back; a failed frequency job used to leave gigabytes of them
in its run folder. If you saved your own submit script under
**Settings > SLURM submit script**, it does not get these changes by
itself: the app says so when you build, and the editor lists what is
missing.

### A SLURM script for one project only

**Settings > SLURM submit script** holds for every project on this computer. To change
something for the open project only, for example to leave out a node that has problems,
press **Overwrite** there. A second window opens with the script that is in use now. Add
your line, such as

```bash
#SBATCH --exclude=cstd01-010
```

and press **Save changes**. The window stays open, and the line above the buttons says
"Saved in <project>.orcast at <time>": the script is in the project file now, so it
also holds for `--execute_project`. As long as that line is orange and says "Not saved
yet", jobs are built with the script from before. **Close** asks before it drops an edit. Calculations that were built already but not submitted have to be
built again. At every Build and Submit the log says how the script of the project differs
from the general one. To go back, press **Overwrite** again, then **Reset to general
script** and **Save changes**.

The script of a project does not follow later changes of the general one. Versions of
Orcastrator from before this feature ignore it, and drop it when they save the project.

### Restarting from the output

Right-click a failed calc and choose **Restart from the .out (N failed)...**,
or **Restart all N failed calcs from the .out...**. What happens depends on
what the output holds:

- **An optimisation** starts again from the last complete geometry printed in
  its output.
- **A relaxed surface scan** over one coordinate keeps the points that
  converged and continues from the step that was running, over the rest of its
  range, from the last geometry printed. Before anything changes, each step in
  the output is checked against the calc's scan settings; if they disagree,
  the calc is not restarted. If one point is left, it runs as a constrained
  optimisation. **Plot scan energy profile** later shows the kept points and the
  new ones as one curve.
- **Anything that never started an optimisation** (a FREQ, an SP, NMR) starts
  again from the beginning with the same input.
- **A calc that starts from another calc's geometry** (a FREQ on its OPT)
  restarts only once that calc has finished. A crashed OPT leaves a
  half-optimised geometry behind, so restart the OPT first and its FREQ
  once the OPT is done.

A window lists what will happen to each calc, and why any cannot be restarted
(a scan over two coordinates, a scan that already finished, a job still in the
queue). After **Restart N**, each calc's geometry is written next to the old
output as `<molecule>.restart1.xyz` (`restart2`, ... for later restarts), the
calc is rebuilt, and it waits for **Submit**. The old output stays in the run
folder. It no longer counts as the calc's output: **Detect jobs** will not link
the old job again, and the status report names each restart.

An overview at the top shows whether the failures share a cause, for example
the same end time or the same nodes. **Save as...** writes the report to a
text file in the project folder; **Copy all** puts it on the clipboard.

## The Workflow tab, in brief

Instead of clicking OPT → derive FREQ → check → derive NMR by hand, you draw the
recipe once as a graph and let the app run it:

```
 Molecules ──▶ Optimize ──▶ Frequencies ──▶ Condition ──▶ Property ──▶ Report
                                            (no imag. freq?)   (NMR/SP)
```

- **Run pipeline** runs it live — the app drives each step and must stay open.
- **▶▶ Submit unattended** (cluster only) hands the whole pipeline to SLURM as a
  dependency chain, so it runs with no GUI; you can close Orcastrator and your
  SSH session.
- **Generate only** creates the planned calculations without launching them.

After a node is added, the view zooms out until all nodes are visible, but not below
60 %: at that size the titles can just be read. The key **Home** shows all nodes.

A calculation made by the Workflow tab can be edited on the Calculations tab.
**Generate** sets it back to what the node says, as long as it is not finished.

The full node reference, editing shortcuts, conditional branching, resume
behaviour, and merged reports are documented in the
[Workflow section of the README](https://github.com/ACH-Repo/ACH-Orca-Workbench#the-workflow-tab).

## Running on a PC

The same app runs on a normal desktop; the cluster-only actions adapt
automatically. **Run locally** replaces Submit when `sbatch` isn't found (point
it at your local `orca` executable once), cores are capped to your CPU, and
coordinate generation, recipes, spectra, and reports all work the same. See
[Running on a PC](https://github.com/ACH-Repo/ACH-Orca-Workbench#running-on-a-pc)
in the README for details.
