"""Bloomberg fetcher stub — requires blpapi / xbbg installed and terminal session."""

from __future__ import annotations
from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord


class BloombergFetcher(BaseFetcher):
    """
    Bloomberg Terminal fetcher via blpapi/xbbg.
    Requires an active Bloomberg terminal session and blpapi installed.
    Stub implementation — raises FetchError with actionable message if unavailable.
    """

    def __init__(self):
        self._available = self._check_availability()

    @property
    def provider_name(self) -> str:
        return "bloomberg"

    def _check_availability(self) -> bool:
        try:
            import blpapi  # noqa: F401
            return True
        except ImportError:
            return False

    def fetch(self, series_id: str, source_config: dict, **kwargs) -> list[RawRecord]:
        if not self._available:
            raise FetchError(
                "Bloomberg (blpapi) is not installed or not available in this environment. "
                "Install blpapi and ensure a Bloomberg terminal session is active."
            )

        ticker = source_config.get("ticker", "")
        if not ticker or ticker.startswith("TODO_VERIFY"):
            raise FetchError(
                f"Bloomberg ticker for '{series_id}' is '{ticker}' — "
                "verify and update series_registry.yaml before fetching."
            )

        # Full implementation would use blpapi BDP/BDH calls here.
        raise NotImplementedError(
            "Bloomberg fetcher full implementation pending terminal availability."
        )
