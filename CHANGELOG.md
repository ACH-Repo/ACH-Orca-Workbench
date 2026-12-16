# Changelog

Changes that a user of Orcastrator notices. Older versions are described in the
commit messages and in `CLAUDE.md`.

## Unreleased (branch `dialog-rework`, after 1.7.0)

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
