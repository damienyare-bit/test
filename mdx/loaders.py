"""Reading the two inputs: the deals file you maintain, and a distributor export."""

from __future__ import annotations

import csv
import json
import os
from datetime import date, datetime
from typing import Any, Iterable

from .config import Config
from .models import Deal, Release, RevenueRow, _as_date

try:  # PyYAML is preferred for hand-maintained files; JSON works without it.
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


# Distributors all name their columns differently. Map the ones we need from
# whatever the export happens to call them, lowercase and punctuation-stripped.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "label": ("label", "labelid", "labelname", "imprint", "vendor", "accountname", "client"),
    "release_date": (
        "releasedate", "originalreleasedate", "streetdate", "digitalreleasedate", "releasedt",
    ),
    "upc": ("upc", "ean", "barcode", "productid", "releaseid", "grid"),
    "isrc": ("isrc", "trackid"),
    "title": ("title", "releasetitle", "producttitle", "albumtitle", "trackname"),
    "artist": ("artist", "artistname", "primaryartist", "mainartist"),
    "release_type": ("releasetype", "producttype", "format", "configuration"),
    "period": (
        "period", "salesperiod", "reportingperiod", "accountingperiod", "salesmonth",
        "statementperiod", "month", "transactionmonth",
    ),
    "revenue": (
        "revenue", "grossrevenue", "netrevenue", "earnings", "royalty", "royalties",
        "amount", "netamount", "grossamount", "payable", "income",
    ),
    "currency": ("currency", "curr", "ccy", "currencycode"),
    "streams": ("streams", "quantity", "units", "playcount", "plays", "downloads"),
    "territory": ("territory", "country", "countrycode", "salesterritory", "region"),
}


def _norm(header: str) -> str:
    return "".join(ch for ch in (header or "").lower() if ch.isalnum())


def map_columns(headers: Iterable[str]) -> dict[str, str]:
    """Resolve canonical field names to the actual column names in an export."""
    normalised = {_norm(h): h for h in headers if h}
    resolved: dict[str, str] = {}
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in normalised:
                resolved[canonical] = normalised[alias]
                break
    return resolved


def _parse_period(value: str) -> date | None:
    """Parse a reporting period into the first day of that period."""
    text = (value or "").strip()
    if not text:
        return None
    for fmt, normalise in (
        ("%Y-%m", lambda d: d),
        ("%Y-%m-%d", lambda d: d.replace(day=1)),
        ("%m/%Y", lambda d: d),
        ("%b %Y", lambda d: d),
        ("%B %Y", lambda d: d),
        ("%Y%m", lambda d: d),
    ):
        try:
            return normalise(datetime.strptime(text, fmt).date().replace(day=1))
        except ValueError:
            continue
    # Quarterly forms such as "2025-Q3".
    upper = text.upper().replace(" ", "")
    if "Q" in upper:
        try:
            year_part, quarter_part = upper.split("Q")
            year = int(year_part.strip("-_"))
            quarter = int(quarter_part)
            if 1 <= quarter <= 4:
                return date(year, (quarter - 1) * 3 + 1, 1)
        except (ValueError, IndexError):
            pass
    return None


def _parse_money(value: Any) -> float:
    """Parse a currency figure, tolerating symbols, thousands separators and (negatives)."""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    negative = text.startswith("(") and text.endswith(")")
    cleaned = "".join(ch for ch in text if ch.isdigit() or ch in ".-")
    if cleaned in ("", "-", "."):
        return 0.0
    try:
        amount = float(cleaned)
    except ValueError:
        return 0.0
    return -amount if negative and amount > 0 else amount


def load_deals(path: str) -> tuple[list[Deal], Config]:
    """Load the deals file (YAML or JSON). Returns the deals and merged config."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Deals file not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()

    if path.endswith((".yaml", ".yml")):
        if yaml is None:
            raise ImportError("PyYAML is required for YAML deals files. pip install pyyaml")
        raw = yaml.safe_load(text)
    else:
        raw = json.loads(text)

    if not isinstance(raw, dict) or "deals" not in raw:
        raise ValueError(
            f"{path} must be a mapping with a top-level `deals:` list "
            "(and an optional `config:` block)."
        )

    config = Config.from_mapping(raw.get("config"))
    entries = raw.get("deals") or []
    if not isinstance(entries, list):
        raise ValueError(f"{path}: `deals` must be a list, got {type(entries).__name__}.")

    deals = [Deal.from_mapping(entry) for entry in entries]

    seen: set[str] = set()
    for deal in deals:
        if deal.label_id in seen:
            raise ValueError(f"Duplicate label_id {deal.label_id!r} in {path}.")
        seen.add(deal.label_id)
        # Advances are contracted in local currency; normalise for comparison.
        deal.advance_paid_rc = config.to_reporting(deal.advance_paid, deal.currency)
        deal.advance_recouped_rc = config.to_reporting(deal.advance_recouped, deal.currency)

    return deals, config


def load_catalogue(
    path: str, config: Config, known_labels: set[str] | None = None
) -> tuple[list[Release], list[RevenueRow], list[str]]:
    """Read a distributor/DSP export into releases and revenue rows.

    One export usually carries both: distinct (label, release) pairs give the
    release history, and rows carrying a period plus an amount give revenue.
    Returns (releases, revenue_rows, warnings).
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"Catalogue export not found: {path}")

    warnings: list[str] = []
    releases: dict[tuple[str, str, date], Release] = {}
    revenue: list[RevenueRow] = []

    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"{path} appears to be empty.")
        cols = map_columns(reader.fieldnames)

        if "label" not in cols:
            raise ValueError(
                f"{path}: could not find a label column. Looked for any of: "
                f"{', '.join(COLUMN_ALIASES['label'])}. Found: {', '.join(reader.fieldnames)}"
            )
        if "release_date" not in cols and "period" not in cols:
            raise ValueError(
                f"{path}: needs at least a release-date or a period column to be useful. "
                f"Found: {', '.join(reader.fieldnames)}"
            )

        unmatched: set[str] = set()
        for line_no, row in enumerate(reader, start=2):
            label = (row.get(cols["label"]) or "").strip()
            if not label:
                continue
            if known_labels is not None and label not in known_labels:
                unmatched.add(label)
                continue

            upc = (row.get(cols.get("upc", ""), "") or "").strip()
            territory = (row.get(cols.get("territory", ""), "") or "").strip()

            # --- release row ---
            if "release_date" in cols:
                raw_date = (row.get(cols["release_date"]) or "").strip()
                if raw_date:
                    try:
                        rdate = _as_date(raw_date, "release_date", label)
                    except ValueError:
                        warnings.append(f"{path}:{line_no}: unparseable release_date {raw_date!r}")
                        rdate = None
                    if rdate:
                        key = (label, upc or (row.get(cols.get("title", ""), "") or ""), rdate)
                        if key not in releases:
                            releases[key] = Release(
                                label_id=label,
                                release_date=rdate,
                                title=(row.get(cols.get("title", ""), "") or "").strip(),
                                artist=(row.get(cols.get("artist", ""), "") or "").strip(),
                                upc=upc,
                                release_type=(
                                    row.get(cols.get("release_type", ""), "") or ""
                                ).strip(),
                            )

            # --- revenue row ---
            if "period" in cols and "revenue" in cols:
                period = _parse_period(row.get(cols["period"], ""))
                if period is None:
                    raw_period = (row.get(cols["period"]) or "").strip()
                    if raw_period:
                        warnings.append(f"{path}:{line_no}: unparseable period {raw_period!r}")
                    continue
                amount = _parse_money(row.get(cols["revenue"]))
                row_ccy = (row.get(cols.get("currency", ""), "") or config.reporting_currency).strip()
                try:
                    amount_rc = config.to_reporting(amount, row_ccy)
                except KeyError as exc:
                    warnings.append(f"{path}:{line_no}: {exc}")
                    continue
                streams_raw = row.get(cols.get("streams", ""), "") or "0"
                try:
                    streams = int(float(str(streams_raw).replace(",", "") or 0))
                except ValueError:
                    streams = 0
                revenue.append(
                    RevenueRow(
                        label_id=label,
                        period=period,
                        gross_revenue=amount_rc,
                        streams=streams,
                        upc=upc,
                        territory=territory,
                    )
                )

        if unmatched:
            preview = ", ".join(sorted(unmatched)[:5])
            more = f" (+{len(unmatched) - 5} more)" if len(unmatched) > 5 else ""
            warnings.append(
                f"{len(unmatched)} label(s) in the export have no matching deal and were "
                f"skipped: {preview}{more}. Check label_id spelling in your deals file."
            )

    return list(releases.values()), revenue, warnings


def attach_activity(
    deals: list[Deal], releases: list[Release], revenue: list[RevenueRow]
) -> None:
    """Hang the loaded activity off each deal, newest last."""
    by_label: dict[str, Deal] = {d.label_id: d for d in deals}
    for deal in deals:
        deal.releases = []
        deal.revenue = []
    for release in releases:
        deal = by_label.get(release.label_id)
        if deal is not None:
            deal.releases.append(release)
    for row in revenue:
        deal = by_label.get(row.label_id)
        if deal is not None:
            deal.revenue.append(row)
    for deal in deals:
        deal.releases.sort(key=lambda r: r.release_date)
        deal.revenue.sort(key=lambda r: r.period)
