"""Tunable thresholds, FX and territory reference data.

Everything a commercial decision depends on lives here rather than being
buried in the rules, so you can retune the model without touching logic.
Override any of it with a `config:` block in your deals file.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any


# Approximate Gregorian start dates for Ramadan. Release planning across MENA
# bends around this window: labels front-load ahead of it and the Eid week is
# the single biggest release moment of the year. Dates drift ~11 days a year,
# so they are tabulated rather than computed.
RAMADAN_START = {
    2024: date(2024, 3, 11),
    2025: date(2025, 3, 1),
    2026: date(2026, 2, 18),
    2027: date(2027, 2, 8),
    2028: date(2028, 1, 28),
    2029: date(2029, 1, 16),
    2030: date(2030, 1, 6),
}

# Territory groupings used for portfolio-level rollups.
TERRITORY_GROUPS = {
    "GCC": {"AE", "SA", "KW", "QA", "BH", "OM"},
    "Levant": {"LB", "JO", "SY", "PS", "IL"},
    "North Africa": {"EG", "MA", "DZ", "TN", "LY"},
    "Turkey": {"TR"},
    "Iraq & Iran": {"IQ", "IR"},
}


@dataclass(frozen=True)
class Thresholds:
    """Cut-offs that turn raw metrics into signals."""

    # --- Contract term ---
    # Renewal decisions need lead time; these bracket "how soon do I act".
    expiry_urgent_days: int = 90
    expiry_warning_days: int = 180
    # Extra cushion before a notice deadline, so a deal never auto-renews
    # simply because nobody looked at it in time.
    notice_buffer_days: int = 30

    # --- Release cadence ---
    # Days with no new release before a label is considered slowing / dormant.
    quiet_days: int = 120
    dormant_days: int = 240
    # A label releasing below this fraction of its contractual minimum is
    # in breach territory, not merely slow.
    commitment_breach_ratio: float = 0.7

    # --- Revenue ---
    # Year-on-year trailing-12-month revenue change.
    revenue_decline_pct: float = -15.0
    revenue_growth_pct: float = 25.0
    # Below this trailing-12m net margin a deal is not paying for itself.
    margin_floor: float = 2000.0

    # --- Recoupment ---
    # Fraction of the advance earned back before more money is sensible.
    recouped_healthy: float = 0.75
    recouped_poor: float = 0.30
    # An advance is only "proven" once the label has had time to work it.
    advance_seasoning_days: int = 365

    # --- Concentration ---
    # Share of a label's revenue coming from one release. High = fragile.
    concentration_risk: float = 0.70

    # --- Seasonal ---
    # Days ahead of Ramadan within which a label with nothing scheduled
    # should be chased.
    ramadan_lead_days: int = 120


@dataclass(frozen=True)
class Config:
    """Full analyzer configuration."""

    reporting_currency: str = "USD"
    # Units of the named currency per 1 unit of reporting currency.
    fx_rates: dict[str, float] = field(
        default_factory=lambda: {
            "USD": 1.0,
            "AED": 3.6725,
            "SAR": 3.75,
            "QAR": 3.64,
            "KWD": 0.307,
            "BHD": 0.376,
            "OMR": 0.3845,
            "EGP": 48.5,
            "TRY": 34.2,
            "MAD": 9.95,
            "JOD": 0.709,
            "LBP": 89500.0,
            "ILS": 3.72,
            "TND": 3.14,
            "DZD": 134.5,
            "IQD": 1310.0,
            "GBP": 0.79,
            "EUR": 0.92,
        }
    )
    thresholds: Thresholds = field(default_factory=Thresholds)

    def to_reporting(self, amount: float, currency: str) -> float:
        """Convert `amount` in `currency` into the reporting currency."""
        if amount is None:
            return 0.0
        code = (currency or self.reporting_currency).upper()
        rate = self.fx_rates.get(code)
        if rate is None:
            raise KeyError(
                f"No FX rate for {code!r}. Add it under config.fx_rates "
                f"(units of {code} per 1 {self.reporting_currency})."
            )
        base = self.fx_rates.get(self.reporting_currency, 1.0)
        return amount / rate * base

    @classmethod
    def from_mapping(cls, raw: dict[str, Any] | None) -> "Config":
        """Build a Config from a user `config:` block, filling gaps with defaults."""
        cfg = cls()
        if not raw:
            return cfg
        if "reporting_currency" in raw:
            cfg = replace(cfg, reporting_currency=str(raw["reporting_currency"]).upper())
        if raw.get("fx_rates"):
            merged = dict(cfg.fx_rates)
            merged.update({k.upper(): float(v) for k, v in raw["fx_rates"].items()})
            cfg = replace(cfg, fx_rates=merged)
        if raw.get("thresholds"):
            known = {f for f in Thresholds.__dataclass_fields__}
            unknown = set(raw["thresholds"]) - known
            if unknown:
                raise KeyError(
                    f"Unknown threshold(s): {', '.join(sorted(unknown))}. "
                    f"Valid: {', '.join(sorted(known))}"
                )
            cfg = replace(cfg, thresholds=replace(cfg.thresholds, **raw["thresholds"]))
        return cfg


def next_ramadan(today: date) -> date | None:
    """The next Ramadan start on or after `today`, if tabulated."""
    upcoming = sorted(d for d in RAMADAN_START.values() if d >= today)
    return upcoming[0] if upcoming else None


def territory_group(code: str) -> str:
    """Map an ISO country code to its regional grouping."""
    code = (code or "").upper()
    for group, members in TERRITORY_GROUPS.items():
        if code in members:
            return group
    return "Other"
