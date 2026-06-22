# IP Dashboard — persistent rules for Claude Code sessions

## Non-negotiable data integrity rules

1. **No fabrication.** Missing/failed/stale → `UNAVAILABLE`. Never estimate, interpolate, or forward-fill.
2. **Provenance on every datum.** `source`, `source_id`, `retrieval_timestamp_utc`, `release_date`, `reference_period`, `units`, `transform_applied`, `raw_value` — all required.
3. **Primary sources first.** Bloomberg → LSEG → FRED → direct publisher. Never scrape what you can get from a terminal.
4. **Cross-validate where ≥2 sources exist.** Flag `DISCREPANCY`, surface both. Never silently pick one.
5. **Validate before use.** Schema, units, range, staleness checks — all must pass before a series contributes.
6. **Point-in-time discipline.** `release_date` ≠ `reference_period`. First-release values never overwritten in vintage store.
7. **Immutable raw layer.** Raw API responses cached verbatim, never mutated. Transforms read from raw, write to derived/.
8. **Per-series isolation.** One failure never aborts the run or contaminates others.
9. **Citation-forcing.** Every output number links to its provenance record. No source = build failure.
10. **TODO_VERIFY tickers are hard blocks.** Never guess or fabricate a ticker. Leave `TODO_VERIFY` and ask the user.

## Architecture

```
registry → fetch (raw, cached) → validate → transform → composite → report
```

Layers: `config/series_registry.yaml` drives everything. `src/fetchers/` → `raw_store/` → `validation/` → `transforms/` → `composite/` → `report/`.

## Build order

1. ✅ series_registry.yaml + RawRecord/provenance schema
2. ✅ Validation layer + tests (28 passing)
3. ✅ FRED fetcher + orchestrator end-to-end smoke test
4. Bloomberg + LSEG fetchers; wire cross-validation
5. Transforms → composite → report
6. Trade-policy overlay + lead-estimation module
7. Scheduling + run-diffing

## Running

```bash
# Set FRED_API_KEY env var, then:
cd ip-dashboard
python -m src.orchestrator  # runs quick smoke test on FRED-available series

# Full test suite:
python -m pytest tests/ -v
```

## TODO_VERIFY tickers (must be confirmed before live use)

These Bloomberg tickers need terminal verification:
- `ism_new_orders`: MFGNO Index
- `ism_inventories`: MFGINV Index
- `ism_customers_inventories`: MFGCIN Index (FRED id also TODO)
- `ism_backlogs`: MFGBAC Index (FRED id also TODO)
- `ism_export_orders`: MFGEX Index (FRED id also TODO)
- `chemical_activity_barometer`: Bloomberg ticker unknown; web scraper also needs parser
- `china_credit_impulse`: TSF data source needs verification
- `korea_20day_exports`: KOEXT20D Index or similar
- `taiwan_export_orders`: TWEOTOT Index or similar
- `semi_book_to_bill`: SEMINABB Index or similar
- `sox_index`: SOX Index confirmed; FRED id not available
- `copper_gold_ratio`: HG1/GC1 Comdty — FRED uses PCOPPUSDM + GOLDAMGBD228NLBM
- `machine_tool_orders_*`: All VDMA/JMTBA/AMT tickers TODO
- `fastenal_daily_sales`: Parsed from investor relations page
- `baltic_dry_index`: BDIY Index (Bloomberg confirmed); not on FRED
- `hy_industrial_spreads`: FRED series for ICE BofA HY Industrial OAS needs verification
- `philly_fed_future_capex`: FRED series id TODO
- `nfib_capex_plans`: FRED series id TODO
- `ism_customers_inventories`: FRED series id TODO
