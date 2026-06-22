"""
Web/direct-publisher fetcher for free official sources.
Parsers implemented where the data format is stable and parseable.
Complex or unstable scrapes fail with an explicit, actionable FetchError.
"""

from __future__ import annotations
import csv
import io
import logging
import re
import time
from datetime import datetime, date, timezone
from typing import Any

import requests

from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord, Provenance

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0

# ACC publishes a stable Excel/CSV at a known URL pattern; update when they restructure
_ACC_CSV_URL = "https://www.americanchemistry.com/content/download/cab-data"
_ACC_XLSX_URL = "https://www.americanchemistry.com/chemistry-in-america/data-industry-statistics/chemical-activity-barometer"

# Fastenal publishes a clean HTML table of monthly sales
_FASTENAL_URL = "https://investor.fastenal.com/financial-information/monthly-sales"

# Taiwan MOEA publishes an Excel file (URL stable by fiscal year)
_TAIWAN_MOEA_URL = "https://www.moea.gov.tw/Mns/dos_e/content/wHandMenuFile.ashx?menu_id=6720"

# Korea Customs publishes 20-day export data; no stable machine-readable URL
_KOREA_CUSTOMS_NOTE = (
    "Korea 20-day customs export data has no stable free API. "
    "Data is published on ~21st of each month at customs.go.kr. "
    "Consider using OECD trade data or manually sourcing the CSV."
)

# SEMI does not publish book-to-bill in machine-readable form without membership
_SEMI_NOTE = (
    "SEMI book-to-bill data requires SEMI membership or licensed data feed. "
    "No stable free machine-readable source is available. Series marked UNAVAILABLE."
)

# AMT publishes USMTO as a monthly PDF/Excel; no stable API
_AMT_NOTE = (
    "US Machine Tool Orders (AMT/USMTO) are published as PDF/Excel reports. "
    "No free machine-readable API. "
    "Manual download from amtonline.org; implement parser once download URL is confirmed."
)

# JMTBA (Japan) and VDMA (Germany) similar situation
_JMTBA_NOTE = (
    "Japan Machine Tool Orders (JMTBA) require parsing the JMTBA press release Excel. "
    "No stable free API. Implement parser once download format is confirmed."
)

_VDMA_NOTE = (
    "German Machine Tool Orders (VDMA) require parsing the VDMA members-area data. "
    "No free machine-readable API."
)

_AIA_NOTE = (
    "AIA Architecture Billings Index is published via press release. "
    "No stable free machine-readable API. "
    "Contact ABI@aia.org for data access."
)

_CASS_NOTE = (
    "Cass Freight Index is published as a PDF. No stable free machine-readable source. "
    "The Cass report at cassinfo.com must be parsed from PDF or screen-read."
)

_IATA_NOTE = (
    "IATA RPK data is published monthly as a PDF press release. "
    "No free machine-readable API without IATA data subscription."
)

_BOSSARD_NOTE = (
    "Bossard book-to-bill is published quarterly in their interim/annual reports. "
    "Parse from investor.bossard.com when IR page HTML is confirmed."
)

_JAPAN_MACHINERY_NOTE = (
    "Japan Core Machinery Orders are published by the Cabinet Office of Japan. "
    "An Excel download is available at https://www.esri.cao.go.jp/en/stat/juchu/juchu-e.html "
    "Implement parser once file format is confirmed."
)


class WebFetcher(BaseFetcher):
    """
    Fetches data directly from publisher websites / CSV endpoints.
    Each supported series has its own parser method.
    Stubs fail with clear, actionable FetchErrors — never silently return empty.
    """

    @property
    def provider_name(self) -> str:
        return "web"

    def fetch(self, series_id: str, source_config: dict, **kwargs) -> list[RawRecord]:
        url = source_config.get("url", "")
        parser = self._get_parser(series_id)
        retrieval_time = self.now_utc()

        raw_content = self._get_with_retry(url) if url else b""
        observations = parser(raw_content, source_config)

        if not observations:
            raise FetchError(
                f"Web parser for '{series_id}' returned no observations from {url or '(no url)'}"
            )

        units = source_config.get("units", "unknown")
        latest_period = observations[-1][0] if observations else "unknown"

        provenance = Provenance(
            source=self.provider_name,
            source_id=url or series_id,
            retrieval_timestamp_utc=retrieval_time,
            release_date=None,
            reference_period=latest_period,
            units=units,
            transform_applied=["scraped"],
            raw_value=observations[-3:],
        )

        return [
            RawRecord(
                series_id=series_id,
                provenance=provenance,
                raw_payload={"url": url, "observations": observations},
                fetch_params={"url": url, "series_id": series_id},
            )
        ]

    def parse_observations(
        self, record: RawRecord
    ) -> list[tuple[str, float | None]]:
        return [
            (period, float(val) if val is not None else None)
            for period, val in record.raw_payload.get("observations", [])
        ]

    # ── Parser dispatch ───────────────────────────────────────────────────

    def _get_parser(self, series_id: str):
        parsers = {
            "trade_policy_uncertainty": self._parse_tpu_csv,
            "chemical_activity_barometer": self._parse_cab,
            "fastenal_daily_sales": self._parse_fastenal,
            "taiwan_export_orders": self._parse_taiwan_moea,
            # Stubs for series with no stable free machine-readable source
            "korea_20day_exports": self._stub(_KOREA_CUSTOMS_NOTE),
            "semi_book_to_bill": self._stub(_SEMI_NOTE),
            "machine_tool_orders_us": self._stub(_AMT_NOTE),
            "machine_tool_orders_japan": self._stub(_JMTBA_NOTE),
            "machine_tool_orders_germany": self._stub(_VDMA_NOTE),
            "aia_architecture_billings": self._stub(_AIA_NOTE),
            "cass_freight_shipments": self._stub(_CASS_NOTE),
            "iata_rpks": self._stub(_IATA_NOTE),
            "bossard_book_to_bill": self._stub(_BOSSARD_NOTE),
            "japan_core_machinery_orders": self._stub(_JAPAN_MACHINERY_NOTE),
            "us_auto_inventory_days_supply": self._stub(
                "US Auto Dealer Days Supply from Wards Automotive requires a subscription. "
                "No free API available."
            ),
        }
        parser = parsers.get(series_id)
        if not parser:
            raise FetchError(
                f"No web parser implemented for series '{series_id}'. "
                "Add a parser in WebFetcher or use a different source provider."
            )
        return parser

    @staticmethod
    def _stub(message: str):
        """Return a parser function that always raises with the given message."""
        def _parser(content: bytes, config: dict) -> list:
            raise FetchError(message)
        return _parser

    # ── Implemented parsers ───────────────────────────────────────────────

    def _parse_tpu_csv(self, content: bytes, config: dict) -> list[tuple[str, float]]:
        """
        Parse Trade Policy Uncertainty CSV from policyuncertainty.com.
        The site publishes a downloadable CSV with Year, Month, TPU columns.
        """
        observations = []
        text = content.decode("utf-8", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            try:
                year = int(
                    row.get("Year") or row.get("year") or row.get("YEAR") or 0
                )
                month = int(
                    row.get("Month") or row.get("month") or row.get("MONTH") or 0
                )
                # Column name varies across versions of the CSV
                value_str = (
                    row.get("Trade Policy Uncertainty")
                    or row.get("TPU")
                    or row.get("tpu")
                    or row.get("US_TPU")
                    or row.get("value")
                    or ""
                ).strip()
                if not year or not month or not value_str:
                    continue
                observations.append((f"{year:04d}-{month:02d}", float(value_str)))
            except (ValueError, KeyError):
                continue
        return observations

    def _parse_cab(self, content: bytes, config: dict) -> list[tuple[str, float]]:
        """
        Parse the ACC Chemical Activity Barometer.
        ACC publishes a monthly Excel file. This parser handles the CSV export of that file.
        Expected columns: Date (or Month/Year), CAB (or CABIndex, ChemicalActivityBarometer).

        If ACC changes their format, update the column-name list below.
        Never guess — raise clearly if format is unrecognised.
        """
        if not content:
            raise FetchError(
                "ACC CAB: empty response. Check the URL in series_registry.yaml. "
                "The ACC CAB Excel is available at their website; "
                "download and re-host as a CSV for stable machine-readable access."
            )

        text = content.decode("utf-8", errors="replace")

        # Try CSV parsing first
        observations = []
        try:
            reader = csv.DictReader(io.StringIO(text))
            headers = reader.fieldnames or []
            # Find date column and value column
            date_col = next(
                (h for h in headers if any(k in h.lower() for k in ["date", "month", "period"])),
                None,
            )
            value_col = next(
                (h for h in headers if any(k in h.lower() for k in ["cab", "chemical", "barometer", "index"])),
                None,
            )
            if not date_col or not value_col:
                raise ValueError(f"Unrecognised ACC CAB CSV columns: {headers}")

            for row in reader:
                try:
                    raw_date = row[date_col].strip()
                    raw_val = row[value_col].strip()
                    if not raw_date or not raw_val:
                        continue
                    period = _parse_date_to_period(raw_date)
                    observations.append((period, float(raw_val)))
                except (ValueError, KeyError):
                    continue
        except Exception as exc:
            raise FetchError(
                f"ACC CAB parser failed: {exc}. "
                "Verify the URL returns a parseable CSV. "
                "If ACC has restructured their site, update the URL and column list in WebFetcher._parse_cab."
            )

        if not observations:
            raise FetchError(
                "ACC CAB: CSV parsed but no observations extracted. "
                "Check column names — expected date + CAB value columns."
            )
        return observations

    def _parse_fastenal(self, content: bytes, config: dict) -> list[tuple[str, float]]:
        """
        Parse Fastenal monthly daily sales from their investor relations page.
        Fastenal publishes a table with Month, Daily Sales Rate (USD millions), YoY%.
        This parser extracts the daily sales rate.
        """
        if not content:
            raise FetchError(
                "Fastenal: empty response from investor page. "
                "Check URL: https://investor.fastenal.com/financial-information/monthly-sales"
            )

        text = content.decode("utf-8", errors="replace")

        # Parse HTML table — look for rows with month names and numeric values
        # Pattern: month-year label and dollar figures
        observations = []
        month_pattern = re.compile(
            r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
            r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
            r"[\s,\-]+(\d{4})",
            re.IGNORECASE,
        )
        # Match dollar amounts like $1.9, $19.3, $193.0 (millions)
        amount_pattern = re.compile(r"\$\s*([\d,]+\.?\d*)")

        lines = text.split("\n")
        for line in lines:
            date_match = month_pattern.search(line)
            amount_match = amount_pattern.search(line)
            if date_match and amount_match:
                try:
                    month_str = date_match.group(1)[:3].capitalize()
                    year_str = date_match.group(2)
                    amount = float(amount_match.group(1).replace(",", ""))
                    period = _month_abbr_to_period(month_str, int(year_str))
                    if period:
                        observations.append((period, amount))
                except (ValueError, AttributeError):
                    continue

        if not observations:
            raise FetchError(
                "Fastenal parser: no observations extracted from investor page. "
                "The page format may have changed — update _parse_fastenal in WebFetcher. "
                "URL: https://investor.fastenal.com/financial-information/monthly-sales"
            )

        # Deduplicate and sort
        seen = set()
        result = []
        for period, val in sorted(observations):
            if period not in seen:
                seen.add(period)
                result.append((period, val))
        return result

    def _parse_taiwan_moea(self, content: bytes, config: dict) -> list[tuple[str, float]]:
        """
        Parse Taiwan Export Orders from the MOEA website.
        MOEA publishes monthly totals in a downloadable Excel/HTML table.
        Total export orders in USD millions.
        """
        raise FetchError(
            "Taiwan Export Orders: MOEA Excel parser not yet implemented. "
            "The MOEA publishes monthly data at: "
            "https://www.moea.gov.tw/Mns/dos_e/content/ContentLink.aspx?menu_id=6720 "
            "Download the Excel file, confirm column structure, then implement "
            "_parse_taiwan_moea in WebFetcher."
        )

    # ── HTTP helper ───────────────────────────────────────────────────────

    def _get_with_retry(self, url: str) -> bytes:
        last_error: Exception | None = None
        headers = {
            "User-Agent": (
                "IP-Dashboard/1.0 (research data collection; "
                "contact maintainer for questions)"
            )
        }
        for attempt in range(_MAX_RETRIES):
            try:
                resp = requests.get(url, timeout=_DEFAULT_TIMEOUT, headers=headers)
                resp.raise_for_status()
                return resp.content
            except Exception as exc:
                last_error = exc
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(_RETRY_BACKOFF * (2 ** attempt))
        raise FetchError(
            f"Web request to '{url}' failed after {_MAX_RETRIES} attempts: {last_error}"
        )


# ── Utility functions ─────────────────────────────────────────────────────────

_MONTH_ABBR = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}


def _month_abbr_to_period(abbr: str, year: int) -> str | None:
    month_num = _MONTH_ABBR.get(abbr.lower()[:3])
    if not month_num:
        return None
    return f"{year:04d}-{month_num}"


def _parse_date_to_period(date_str: str) -> str:
    """Convert various date string formats to YYYY-MM."""
    date_str = date_str.strip()
    # Try common formats
    for fmt in ("%Y-%m-%d", "%Y-%m", "%m/%d/%Y", "%m/%Y", "%B %Y", "%b %Y", "%b-%Y"):
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.strftime("%Y-%m")
        except ValueError:
            continue
    raise ValueError(f"Cannot parse date string: '{date_str}'")
