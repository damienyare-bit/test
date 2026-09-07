"""Tests for the parts a commercial decision actually rests on."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mdx.config import Config, Thresholds, next_ramadan, territory_group
from mdx.loaders import _parse_money, _parse_period, load_catalogue, load_deals, map_columns
from mdx.metrics import compute
from mdx.models import Deal, Release, RevenueRow
from mdx.rules import ACTIONS, Severity, assess

TODAY = date(2026, 9, 7)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEALS = os.path.join(ROOT, "data", "deals.example.yaml")
CATALOGUE = os.path.join(ROOT, "data", "catalogue.example.csv")


def build_deal(**kw) -> Deal:
    base = dict(
        label_id="test", label_name="Test Label", territory="AE", currency="USD",
        start_date=date(2023, 1, 1), end_date=date(2027, 1, 1),
        distribution_fee_pct=20.0,
    )
    base.update(kw)
    return Deal(**base)


def monthly_revenue(label, end, months, amount, upc="upc1"):
    """`months` consecutive monthly rows ending at `end`."""
    rows = []
    for i in range(months):
        total = end.year * 12 + (end.month - 1) - i
        rows.append(
            RevenueRow(
                label_id=label,
                period=date(total // 12, total % 12 + 1, 1),
                gross_revenue=amount,
                upc=upc,
            )
        )
    return sorted(rows, key=lambda r: r.period)


class TestConfig(unittest.TestCase):
    def test_fx_converts_to_reporting_currency(self):
        cfg = Config()
        self.assertAlmostEqual(cfg.to_reporting(3672.5, "AED"), 1000.0, places=1)
        self.assertAlmostEqual(cfg.to_reporting(100.0, "USD"), 100.0)

    def test_unknown_currency_is_a_clear_error(self):
        with self.assertRaises(KeyError) as ctx:
            Config().to_reporting(10, "XYZ")
        self.assertIn("XYZ", str(ctx.exception))

    def test_non_usd_reporting_currency(self):
        cfg = Config(reporting_currency="AED")
        # 1000 USD should come back as ~3672.5 AED.
        self.assertAlmostEqual(cfg.to_reporting(1000.0, "USD"), 3672.5, places=1)

    def test_thresholds_override_and_reject_typos(self):
        cfg = Config.from_mapping({"thresholds": {"quiet_days": 45}})
        self.assertEqual(cfg.thresholds.quiet_days, 45)
        self.assertEqual(cfg.thresholds.dormant_days, Thresholds().dormant_days)
        with self.assertRaises(KeyError):
            Config.from_mapping({"thresholds": {"quite_days": 45}})

    def test_territory_grouping(self):
        self.assertEqual(territory_group("AE"), "GCC")
        self.assertEqual(territory_group("eg"), "North Africa")
        self.assertEqual(territory_group("ZZ"), "Other")

    def test_next_ramadan_is_in_the_future(self):
        self.assertGreaterEqual(next_ramadan(TODAY), TODAY)


class TestParsing(unittest.TestCase):
    def test_column_aliases_across_distributors(self):
        cols = map_columns(
            ["Label Name", "Original Release Date", "UPC", "Sales Period", "Net Revenue", "Currency"]
        )
        self.assertEqual(cols["label"], "Label Name")
        self.assertEqual(cols["release_date"], "Original Release Date")
        self.assertEqual(cols["period"], "Sales Period")
        self.assertEqual(cols["revenue"], "Net Revenue")

    def test_period_formats(self):
        self.assertEqual(_parse_period("2025-03"), date(2025, 3, 1))
        self.assertEqual(_parse_period("2025-03-17"), date(2025, 3, 1))
        self.assertEqual(_parse_period("Mar 2025"), date(2025, 3, 1))
        self.assertEqual(_parse_period("2025-Q3"), date(2025, 7, 1))
        self.assertIsNone(_parse_period("not a date"))

    def test_money_formats(self):
        self.assertAlmostEqual(_parse_money("1,234.56"), 1234.56)
        self.assertAlmostEqual(_parse_money("$1,234"), 1234.0)
        self.assertAlmostEqual(_parse_money("(500)"), -500.0)  # accounting negative
        self.assertAlmostEqual(_parse_money(""), 0.0)
        self.assertAlmostEqual(_parse_money("-12.5"), -12.5)


class TestValidation(unittest.TestCase):
    def test_missing_required_field(self):
        with self.assertRaises(ValueError):
            Deal.from_mapping({"label_name": "No id"})

    def test_end_before_start_rejected(self):
        with self.assertRaises(ValueError):
            Deal.from_mapping({
                "label_id": "x", "label_name": "X",
                "start_date": "2026-01-01", "end_date": "2025-01-01",
            })

    def test_over_recouped_rejected(self):
        with self.assertRaises(ValueError):
            Deal.from_mapping({
                "label_id": "x", "label_name": "X",
                "advance_paid": 100, "advance_recouped": 200,
            })

    def test_fee_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            Deal.from_mapping({"label_id": "x", "label_name": "X", "distribution_fee_pct": 150})


class TestTermTiming(unittest.TestCase):
    def test_notice_deadline_and_countdown(self):
        deal = build_deal(end_date=date(2026, 12, 31), notice_period_days=90)
        self.assertEqual(deal.notice_deadline(), date(2026, 10, 2))
        self.assertEqual(deal.days_to_notice_deadline(TODAY), 25)

    def test_missed_notice_on_auto_renew_is_critical(self):
        deal = build_deal(end_date=date(2027, 6, 30), notice_period_days=365, auto_renew=True)
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertIn("NOTICE_MISSED", {s.code for s in a.signals})
        self.assertEqual(a.action, "AUTO_RENEWED")
        self.assertEqual(a.urgency, Severity.CRITICAL)

    def test_missed_notice_without_auto_renew_is_not_flagged(self):
        deal = build_deal(end_date=date(2027, 6, 30), notice_period_days=365, auto_renew=False)
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertNotIn("NOTICE_MISSED", {s.code for s in a.signals})


class TestActivity(unittest.TestCase):
    def test_dormant_label_gets_urgent_check_in(self):
        deal = build_deal(end_date=date(2029, 1, 1))
        deal.releases = [Release("test", TODAY - timedelta(days=400))]
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertIn("DORMANT", {s.code for s in a.signals})
        self.assertEqual(a.action, "CHECK_IN_URGENT")

    def test_commitment_breach_detected(self):
        deal = build_deal(end_date=date(2029, 1, 1), min_releases_per_year=6)
        deal.releases = [Release("test", TODAY - timedelta(days=30))]
        m = compute(deal, Config(), TODAY)
        self.assertLess(m.commitment_ratio, 0.7)
        self.assertEqual(assess(m, Config()).action, "ESCALATE_BREACH")

    def test_meeting_commitment_is_positive(self):
        deal = build_deal(end_date=date(2029, 1, 1), min_releases_per_year=2)
        deal.releases = [
            Release("test", TODAY - timedelta(days=d)) for d in (30, 120, 200)
        ]
        a = assess(compute(deal, Config(), TODAY), Config())
        positives = {s.code for s in a.signals if s.positive}
        self.assertIn("COMMITMENT_MET", positives)


class TestRevenue(unittest.TestCase):
    def test_yoy_suppressed_when_prior_year_incomplete(self):
        """A label with only 14 months of data has no comparable prior year."""
        deal = build_deal()
        deal.revenue = monthly_revenue("test", date(2026, 9, 1), 14, 1000.0)
        m = compute(deal, Config(), TODAY)
        self.assertTrue(m.prior_window_partial)
        self.assertIsNone(m.revenue_yoy_pct)
        self.assertIn("SHORT_HISTORY", {s.code for s in assess(m, Config()).signals})

    def test_yoy_computed_with_full_history(self):
        deal = build_deal()
        deal.revenue = (
            monthly_revenue("test", date(2025, 9, 1), 12, 100.0)
            + monthly_revenue("test", date(2026, 9, 1), 12, 200.0)
        )
        m = compute(deal, Config(), TODAY)
        self.assertFalse(m.prior_window_partial)
        self.assertAlmostEqual(m.revenue_yoy_pct, 100.0, places=1)

    def test_growth_not_positive_when_recent_quarter_falling(self):
        """Trailing-12 growth must not read as good news during a collapse."""
        deal = build_deal()
        rows = monthly_revenue("test", date(2025, 9, 1), 12, 100.0)
        rows += monthly_revenue("test", date(2026, 6, 1), 9, 400.0)
        rows += monthly_revenue("test", date(2026, 9, 1), 3, 20.0)
        deal.revenue = sorted(rows, key=lambda r: r.period)
        m = compute(deal, Config(), TODAY)
        self.assertGreater(m.revenue_yoy_pct, 25.0)
        self.assertLess(m.revenue_momentum_pct, -15.0)
        codes = {s.code for s in assess(m, Config()).signals}
        self.assertIn("GROWTH_STALLING", codes)
        self.assertNotIn("REVENUE_GROWTH", codes)

    def test_concentration_risk(self):
        deal = build_deal()
        deal.revenue = (
            monthly_revenue("test", date(2026, 9, 1), 12, 900.0, upc="hit")
            + monthly_revenue("test", date(2026, 9, 1), 12, 100.0, upc="other")
        )
        m = compute(deal, Config(), TODAY)
        self.assertAlmostEqual(m.top_release_share, 0.9, places=2)
        self.assertIn("CONCENTRATION", {s.code for s in assess(m, Config()).signals})


class TestAdvance(unittest.TestCase):
    def test_increase_when_recouped_and_growing(self):
        deal = build_deal(advance_paid=10000, advance_recouped=9000, min_releases_per_year=2)
        deal.advance_paid_rc, deal.advance_recouped_rc = 10000.0, 9000.0
        deal.releases = [Release("test", TODAY - timedelta(days=d)) for d in (20, 150, 300)]
        deal.revenue = (
            monthly_revenue("test", date(2025, 9, 1), 12, 1000.0)
            + monthly_revenue("test", date(2026, 9, 1), 12, 2000.0)
        )
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertEqual(a.advance_verdict, "increase")

    def test_do_not_add_money_when_unrecouped(self):
        deal = build_deal(advance_paid=10000, advance_recouped=1000)
        deal.advance_paid_rc, deal.advance_recouped_rc = 10000.0, 1000.0
        deal.revenue = monthly_revenue("test", date(2026, 9, 1), 24, 50.0)
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertEqual(a.advance_verdict, "reduce_or_none")
        self.assertIn("ADVANCE_UNRECOUPED", {s.code for s in a.signals})

    def test_new_advance_not_judged_before_seasoning(self):
        deal = build_deal(start_date=TODAY - timedelta(days=60), advance_paid=10000)
        deal.advance_paid_rc = 10000.0
        a = assess(compute(deal, Config(), TODAY), Config())
        self.assertEqual(a.advance_verdict, "too_early")

    def test_recoupment_projection(self):
        deal = build_deal(advance_paid=12000, advance_recouped=0, distribution_fee_pct=50.0)
        deal.advance_paid_rc, deal.advance_recouped_rc = 12000.0, 0.0
        deal.revenue = monthly_revenue("test", date(2026, 9, 1), 24, 200.0)
        m = compute(deal, Config(), TODAY)
        # 2400/yr revenue at 50% = 1200/yr to us = 100/month against 12000 owed.
        self.assertAlmostEqual(m.months_to_recoup, 120.0, places=0)


class TestEndToEnd(unittest.TestCase):
    def test_example_data_loads_and_assesses(self):
        deals, config = load_deals(DEALS)
        self.assertEqual(len(deals), 8)
        releases, revenue, warnings = load_catalogue(
            CATALOGUE, config, known_labels={d.label_id for d in deals}
        )
        self.assertEqual(warnings, [])
        self.assertTrue(releases and revenue)

    def test_unmatched_labels_are_warned_not_silent(self):
        _, config = load_deals(DEALS)
        _, _, warnings = load_catalogue(CATALOGUE, config, known_labels={"kopru"})
        self.assertTrue(any("no matching deal" in w for w in warnings))

    def test_cli_runs_every_output_format(self):
        for fmt in ("text", "markdown", "csv"):
            with tempfile.NamedTemporaryFile(suffix=".out", delete=False) as tmp:
                path = tmp.name
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "mdx", "--deals", DEALS, "--catalogue", CATALOGUE,
                     "--as-of", "2026-09-07", "--format", fmt, "-o", path],
                    cwd=ROOT, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                with open(path) as handle:
                    self.assertTrue(handle.read().strip())
            finally:
                os.unlink(path)

    def test_missing_file_exits_cleanly(self):
        result = subprocess.run(
            [sys.executable, "-m", "mdx", "--deals", "nope.yaml"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("not found", result.stderr)

    def test_every_example_deal_gets_an_actionable_verdict(self):
        from mdx.loaders import attach_activity
        deals, config = load_deals(DEALS)
        releases, revenue, _ = load_catalogue(
            CATALOGUE, config, known_labels={d.label_id for d in deals}
        )
        attach_activity(deals, releases, revenue)
        assessments = [assess(compute(d, config, TODAY), config) for d in deals]
        actions = {a.action for a in assessments}
        # The example set is built to exercise the distinct decision paths.
        self.assertGreaterEqual(len(actions), 5)
        for expected in ("AUTO_RENEWED", "DO_NOT_RENEW", "RENEW_WITH_MORE_ADVANCE"):
            self.assertIn(expected, actions)
        # Every deal must get a known action and at least one reason for it.
        for a in assessments:
            self.assertIn(a.action, ACTIONS)
            self.assertTrue(a.reasons(), f"{a.deal.label_id} has no stated reasoning")
            self.assertTrue(0.0 <= a.health_score <= 100.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
