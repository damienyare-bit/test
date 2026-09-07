"""From metrics to a recommendation, with the reasoning kept visible.

Nothing here is a black box: every deal gets a set of named signals, a
health score built from four weighted components, and a headline action
derived from both. If you disagree with a call, the signals show you which
input drove it and `config.thresholds` is where you retune it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

from .config import Config
from .metrics import DealMetrics


class Severity(IntEnum):
    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4

    @property
    def label(self) -> str:
        return self.name


@dataclass
class Signal:
    """One observation about a deal."""

    code: str
    severity: Severity
    message: str
    category: str = "general"
    positive: bool = False


# Headline actions, ordered by how soon they need your attention.
ACTIONS = {
    "SERVE_NOTICE_NOW": "Serve notice now — deadline is imminent and the deal is underperforming",
    "DECIDE_BEFORE_NOTICE": "Decide before the notice deadline — it auto-renews otherwise",
    "AUTO_RENEWED": "Notice window missed — the term has already rolled over",
    "ESCALATE_BREACH": "Escalate — label is below its contractual minimum",
    "CHECK_IN_URGENT": "Check in urgently — the label has gone quiet",
    "DO_NOT_RENEW": "Let it lapse — performance does not justify renewal",
    "RENEGOTIATE": "Renew only on revised terms",
    "RENEW_WITH_MORE_ADVANCE": "Renew and increase the advance — performance supports it",
    "RENEW": "Renew on current terms",
    "CHECK_IN": "Worth a check-in",
    "HOLD": "No action — performing and not near a decision point",
}


@dataclass
class Assessment:
    """The full verdict on one deal."""

    metrics: DealMetrics
    signals: list[Signal] = field(default_factory=list)
    action: str = "HOLD"
    health_score: float = 0.0
    score_components: dict[str, float] = field(default_factory=dict)
    advance_verdict: str = "no_change"
    advance_rationale: str = ""

    @property
    def deal(self):
        return self.metrics.deal

    @property
    def urgency(self) -> Severity:
        """The highest severity among non-positive signals."""
        negatives = [s.severity for s in self.signals if not s.positive]
        return max(negatives) if negatives else Severity.INFO

    @property
    def action_text(self) -> str:
        return ACTIONS.get(self.action, self.action)

    def reasons(self, limit: int = 4) -> list[str]:
        """The signals that most drove the call, worst first."""
        ordered = sorted(
            self.signals, key=lambda s: (s.positive, -int(s.severity))
        )
        return [s.message for s in ordered[:limit]]


def _score(m: DealMetrics, config: Config) -> tuple[float, dict[str, float]]:
    """Health score 0-100 from four equally-weighted components.

    A component scores 50 (neutral) when there is no evidence either way, so
    a label with thin data lands mid-table rather than being condemned or
    flattered by absent numbers.
    """
    t = config.thresholds
    parts: dict[str, float] = {}

    # 1. Revenue trajectory. With no comparable prior year, fall back to
    # short-term momentum rather than scoring a partial window as growth.
    if m.revenue_yoy_pct is None:
        if m.revenue_momentum_pct is not None:
            parts["revenue"] = max(0.0, min(100.0, 50.0 + m.revenue_momentum_pct))
        else:
            parts["revenue"] = 50.0 if m.revenue_ttm > 0 else 40.0
    else:
        # Map -50%..+50% YoY onto 0..100, clamped.
        parts["revenue"] = max(0.0, min(100.0, 50.0 + m.revenue_yoy_pct))

    # 2. Release cadence against commitment (or against its own history).
    if m.commitment_ratio is not None:
        parts["cadence"] = max(0.0, min(100.0, m.commitment_ratio * 70.0))
    elif m.days_since_last_release is None:
        parts["cadence"] = 20.0  # contracted but never delivered
    else:
        ratio = 1.0 - (m.days_since_last_release / max(1, t.dormant_days))
        parts["cadence"] = max(0.0, min(100.0, ratio * 100.0))

    # 3. Recoupment of any advance.
    if m.recouped_ratio is None:
        parts["recoupment"] = 60.0  # no advance at risk
    else:
        parts["recoupment"] = max(0.0, min(100.0, m.recouped_ratio * 100.0))

    # 4. Whether the deal pays for itself.
    if t.margin_floor > 0:
        parts["margin"] = max(0.0, min(100.0, (m.margin_ttm / t.margin_floor) * 50.0))
    else:
        parts["margin"] = 50.0

    return sum(parts.values()) / len(parts), parts


def _signals(m: DealMetrics, config: Config) -> list[Signal]:
    """Every observation worth surfacing about this deal."""
    t = config.thresholds
    deal = m.deal
    out: list[Signal] = []

    def add(code, severity, message, category="general", positive=False):
        out.append(Signal(code, severity, message, category, positive))

    # --- term and notice ---
    if m.notice_window_missed:
        add(
            "NOTICE_MISSED",
            Severity.CRITICAL,
            f"Notice deadline ({m.notice_deadline}) has passed and the deal auto-renews "
            f"— the term has already rolled over for {deal.renewal_term_months} months.",
            "term",
        )
    elif m.days_to_notice_deadline is not None and m.days_to_notice_deadline >= 0:
        if m.days_to_notice_deadline <= t.notice_buffer_days:
            add(
                "NOTICE_IMMINENT",
                Severity.CRITICAL,
                f"{m.days_to_notice_deadline} days left to serve notice "
                f"(deadline {m.notice_deadline}).",
                "term",
            )
        elif m.days_to_notice_deadline <= t.expiry_warning_days:
            add(
                "NOTICE_APPROACHING",
                Severity.MEDIUM,
                f"Notice deadline in {m.days_to_notice_deadline} days ({m.notice_deadline}).",
                "term",
            )

    if m.days_to_expiry is not None:
        if m.days_to_expiry < 0:
            add(
                "EXPIRED",
                Severity.CRITICAL,
                f"Term expired {abs(m.days_to_expiry)} days ago ({deal.end_date}).",
                "term",
            )
        elif m.days_to_expiry <= t.expiry_urgent_days:
            add(
                "EXPIRY_URGENT",
                Severity.HIGH,
                f"Term ends in {m.days_to_expiry} days ({deal.end_date}).",
                "term",
            )
        elif m.days_to_expiry <= t.expiry_warning_days:
            add(
                "EXPIRY_APPROACHING",
                Severity.MEDIUM,
                f"Term ends in {m.days_to_expiry} days ({deal.end_date}).",
                "term",
            )

    # --- release activity ---
    if m.days_since_last_release is None:
        add(
            "NO_RELEASES",
            Severity.HIGH,
            "No releases on record for this label at all.",
            "activity",
        )
    elif m.days_since_last_release >= t.dormant_days:
        add(
            "DORMANT",
            Severity.HIGH,
            f"Dormant: nothing released for {m.days_since_last_release} days "
            f"(last was {m.last_release_date}).",
            "activity",
        )
    elif m.days_since_last_release >= t.quiet_days:
        add(
            "QUIET",
            Severity.MEDIUM,
            f"Quiet: {m.days_since_last_release} days since the last release "
            f"({m.last_release_date}).",
            "activity",
        )

    if m.commitment_ratio is not None:
        if m.commitment_ratio < t.commitment_breach_ratio:
            add(
                "COMMITMENT_BREACH",
                Severity.HIGH,
                f"Below minimum commitment: {m.releases_ttm} releases in the last year "
                f"against {deal.min_releases_per_year} contracted "
                f"({m.commitment_ratio:.0%}).",
                "activity",
            )
        elif m.commitment_ratio >= 1.0:
            add(
                "COMMITMENT_MET",
                Severity.INFO,
                f"Meeting commitment: {m.releases_ttm} of {deal.min_releases_per_year} releases.",
                "activity",
                positive=True,
            )

    # --- revenue ---
    if m.prior_window_partial:
        add(
            "SHORT_HISTORY",
            Severity.LOW,
            f"Only {m.first_period} onward is reported, so there is no full prior year "
            "to compare against — year-on-year growth is not meaningful yet.",
            "data",
        )
    if m.revenue_yoy_pct is not None:
        if m.revenue_yoy_pct <= t.revenue_decline_pct:
            add(
                "REVENUE_DECLINE",
                Severity.HIGH,
                f"Revenue down {abs(m.revenue_yoy_pct):.0f}% year on year "
                f"({m.revenue_prior_ttm:,.0f} to {m.revenue_ttm:,.0f}).",
                "revenue",
            )
        elif m.revenue_yoy_pct >= t.revenue_growth_pct:
            # A trailing-12 figure lags by design. If the recent quarter is
            # falling, growth over the full year is a rear-view mirror, not
            # good news — report it, but never as a positive.
            momentum_falling = (
                m.revenue_momentum_pct is not None
                and m.revenue_momentum_pct <= t.revenue_decline_pct
            )
            if momentum_falling:
                add(
                    "GROWTH_STALLING",
                    Severity.MEDIUM,
                    f"Trailing 12m revenue is up {m.revenue_yoy_pct:.0f}% but that is "
                    "backward-looking — the most recent quarter is already falling.",
                    "revenue",
                )
            else:
                add(
                    "REVENUE_GROWTH",
                    Severity.INFO,
                    f"Revenue up {m.revenue_yoy_pct:.0f}% year on year "
                    f"({m.revenue_prior_ttm:,.0f} to {m.revenue_ttm:,.0f}).",
                    "revenue",
                    positive=True,
                )

    if m.revenue_momentum_pct is not None and m.revenue_momentum_pct <= t.revenue_decline_pct:
        add(
            "MOMENTUM_LOSS",
            Severity.MEDIUM,
            f"Recent momentum falling: last 3 months down "
            f"{abs(m.revenue_momentum_pct):.0f}% on the 3 before.",
            "revenue",
        )

    if m.revenue_ttm > 0 and m.margin_ttm < t.margin_floor:
        add(
            "THIN_MARGIN",
            Severity.MEDIUM,
            f"Our share is only {m.margin_ttm:,.0f} {config.reporting_currency} a year "
            f"— below the {t.margin_floor:,.0f} floor for servicing this deal.",
            "economics",
        )

    if m.top_release_share is not None and m.top_release_share >= t.concentration_risk:
        add(
            "CONCENTRATION",
            Severity.MEDIUM,
            f"{m.top_release_share:.0%} of revenue comes from a single release "
            "— the catalogue is fragile.",
            "risk",
        )

    # --- advance ---
    if m.recouped_ratio is not None:
        if m.recouped_ratio < t.recouped_poor and m.advance_seasoned:
            add(
                "ADVANCE_UNRECOUPED",
                Severity.HIGH,
                f"Only {m.recouped_ratio:.0%} of the advance recouped after a full year; "
                f"{m.unrecouped:,.0f} {config.reporting_currency} still outstanding.",
                "advance",
            )
        elif m.recouped_ratio >= t.recouped_healthy:
            add(
                "ADVANCE_RECOUPED",
                Severity.INFO,
                f"{m.recouped_ratio:.0%} of the advance recouped.",
                "advance",
                positive=True,
            )
        if m.months_to_recoup is not None and m.months_to_recoup > 36:
            add(
                "SLOW_RECOUP",
                Severity.MEDIUM,
                f"At the current rate the advance takes "
                f"{m.months_to_recoup:.0f} more months to recoup.",
                "advance",
            )

    # --- relationship ---
    if m.days_since_contact is not None and m.days_since_contact >= 180:
        add(
            "NO_CONTACT",
            Severity.MEDIUM,
            f"No logged contact for {m.days_since_contact} days "
            f"(last {deal.last_contact_date}).",
            "relationship",
        )

    # --- seasonal ---
    if (
        m.days_to_ramadan is not None
        and 0 <= m.days_to_ramadan <= t.ramadan_lead_days
        and (m.days_since_last_release is None or m.days_since_last_release >= t.quiet_days)
    ):
        add(
            "RAMADAN_GAP",
            Severity.MEDIUM,
            f"Ramadan is {m.days_to_ramadan} days away and this label has nothing recent "
            "— the biggest release window of the year is about to be missed.",
            "seasonal",
        )

    # --- data quality ---
    if m.data_lag_days is not None and m.data_lag_days > 120:
        add(
            "STALE_DATA",
            Severity.LOW,
            f"Revenue data ends {m.data_lag_days} days ago ({m.latest_period}) "
            "— conclusions may be out of date.",
            "data",
        )
    for warning in m.warnings:
        add("DATA_WARNING", Severity.LOW, warning, "data")

    return out


def _advance_verdict(m: DealMetrics, score: float, config: Config) -> tuple[str, str]:
    """Answer 'should I put more money in?' with the reason attached."""
    t = config.thresholds

    if m.deal.advance_paid_rc <= 0:
        if score >= 65 and m.revenue_ttm > 0:
            return (
                "consider_first_advance",
                "No advance in place and the label is performing — an advance is the "
                "obvious lever to lock in the next term.",
            )
        return "no_change", "No advance in place; performance does not yet justify one."

    if not m.advance_seasoned:
        return (
            "too_early",
            f"Advance is less than {t.advance_seasoning_days} days old — too early to judge.",
        )

    recouped = m.recouped_ratio or 0.0
    growing = (m.revenue_yoy_pct or 0.0) > 0
    meeting = m.commitment_ratio is None or m.commitment_ratio >= 1.0

    if recouped >= t.recouped_healthy and growing and meeting:
        return (
            "increase",
            f"{recouped:.0%} recouped, revenue growing and commitments met "
            "— more money here is well covered.",
        )
    if recouped >= t.recouped_healthy and not growing:
        return (
            "hold",
            f"{recouped:.0%} recouped but revenue is not growing — hold the advance flat.",
        )
    if recouped < t.recouped_poor:
        return (
            "reduce_or_none",
            f"Only {recouped:.0%} recouped — do not put more in until the existing "
            "advance earns out.",
        )
    return "hold", f"{recouped:.0%} recouped — mid-range; hold at the current level."


def _action(m: DealMetrics, signals: list[Signal], score: float, config: Config) -> str:
    """Pick the single headline action, worst-first."""
    t = config.thresholds
    codes = {s.code for s in signals}
    near_decision = (
        m.days_to_expiry is not None and m.days_to_expiry <= t.expiry_warning_days
    ) or (
        m.days_to_notice_deadline is not None
        and 0 <= m.days_to_notice_deadline <= t.expiry_warning_days
    )

    if "NOTICE_MISSED" in codes:
        return "AUTO_RENEWED"

    # A deal at or near its decision point gets a renewal verdict, whatever
    # else is wrong with it: "escalate the breach" is not useful advice on a
    # deal you have seven weeks to walk away from. Urgency still comes from
    # the signals, so these sort to the top of the board on their own.
    if near_decision or "EXPIRED" in codes:
        notice_open = (
            m.days_to_notice_deadline is not None and m.days_to_notice_deadline >= 0
        )
        # With no revenue history there is nothing to score against; say so
        # rather than condemning the deal on absent data.
        if m.revenue_ttm <= 0 and m.releases_ttm == 0 and notice_open:
            return "DECIDE_BEFORE_NOTICE"
        if score < 40:
            return "SERVE_NOTICE_NOW" if notice_open else "DO_NOT_RENEW"
        if score < 60:
            return "RENEGOTIATE"
        if score >= 75 and m.recouped_ratio is not None and m.recouped_ratio >= t.recouped_healthy:
            return "RENEW_WITH_MORE_ADVANCE"
        return "RENEW"

    if "COMMITMENT_BREACH" in codes:
        return "ESCALATE_BREACH"

    if "DORMANT" in codes or "NO_RELEASES" in codes:
        return "CHECK_IN_URGENT"
    if codes & {"QUIET", "REVENUE_DECLINE", "RAMADAN_GAP", "NO_CONTACT", "MOMENTUM_LOSS"}:
        return "CHECK_IN"
    return "HOLD"


def assess(m: DealMetrics, config: Config) -> Assessment:
    """Full verdict for one deal."""
    score, parts = _score(m, config)
    signals = _signals(m, config)
    verdict, rationale = _advance_verdict(m, score, config)
    return Assessment(
        metrics=m,
        signals=signals,
        action=_action(m, signals, score, config),
        health_score=score,
        score_components=parts,
        advance_verdict=verdict,
        advance_rationale=rationale,
    )


def priority(a: Assessment) -> tuple:
    """Sort key: most urgent first, then weakest, then biggest at stake."""
    return (-int(a.urgency), a.health_score, -a.metrics.revenue_ttm)
