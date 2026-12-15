"""Source package of the noise-characterisation notebooks in ``notebooks/``.

Modules (notebooks import them as ``from uwbnoise import data, stats, ...``):

``data``     batches -> runs -> samples, condition labels, quality gates
``physics``  DS-TWR / DW3000 constants and per-sample timing quantities
``stats``    run-level (cluster) statistics, temporal structure, spectra, distribution families
``effects``  A/A noise floor and condition contrasts with proof
``models``   noise models, leave-one-batch-out scoreboard, generative sampler
``plots``    the figures shared by several notebooks
``phase``    first-path phase: bias from the phase histogram, locks between the receptions, live correction
``phase_plots``  the figures of notebook 03a
``design``   power analysis and randomised campaign schedules

Raw data is read-only: every derived quantity is a new column, ``raw_m`` is never modified.
"""

from __future__ import annotations

import warnings

import matplotlib.pyplot as plt
import pandas as pd


def setup_notebook() -> None:
    """Shared display defaults; call once at the top of every notebook."""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    pd.set_option("display.width", 200, "display.max_columns", 40, "display.max_colwidth", 60)
    plt.rcParams.update(
        {
            "figure.dpi": 100,
            "figure.figsize": (11, 3.6),
            "axes.grid": True,
            "grid.alpha": 0.25,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "legend.fontsize": 8,
        }
    )
