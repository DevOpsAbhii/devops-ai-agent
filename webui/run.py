"""Launcher for the devopsiq web UI from a repository checkout.

Two import roots are needed when running from a checkout:
- ``webui/`` (this directory) so the ``webui`` package resolves — the
  project folder and the package share the name, which is why a bare
  ``uvicorn webui.server:app`` fails from the repo root;
- the repository root, where the ``agent`` / ``tools`` / ``main``
  modules live (for pip-installed users these come from site-packages
  instead, and the extra path entry is simply harmless).

Usage:

    .venv/bin/python webui/run.py        # from the repository root

Installed users get the same thing via the ``devopsiq-web`` console
script instead.
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent))

from webui.server import main  # noqa: E402

if __name__ == "__main__":
    main()
