"""Orcastrator — composer for ORCA quantum chemistry calculations on SLURM clusters.

Designed to run on the Lido login node and be shown on your own desktop over
a remote desktop (ThinLinc) or X11 forwarding; it also runs on a plain PC.

Called "ORCA Workbench" up to 1.6.0. The import package (`orca_workbench`),
the command (`orca-workbench`) and the PyPI distribution keep that name (a
settled decision); only the name a person reads changed. APP_NAME is that name.
"""

__version__ = "1.7.0"

APP_NAME = "Orcastrator"
FORMER_NAME = "ORCA Workbench"
