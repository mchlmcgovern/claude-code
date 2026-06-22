"""
OECD public SDMX API fetcher — no API key required.
Used for: Business Confidence Indicators (proxy for Ifo-style data),
Composite Leading Indicators, and other OECD-published series.

OECD SDMX REST endpoint:
  https://sdmx.oecd.org/public/rest/data/{dataflow}/{key}?format=jsondata&startPeriod={start}

Key dataflows used:
  DF_BCI  — Business Confidence Indicator (monthly, by country)
  DF_CLI  — Composite Leading Indicator (monthly, by country)
"""

from __future__ import annotations
import logging
import time
from datetime import datetime, date, timezone
from typing import Any

import requests

from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord, Provenance

logger = logging.getLogger(__name__)

_OECD_BASE = "https://sdmx.oecd.org/public/rest/data"
_DEFAULT_TIMEOUT = 45
_MAX_RETRIES = 3
_RETRY_BACKOFF = 3.0

# Dataflow → (dataflow_id, measure, description)
_DATAFLOW_MAP = {
    "DF_BCI": ("OECD,DF_BCI,1.0", "BCCI", "Business Confidence Indicator"),
    "DF_CLI": ("OECD,DF_CLI,1.0", "CLI", "Composite Leading Indicator"),
    "DF_KEI": ("OECD,DF_KEI,1.0", None, "Key Economic Indicators"),
}

# ISO 3166-1 alpha-3 country codes used in OECD SDMX
_COUNTRY_CODES = {
    "germany": "DEU",
    "usa": "USA",
    "japan": "JPN",
    "uk": "GBR",
    "france": "FRA",
    "china": "CHN",
    "korea": "KOR",
    "oecd_total": "OECD",
}


class OECDFetcher(BaseFetcher):
    """
    Fetches monthly economic indicators from the OECD public SDMX API.
    No API key required. Returns data in OECD SDMX JSON format.
    """

    @property
    def provider_name(self) -> str:
        return "oecd"

    def fetch(
        self,
        series_id: str,
        source_config: dict,
        observation_start: str = "2000-01",
        **kwargs,
    ) -> list[RawRecord]:
        dataflow = source_config.get("dataflow")
        country = source_config.get("country", "DEU")
        measure = source_config.get("measure")

        if not dataflow:
            raise FetchError(f"No dataflow in source_config for OECD series '{series_id}'")

        dataflow_spec = _DATAFLOW_MAP.get(dataflow)
        if not dataflow_spec:
            raise FetchError(f"Unknown OECD dataflow '{dataflow}' for series '{series_id}'")

        dataflow_id, default_measure, description = dataflow_spec
        measure = measure or default_measure
        if not measure:
            raise FetchError(f"No measure specified for OECD dataflow '{dataflow}'")

        # OECD SDMX key format: {COUNTRY}.{MEASURE}.{FREQUENCY}
        key = f"{country}.{measure}.M"
        url = f"{_OECD_BASE}/{dataflow_id}/{key}"
        params = {
            "format": "jsondata",
            "startPeriod": observation_start,
        }

        retrieval_time = self.now_utc()
        raw_payload = self._get_with_retry(url, params)

        observations = self._extract_observations(raw_payload)
        if not observations:
            raise FetchError(
                f"OECD API returned no observations for {dataflow}/{country}/{measure}"
            )

        units = source_config.get("units", "index")
        latest_period = observations[-1][0] if observations else "unknown"

        provenance = Provenance(
            source=self.provider_name,
            source_id=f"{dataflow}/{country}/{measure}",
            retrieval_timestamp_utc=retrieval_time,
            release_date=None,
            reference_period=latest_period,
            units=units,
            transform_applied=[],
            raw_value=observations[-3:],
        )

        record = RawRecord(
            series_id=series_id,
            provenance=provenance,
            raw_payload={
                "dataflow": dataflow,
                "country": country,
                "measure": measure,
                "description": description,
                "observations": observations,
                "source": "OECD SDMX API",
                "url": url,
            },
            fetch_params={"url": url, **params},
        )
        return [record]

    def parse_observations(
        self, record: RawRecord
    ) -> list[tuple[str, float | None]]:
        return [
            (period, float(val) if val is not None else None)
            for period, val in record.raw_payload.get("observations", [])
        ]

    def _extract_observations(self, payload: dict) -> list[tuple[str, float | None]]:
        """Parse OECD SDMX JSON format into (period, value) pairs."""
        try:
            structure = payload.get("data", {}).get("structure", {})
            dimensions = structure.get("dimensions", {}).get("observation", [])
            time_dim = next((d for d in dimensions if d.get("id") == "TIME_PERIOD"), None)
            if not time_dim:
                raise FetchError("No TIME_PERIOD dimension in OECD response")

            time_values = [v["id"] for v in time_dim.get("values", [])]

            datasets = payload.get("data", {}).get("dataSets", [])
            if not datasets:
                raise FetchError("No dataSets in OECD response")

            obs_data = datasets[0].get("series", {})
            if not obs_data:
                raise FetchError("No series data in OECD response")

            # Take the first (and usually only) series key
            series_key = next(iter(obs_data))
            obs_map = obs_data[series_key].get("observations", {})

            observations = []
            for idx_str, vals in sorted(obs_map.items(), key=lambda x: int(x[0])):
                idx = int(idx_str)
                if idx >= len(time_values):
                    continue
                period = time_values[idx]
                # OECD uses None for missing
                raw_val = vals[0] if vals else None
                observations.append((period, float(raw_val) if raw_val is not None else None))

            return observations
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(f"Failed to parse OECD SDMX response: {exc}")

    def _get_with_retry(self, url: str, params: dict) -> dict:
        last_error: Exception | None = None
        headers = {"Accept": "application/json"}
        for attempt in range(_MAX_RETRIES):
            try:
                resp = requests.get(url, params=params, timeout=_DEFAULT_TIMEOUT, headers=headers)
                if resp.status_code == 404:
                    raise FetchError(f"OECD series not found (404): {url}")
                resp.raise_for_status()
                return resp.json()
            except FetchError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_RETRY_BACKOFF * (2 ** attempt))
        raise FetchError(
            f"OECD API request failed after {_MAX_RETRIES} attempts: {last_error}"
        )
