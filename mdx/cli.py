"""Command line entry point."""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime

from . import __version__, report
from .config import Config
from .loaders import attach_activity, load_catalogue, load_deals
from .metrics import compute
from .rules import Severity, assess, priority


def _parse_as_of(value: str | None) -> date:
    if not value:
        return date.today()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise SystemExit(f"--as-of must be YYYY-MM-DD, got {value!r}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mdx",
        description=(
            "Analyze Middle East distribution agreements: renewal timing, label "
            "activity, revenue trend and whether an advance is justified."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  mdx --deals deals.yaml --catalogue export.csv\n"
            "  mdx --deals deals.yaml --catalogue export.csv --label kopru\n"
            "  mdx --deals deals.yaml --catalogue export.csv --action CHECK_IN\n"
            "  mdx --deals deals.yaml --catalogue export.csv --format csv -o board.csv\n"
        ),
    )
    p.add_argument("--deals", required=True, help="Deals file you maintain (YAML or JSON).")
    p.add_argument("--catalogue", help="Distributor/DSP export CSV (releases and revenue).")
    p.add_argument("--as-of", help="Analyse as at this date (YYYY-MM-DD). Defaults to today.")
    p.add_argument(
        "--format",
        choices=["text", "markdown", "csv"],
        default="text",
        help="Output format (default: text).",
    )
    p.add_argument("-o", "--output", help="Write to this file instead of stdout.")
    p.add_argument(
        "--label",
        action="append",
        help="Show full detail for a label (id or name substring). Repeatable.",
    )
    p.add_argument("--action", action="append", help="Only show deals with this action code.")
    p.add_argument(
        "--min-severity",
        choices=[s.name for s in Severity],
        help="Only show deals at or above this urgency.",
    )
    p.add_argument("--detail", action="store_true", help="Print full detail for every deal shown.")
    p.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any load warnings were raised.",
    )
    p.add_argument("--version", action="version", version=f"mdx {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    as_of = _parse_as_of(args.as_of)

    try:
        deals, config = load_deals(args.deals)
    except (FileNotFoundError, ValueError, KeyError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not deals:
        print(f"error: no deals found in {args.deals}", file=sys.stderr)
        return 2

    warnings: list[str] = []
    if args.catalogue:
        try:
            releases, revenue, warnings = load_catalogue(
                args.catalogue, config, known_labels={d.label_id for d in deals}
            )
        except (FileNotFoundError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        attach_activity(deals, releases, revenue)
    else:
        print(
            "warning: no --catalogue given; activity and revenue signals will be empty.",
            file=sys.stderr,
        )

    assessments = [assess(compute(d, config, as_of), config) for d in deals]

    # --- filters ---
    selected = assessments
    if args.action:
        wanted = {a.upper() for a in args.action}
        selected = [a for a in selected if a.action in wanted]
    if args.min_severity:
        floor = Severity[args.min_severity]
        selected = [a for a in selected if a.urgency >= floor]
    if args.label:
        needles = [n.lower() for n in args.label]
        selected = [
            a
            for a in selected
            if any(
                n in a.deal.label_id.lower() or n in a.deal.label_name.lower() for n in needles
            )
        ]

    selected.sort(key=priority)

    # --- render ---
    if args.format == "csv":
        text = report.to_csv(selected, config)
    elif args.format == "markdown":
        text = report.to_markdown(selected, config, as_of)
    else:
        chunks = [f"Middle East distribution portfolio — as at {as_of}\n"]
        if not args.label and not args.action and not args.min_severity:
            chunks.append(report.portfolio_summary(assessments, config))
        chunks.append(report.action_board(selected, config))
        if args.detail or args.label:
            chunks.append("\n")
            chunks.extend(report.deal_detail(a, config) + "\n" for a in selected)
        text = "".join(chunks)
        if not selected:
            text += "\n  No deals matched the filters.\n"

    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"Wrote {args.output} ({len(selected)} deals)", file=sys.stderr)
    else:
        sys.stdout.write(text)

    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if args.strict and warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
