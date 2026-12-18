# Changelog

Changes that a user of Orcastrator notices. Older versions are described in the
commit messages and in `CLAUDE.md`.

## Unreleased (branch `dialog-rework`, after 1.7.0)

### After run 4

- Started from the Windows Start menu, Orcastrator stayed invisible and kept a processor
  busy: it tried to keep the unsaved project in `C:\Windows\System32`. Where nothing can be
  kept in the starting folder, it now works in the folder `Orcastrator` of the home
  directory, and the status line names the file. Saving into a folder without write access
  could hang in the same way; now it says what is wrong.
- The status of a calculation that waits for another one is "awaiting EPR 000". One that
  would write into the folder of another is still orange, with the line above the table;
  its status no longer says "same folder as ...", but "needs another category" once
  nothing else is in the way.
- Run macro... warns in red and in larger letters, and says that the save file and the
  results are not protected from a macro. It also says when a file never uses `project`:
  then it is an ordinary Python script and not a macro.

- **Settings > SLURM submit script > Overwrite** changes the script for the open project
  only, for example to leave out a node. It is saved in the project file. Calculations
  that were built but not submitted have to be built again. Build and Submit say in the
  log how the script of the project differs from the general one. Older versions of
  Orcastrator ignore the project's script and drop it when they save the project.
- The text above the SLURM script is down to two sentences.
- Both SLURM script windows save only when you press **Save changes**, and they stay open
  afterwards. A line above the buttons says what was saved, when and where. It turns
  orange, with "(not saved)" in the title, as soon as the text differs from the script in
  use. **Close** asks before it drops an edit. The script of a project is written into the
  project file at once; if the project has no file yet, the line says so.

### Run 4: macros, and a guide for AI agents

**Macros (new menu Macro, between Settings and Help)**

- A macro is a Python file that adds molecules and calculations, or changes planned
  ones. **Run macro...** shows its text first, then what it would change, row by row,
  with what it printed. Nothing in the project changes before Apply, and one Ctrl+Z
  takes all of it back. The last five macros are in the menu.
- A macro works on a copy of the project, in a process of its own, so it can be
  stopped and cannot crash the window. That protects the project, not the computer:
  code in a macro that writes or deletes files does so as soon as it runs.
- There is no command to submit, build, cancel or delete. The rules of the windows
  hold: finished and running calculations are not changed, locked molecules stay, what
  exists is not added twice (so a macro can be run again), an unknown charge stays
  unknown.
- An error changes nothing. The message names the line, marks it in the text and says
  what to do; after a correction, Run again.
- **New macro...** starts from a commented example.
- `orca-workbench --macro FILE.py PROJECT.orcast` prints the same preview without a
  window and changes nothing. With `--apply` it writes the project file, after a copy
  of it has been put beside it, and refuses while the project is open in Orcastrator.

**For AI agents**

- **Macro > Copy project summary** puts on the clipboard what an agent needs to know: the
  folder, the molecules, calculations and recipes, and the numbered atoms of the selected
  molecules. Long lists are cut, and it says what was left out. Of the settings only cores
  and memory per core are in it.
- **Macro > Copy guide for AI agents**, or `orca-workbench --ai-guide`: how a project is laid
  out, how charge and multiplicity belong into an .xyz, all commands of a macro with
  examples, and what an agent must not do. It comes with the package
  (`orca_workbench/data/ai_guide.md`), and the tests run every example in it.

**Results are safe**

- `submit_all.sh`, started by hand, skips a folder that holds a finished result and
  says so. `./submit_all.sh --replace` submits everything all the same.
- Another charge or multiplicity after Build: the calculations of this molecule that
  are built but not submitted have to be built again. Before, Submit would have sent
  the input with the old charge.

**Smaller things**

- Importing `A.xyz` when there is a molecule `a` gives it the name `A_2`: on Windows
  both would have been the same file.
- A category such as `..` no longer leads out of the folder of the molecule.
- The constraints window says what can be used as a value when it cannot read one.

### Run 3: adding and editing many calculations at once

**New**

- Calculations > "Add..." opens one window for everything: several molecules times
  several recipes, a category, and a follow-up that starts from each optimisation
  (OPT, then FREQ). What exists already is marked and left out. It replaces "Add" and
  "Add for all molecules...". "Derive..." uses the same window.
- The section on the right of the Calculations tab edits one or several calculations.
  Fields that differ say "(different)", and only what you change is written. New in
  it: constraints and scans, extra keywords, orbitals of the parent, a condition, and
  the choice of the calculation that the geometry comes from.
- Constraints and scans for several calculations at once, with one value for all or
  one value each. A column of values can be pasted, and the constraints can be taken
  from the text of an ORCA input.
- Molecules: charge, multiplicity and comment of several selected molecules are
  changed together.
- Workflow: after a node is added, the view zooms out until all nodes are visible,
  but not below 60 %. The key Home shows all nodes.

**Results are safe**

- Two calculations could share one run folder, and submitting the second replaced the
  results of the first. Such a calculation is orange now, a line above the table
  offers it another category, and nothing finished is replaced without a question.
  `--execute_project` and `--run` leave it out and say so.

**Repaired**

- "Save as" into another folder takes the structures along. Before, the molecules
  pointed at files that were not there.
- "Import calcs..." keeps constraints, scans, extra keywords, and the link from a FREQ
  to its OPT. Recipes beside the calculations are copied into the project.
- "Import calcs..." saves the recipes it makes from the inputs in the folder `recipes`
  beside the project file. They used to go into the program's own recipes.
- A calculation that starts from a FREQ, an NMR job or a single point could never be
  built, because such a job writes no geometry. It takes the one that job was
  calculated at.
- `.xyz` files written by the program keep eight decimals instead of five, like the
  inputs.
- After an import or a paste, all new rows are selected instead of the first one.
- F5 on the Workflow tab stays on that tab.

### Run 2: copy, paste, undo, and fewer windows

**New**

- Ctrl+Z and Ctrl+Y (or Ctrl+Shift+Z) undo and redo what was done to the rows of
  Molecules, Recipes and Calculations, also with Caps Lock on. The new Edit menu
  names the next step. Jobs and run folders are never undone; the line at the bottom
  says when something cannot be.
- Molecules: Ctrl+C and Ctrl+V copy rows, also into another Orcastrator window.
- Recipes: Ctrl+C and Ctrl+V copy recipes into the folder `recipes` beside the
  project file. That folder goes along with Save as and into an archive.
- Workflow: with a node selected, the "Add node" buttons put the new node to its
  right, connect it and select it.
- A third click on a column heading brings back the table's own order (Molecules
  and Calculations). Molecules can also be sorted by the lock.
- The five tabs have tooltips.

**Fewer windows**

- Importing or pasting several structures without a charge opens no window. Their
  rows are yellow, and a line above the table counts them and has the button
  "Set charges...". Only a single structure is still asked for at once.
- Import errors, a locked molecule, a molecule without coordinates and a program
  that does not start are reported in a line instead of a window.

**Repaired**

- Ctrl+Z in a text field could bring back text typed for another row. It also
  undoes Ctrl+V in a field now, and works with Caps Lock on.
- Renaming a molecule's file left its planned calculations without a molecule. They
  follow the new name now. Once a calculation is built, the name is fixed.
- Several selected molecules stay selected when the table is drawn again.
- Ctrl+N, Ctrl+O and Ctrl+S work with Caps Lock on.
- The autosave message no longer replaces the last message at the bottom.

### Run 1: repairs, the round trip with MoloM, tooltips

**Repaired**

- "Geometry constraints / scan..." on the Calculations tab opens again. It failed
  since the MoloM button was added to it. Its Save button now stays on the screen
  with any number of constraints, and its hints can be read in the dark looks.
- Editing a geometry in MoloM works: MoloM now shows its "Round trip" banner and
  Ctrl+S writes back.
- "Submit unattended" counts the calculations it skips correctly when there is no
  delay between submissions.
- Errors in buttons and menus are shown in a window and written to
  `~/.orca_workbench.log`. Started as `orca-workbench-gui`, they were invisible.

**Molecules tab**

- Double-click opens a molecule for editing, not only for viewing. The geometry is
  taken over on each save. View-only is in the right-click menu.
- Double-click on a molecule without coordinates opens the editor to draw it.
- After an edit the SMILES is read off the new geometry, or the old one is marked
  as outdated.
- The charge comes from the file, else from the SMILES, else you are asked. A
  molecule with an unknown charge shows "?" and is not built. It used to get
  charge 0 silently.
- The form says when charge and multiplicity do not fit the number of electrons.
- The comment line of the project's .xyz files follows changes to name, charge,
  multiplicity, SMILES and comment.
- "Starting MoloM for ..." with a moving bar at the lower left until the program
  has its window.

**Tooltips and help**

- All tooltips are one or two short sentences, two points larger, and appear next to
  the pointer without covering what it is on or leaving the screen.
- New: Help > Tables and keys, with what used to be in the long tooltips.

**Project files**

- A molecule with an unknown charge or an outdated SMILES is noted in a new entry
  `molecule_flags` of the project file. Older versions open such a project, but do
  not know about the notes: they would calculate an unknown charge as 0.
