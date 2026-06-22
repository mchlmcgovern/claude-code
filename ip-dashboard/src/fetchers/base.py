"""Abstract base class for all data fetchers."""

from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from src.schema import RawRecord, Provenance


class FetchError(Exception):
    """Raised when a fetch cannot be completed; never silently swallowed."""


class BaseFetcher(ABC):
    """All fetchers return RawRecord objects — provenance-complete, immutable."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        ...

    @abstractmethod
    def fetch(self, series_id: str, source_config: dict, **kwargs) -> list[RawRecord]:
        """
        Fetch a time series. Returns a list of RawRecords (one per observation
        or one containing the full payload — fetcher decides granularity).
        Raises FetchError on any failure; never returns partial/fabricated data.
        """

    @staticmethod
    def now_utc() -> datetime:
        return datetime.now(timezone.utc)

    def _make_provenance(
        self,
        source_id: str,
        units: str,
        raw_value: Any,
        reference_period: str,
        release_date=None,
        transforms: list[str] | None = None,
    ) -> Provenance:
        return Provenance(
            source=self.provider_name,
            source_id=source_id,
            retrieval_timestamp_utc=self.now_utc(),
            release_date=release_date,
            reference_period=reference_period,
            units=units,
            transform_applied=transforms or [],
            raw_value=raw_value,
        )
