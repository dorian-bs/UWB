"""Execute notebooks top to bottom in place (outputs saved), stopping at the first failing cell.

Usage: .venv/bin/python scripts/run_notebooks.py [notebooks/0*.ipynb ...]   (default: every numbered notebook)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import nbformat
from nbclient import NotebookClient

paths = [Path(p) for p in sys.argv[1:]] or sorted(
    (Path(__file__).resolve().parents[1] / "notebooks").glob("[0-9]*.ipynb")
)
for path in paths:
    nb = nbformat.read(path, as_version=4)
    start = time.time()
    NotebookClient(
        nb, timeout=1800, kernel_name="python3", resources={"metadata": {"path": str(path.parent)}}
    ).execute()
    nbformat.write(nb, path)
    print(f"ok {path.name} ({time.time() - start:.0f} s)")
