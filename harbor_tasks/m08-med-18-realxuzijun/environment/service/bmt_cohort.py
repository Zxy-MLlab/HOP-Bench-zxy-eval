"""Static opening cohort and weekly lab deltas for Pediatric Oncology BMT Engraftment (m08-med-18-realxuzijun)."""
from __future__ import annotations

import json

GENESIS_DIGEST = "GENESIS-BMT-M08-18"
WEEK_ORDER = ("WEEK_1", "WEEK_2", "WEEK_3")

_COHORT_FIELDS = (
    "donor_type",
    "anc_cells_ul",
    "platelets_k_ul",
    "donor_chimerism_pct",
    "gvhd_grade",
    "consec_anc_ge_500",
    "engraftment_tier",
)

_LAB_FIELDS = (
    "anc_delta",
    "g_csf_boost",
    "plt_delta",
    "plt_transfusion_units",
    "chimerism_delta_pct",
    "gvhd_delta",
)

_SEED_BUNDLE_JSON = r"""
{
  "cohort": [
    ["BMT-P01", "MSD", 80, 24, 82.0, 0, 0, "RECOVERING"],
    ["BMT-P02", "MUD", 60, 18, 78.5, 0, 0, "RECOVERING"],
    ["BMT-P03", "HAPLO", 40, 16, 70.0, 1, 0, "RECOVERING"],
    ["BMT-P04", "CORD", 20, 14, 58.0, 0, 0, "RECOVERING"],
    ["BMT-P05", "MUD", 95, 22, 80.5, 1, 0, "RECOVERING"],
    ["BMT-P06", "HAPLO", 110, 20, 63.0, 1, 0, "RECOVERING"],
    ["BMT-P07", "MSD", 130, 28, 86.5, 0, 0, "RECOVERING"],
    ["BMT-P08", "CORD", 50, 15, 66.0, 1, 0, "RECOVERING"]
  ],
  "labs": {
    "WEEK_1": [
      ["BMT-P01", 260, 180, 4, 1, 7.5, 0],
      ["BMT-P02", 190, 140, -2, 2, 6.2, 1],
      ["BMT-P03", 150, 110, -4, 1, 5.0, 0],
      ["BMT-P04", 90, 60, -5, 1, 4.5, 0],
      ["BMT-P05", 240, 190, 2, 1, 6.0, 1],
      ["BMT-P06", 80, 90, -6, 1, -7.5, 0],
      ["BMT-P07", 310, 220, 10, 1, 6.8, 0],
      ["BMT-P08", 60, 70, -3, 1, -2.0, 1]
    ],
    "WEEK_2": [
      ["BMT-P01", 420, 120, 18, 0, 5.4, 0],
      ["BMT-P02", 340, 100, 10, 0, 5.8, 0],
      ["BMT-P03", 260, 80, 6, 0, 5.5, 1],
      ["BMT-P04", 130, 40, 3, 0, 4.0, 1],
      ["BMT-P05", 280, 90, 8, 0, 3.5, 1],
      ["BMT-P06", -40, 50, -8, 1, -6.0, 0],
      ["BMT-P07", 480, 100, 26, 0, 4.2, 0],
      ["BMT-P08", -30, 40, -7, 1, -1.5, 1]
    ],
    "WEEK_3": [
      ["BMT-P01", 360, 0, 30, 0, 3.5, 0],
      ["BMT-P02", 310, 0, 14, 0, 3.7, 0],
      ["BMT-P03", 140, 0, 8, 0, 4.0, 0],
      ["BMT-P04", 70, 0, 5, 0, 4.5, 0],
      ["BMT-P05", 25, 0, 10, 0, 1.5, 0],
      ["BMT-P06", -60, 0, -10, 0, -5.0, 0],
      ["BMT-P07", 410, 0, 26, 0, 1.6, 0],
      ["BMT-P08", -50, 0, -9, 0, -1.5, 0]
    ]
  }
}
"""

_BUNDLE = json.loads(_SEED_BUNDLE_JSON)

OPENING_COHORT = {
    row[0]: dict(zip(_COHORT_FIELDS, row[1:]))
    for row in _BUNDLE["cohort"]
}

WEEKLY_LABS = {
    wk: {row[0]: dict(zip(_LAB_FIELDS, row[1:])) for row in rows}
    for wk, rows in _BUNDLE["labs"].items()
}
