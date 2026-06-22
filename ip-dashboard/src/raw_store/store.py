"""
Immutable raw cache — verbatim API responses stored as JSON, partitioned by pull date.
Never mutated; transforms always read from raw and write to derived/.
"""

from __future__ import annotations
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from src.schema import RawRecord

_RAW_BASE = Path(__file__).parents[2] / "data" / "raw"
_DERIVED_BASE = Path(__file__).parents[2] / "data" / "derived"
_VINTAGE_BASE = Path(__file__).parents[2] / "data" / "vintage"


def _pull_dir(pull_date: datetime | None = None) -> Path:
    d = pull_date or datetime.now(timezone.utc)
    return _RAW_BASE / d.strftime("%Y-%m-%d")


def save_raw(record: RawRecord, pull_date: datetime | None = None) -> Path:
    """Write a RawRecord to the immutable raw store. Returns the file path."""
    pull_dir = _pull_dir(pull_date)
    pull_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{record.series_id}__{record.provenance.source}.json"
    path = pull_dir / filename

    with open(path, "w") as f:
        json.dump(record.to_dict(), f, indent=2, default=str)

    return path


def load_raw(
    series_id: str, source: str, pull_date: datetime | None = None
) -> RawRecord | None:
    """Load a cached RawRecord. Returns None if not found."""
    pull_dir = _pull_dir(pull_date)
    path = pull_dir / f"{series_id}__{source}.json"
    if not path.exists():
        return None

    with open(path) as f:
        data = json.load(f)

    from src.schema import Provenance
    from datetime import date

    prov_data = data["provenance"]
    provenance = Provenance(
        source=prov_data["source"],
        source_id=prov_data["source_id"],
        retrieval_timestamp_utc=datetime.fromisoformat(
            prov_data["retrieval_timestamp_utc"]
        ),
        release_date=(
            date.fromisoformat(prov_data["release_date"])
            if prov_data.get("release_date")
            else None
        ),
        reference_period=prov_data["reference_period"],
        units=prov_data["units"],
        transform_applied=prov_data["transform_applied"],
        raw_value=prov_data["raw_value"],
    )

    return RawRecord(
        series_id=data["series_id"],
        provenance=provenance,
        raw_payload=data["raw_payload"],
        fetch_params=data["fetch_params"],
    )


def save_derived(series_id: str, data: dict, pull_date: datetime | None = None) -> Path:
    """Write validated + transformed derived data."""
    d = pull_date or datetime.now(timezone.utc)
    derived_dir = _DERIVED_BASE / d.strftime("%Y-%m-%d")
    derived_dir.mkdir(parents=True, exist_ok=True)
    path = derived_dir / f"{series_id}.json"
    with open(path, "w") as f:
        json.dump(data, f, indent=2, default=str)
    return path


def save_vintage(series_id: str, period: str, value: float, provenance_dict: dict) -> Path:
    """Append-only vintage history — first-release values never overwritten."""
    vintage_dir = _VINTAGE_BASE / series_id
    vintage_dir.mkdir(parents=True, exist_ok=True)
    path = vintage_dir / "history.jsonl"
    entry = {
        "series_id": series_id,
        "reference_period": period,
        "value": value,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "provenance": provenance_dict,
    }
    with open(path, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")
    return path


def load_vintage_history(series_id: str) -> list[dict]:
    """Load all vintage entries for a series."""
    path = _VINTAGE_BASE / series_id / "history.jsonl"
    if not path.exists():
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]
