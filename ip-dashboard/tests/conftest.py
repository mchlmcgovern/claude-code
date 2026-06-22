"""
Shared pytest fixtures and helpers.
Network connectivity checks: skip integration tests gracefully when the
execution environment blocks external API access.
"""

import pytest
import requests


def _host_reachable(host: str) -> bool:
    """Return True if the host is accessible (not blocked by egress proxy)."""
    try:
        r = requests.get(f"https://{host}", timeout=8)
        # Egress proxy returns a distinctive 403 body when host is blocked
        if "not in allowlist" in r.text or "network egress" in r.text.lower():
            return False
        return True
    except Exception:
        return False


# Evaluated once per session
_FRED_REACHABLE = None
_YAHOO_REACHABLE = None
_OECD_REACHABLE = None


def fred_available() -> bool:
    global _FRED_REACHABLE
    if _FRED_REACHABLE is None:
        import os
        if not os.environ.get("FRED_API_KEY"):
            _FRED_REACHABLE = False
        else:
            _FRED_REACHABLE = _host_reachable("api.stlouisfed.org")
    return _FRED_REACHABLE


def yahoo_available() -> bool:
    global _YAHOO_REACHABLE
    if _YAHOO_REACHABLE is None:
        _YAHOO_REACHABLE = _host_reachable("query1.finance.yahoo.com")
    return _YAHOO_REACHABLE


def oecd_available() -> bool:
    global _OECD_REACHABLE
    if _OECD_REACHABLE is None:
        _OECD_REACHABLE = _host_reachable("sdmx.oecd.org")
    return _OECD_REACHABLE


# Pytest markers used by integration test files
requires_fred = pytest.mark.skipif(
    not fred_available(),
    reason="FRED API key not set or api.stlouisfed.org not reachable",
)

requires_yahoo = pytest.mark.skipif(
    not yahoo_available(),
    reason="Yahoo Finance not reachable (query1.finance.yahoo.com blocked by egress policy)",
)

requires_oecd = pytest.mark.skipif(
    not oecd_available(),
    reason="OECD API not reachable (sdmx.oecd.org blocked by egress policy)",
)
