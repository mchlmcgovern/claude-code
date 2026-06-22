"""Web/direct-publisher fetcher for free official sources (ACC, TPU, IATA, etc.)."""

from __future__ import annotations
import io
import time
from datetime import datetime, date, timezone
from typing import Any

import requests

from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord, Provenance


_DEFAULT_TIMEOUT = 30
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0


class WebFetcher(BaseFetcher):
    """
    Fetches data directly from publisher websites / CSV endpoints.
    Each supported series has its own parse method.
    Scraped values get the strictest validation (flagged as 'scraped').
    """

    @property
    def provider_name(self) -> str:
        return "web"

    def fetch(self, series_id: str, source_config: dict, **kwargs) -> list[RawRecord]:
        url = source_config.get("url")
        if not url:
            raise FetchError(f"No URL in source_config for series '{series_id}'")

        parser = self._get_parser(series_id)
        retrieval_time = self.now_utc()
        raw_content = self._get_with_retry(url)

        observations = parser(raw_content)
        if not observations:
            raise FetchError(
                f"Web parser for '{series_id}' returned no observations from {url}"
            )

        provenance = Provenance(
            source=self.provider_name,
            source_id=url,
            retrieval_timestamp_utc=retrieval_time,
            release_date=None,
            reference_period=observations[-1][0] if observations else "unknown",
            units=source_config.get("units", "unknown"),
            transform_applied=["scraped"],
            raw_value=observations,
        )

        return [
            RawRecord(
                series_id=series_id,
                provenance=provenance,
                raw_payload={"url": url, "observations": observations},
                fetch_params={"url": url, "series_id": series_id},
            )
        ]

    def _get_with_retry(self, url: str) -> bytes:
        last_error: Exception | None = None
        headers = {"User-Agent": "IP-Dashboard/1.0 (research; contact: user)"}
        for attempt in range(_MAX_RETRIES):
            try:
                resp = requests.get(url, timeout=_DEFAULT_TIMEOUT, headers=headers)
                resp.raise_for_status()
                return resp.content
            except Exception as exc:
                last_error = exc
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_RETRY_BACKOFF * (2 ** attempt))
        raise FetchError(f"Web request to {url} failed after {_MAX_RETRIES} attempts: {last_error}")

    def _get_parser(self, series_id: str):
        parsers = {
            "trade_policy_uncertainty": self._parse_tpu_csv,
            "chemical_activity_barometer": self._parse_cab_web,
        }
        parser = parsers.get(series_id)
        if not parser:
            raise FetchError(
                f"No web parser implemented for series '{series_id}'. "
                "Add a parser in WebFetcher or use a different source."
            )
        return parser

    def _parse_tpu_csv(self, content: bytes) -> list[tuple[str, float]]:
        """
        Parse Trade Policy Uncertainty CSV from policyuncertainty.com.
        Expected columns: Year, Month, TPU (or similar).
        """
        import csv
        observations = []
        text = content.decode("utf-8", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            try:
                year = int(row.get("Year") or row.get("year") or 0)
                month = int(row.get("Month") or row.get("month") or 0)
                # Column names vary — try common variants
                value_str = (
                    row.get("TPU")
                    or row.get("tpu")
                    or row.get("Trade Policy Uncertainty")
                    or row.get("value")
                    or ""
                ).strip()
                if not year or not month or not value_str:
                    continue
                observations.append((f"{year:04d}-{month:02d}", float(value_str)))
            except (ValueError, KeyError):
                continue
        return observations

    def _parse_cab_web(self, content: bytes) -> list[tuple[str, float]]:
        """
        Parse Chemical Activity Barometer from ACC press release page.
        This is a best-effort HTML scrape — use Bloomberg as primary where available.
        Falls back to raising FetchError rather than guessing.
        """
        raise FetchError(
            "CAB web scraping requires a custom parser tuned to the ACC HTML structure. "
            "Use Bloomberg as primary source for this series. "
            "Implement _parse_cab_web once the ACC HTML format is confirmed."
        )
