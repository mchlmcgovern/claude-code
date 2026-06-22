"""FRED API fetcher — official US statistical data, free, primary source for US series."""

from __future__ import annotations
import os
import time
from datetime import datetime, date, timezone
from typing import Any

import requests

from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord, Provenance


FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"
_DEFAULT_TIMEOUT = 30
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0  # seconds


class FREDFetcher(BaseFetcher):
    """
    Fetches time series from FRED (Federal Reserve Bank of St. Louis).
    Requires env var FRED_API_KEY or explicit api_key parameter.
    Returns one RawRecord per fetch call containing the full observation list.
    """

    def __init__(self, api_key: str | None = None):
        self._api_key = api_key or os.environ.get("FRED_API_KEY")
        if not self._api_key:
            raise FetchError(
                "FRED API key not found. Set FRED_API_KEY env var or pass api_key."
            )

    @property
    def provider_name(self) -> str:
        return "fred"

    def fetch(
        self,
        series_id: str,
        source_config: dict,
        observation_start: str = "2000-01-01",
        observation_end: str | None = None,
        **kwargs,
    ) -> list[RawRecord]:
        fred_id = source_config.get("id")
        if not fred_id:
            raise FetchError(f"No FRED id in source_config for series '{series_id}'")
        if fred_id.startswith("TODO_VERIFY"):
            raise FetchError(
                f"FRED id for '{series_id}' is TODO_VERIFY — cannot fetch without a verified ticker"
            )

        params: dict[str, Any] = {
            "series_id": fred_id,
            "api_key": self._api_key,
            "file_type": "json",
            "observation_start": observation_start,
            "sort_order": "asc",
        }
        if observation_end:
            params["observation_end"] = observation_end

        fetch_params = {k: v for k, v in params.items() if k != "api_key"}
        retrieval_time = self.now_utc()

        raw_payload = self._get_with_retry(FRED_BASE, params)

        observations = raw_payload.get("observations", [])
        if not observations:
            raise FetchError(
                f"FRED returned no observations for series_id='{fred_id}'"
            )

        units = source_config.get("units", "unknown")

        provenance = Provenance(
            source=self.provider_name,
            source_id=fred_id,
            retrieval_timestamp_utc=retrieval_time,
            release_date=None,  # FRED doesn't expose original release date in obs endpoint
            reference_period=observations[-1]["date"] if observations else "unknown",
            units=units,
            transform_applied=[],
            raw_value=observations,
        )

        record = RawRecord(
            series_id=series_id,
            provenance=provenance,
            raw_payload=raw_payload,
            fetch_params=fetch_params,
        )
        return [record]

    def _get_with_retry(self, url: str, params: dict) -> dict:
        last_error: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            try:
                resp = requests.get(url, params=params, timeout=_DEFAULT_TIMEOUT)
                resp.raise_for_status()
                data = resp.json()
                if "error_code" in data:
                    raise FetchError(
                        f"FRED API error {data['error_code']}: {data.get('error_message', '')}"
                    )
                return data
            except FetchError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_RETRY_BACKOFF * (2 ** attempt))

        raise FetchError(
            f"FRED request failed after {_MAX_RETRIES} attempts: {last_error}"
        )

    def parse_observations(
        self, record: RawRecord
    ) -> list[tuple[str, float | None]]:
        """
        Extract (date_str, value) pairs from a RawRecord.
        FRED uses '.' for missing values — these become None, not 0 or estimated.
        """
        observations = record.raw_payload.get("observations", [])
        results = []
        for obs in observations:
            raw_val = obs.get("value", ".")
            if raw_val == "." or raw_val is None:
                results.append((obs["date"], None))
            else:
                try:
                    results.append((obs["date"], float(raw_val)))
                except (ValueError, TypeError):
                    results.append((obs["date"], None))
        return results
