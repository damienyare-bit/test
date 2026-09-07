"""Rendering assessments: terminal briefing, per-deal detail, markdown and CSV."""

from __future__ import annotations

import csv
import io
from collections import defaultdict

from .config import Config
from .rules import ACTIONS, Assessment, Severity, priority

# Order actions by how soon they need attention.
ACTION_ORDER = [
    "AUTO_RENEWED",
    "SERVE_NOTICE_NOW",
    "DECIDE_BEFORE_NOTICE",
    "ESCALATE_BREACH",
    "CHECK_IN_URGENT",
    "DO_NOT_RENEW",
    "RENEGOTIATE",
    "RENEW_WITH_MORE_ADVANCE",
    "RENEW",
    "CHECK_IN",
    "HOLD",
]

SEVERITY_MARK = {
    Severity.CRITICAL: "!!",
    Severity.HIGH: "! ",
    Severity.MEDIUM: "~ ",
    Severity.LOW: ". ",
    Severity.INFO: "  ",
}


def _money(value: float | None, currency: str) -> str:
    if value is None:
        return "-"
    # Avoid rendering a rounded-to-zero negative as "-0".
    if abs(value) < 0.5:
        value = 0.0
    return f"{value:,.0f} {currency}"


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.0f}%"


def _table(rows: list[list[str]], headers: list[str]) -> str:
    """A plain fixed-width table that survives any terminal."""
    if not rows:
        return "  (none)\n"
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    out = io.StringIO()
    out.write("  " + "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip() + "\n")
    out.write("  " + "  ".join("-" * widths[i] for i in range(len(headers))) + "\n")
    for row in rows:
        out.write("  " + "  ".join(row[i].ljust(widths[i]) for i in range(len(row))).rstrip() + "\n")
    return out.getvalue()


def portfolio_summary(assessments: list[Assessment], config: Config) -> str:
    """Top-of-report totals across every deal."""
    ccy = config.reporting_currency
    total_rev = sum(a.metrics.revenue_ttm for a in assessments)
    total_margin = sum(a.metrics.margin_ttm for a in assessments)
    total_unrecouped = sum(a.metrics.unrecouped for a in assessments)
    total_advances = sum(a.deal.advance_paid_rc for a in assessments)
    urgent = [a for a in assessments if a.urgency >= Severity.HIGH]

    out = io.StringIO()
    out.write("PORTFOLIO\n")
    out.write(f"  Deals under management      {len(assessments)}\n")
    out.write(f"  Trailing 12m revenue        {_money(total_rev, ccy)}\n")
    out.write(f"  Our share of that           {_money(total_margin, ccy)}\n")
    out.write(f"  Advances outstanding        {_money(total_unrecouped, ccy)}")
    if total_advances > 0:
        out.write(f"  (of {_money(total_advances, ccy)} paid)")
    out.write("\n")
    out.write(f"  Deals needing attention     {len(urgent)}\n")

    by_group: dict[str, list[Assessment]] = defaultdict(list)
    for a in assessments:
        by_group[a.deal.territory_group].append(a)
    if len(by_group) > 1:
        out.write("\n  By region:\n")
        rows = []
        for group, items in sorted(
            by_group.items(), key=lambda kv: -sum(a.metrics.revenue_ttm for a in kv[1])
        ):
            rows.append([
                group,
                str(len(items)),
                _money(sum(a.metrics.revenue_ttm for a in items), ccy),
                str(sum(1 for a in items if a.urgency >= Severity.HIGH)),
            ])
        out.write(_table(rows, ["Region", "Deals", "TTM revenue", "Flagged"]))
    return out.getvalue()


def action_board(assessments: list[Assessment], config: Config) -> str:
    """Deals grouped by what to do about them."""
    ccy = config.reporting_currency
    grouped: dict[str, list[Assessment]] = defaultdict(list)
    for a in assessments:
        grouped[a.action].append(a)

    out = io.StringIO()
    for action in ACTION_ORDER:
        items = grouped.get(action)
        if not items:
            continue
        items.sort(key=priority)
        out.write(f"\n{ACTIONS[action].upper()}\n")
        rows = []
        for a in items:
            m = a.metrics
            rows.append([
                SEVERITY_MARK[a.urgency] + a.deal.label_name,
                a.deal.territory or "-",
                f"{a.health_score:.0f}",
                _money(m.revenue_ttm, ccy),
                _pct(m.revenue_yoy_pct),
                str(m.releases_ttm),
                (str(m.days_since_last_release) if m.days_since_last_release is not None else "-"),
                (str(m.days_to_expiry) if m.days_to_expiry is not None else "-"),
            ])
        out.write(
            _table(
                rows,
                ["Label", "Terr", "Score", "TTM rev", "YoY", "Rel", "DaysQuiet", "DaysLeft"],
            )
        )
        for a in items:
            top = a.reasons(limit=2)
            if top:
                out.write(f"    {a.deal.label_name}: {top[0]}\n")
                for reason in top[1:]:
                    out.write(f"      {reason}\n")
    return out.getvalue()


def deal_detail(a: Assessment, config: Config) -> str:
    """Everything known about one deal, for when you open the file on it."""
    m, deal = a.metrics, a.deal
    ccy = config.reporting_currency
    out = io.StringIO()

    out.write("=" * 72 + "\n")
    out.write(f"{deal.label_name}  ({deal.label_id})\n")
    out.write("=" * 72 + "\n")
    out.write(f"Territory        {deal.territory or '-'} ({deal.territory_group})\n")
    out.write(f"Term             {deal.start_date or '?'} to {deal.end_date or '?'}")
    if m.days_to_expiry is not None:
        out.write(f"  ({m.days_to_expiry} days left)")
    out.write("\n")
    if m.notice_deadline:
        out.write(
            f"Notice deadline  {m.notice_deadline} "
            f"({m.days_to_notice_deadline} days)"
            f"{'  AUTO-RENEWS' if deal.auto_renew else ''}\n"
        )
    out.write(f"Distribution fee {deal.distribution_fee_pct:.1f}%\n")

    out.write(f"\nVERDICT          {a.action_text}\n")
    out.write(f"Health score     {a.health_score:.0f}/100  (")
    out.write(", ".join(f"{k} {v:.0f}" for k, v in a.score_components.items()))
    out.write(")\n")
    out.write(f"Advance call     {a.advance_verdict.replace('_', ' ')} — {a.advance_rationale}\n")

    out.write("\nACTIVITY\n")
    out.write(f"  Releases         {m.releases_total} total, {m.releases_ttm} in last 12m")
    if m.releases_prior_ttm:
        out.write(f" (vs {m.releases_prior_ttm} the year before)")
    out.write("\n")
    if m.last_release_date:
        out.write(f"  Last release     {m.last_release_date} ({m.days_since_last_release} days ago)\n")
    if m.median_gap_days is not None:
        out.write(f"  Typical gap      {m.median_gap_days:.0f} days between releases\n")
    if deal.min_releases_per_year:
        out.write(
            f"  Commitment       {deal.min_releases_per_year}/year"
            f"{f' — running at {m.commitment_ratio:.0%}' if m.commitment_ratio is not None else ''}\n"
        )

    out.write("\nREVENUE\n")
    out.write(f"  Trailing 12m     {_money(m.revenue_ttm, ccy)}  ({_pct(m.revenue_yoy_pct)} YoY)\n")
    out.write(f"  Last 3m          {_money(m.revenue_recent_3m, ccy)}  ({_pct(m.revenue_momentum_pct)})\n")
    out.write(f"  Lifetime         {_money(m.revenue_lifetime, ccy)}\n")
    out.write(f"  Our share (12m)  {_money(m.margin_ttm, ccy)}\n")
    if m.revenue_per_release_ttm is not None:
        out.write(f"  Per release      {_money(m.revenue_per_release_ttm, ccy)}\n")
    if m.top_release_share is not None:
        out.write(f"  Top release      {m.top_release_share:.0%} of trailing revenue\n")
    if m.latest_period:
        out.write(f"  Data through     {m.latest_period} ({m.data_lag_days} days lag)\n")

    if deal.advance_paid_rc > 0:
        out.write("\nADVANCE\n")
        out.write(f"  Paid             {_money(deal.advance_paid_rc, ccy)}")
        if deal.currency != ccy:
            out.write(f"  ({deal.advance_paid:,.0f} {deal.currency})")
        out.write("\n")
        recouped_pct = f"  ({m.recouped_ratio:.0%})" if m.recouped_ratio is not None else ""
        out.write(f"  Recouped         {_money(deal.advance_recouped_rc, ccy)}{recouped_pct}\n")
        out.write(f"  Outstanding      {_money(m.unrecouped, ccy)}\n")
        if m.months_to_recoup is not None:
            out.write(f"  Projected        {m.months_to_recoup:.0f} months to full recoupment\n")
        if m.advance_multiple is not None:
            out.write(f"  Lifetime return  {m.advance_multiple:.2f}x the advance in gross revenue\n")

    out.write("\nSIGNALS\n")
    ordered = sorted(a.signals, key=lambda s: (s.positive, -int(s.severity)))
    for s in ordered:
        mark = "+ " if s.positive else SEVERITY_MARK[s.severity]
        out.write(f"  {mark}[{s.category}] {s.message}\n")
    if deal.notes:
        out.write(f"\nNOTES\n  {deal.notes}\n")
    return out.getvalue()


def to_markdown(assessments: list[Assessment], config: Config, as_of) -> str:
    """A shareable brief."""
    ccy = config.reporting_currency
    out = io.StringIO()
    out.write(f"# Middle East distribution portfolio — {as_of}\n\n")
    total_rev = sum(a.metrics.revenue_ttm for a in assessments)
    total_margin = sum(a.metrics.margin_ttm for a in assessments)
    total_unrecouped = sum(a.metrics.unrecouped for a in assessments)
    out.write(
        f"{len(assessments)} deals · {_money(total_rev, ccy)} trailing 12m revenue · "
        f"{_money(total_margin, ccy)} our share · {_money(total_unrecouped, ccy)} advances outstanding\n\n"
    )

    grouped: dict[str, list[Assessment]] = defaultdict(list)
    for a in assessments:
        grouped[a.action].append(a)

    for action in ACTION_ORDER:
        items = grouped.get(action)
        if not items:
            continue
        items.sort(key=priority)
        out.write(f"## {ACTIONS[action]}\n\n")
        out.write("| Label | Territory | Score | TTM revenue | YoY | Releases 12m | Why |\n")
        out.write("|---|---|---:|---:|---:|---:|---|\n")
        for a in items:
            m = a.metrics
            why = a.reasons(limit=1)
            out.write(
                f"| {a.deal.label_name} | {a.deal.territory or '-'} | {a.health_score:.0f} | "
                f"{_money(m.revenue_ttm, ccy)} | {_pct(m.revenue_yoy_pct)} | {m.releases_ttm} | "
                f"{why[0] if why else '-'} |\n"
            )
        out.write("\n")
    return out.getvalue()


def to_csv(assessments: list[Assessment], config: Config) -> str:
    """One row per deal, for pasting into a board pack or a spreadsheet."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "label_id", "label_name", "territory", "region", "action", "action_text",
        "health_score", "urgency", "end_date", "days_to_expiry", "notice_deadline",
        "days_to_notice_deadline", "releases_ttm", "days_since_last_release",
        "commitment_ratio", f"revenue_ttm_{config.reporting_currency}",
        "revenue_yoy_pct", f"margin_ttm_{config.reporting_currency}",
        f"advance_paid_{config.reporting_currency}", "recouped_ratio",
        f"unrecouped_{config.reporting_currency}", "months_to_recoup",
        "advance_verdict", "advance_rationale", "top_signals",
    ])
    for a in sorted(assessments, key=priority):
        m, d = a.metrics, a.deal
        writer.writerow([
            d.label_id, d.label_name, d.territory, d.territory_group,
            a.action, a.action_text, f"{a.health_score:.1f}", a.urgency.label,
            d.end_date or "", m.days_to_expiry if m.days_to_expiry is not None else "",
            m.notice_deadline or "",
            m.days_to_notice_deadline if m.days_to_notice_deadline is not None else "",
            m.releases_ttm,
            m.days_since_last_release if m.days_since_last_release is not None else "",
            f"{m.commitment_ratio:.2f}" if m.commitment_ratio is not None else "",
            f"{m.revenue_ttm:.2f}",
            f"{m.revenue_yoy_pct:.1f}" if m.revenue_yoy_pct is not None else "",
            f"{m.margin_ttm:.2f}", f"{d.advance_paid_rc:.2f}",
            f"{m.recouped_ratio:.3f}" if m.recouped_ratio is not None else "",
            f"{m.unrecouped:.2f}",
            f"{m.months_to_recoup:.1f}" if m.months_to_recoup is not None else "",
            a.advance_verdict, a.advance_rationale,
            " | ".join(a.reasons(limit=3)),
        ])
    return buf.getvalue()
