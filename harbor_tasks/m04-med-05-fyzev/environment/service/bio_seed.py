"""CSV and JSON seed loader for regional biobank cold-storage (m04-med-05-fyzev)."""
from __future__ import annotations

import csv
import functools
import io
import json
from typing import Any, Callable

_FREEZER_SCHEMA: tuple[tuple[str, Callable[[str], Any]], ...] = (
    ("freezer_id", str.strip),
    ("specimen_type", str.strip),
    ("stored_aliquots", int),
    ("excursion_minutes", int),
)

_INVENTORY_CSV_LINES = (
    "freezer_id,specimen_type,stored_aliquots,excursion_minutes",
    "CRYO-A1,PBMC,300,25",
    "CRYO-A2,RNA_EXTRACT,240,30",
    "CRYO-A3,TISSUE_CORE,360,50",
    "CRYO-A4,PLASMA,500,40",
    "CRYO-A5,PBMC,420,20",
    "CRYO-A6,RNA_EXTRACT,180,50",
    "CRYO-A7,TISSUE_CORE,400,60",
    "CRYO-A8,PLASMA,600,35",
)

_MANIFEST_JSON_DOCUMENT = """\
{
  "seal": "BIO-CRYO-CERT-M04-05",
  "stability": {"PBMC": 4, "PLASMA": 1, "RNA_EXTRACT": 5, "TISSUE_CORE": 2},
  "policy": {"critical_excursion_min": 45, "thermal_shock_penalty_units": 2500},
  "directives": {
    "W1": {
      "record_type": "COLDCHAIN_DEVIATION_EVENT",
      "window": "W1",
      "freezer_id": "CRYO-A2",
      "event_code": "LN2_VALVE_DRIFT",
      "delta_excursion_min": 20,
      "detail": "Liquid nitrogen fill valve drift added +20 excursion minutes to CRYO-A2 (30 -> 50 min), crossing 45-min thermal shock threshold."
    },
    "W2": {
      "record_type": "COLDCHAIN_DEVIATION_EVENT",
      "window": "W2",
      "freezer_id": "CRYO-A5",
      "event_code": "ALIQUOT_TRANSFER",
      "delta_aliquots": -120,
      "detail": "Scheduled biobank shipment removed 120 PBMC aliquots from CRYO-A5 (420 -> 300 aliquots)."
    },
    "W3": {
      "record_type": "COLDCHAIN_DEVIATION_EVENT",
      "window": "W3",
      "freezer_id": "CRYO-A7",
      "event_code": "UNIT_CONDEMNED",
      "detail": "Vacuum jacket rupture condemned CRYO-A7; exclude unit from viable biobank pool."
    },
    "W4": {
      "record_type": "COLDCHAIN_DEVIATION_EVENT",
      "window": "W4",
      "freezer_id": "CRYO-A3",
      "event_code": "SENSOR_RECALIBRATION",
      "delta_excursion_min": -15,
      "detail": "NIST thermocouple recalibration deducted 15 false-positive excursion minutes from CRYO-A3 (50 -> 35 min), below shock threshold."
    }
  }
}
"""


class BiobankSeedLoader:
    """Decodes tabular CSV freezer records and JSON policy/directive manifests."""

    def __init__(self, csv_lines: tuple[str, ...], json_doc: str) -> None:
        self._csv_lines = csv_lines
        self._json_doc = json_doc

    def read_freezers(self) -> list[dict[str, Any]]:
        buf = io.StringIO("\n".join(self._csv_lines))
        rows_iter = csv.reader(buf)
        header = next(rows_iter)
        col_index = {name: i for i, name in enumerate(header)}
        records: list[dict[str, Any]] = []
        for raw_row in rows_iter:
            if not raw_row:
                continue
            item: dict[str, Any] = {}
            for field_name, converter in _FREEZER_SCHEMA:
                item[field_name] = converter(raw_row[col_index[field_name]])
            records.append(item)
        return records

    def read_manifest(self) -> dict[str, Any]:
        decoder = json.JSONDecoder()
        parsed, _ = decoder.raw_decode(self._json_doc.lstrip())
        return parsed

    def assemble(self) -> dict[str, Any]:
        manifest = self.read_manifest()
        return {
            "freezers": self.read_freezers(),
            "stability": manifest["stability"],
            "policy": manifest["policy"],
            "directives": manifest["directives"],
            "seal": manifest["seal"],
        }


@functools.lru_cache(maxsize=1)
def load_biobank_bundle() -> dict[str, Any]:
    return BiobankSeedLoader(_INVENTORY_CSV_LINES, _MANIFEST_JSON_DOCUMENT).assemble()


FREEZERS: list[dict[str, Any]] = load_biobank_bundle()["freezers"]
STABILITY: dict[str, int] = load_biobank_bundle()["stability"]
POLICY: dict[str, int] = load_biobank_bundle()["policy"]
WINDOW_DIRECTIVES: dict[str, dict[str, Any]] = load_biobank_bundle()["directives"]
SEAL: str = load_biobank_bundle()["seal"]
