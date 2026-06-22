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

## Data sources (Bloomberg/LSEG removed; free APIs only)

| Provider | Use | Auth |
|----------|-----|------|
| **FRED** | US official data, German surveys (Ifo/ZEW), HY spreads | `FRED_API_KEY` env var |
| **Yahoo Finance** (`yfinance`) | `^SOX`, `HG=F` copper, `GC=F` gold, `^BDI` Baltic Dry | None |
| **OECD public API** | Germany BCI, Japan CLI, global leading indicators | None |
| **Web/CSV** | TPU index (policyuncertainty.com), ACC CAB, Fastenal, Taiwan MOEA | None |

## Build order

1. ✅ series_registry.yaml + RawRecord/provenance schema
2. ✅ Validation layer + tests (28 passing)
3. ✅ FRED fetcher (free, official US data)
4. ✅ Yahoo Finance fetcher (`yfinance`) — SOX, copper, gold, Baltic Dry
5. ✅ OECD API fetcher — Germany BCI, Composite Leading Indicators
6. ✅ Web fetcher — TPU CSV, Fastenal HTML, ACC CSV; stubs for press-release-only sources
7. ✅ Orchestrator + composite + report
8. Lead-estimation module (empirical cross-correlation vs INDPRO)
9. Scheduling + run-diffing

## Running

```bash
# Set FRED_API_KEY env var, then:
cd ip-dashboard
python -m src.orchestrator          # smoke test on free-API series

# Full test suite (network-gated tests skip gracefully):
python -m pytest tests/ -v

# With live network access all 61 tests run; without, 28 unit tests run, 33 skipped
```

## TODO_VERIFY_FRED (confirm with live FRED API call)

These series IDs are plausible FRED IDs but unconfirmed:
- `ism_customers_inventories`: likely `NAPMCI`
- `ism_backlogs`: likely `NAPMBOC`
- `ism_export_orders`: likely `NAPMEX`
- `philly_fed_future_capex`: check Philadelphia Fed survey sub-indices
- `nfib_capex_plans`: check FRED for NFIB series

## Web parsers still needed (stubs currently raise FetchError)

These are available at their source but need a custom parser once the HTML/Excel format is confirmed:
- `taiwan_export_orders`: MOEA Excel format
- `machine_tool_orders_us/jp/de`: AMT/JMTBA/VDMA press release Excel
- `japan_core_machinery_orders`: Cabinet Office Excel
- `bossard_book_to_bill`: quarterly investor report
- `aia_architecture_billings`: AIA press release
- `cass_freight_shipments`: Cass PDF
- `iata_rpks`: IATA PDF press release
- `korea_20day_exports`: Korea Customs HTML
- `semi_book_to_bill`: SEMI press release (membership required for structured data)
