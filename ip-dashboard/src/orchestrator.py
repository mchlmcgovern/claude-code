"""
Orchestrator — drives a full run: registry → fetch → validate → transform → composite → report.
Per-series isolation: one series failing never aborts the run or contaminates others.
Structured run manifest written to runs/.
"""

from __future__ import annotations
import json
import logging
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.fetchers.fred import FREDFetcher
from src.fetchers.bloomberg import BloombergFetcher
from src.fetchers.web import WebFetcher
from src.fetchers.base import FetchError
from src.raw_store.store import save_raw, save_derived, save_vintage, load_raw
from src.transforms.transforms import apply_pipeline, zscore_10y, momentum_3m
from src.validation.validator import SeriesValidator, ValidationConfig
from src.composite.composite import build_composite, compute_lead_correlation
from src.report.report import render_report
from src.schema import SeriesStatus, ValidatedPoint

logger = logging.getLogger(__name__)

_REGISTRY_PATH = Path(__file__).parents[1] / "config" / "series_registry.yaml"
_RUNS_DIR = Path(__file__).parents[1] / "runs"
_REPORTS_DIR = Path(__file__).parents[1] / "reports"


def load_registry() -> list[dict]:
    with open(_REGISTRY_PATH) as f:
        data = yaml.safe_load(f)
    return data.get("series", [])


def run(
    series_filter: list[str] | None = None,
    use_cache: bool = True,
    fred_api_key: str | None = None,
) -> Path:
    """
    Execute a full pipeline run.
    series_filter: optional list of series IDs to restrict the run.
    use_cache: if True, use today's cached raw records if present.
    Returns path to the rendered markdown report.
    """
    run_ts = datetime.now(timezone.utc).isoformat()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    _RUNS_DIR.mkdir(parents=True, exist_ok=True)
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    registry = load_registry()
    if series_filter:
        registry = [s for s in registry if s["id"] in series_filter]

    logger.info("Starting run %s | %d series", run_id, len(registry))

    # Initialise fetchers (fail-safe — missing credentials → fetcher marked unavailable)
    fetchers = _init_fetchers(fred_api_key)

    # ── Per-series fetch + validate + transform ───────────────────────────
    series_data: dict[str, dict] = {}
    validated_points: dict[str, list[ValidatedPoint]] = {}
    run_manifest: dict[str, dict] = {}

    for reg in registry:
        sid = reg["id"]
        if reg.get("type") == "computed":
            # Computed series handled after inputs are ready
            continue

        manifest_entry: dict = {"series_id": sid, "status": "PENDING", "errors": []}
        try:
            _process_series(
                reg, fetchers, series_data, validated_points, use_cache, run_ts
            )
            manifest_entry["status"] = series_data.get(sid, {}).get("status", SeriesStatus.UNAVAILABLE).value
        except Exception as exc:
            logger.error("Series '%s' failed: %s", sid, exc, exc_info=True)
            manifest_entry["status"] = "UNAVAILABLE"
            manifest_entry["errors"].append(str(exc))
            series_data[sid] = {"status": SeriesStatus.UNAVAILABLE, "error": str(exc)}
            validated_points[sid] = []

        run_manifest[sid] = manifest_entry

    # ── Computed series ───────────────────────────────────────────────────
    for reg in registry:
        if reg.get("type") != "computed":
            continue
        sid = reg["id"]
        try:
            _process_computed_series(reg, series_data, validated_points, run_ts)
            run_manifest[sid] = {
                "series_id": sid,
                "status": series_data.get(sid, {}).get("status", SeriesStatus.UNAVAILABLE).value,
            }
        except Exception as exc:
            logger.error("Computed series '%s' failed: %s", sid, exc)
            series_data[sid] = {"status": SeriesStatus.UNAVAILABLE, "error": str(exc)}
            validated_points[sid] = []
            run_manifest[sid] = {"series_id": sid, "status": "UNAVAILABLE", "errors": [str(exc)]}

    # ── Trade policy overlay ──────────────────────────────────────────────
    tpu_zscore = _extract_latest_zscore(series_data, "trade_policy_uncertainty")

    # ── Composite ─────────────────────────────────────────────────────────
    composite = build_composite(
        series_data=series_data,
        registry=registry,
        tpu_zscore=tpu_zscore,
        run_timestamp=run_ts,
    )

    # ── Report ────────────────────────────────────────────────────────────
    report_md = render_report(
        composite=composite,
        validated_points=validated_points,
        registry=registry,
        run_timestamp=run_ts,
    )
    report_path = _REPORTS_DIR / f"dashboard_{run_id}.md"
    report_path.write_text(report_md)
    logger.info("Report written to %s", report_path)

    # ── Run manifest ──────────────────────────────────────────────────────
    manifest_path = _RUNS_DIR / f"manifest_{run_id}.json"
    manifest_path.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "run_timestamp": run_ts,
                "composite": {
                    "level": composite.level,
                    "momentum": composite.momentum,
                    "breadth": composite.breadth,
                    "trade_policy_flag": composite.trade_policy_flag,
                    "data_health": composite.data_health_line,
                },
                "series": run_manifest,
            },
            indent=2,
            default=str,
        )
    )

    print(report_md)
    return report_path


# ── Internal helpers ─────────────────────────────────────────────────────────

def _init_fetchers(fred_api_key: str | None) -> dict:
    fetchers = {}
    try:
        fetchers["fred"] = FREDFetcher(api_key=fred_api_key)
        logger.info("FRED fetcher initialised")
    except FetchError as e:
        logger.warning("FRED unavailable: %s", e)

    try:
        fetchers["bloomberg"] = BloombergFetcher()
        logger.info("Bloomberg fetcher initialised")
    except Exception as e:
        logger.warning("Bloomberg unavailable: %s", e)

    fetchers["web"] = WebFetcher()
    return fetchers


def _process_series(
    reg: dict,
    fetchers: dict,
    series_data: dict,
    validated_points: dict,
    use_cache: bool,
    run_ts: str,
) -> None:
    sid = reg["id"]
    sources = reg.get("sources", [])
    primary_record = None
    secondary_record = None

    for i, source_cfg in enumerate(sources):
        provider = source_cfg.get("provider")
        fetcher = fetchers.get(provider)
        if fetcher is None:
            logger.warning("[%s] No fetcher for provider '%s'", sid, provider)
            continue

        # Check cache first
        cached = load_raw(sid, provider) if use_cache else None
        if cached:
            logger.info("[%s] Using cached raw from %s", sid, provider)
            record = cached
        else:
            try:
                records = fetcher.fetch(sid, source_cfg)
                record = records[0] if records else None
                if record:
                    save_raw(record)
            except FetchError as e:
                logger.warning("[%s] Fetch from %s failed: %s", sid, provider, e)
                record = None

        if record is None:
            continue

        if i == 0:
            primary_record = record
        elif i == 1:
            secondary_record = record

    if primary_record is None:
        raise FetchError(f"All sources failed for series '{sid}'")

    # Parse observations from FRED or generic payload
    provider = sources[0].get("provider") if sources else None
    fetcher = fetchers.get(provider)

    if hasattr(fetcher, "parse_observations"):
        obs = fetcher.parse_observations(primary_record)
    else:
        obs = primary_record.raw_payload.get("observations", [])

    secondary_obs = None
    if secondary_record:
        sec_provider = sources[1].get("provider") if len(sources) > 1 else None
        sec_fetcher = fetchers.get(sec_provider)
        if hasattr(sec_fetcher, "parse_observations"):
            secondary_obs = sec_fetcher.parse_observations(secondary_record)

    # Validate
    config = ValidationConfig(
        expected_range=tuple(reg.get("expected_range", [-1e9, 1e9])),
        expected_units=reg.get("units", "unknown"),
        cadence=reg.get("cadence", "monthly"),
    )
    validator = SeriesValidator(sid, config)
    result = validator.validate_observations(
        obs,
        primary_record.provenance,
        primary_record,
        secondary_obs,
        secondary_record.provenance if secondary_record else None,
    )

    # Staleness check on most recent period
    if result.points:
        stale_status, stale_reason = validator.check_staleness(
            result.points[-1].reference_period
        )
        if stale_status == SeriesStatus.STALE:
            result.status = SeriesStatus.STALE
            for pt in result.points:
                if pt.status == SeriesStatus.OK:
                    pt.status = SeriesStatus.STALE
                    pt.status_reason = stale_reason

    validated_points[sid] = result.points

    # Save vintage for the most recent point
    if result.points:
        latest = result.points[-1]
        save_vintage(sid, latest.reference_period, latest.value, latest.provenance.__dict__ if hasattr(latest.provenance, '__dict__') else {})

    # Apply transforms
    clean_obs = [(p.reference_period, p.value) for p in result.points if p.status != SeriesStatus.UNAVAILABLE]
    transforms = reg.get("transform", [])

    # Separate z-score and momentum transforms to store both
    zscore_pipeline = [t for t in transforms if t in ("zscore_10y", "zscore_5y", "invert", "yoy_pct", "mom_pct", "monthly_mean")]
    zscore_obs = apply_pipeline(clean_obs, zscore_pipeline)
    momentum_obs = momentum_3m(zscore_obs) if zscore_obs else []

    derived = {
        "status": result.status,
        "n_points": len(result.points),
        "zscore_observations": zscore_obs,
        "momentum_observations": momentum_obs,
        "latest_period": result.points[-1].reference_period if result.points else None,
    }
    series_data[sid] = derived
    save_derived(sid, {k: v if not callable(v) else str(v) for k, v in derived.items()})

    logger.info(
        "[%s] %s | %d pts | latest z=%.2f mom=%.2f",
        sid,
        result.status.value,
        len(result.points),
        zscore_obs[-1][1] if zscore_obs else float("nan"),
        momentum_obs[-1][1] if momentum_obs else float("nan"),
    )


def _process_computed_series(
    reg: dict,
    series_data: dict,
    validated_points: dict,
    run_ts: str,
) -> None:
    sid = reg["id"]
    inputs = reg.get("inputs", [])

    # Check all inputs are available
    input_obs: dict[str, list] = {}
    for inp in inputs:
        if series_data.get(inp, {}).get("status") == SeriesStatus.UNAVAILABLE:
            raise FetchError(
                f"Computed series '{sid}' UNAVAILABLE: input '{inp}' is UNAVAILABLE"
            )
        input_obs[inp] = series_data.get(inp, {}).get("zscore_observations", [])

    from src.transforms.transforms import compute_spread, compute_ratio

    if sid == "ism_neworders_minus_inventories":
        raw_a = _raw_obs_for(series_data, "ism_new_orders", validated_points)
        raw_b = _raw_obs_for(series_data, "ism_inventories", validated_points)
        computed = compute_spread(raw_a, raw_b)
    elif sid == "copper_gold_ratio":
        raw_num = _raw_obs_for(series_data, "copper_price", validated_points)
        raw_den = _raw_obs_for(series_data, "gold_price", validated_points)
        computed = compute_ratio(raw_num, raw_den)
    else:
        raise FetchError(f"No compute logic defined for '{sid}'")

    if not computed:
        raise FetchError(f"Computed series '{sid}' produced no observations")

    transforms = reg.get("transform", [])
    zscore_pipeline = [t for t in transforms if t in ("zscore_10y", "zscore_5y", "invert", "yoy_pct", "mom_pct")]
    zscore_obs = apply_pipeline(computed, zscore_pipeline)
    momentum_obs = momentum_3m(zscore_obs) if zscore_obs else []

    series_data[sid] = {
        "status": SeriesStatus.OK,
        "n_points": len(computed),
        "zscore_observations": zscore_obs,
        "momentum_observations": momentum_obs,
        "latest_period": computed[-1][0] if computed else None,
    }
    validated_points[sid] = []  # computed series have no individual ValidatedPoints


def _raw_obs_for(series_data: dict, sid: str, validated_points: dict) -> list:
    pts = validated_points.get(sid, [])
    if pts:
        return [(p.reference_period, p.value) for p in pts]
    return series_data.get(sid, {}).get("zscore_observations", [])


def _extract_latest_zscore(series_data: dict, sid: str) -> float | None:
    obs = series_data.get(sid, {}).get("zscore_observations", [])
    return obs[-1][1] if obs else None


if __name__ == "__main__":
    # Quick smoke-test: run on a handful of FRED-available series
    quick_series = [
        "us_industrial_production",
        "ism_new_orders",
        "ism_inventories",
        "mfg_temp_staffing",
        "mfg_avg_weekly_hours",
        "light_vehicle_saar",
        "us_housing_starts",
        "empire_future_activity",
        "copper_price",
        "gold_price",
        "ism_neworders_minus_inventories",
        "copper_gold_ratio",
    ]
    run(series_filter=quick_series)
