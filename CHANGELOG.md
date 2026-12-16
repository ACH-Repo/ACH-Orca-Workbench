# Changelog

Changes that a user of Orcastrator notices. Older versions are described in the
commit messages and in `CLAUDE.md`.

## Unreleased (branch `dialog-rework`, after 1.7.0)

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
