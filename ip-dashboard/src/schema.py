"""Core provenance and record schemas — every datum carries full lineage."""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import datetime, date
from enum import Enum
from typing import Any, Optional


class SeriesStatus(str, Enum):
    OK = "OK"
    STALE = "STALE"
    SUSPECT = "SUSPECT"
    DISCREPANCY = "DISCREPANCY"
    UNAVAILABLE = "UNAVAILABLE"


class DataProvider(str, Enum):
    FRED = "fred"
    BLOOMBERG = "bloomberg"
    LSEG = "lseg"
    WEB = "web"
    COMPUTED = "computed"


@dataclass
class Provenance:
    source: str                      # e.g. "fred", "bloomberg", "web"
    source_id: str                   # ticker / FRED series id / URL
    retrieval_timestamp_utc: datetime
    release_date: Optional[date]     # when the issuer published it
    reference_period: str            # e.g. "2024-05" (the period the value describes)
    units: str
    transform_applied: list[str]     # ordered list of transforms
    raw_value: Any                   # the untransformed value


@dataclass
class RawRecord:
    """Immutable record from a single fetch — never mutated after creation."""
    series_id: str
    provenance: Provenance
    raw_payload: Any                 # verbatim API/HTTP response payload
    fetch_params: dict               # request params for reproducibility

    def to_dict(self) -> dict:
        d = asdict(self)
        d["provenance"]["retrieval_timestamp_utc"] = (
            self.provenance.retrieval_timestamp_utc.isoformat()
        )
        if self.provenance.release_date:
            d["provenance"]["release_date"] = self.provenance.release_date.isoformat()
        return d


@dataclass
class ValidatedPoint:
    """A single time-series observation that passed validation."""
    series_id: str
    reference_period: str           # YYYY-MM or YYYY-MM-DD
    value: float
    status: SeriesStatus
    status_reason: Optional[str]
    provenance: Provenance
    cross_source_value: Optional[float] = None   # second source for comparison
    cross_source_provenance: Optional[Provenance] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        d["provenance"]["retrieval_timestamp_utc"] = (
            self.provenance.retrieval_timestamp_utc.isoformat()
        )
        if self.provenance.release_date:
            d["provenance"]["release_date"] = self.provenance.release_date.isoformat()
        return d


@dataclass
class SeriesValidationResult:
    """Validation outcome for one series in one run."""
    series_id: str
    status: SeriesStatus
    reason: Optional[str]
    points: list[ValidatedPoint] = field(default_factory=list)
    discrepancy_detail: Optional[str] = None
