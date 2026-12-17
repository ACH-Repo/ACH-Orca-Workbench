# Orcastrator: guide for AI agents

Orcastrator is a desktop program for planning, submitting and evaluating ORCA
calculations (quantum chemistry), usually on a SLURM cluster. You change a project by
writing a **macro**: a short Python file that the user runs in Orcastrator. Orcastrator
shows the user what the macro would change; the user decides. You do not have to read
the source code of Orcastrator: this guide and the project summary are enough.

## How to proceed

1. Ask the user for the project summary (menu Macro > Copy project summary). It lists the
   molecules, calculations and recipes, and the numbered atoms of the molecules that are
   selected in the table. Do not guess names of recipes or numbers of atoms.
2. Put the macro and new structures (.xyz) into one folder, best beside the project file.
   If you cannot write files, give the user the texts and the names to save them under.
3. If you have a terminal on that computer, check the macro. This prints the preview and
   changes nothing, whether the project is open or not:

   ```console
   orca-workbench --macro add_acids.py acids.orcast
   ```

4. Tell the user to run it: Macro > Run macro..., read the preview, Apply. Ctrl+Z takes all
   of it back. Build and submit are the user's own steps on the Calculations tab.

## What you must not do

- Do not edit the .orcast file. An open project is held in memory and written over it.
- Do not submit or start anything by yourself: no sbatch, no submit_all.sh, no orca. Never
  start ORCA on the login node of a cluster.
- Do not write, move or delete anything in `calcs/` or `XYZ_INI/`. Results cannot be brought
  back. Reading the outputs (.out) there is fine.
- `orca-workbench --execute_project PROJECT.orcast` builds **and submits** every calculation
  that is not finished, and the steps of the workflow graph too (finished results and queued
  jobs are left out). On a computer without SLURM it runs them at once. Say so and ask first.
- `--macro ... --apply` writes the project file without the user having seen the preview. Use
  it only if the user asked for that. The project must be closed. A copy is kept beside it.
- Do not write or delete files in a macro. The preview does not show it, and nothing undoes it.

## What a project is made of

```text
acids.orcast         the project: molecules, calculations, settings
XYZ_INI/NAME.xyz     the structure of each molecule
recipes/             recipes that belong to this project
calcs/MOLECULE/CATEGORY/TYPE/METHOD/     input and results of one calculation
```

- **Molecule**: a structure with charge and multiplicity. Its name is the name of its file.
- **Recipe**: an ORCA input without the coordinates. Its type is OPT, FREQ, SP, NMR, ...
- **Calculation**: a recipe applied to a molecule. It starts from the geometry of the
  molecule, or from the geometry that another calculation of this molecule ends with. Then
  it waits for that one, and Orcastrator takes care of the order of the jobs.
- **Category**: a word of your choice that keeps calculations of one molecule with the same
  recipe apart, for example "free" and "fixed". It is part of the folder, so two
  calculations with the same molecule, recipe and category cannot exist.
- **State** of a calculation: `planned`, `built` (input written), `running` (or queued),
  `finished`, `failed` (error in the output) or `stopped` (ended before it was done).

## Structures: charge and multiplicity belong into the .xyz

The second line of an .xyz is a comment. Put a JSON object there. Orcastrator reads it on
every import, and the user does not have to type the charge. `formic_acid.xyz`:

```xyz
5
{"charge": 0, "multiplicity": 1, "comment": "from SMILES, MMFF94"}
O  -0.4685   1.0702   0.5625
C  -0.4214   0.0070  -0.0267
O   0.7436  -0.5470  -0.3957
H  -1.2765  -0.6171  -0.3246
H   1.4227   0.0869  -0.0828
```

- Known keys, all optional: `charge`, `multiplicity`, `comment` (say where the structure comes
  from), `name` (for the table), `smiles`. Other keys are kept.
- If you do not know the charge, leave it out and tell the user. Never write 0 as a guess: a
  wrong charge gives a result that looks right. Without a charge the molecule is marked, and
  its calculations are not built before the user sets one.
- File names: letters, digits, `_`, `-`, `.`. Choose names that say what it is.

## A complete macro

`add_acids.py`, in one folder with the two .xyz files. `project` is there from the start;
nothing has to be imported.

```python
for name, charge in (("formic_acid", 0), ("formate", -1)):
    mol = project.add_molecule(name + ".xyz", charge=charge)
    opt = mol.add_calc("DEFAULT OPT (B3LYP)", category="free")
    freq = opt.derive("DEFAULT FREQ (B3LYP)")
    opt.derive("SP energy (DLPNO-CCSD(T))", condition=("no_imaginary_freqs", freq))
    print(mol.name, len(mol.atoms), "atoms")
```

This adds 2 molecules and 6 calculations: FREQ and SP start from the optimized geometry, and
the SP runs only if the FREQ finds no imaginary frequency.

## All commands

Lists and values to read (they cannot be assigned to):

| Object | Attributes |
| --- | --- |
| `project` | `molecules`, `calculations`, `recipes`, `folder` |
| molecule | `name`, `charge` (None: not known), `multiplicity`, `comment`, `smiles`, `locked`, `atoms` (list of (element, x, y, z)), `calculations` |
| calculation | `molecule`, `recipe` (its name), `type`, `category`, `state`, `starts_from` (a calculation, or None: the molecule), `constraints`, `scans`, `keywords`, `orbitals`, `condition`, `folder` (with input and results; relative to the folder of the project) |
| recipe | `name`, `type`, `method`, `variant`, `text` |

Commands:

| Command | What it does |
| --- | --- |
| `project.molecule(name)`, `project.recipe(name)` | the one with this name, or an error that names similar ones |
| `project.add_molecule(file, charge=, multiplicity=, name=, comment=, structure=)` | adds a molecule from .xyz, .sdf, .mol, .pdb, .cif, ... and returns it. The path is relative to the folder of the macro. `structure=0` picks one from a file with several, `-1` the last |
| `molecule.add_calc(recipe, category="gen", constraints=, scans=, keywords=, condition=)` | adds a calculation that starts from the molecule, and returns it |
| `calculation.derive(recipe, category=, orbitals=, constraints=, scans=, keywords=, condition=)` | adds one that starts from the geometry this one ends with; the same category if none is given. `orbitals=True`: from its orbitals too (MOREAD, needs the same basis set) |
| `molecule.change(charge=, multiplicity=, comment=)` | changes what is given |
| `calculation.change(recipe=, category=, constraints=, scans=, keywords=, orbitals=, condition=)` | changes what is given; `None` removes constraints, scans, keywords or a condition |
| `print(...)` | is shown to the user in the preview |

- `keywords` is a text that is added to the `!` line, for example `"TightSCF"`.
- `condition=(WHAT, calculation)`: runs only if that calculation of the same molecule meets it.
  WHAT is `"no_imaginary_freqs"`, `"has_imaginary_freqs"` or `"terminated_ok"`.
- There is no command to remove, build, submit or cancel, and none for the graph on the
  Workflow tab. The user does that in the windows.

Rules, the same as in the windows:

- What is there already is not added twice; you get the one that is there. So a macro can be
  run again after a correction. If the existing one has other settings, that is an error: use
  `change`, or another category.
- `finished` and `running` calculations are not changed, nor are `locked` molecules. `change`
  returns False for them, and the preview names them. It is no error.
- If the multiplicity is not given, it is the lowest that fits the number of electrons.
  Give it for open shells, such as high-spin metal ions.
- An error stops the macro and nothing is changed. The message names the line.

## Constraints and scans

Atom numbers start at **0**, as in ORCA, in the order of the .xyz. Viewers often count from 1.

```python
acid = project.add_molecule("formic_acid.xyz")
acid.add_calc("DEFAULT OPT (B3LYP)", category="fixed", constraints=[
    ("B", 1, 2, 1.34),          # bond between atoms 1 and 2, held at 1.34 Angstrom
    ("A", 0, 1, 2),             # angle 0-1-2, held at its present value
    ("D", 0, 1, 2, 4, 180),     # dihedral 0-1-2-4, held at 180 degrees
    ("C", 3)])                  # atom 3 stays where it is; ("C", 3, 4) for several
acid.add_calc("DEFAULT OPT (B3LYP)", category="scan", scans=[
    ("D", 0, 1, 2, 4, 0, 180, 13)])     # 13 points from 0 to 180: one every 15 degrees
acid.add_calc("DEFAULT OPT (B3LYP)", category="stretch", scans=[
    ("B", 2, 4, "current", "current + 0.5", 6)])    # relative to the structure
```

- Only for recipes that optimize (OPT). In a chain give them to the OPT, not to the FREQ.
- The last number of a scan is the number of points, not of steps.
- Two scans in one calculation are a grid: 10 and 10 points are 100 optimizations.
- What is scanned cannot be held in the same calculation.
- `change(constraints=[...])` replaces the whole list. To add one:
  `opt.change(constraints=opt.constraints + [("B", 0, 1)])`.

## Structures from earlier results

ORCA leaves the structures beside the output: `NAME.xyz` after an optimization, `NAME.001.xyz`,
`NAME.002.xyz`, ... for the points of a scan. ORCA writes no charge into them, so pass it on.
To go on with the **same** molecule, use `derive`. For a new molecule from point 4 of a scan:

```python
scan = [c for c in project.calculations if c.scans and c.state == "finished"][0]
old = scan.molecule
new = project.add_molecule("%s/%s/%s.004.xyz" % (project.folder, scan.folder, old.name),
                           charge=old.charge, multiplicity=old.multiplicity,
                           name=old.name + "_point4", comment="point 4 of the scan")
new.add_calc(scan.recipe, category="free")
```

## Looking things up, and changing what is planned

A macro may also only print. This one changes nothing:

```python
for mol in project.molecules:
    print(mol.name, mol.charge, mol.multiplicity, [c.recipe for c in mol.calculations])
for number, atom in enumerate(project.molecules[0].atoms):
    print(number, *atom)
```

This one holds every O-H bond in the planned optimizations. It finds the atoms by their
distance instead of relying on numbers:

```python
def distance(a, b):
    return sum((a[i] - b[i]) ** 2 for i in (1, 2, 3)) ** 0.5

for mol in project.molecules:
    atoms = mol.atoms
    bonds = [("B", o, h) for o in range(len(atoms)) for h in range(len(atoms))
             if atoms[o][0] == "O" and atoms[h][0] == "H" and distance(atoms[o], atoms[h]) < 1.2]
    for calc in mol.calculations:
        if calc.type == "OPT" and calc.state == "planned" and not calc.scans:
            calc.change(constraints=bonds, keywords="TightSCF")
```

## Recipes

A recipe is a complete ORCA input with the line `!!##COORDS_SEC##!!` where the coordinates
belong. Orcastrator writes charge, multiplicity, coordinates, constraints and scans itself.
Do not put them into a recipe. `%pal nprocs` and `%maxcore` are in the recipe, but the user
may have set them for all jobs (the summary says so).

Macros do not make recipes. If one is missing, give the user this text to copy; pressed on
the Recipes tab, Ctrl+V adds it to the project. Run the macro after that.

```text
# Orcastrator copy: 1 recipe (paste it into a Recipes table)
{"format": 1, "kind": "recipes", "items": [{"name": "OPT (PBE0)", "calctype": "OPT", "method_label": "PBE0_def2-SVP", "variant": "", "template": "! PBE0 D4 def2-SVP Opt\n%maxcore 3000\n%pal nprocs 8 end\n\n!!##COORDS_SEC##!!\n"}]}
```

`calctype`, `method_label` and `variant` become folders, so no spaces in them. Recipes with the
same three share a folder: give the second one another `variant`.

## Common mistakes

- FREQ with another method than the OPT before it. The geometry is no minimum there, and the
  frequencies mean nothing. Take the recipes in pairs.
- Counting atoms from 1, or from a picture. Print `atoms`, or use the summary.
- A charge of 0 for an ion, or a charge that was not given and not mentioned.
- Adding the FREQ with `molecule.add_calc`: it would start from the unoptimized structure. Use
  `opt.derive`.
- One category for variants that differ only in constraints. They need one each, for example
  `category="angle%d" % angle`, or one molecule each.
- SMILES: macros read coordinates only. A list of SMILES goes in through Import files... on the
  Molecules tab, then Generate XYZ.
- Telling the user that the calculations are running. After Apply they are only planned.
