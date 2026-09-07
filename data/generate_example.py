"""Generate the example distributor export.

Deterministic, so the sample data is reproducible and each recommendation
path in the engine is exercised by at least one label. Replace the output
with your real distributor export when you wire this up.
"""

from __future__ import annotations

import csv
import os
import random
from datetime import date, timedelta

AS_OF = date(2026, 9, 7)
OUT = os.path.join(os.path.dirname(__file__), "catalogue.example.csv")

# label_id -> (currency, release cadence in days, base monthly revenue IN USD,
#              monthly growth factor, months of history, months since last release)
# Bases are quoted in USD and converted to the deal currency below, so the
# labels stay comparable to each other regardless of denomination.
# Rough units per USD, used only to keep sample stream counts sane relative
# to revenue booked in local currency.
PER_USD = {"TRY": 34.2, "EGP": 48.5, "SAR": 3.75, "AED": 3.6725,
           "USD": 1.0, "MAD": 9.95, "JOD": 0.709, "IQD": 1310.0}

LABELS = {
    "kopru":      ("TRY", 55,  7400, 1.021, 30, 1),   # strong grower, Turkey
    "nile-tone":  ("EGP", 70,  3900, 1.012, 30, 2),   # steady, Egypt
    "rasha-rec":  ("SAR", 150, 6100, 0.952, 30, 4),   # genuinely declining, Saudi
    "dune-audio": ("AED", 120, 4200, 0.996, 30, 11),  # dormant, UAE
    "cedar-snd":  ("USD", 165, 620,  0.985, 30, 5),   # thin margin, Lebanon
    "atlas-mgh":  ("MAD", 210, 1900, 1.004, 24, 8),   # under-delivering, Morocco
    "levant-co":  ("JOD", 80,  2600, 1.031, 18, 1),   # newer grower, Jordan
    "basra-bt":   ("IQD", 300, 800,  0.975, 30, 14),  # failing, Iraq
}

TERRITORY = {
    "kopru": "TR", "nile-tone": "EG", "rasha-rec": "SA", "dune-audio": "AE",
    "cedar-snd": "LB", "atlas-mgh": "MA", "levant-co": "JO", "basra-bt": "IQ",
}

ARTISTS = [
    "Selin Aydar", "Mostafa Nour", "Rana Al-Fahd", "Yousef Hadid", "Layal Boustani",
    "Karim Zayd", "Dina Marwan", "Omar Tariq", "Hala Nasser", "Bilal Rahim",
]
WORDS = ["Gece", "Sahara", "Mawj", "Noor", "Layali", "Reef", "Qamar", "Habibi",
         "Sokoot", "Tariq", "Yalla", "Ashwak", "Bahr", "Ruh", "Nasim"]


def month_start(anchor: date, months_back: int) -> date:
    total = anchor.year * 12 + (anchor.month - 1) - months_back
    return date(total // 12, total % 12 + 1, 1)


def main() -> None:
    rng = random.Random(20260907)
    rows = []

    for label, (ccy, cadence, base, growth, history, quiet_months) in LABELS.items():
        last_release = AS_OF - timedelta(days=int(quiet_months * 30.44))
        # Build a release history backwards from the last release.
        releases = []
        cursor = last_release
        while cursor > AS_OF - timedelta(days=history * 31):
            releases.append(cursor)
            cursor -= timedelta(days=cadence + rng.randint(-12, 12))
        releases.sort()

        catalogue = []
        for i, rdate in enumerate(releases):
            upc = f"{hash((label, i)) % 10**12:012d}"
            catalogue.append((
                upc,
                rdate,
                f"{rng.choice(WORDS)} {rng.choice(WORDS)}",
                rng.choice(ARTISTS),
                "Album" if i % 4 == 0 else "Single",
            ))

        # Revenue: every release earns in every month after it ships, decaying
        # with age, with one breakout title per label to create concentration.
        breakout = rng.randrange(len(catalogue)) if catalogue else None
        for months_back in range(history, -1, -1):
            period = month_start(AS_OF, months_back)
            factor = growth ** (history - months_back)
            for idx, (upc, rdate, title, artist, rtype) in enumerate(catalogue):
                if rdate > period:
                    continue
                age_months = (period.year - rdate.year) * 12 + (period.month - rdate.month)
                # Streaming revenue for a release fades fast; a half-life of
                # roughly 7 months means a label that stops releasing goes into
                # real decline rather than coasting on back catalogue.
                decay = 0.5 ** (age_months / 7.0)
                weight = 3.4 if idx == breakout else 1.0
                base_local = base * PER_USD[ccy]
                amount = base_local * factor * decay * weight / max(1, len(catalogue)) * 1.6
                amount *= rng.uniform(0.85, 1.15)
                if amount < 0.5:
                    continue
                rows.append({
                    "Label": label,
                    "Territory": TERRITORY[label],
                    "UPC": upc,
                    "Release Title": title,
                    "Artist": artist,
                    "Product Type": rtype,
                    "Release Date": rdate.isoformat(),
                    "Sales Period": period.strftime("%Y-%m"),
                    "Streams": int(amount / PER_USD[ccy] * rng.uniform(180, 320)),
                    "Currency": ccy,
                    "Net Revenue": f"{amount:.2f}",
                })

    rows.sort(key=lambda r: (r["Label"], r["Sales Period"], r["UPC"]))
    with open(OUT, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {OUT}: {len(rows)} rows across {len(LABELS)} labels")


if __name__ == "__main__":
    main()
