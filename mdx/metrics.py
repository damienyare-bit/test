"""Turning contract terms plus activity into the numbers a decision rests on.

Contract timing is measured against today. Revenue windows are measured
against the latest period present in the export, because distributor
reporting always lags — comparing a stale trailing-12 against today's date
would make every healthy label look like it was collapsing.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date

from .config import Config, next_ramadan
from .models import Deal


def _months_before(anchor: date, months: int) -> date:
    """The first of the month `months` before `anchor`'s month."""
    total = anchor.year * 12 + (anchor.month - 1) - months
    return date(total // 12, total % 12 + 1, 1)


def _pct_change(current: float, prior: float) -> float | None:
    """Percentage change, or None when there is no meaningful base."""
    if prior <= 0:
        return None
    return (current - prior) / prior * 100.0


@dataclass
class DealMetrics:
    """Everything computed for one deal."""

    deal: Deal
    as_of: date

    # Term
    days_to_expiry: int | None = None
    days_to_notice_deadline: int | None = None
    notice_deadline: date | None = None
    notice_window_missed: bool = False

    # Release activity
    releases_total: int = 0
    releases_ttm: int = 0
    releases_prior_ttm: int = 0
    days_since_last_release: int | None = None
    last_release_date: date | None = None
    median_gap_days: float | None = None
    commitment_ratio: float | None = None

    # Revenue (reporting currency)
    latest_period: date | None = None
    data_lag_days: int | None = None
    revenue_ttm: float = 0.0
    revenue_prior_ttm: float = 0.0
    revenue_yoy_pct: float | None = None
    # True when the export does not reach far enough back to cover the whole
    # prior-year window, which makes any YoY comparison against it misleading.
    prior_window_partial: bool = False
    first_period: date | None = None
    revenue_recent_3m: float = 0.0
    revenue_prior_3m: float = 0.0
    revenue_momentum_pct: float | None = None
    revenue_lifetime: float = 0.0
    streams_ttm: int = 0

    # Our economics
    margin_ttm: float = 0.0
    margin_lifetime: float = 0.0
    revenue_per_release_ttm: float | None = None

    # Advance
    recouped_ratio: float | None = None
    unrecouped: float = 0.0
    months_to_recoup: float | None = None
    advance_seasoned: bool = True
    advance_multiple: float | None = None  # lifetime revenue / advance

    # Risk
    top_release_share: float | None = None

    # Relationship / seasonal
    days_since_contact: int | None = None
    days_to_ramadan: int | None = None

    warnings: list[str] = field(default_factory=list)


def compute(deal: Deal, config: Config, as_of: date) -> DealMetrics:
    """Compute all metrics for a single deal."""
    m = DealMetrics(deal=deal, as_of=as_of)
    t = config.thresholds

    # --- contract term ---
    m.days_to_expiry = deal.days_to_expiry(as_of)
    m.notice_deadline = deal.notice_deadline()
    m.days_to_notice_deadline = deal.days_to_notice_deadline(as_of)
    if m.days_to_notice_deadline is not None and m.days_to_notice_deadline < 0:
        # The deadline to serve non-renewal has passed while the term still runs.
        m.notice_window_missed = deal.auto_renew and (m.days_to_expiry or 0) > 0

    if deal.end_date is None:
        m.warnings.append("No end_date set — renewal timing cannot be assessed.")

    # --- release cadence ---
    releases = deal.releases
    m.releases_total = len(releases)
    if releases:
        m.last_release_date = releases[-1].release_date
        m.days_since_last_release = (as_of - m.last_release_date).days

        window_start = date(as_of.year - 1, as_of.month, 1)
        prior_start = date(as_of.year - 2, as_of.month, 1)
        m.releases_ttm = sum(1 for r in releases if r.release_date >= window_start)
        m.releases_prior_ttm = sum(
            1 for r in releases if prior_start <= r.release_date < window_start
        )

        if len(releases) >= 2:
            gaps = [
                (releases[i + 1].release_date - releases[i].release_date).days
                for i in range(len(releases) - 1)
            ]
            m.median_gap_days = statistics.median(gaps)

        if deal.min_releases_per_year > 0:
            m.commitment_ratio = m.releases_ttm / deal.min_releases_per_year
    else:
        m.warnings.append("No releases found in the export for this label.")

    # --- revenue ---
    revenue = deal.revenue
    if revenue:
        m.latest_period = revenue[-1].period
        m.first_period = revenue[0].period
        m.data_lag_days = (as_of - m.latest_period).days

        ttm_start = _months_before(m.latest_period, 11)
        prior_start = _months_before(m.latest_period, 23)
        # A label that only started reporting midway through the prior window
        # will show enormous "growth" that is really just missing history.
        m.prior_window_partial = m.first_period > prior_start
        recent_3m_start = _months_before(m.latest_period, 2)
        prior_3m_start = _months_before(m.latest_period, 5)

        for row in revenue:
            m.revenue_lifetime += row.gross_revenue
            if row.period >= ttm_start:
                m.revenue_ttm += row.gross_revenue
                m.streams_ttm += row.streams
            elif row.period >= prior_start:
                m.revenue_prior_ttm += row.gross_revenue
            if row.period >= recent_3m_start:
                m.revenue_recent_3m += row.gross_revenue
            elif row.period >= prior_3m_start:
                m.revenue_prior_3m += row.gross_revenue

        m.revenue_yoy_pct = (
            None if m.prior_window_partial else _pct_change(m.revenue_ttm, m.revenue_prior_ttm)
        )
        m.revenue_momentum_pct = _pct_change(m.revenue_recent_3m, m.revenue_prior_3m)

        # Concentration: how much of trailing revenue rides on one release.
        by_upc: dict[str, float] = {}
        for row in revenue:
            if row.period >= ttm_start and row.upc:
                by_upc[row.upc] = by_upc.get(row.upc, 0.0) + row.gross_revenue
        if by_upc and m.revenue_ttm > 0:
            m.top_release_share = max(by_upc.values()) / m.revenue_ttm
    else:
        m.warnings.append("No revenue rows found in the export for this label.")

    # --- our economics ---
    fee = deal.distribution_fee_pct / 100.0
    m.margin_ttm = m.revenue_ttm * fee
    m.margin_lifetime = m.revenue_lifetime * fee
    if m.releases_ttm > 0:
        m.revenue_per_release_ttm = m.revenue_ttm / m.releases_ttm

    # --- advance and recoupment ---
    m.recouped_ratio = deal.recouped_ratio
    m.unrecouped = deal.unrecouped_rc
    if deal.advance_paid_rc > 0:
        m.advance_multiple = m.revenue_lifetime / deal.advance_paid_rc
        if deal.start_date is not None:
            m.advance_seasoned = (as_of - deal.start_date).days >= t.advance_seasoning_days
        # Project recoupment off the label's own recent earning rate.
        monthly_to_us = (m.revenue_ttm * fee) / 12.0 if m.revenue_ttm > 0 else 0.0
        if m.unrecouped > 0 and monthly_to_us > 0:
            m.months_to_recoup = m.unrecouped / monthly_to_us

    # --- relationship and season ---
    if deal.last_contact_date is not None:
        m.days_since_contact = (as_of - deal.last_contact_date).days
    ramadan = next_ramadan(as_of)
    if ramadan is not None:
        m.days_to_ramadan = (ramadan - as_of).days
    else:
        m.warnings.append(
            "No Ramadan date tabulated beyond the config table — extend RAMADAN_START."
        )

    return m
