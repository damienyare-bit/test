# Middle East distribution deal analyzer

A command line tool that reads every distribution agreement you have and tells
you what to do about each one: renew, renegotiate, walk away, put more money
in, or pick up the phone.

It answers four questions per deal:

| Question | What drives the answer |
|---|---|
| Should I renew? | Health score at the decision point, plus how close the term or notice deadline is |
| Should I give a bigger advance? | Recoupment rate, revenue direction, and whether commitments are being met |
| Has the label gone quiet? | Days since last release, cadence against its own history and its contracted minimum |
| Is it time to check in? | Dormancy, falling momentum, contact gaps, and the run-up to Ramadan |

## Install

```bash
pip install -r requirements.txt      # PyYAML only
```

Optionally `pip install -e .` to get an `mdx` command; otherwise run it as
`python3 -m mdx`.

## Run it

The example data ships with the repo, so you can see it work immediately:

```bash
python3 -m mdx --deals data/deals.example.yaml \
               --catalogue data/catalogue.example.csv
```

Eight fictional MENA labels, each built to land on a different verdict.

## The two inputs

### 1. `deals.yaml` — the terms, maintained by you

This is your source of truth for what was contracted. Copy
`data/deals.example.yaml` and edit.

```yaml
config:
  reporting_currency: USD
  fx_rates: { SAR: 3.75, AED: 3.6725, EGP: 48.5 }
  thresholds:
    dormant_days: 240          # every threshold is tunable

deals:
  - label_id: rasha-rec        # MUST match the label name in your export
    label_name: Rasha Recordings
    territory: SA
    currency: SAR              # advances are in this currency
    start_date: 2022-09-01
    end_date: 2027-08-31
    notice_period_days: 365    # how long before expiry notice must be served
    auto_renew: true
    renewal_term_months: 24
    distribution_fee_pct: 20.0 # your share of gross
    advance_paid: 200000
    advance_recouped: 91000
    min_releases_per_year: 4
    last_contact_date: 2026-02-10
    notes: Riyadh.
```

Only `label_id` and `label_name` are required. Everything else degrades
gracefully — a deal with no `end_date` simply won't get renewal timing, and
says so rather than guessing.

The file is validated on load: an end date before a start date, recoupment
above the advance, or a fee outside 0–100 are rejected with the label named,
rather than silently producing a wrong recommendation.

### 2. The distributor export — the activity

Any CSV from your distributor or DSP reporting. Column names are detected
automatically across the common variants, so `Label` / `Label Name` /
`Imprint` / `Vendor` all work, as do `Net Revenue` / `Earnings` / `Royalties`
and `Sales Period` / `Accounting Period` / `Month`.

What it looks for:

| Needed | Used for |
|---|---|
| label | Joining rows to a deal (must match `label_id`) |
| release date | Cadence, dormancy, commitment tracking |
| period + revenue | Trailing-12, year-on-year, momentum, recoupment |
| UPC | Concentration risk |
| currency | Per-row FX conversion |
| territory, title, artist, streams | Context |

Periods parse as `2025-03`, `2025-03-17`, `Mar 2025` or `2025-Q3`. Amounts
tolerate currency symbols, thousands separators and `(500)` for negatives.
Rows for labels with no matching deal are skipped and reported, so a
misspelled `label_id` surfaces as a warning instead of a silently empty label.

## Reading the output

```
NOTICE WINDOW MISSED — THE TERM HAS ALREADY ROLLED OVER
  Label               Terr  Score  TTM rev     YoY   Rel  DaysQuiet  DaysLeft
  !!Rasha Recordings  SA    40     14,539 USD  -43%  2    121        358
    Rasha Recordings: Notice deadline (2026-08-31) has passed and the deal
    auto-renews — the term has already rolled over for 24 months.
```

Deals are grouped by what to do and sorted by urgency. `!!` is critical, `!`
high, `~` medium.

Full detail on one deal:

```bash
python3 -m mdx --deals deals.yaml --catalogue export.csv --label rasha
```

Other flags:

```bash
--as-of 2026-12-01          # analyse as at a date, e.g. to rehearse a renewal round
--action CHECK_IN           # filter to one verdict
--min-severity HIGH         # only what needs attention
--detail                    # full breakdown for everything shown
--format markdown -o brief.md
--format csv -o board.csv   # one row per deal for a board pack
--strict                    # non-zero exit if any load warning was raised
```

## How the verdict is reached

Nothing is a black box. Each deal gets a **health score out of 100**, the mean
of four equally weighted components:

- **revenue** — year-on-year trailing-12 direction
- **cadence** — releases against the contracted minimum, or against its own history
- **recoupment** — how much of any advance has been earned back
- **margin** — whether your share clears the floor for servicing the deal

A component scores neutral when there is no evidence either way, so a label
with thin data lands mid-table instead of being condemned by absent numbers.

The score then meets the calendar. A deal at or near its decision point gets a
renewal verdict; one with term left to run gets an operational one:

| Score at decision point | Verdict |
|---|---|
| < 40 | Serve notice / let it lapse |
| 40–59 | Renew only on revised terms |
| 60–74 | Renew on current terms |
| 75+ and advance recouped | Renew and increase the advance |

Every deal also carries its **signals** — the individual observations, each
tagged by category and severity — so you can see exactly which input drove the
call and disagree with it on the merits.

## Three traps it is built to avoid

These are the cases where a naive trailing-12 report misleads you:

1. **Growth that is really missing history.** A label reporting for 14 months
   has no comparable prior year. Rather than showing a meaningless "+582%", the
   tool suppresses year-on-year entirely, says why, and scores on recent
   momentum instead.

2. **Growth that is really a collapse.** A label can release one breakout
   record, go silent, and still show trailing-12 growth while its most recent
   quarter falls 36%. When momentum contradicts the annual figure, the tool
   refuses to report it as good news.

3. **The deadline nobody watched.** Notice periods run long in this region —
   a year is not unusual. The tool tracks the notice deadline separately from
   expiry and raises it as critical, including flagging deals that have
   *already* auto-renewed because the window closed unnoticed.

## Regional handling

- **Multi-currency** — advances in SAR/AED/EGP/TRY/JOD/IQD and others are
  converted to one reporting currency so deals are comparable. Rates live in
  `config.fx_rates`; they are static, so refresh them when they move.
- **Territory rollups** — GCC, Levant, North Africa, Turkey, Iraq & Iran.
- **Ramadan** — the biggest release window of the year. A label with nothing
  recent inside the run-up gets flagged while there is still time to act.
  Dates are tabulated in `mdx/config.py` through 2030; extend the table beyond
  that.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

32 tests covering FX, validation, column detection across distributor
formats, notice-deadline arithmetic, each recommendation path, and the three
traps above.

## Layout

```
mdx/
  config.py    thresholds, FX, territories, Ramadan calendar
  models.py    Deal, Release, RevenueRow + validation
  loaders.py   deals file and distributor CSV ingestion
  metrics.py   trailing windows, cadence, recoupment projection
  rules.py     signals, health score, verdicts
  report.py    terminal, markdown and CSV output
  cli.py       argument handling
data/
  deals.example.yaml       eight worked scenarios
  catalogue.example.csv    generated sample export
  generate_example.py      regenerates the sample deterministically
```

## Limits worth knowing

- FX rates are static, not live. Long-run comparisons across a devaluing
  currency (TRY, EGP) will understate or overstate accordingly.
- Recoupment projection assumes the label keeps earning at its trailing-12
  rate. It is a planning figure, not a forecast.
- The tool reads what the export gives it. Distributor reporting lags, and a
  lag beyond 120 days is flagged, but it cannot know about a release that
  shipped last week and has not yet been reported.
- Advance and recoupment figures come from your deals file, not from royalty
  statements. They are only as current as you keep them.
