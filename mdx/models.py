"""Domain objects: the deal as written, and the activity underneath it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .config import territory_group


def _as_date(value: Any, field_name: str, deal: str) -> date | None:
    """Coerce YAML/CSV date-ish values into a `date`."""
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%b-%Y", "%Y/%m/%d"):
        try:
            from datetime import datetime

            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"[{deal}] Cannot parse {field_name}={value!r} as a date (use YYYY-MM-DD).")


@dataclass
class Release:
    """One release delivered by a distributed label."""

    label_id: str
    release_date: date
    title: str = ""
    artist: str = ""
    upc: str = ""
    release_type: str = ""  # single / EP / album

    @property
    def is_album(self) -> bool:
        return self.release_type.strip().lower() in {"album", "lp"}


@dataclass
class RevenueRow:
    """Revenue booked for a label in one accounting period."""

    label_id: str
    period: date  # first day of the period
    gross_revenue: float  # in reporting currency, already converted
    streams: int = 0
    upc: str = ""
    territory: str = ""


@dataclass
class Deal:
    """A distribution agreement with a label, as contracted."""

    label_id: str
    label_name: str
    territory: str = ""
    currency: str = "USD"

    # Term
    start_date: date | None = None
    end_date: date | None = None
    # Days before end_date by which non-renewal must be served.
    notice_period_days: int = 0
    auto_renew: bool = False
    renewal_term_months: int = 12

    # Economics
    distribution_fee_pct: float = 0.0  # our share of gross, as a percentage
    advance_paid: float = 0.0  # in `currency`
    advance_recouped: float = 0.0  # in `currency`

    # Commitments
    min_releases_per_year: int = 0

    # Relationship
    last_contact_date: date | None = None
    notes: str = ""

    # Populated post-load, in reporting currency.
    advance_paid_rc: float = 0.0
    advance_recouped_rc: float = 0.0

    releases: list[Release] = field(default_factory=list)
    revenue: list[RevenueRow] = field(default_factory=list)

    # --- derived ---

    @property
    def territory_group(self) -> str:
        return territory_group(self.territory)

    @property
    def unrecouped_rc(self) -> float:
        """Advance still to be earned back, in reporting currency."""
        return max(0.0, self.advance_paid_rc - self.advance_recouped_rc)

    @property
    def recouped_ratio(self) -> float | None:
        """Fraction of the advance earned back; None when there is no advance."""
        if self.advance_paid_rc <= 0:
            return None
        return self.advance_recouped_rc / self.advance_paid_rc

    def days_to_expiry(self, today: date) -> int | None:
        if self.end_date is None:
            return None
        return (self.end_date - today).days

    def notice_deadline(self) -> date | None:
        """Last day to serve notice of non-renewal."""
        if self.end_date is None or self.notice_period_days <= 0:
            return None
        return self.end_date - timedelta(days=self.notice_period_days)

    def days_to_notice_deadline(self, today: date) -> int | None:
        deadline = self.notice_deadline()
        return None if deadline is None else (deadline - today).days

    def term_months(self) -> int | None:
        if self.start_date is None or self.end_date is None:
            return None
        return max(
            1,
            round((self.end_date - self.start_date).days / 30.44),
        )

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> "Deal":
        """Build a Deal from one entry of the deals file, validating as we go."""
        missing = [k for k in ("label_id", "label_name") if not raw.get(k)]
        if missing:
            raise ValueError(
                f"Deal entry is missing required field(s): {', '.join(missing)} "
                f"(entry: {raw!r})"
            )
        name = str(raw["label_id"])

        def num(key: str, default: float = 0.0) -> float:
            value = raw.get(key, default)
            if value in (None, ""):
                return default
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"[{name}] {key}={value!r} is not a number.") from exc

        fee = num("distribution_fee_pct")
        if not 0 <= fee <= 100:
            raise ValueError(
                f"[{name}] distribution_fee_pct={fee} must be a percentage between 0 and 100."
            )

        deal = cls(
            label_id=name,
            label_name=str(raw["label_name"]),
            territory=str(raw.get("territory", "") or ""),
            currency=str(raw.get("currency", "USD") or "USD").upper(),
            start_date=_as_date(raw.get("start_date"), "start_date", name),
            end_date=_as_date(raw.get("end_date"), "end_date", name),
            notice_period_days=int(num("notice_period_days")),
            auto_renew=bool(raw.get("auto_renew", False)),
            renewal_term_months=int(num("renewal_term_months", 12)),
            distribution_fee_pct=fee,
            advance_paid=num("advance_paid"),
            advance_recouped=num("advance_recouped"),
            min_releases_per_year=int(num("min_releases_per_year")),
            last_contact_date=_as_date(raw.get("last_contact_date"), "last_contact_date", name),
            notes=str(raw.get("notes", "") or ""),
        )
        if deal.start_date and deal.end_date and deal.end_date < deal.start_date:
            raise ValueError(f"[{name}] end_date {deal.end_date} precedes start_date {deal.start_date}.")
        if deal.advance_recouped > deal.advance_paid and deal.advance_paid > 0:
            raise ValueError(
                f"[{name}] advance_recouped ({deal.advance_recouped}) exceeds "
                f"advance_paid ({deal.advance_paid})."
            )
        return deal
