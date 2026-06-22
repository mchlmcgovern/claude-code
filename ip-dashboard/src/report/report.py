"""
Markdown report generator — every number is cited, every cell has a status badge,
and a data-health header line is always present. No number appears without provenance.
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional

from src.composite.composite import CompositeResult, SeriesContribution
from src.schema import SeriesStatus, ValidatedPoint

_STATUS_BADGE = {
    SeriesStatus.OK: "✓ OK",
    SeriesStatus.STALE: "⚠ STALE",
    SeriesStatus.SUSPECT: "⚑ SUSPECT",
    SeriesStatus.DISCREPANCY: "⊘ DISCREPANCY",
    SeriesStatus.UNAVAILABLE: "✗ UNAVAILABLE",
}

_TIER_LABEL = {
    1: "Tier 1 — Highest signal / genuine lead",
    2: "Tier 2 — Orders, capex & machinery cycle",
    3: "Tier 3 — Auto cycle",
    4: "Tier 4 — Labour as leading signal",
    5: "Tier 5 — Expectations surveys",
    6: "Tier 6 — Real-time freight & physical activity",
    7: "Tier 7 — Market-derived cross-checks",
}


def render_report(
    composite: CompositeResult,
    validated_points: dict[str, list[ValidatedPoint]],
    registry: list[dict],
    run_timestamp: str | None = None,
) -> str:
    now = run_timestamp or datetime.now(timezone.utc).isoformat()
    reg_map = {s["id"]: s for s in registry}
    lines: list[str] = []

    # ── Header ────────────────────────────────────────────────────────────
    lines += [
        "# IP Leading Indicator Dashboard",
        f"**Run:** {now}",
        "",
        "## Composite Signal",
        "",
        _render_composite_header(composite),
        "",
        "---",
        "",
    ]

    # ── Tier sections ─────────────────────────────────────────────────────
    tiers_seen: set[int] = set()
    contribs_by_tier: dict[int, list[SeriesContribution]] = {}
    for c in composite.contributions:
        contribs_by_tier.setdefault(c.tier, []).append(c)

    for tier in sorted(contribs_by_tier.keys()):
        if tier == 0:
            continue  # reference / overlay series handled separately
        label = _TIER_LABEL.get(tier, f"Tier {tier}")
        lines += [f"## {label}", ""]
        lines += [
            "| Series | Status | Latest Z | Momentum | Weight | Source | As-of |",
            "|--------|--------|----------|----------|--------|--------|-------|",
        ]
        for c in contribs_by_tier[tier]:
            reg = reg_map.get(c.series_id, {})
            pts = validated_points.get(c.series_id, [])
            latest_pt = pts[-1] if pts else None
            source_str = _source_cell(latest_pt)
            as_of = latest_pt.reference_period if latest_pt else "—"
            z_str = f"{c.latest_zscore:.2f}" if c.latest_zscore is not None else "—"
            mom_str = f"{c.momentum:+.2f}" if c.momentum is not None else "—"
            badge = _STATUS_BADGE.get(c.status, c.status)
            lines.append(
                f"| {reg.get('name', c.series_id)} "
                f"| {badge} "
                f"| {z_str} "
                f"| {mom_str} "
                f"| {c.weight:.1f} "
                f"| {source_str} "
                f"| {as_of} |"
            )
        lines.append("")

    # ── Sub-sector map ────────────────────────────────────────────────────
    lines += [
        "## Sub-sector signal map",
        "",
        "| Sub-sector | Key signals (by series id) | Composite tilt |",
        "|------------|---------------------------|----------------|",
    ]
    subsectors = _build_subsector_map(composite.contributions, registry)
    for sector, entries in sorted(subsectors.items()):
        ids = ", ".join(e["series_id"] for e in entries[:5])
        avg_mom = _avg_momentum(entries)
        tilt = _momentum_label(avg_mom)
        lines.append(f"| {sector} | {ids} | {tilt} |")
    lines.append("")

    # ── Trade-policy overlay ──────────────────────────────────────────────
    if composite.trade_policy_flag:
        lines += [
            "## ⚑ Trade-Policy Distortion Active",
            "",
            f"> TPU z-score: **{composite.tpu_zscore:.2f}** — orders/inventory signals down-weighted. "
            "Do not read New Orders − Inventories spread at face value. "
            "Payback quarter risk elevated.",
            "",
        ]

    # ── Provenance appendix ───────────────────────────────────────────────
    lines += [
        "---",
        "",
        "## Data provenance",
        "",
        "Every number above resolves to the following source records.",
        "",
    ]
    for series_id, pts in validated_points.items():
        if not pts:
            continue
        latest = pts[-1]
        prov = latest.provenance
        lines += [
            f"**{series_id}**",
            f"- Source: `{prov.source}` / `{prov.source_id}`",
            f"- Retrieval: `{prov.retrieval_timestamp_utc.isoformat() if hasattr(prov.retrieval_timestamp_utc, 'isoformat') else prov.retrieval_timestamp_utc}`",
            f"- Reference period: `{latest.reference_period}`",
            f"- Units: `{prov.units}`",
            f"- Transforms: `{prov.transform_applied}`",
            f"- Status: `{latest.status.value}`" + (f" — {latest.status_reason}" if latest.status_reason else ""),
            "",
        ]

    return "\n".join(lines)


def _render_composite_header(composite: CompositeResult) -> str:
    level = f"{composite.level:.2f}" if composite.level is not None else "UNAVAILABLE"
    momentum = f"{composite.momentum:+.2f}" if composite.momentum is not None else "UNAVAILABLE"
    breadth = f"{composite.breadth:.0f}%" if composite.breadth is not None else "UNAVAILABLE"
    flag = " | ⚑ **TRADE-POLICY FRONT-RUNNING RISK — discount orders signal**" if composite.trade_policy_flag else ""

    return (
        f"| Metric | Value |\n"
        f"|--------|-------|\n"
        f"| **Level** (weighted z-score) | {level} |\n"
        f"| **Momentum** (3m change) | {momentum} |\n"
        f"| **Breadth** (% improving) | {breadth} |\n"
        f"| **Data health** | {composite.data_health_line}{flag} |"
    )


def _source_cell(pt: Optional[ValidatedPoint]) -> str:
    if pt is None:
        return "—"
    return f"`{pt.provenance.source}/{pt.provenance.source_id}`"


def _build_subsector_map(
    contributions: list[SeriesContribution], registry: list[dict]
) -> dict[str, list[dict]]:
    reg_map = {s["id"]: s for s in registry}
    result: dict[str, list[dict]] = {}
    for c in contributions:
        reg = reg_map.get(c.series_id, {})
        for sector in reg.get("subsectors", []):
            if sector == "all":
                continue
            result.setdefault(sector, []).append(
                {"series_id": c.series_id, "momentum": c.momentum}
            )
    return result


def _avg_momentum(entries: list[dict]) -> float | None:
    vals = [e["momentum"] for e in entries if e.get("momentum") is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def _momentum_label(m: float | None) -> str:
    if m is None:
        return "—"
    if m > 0.3:
        return "▲ Improving"
    if m < -0.3:
        return "▼ Deteriorating"
    return "→ Neutral"
