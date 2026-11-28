"""Deterministically generate the sample retail dataset `sales_2026.csv`.

The data is synthetic but shaped like real retail sales: seasonality, regional
mix, per-product price points, decimal discounts (0.00-0.35), a handful of
missing values and exact duplicate rows so data-quality checks have something
to find. A demand shift in Sep-2026 (Electronics in the West/North regions)
gives analysis questions a real signal to discover - nothing downstream is
hard-coded to it.

Run:  python sample_data/generate_sales_data.py
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

SEED = 2026
OUT = Path(__file__).with_name("sales_2026.csv")

CATALOG = {
    "Electronics": {"Laptop Pro 14": 1199.0, "Wireless Earbuds": 89.0,
                    "4K Monitor 27": 349.0, "Smartwatch S2": 229.0},
    "Furniture": {"Ergo Office Chair": 279.0, "Standing Desk": 489.0,
                  "Bookshelf Oak": 159.0},
    "Office Supplies": {"Printer Paper A4": 7.5, "Gel Pens (12pk)": 9.9,
                        "Desk Organizer": 24.0, "Stapler Heavy Duty": 18.5},
    "Apparel": {"Rain Jacket": 79.0, "Running Shoes": 119.0, "Wool Sweater": 64.0},
}
REGIONS = {"North": 0.27, "South": 0.24, "East": 0.29, "West": 0.20}
MONTH_SEASONALITY = {1: 0.85, 2: 0.80, 3: 0.92, 4: 0.95, 5: 1.0, 6: 1.02,
                     7: 1.05, 8: 1.12, 9: 1.0, 10: 1.08}
UNIT_RANGE = {"Electronics": (1, 4), "Furniture": (1, 3),
              "Office Supplies": (5, 60), "Apparel": (1, 6)}


def generate(n_orders: int = 6000) -> pd.DataFrame:
    rng = np.random.default_rng(SEED)
    days = pd.date_range("2026-01-01", "2026-10-31", freq="D")
    day_weights = np.array([MONTH_SEASONALITY[d.month] for d in days])
    # Weekends slightly busier for retail.
    day_weights *= np.where(days.day_of_week >= 5, 1.15, 1.0)
    day_weights /= day_weights.sum()

    rows = []
    cats = list(CATALOG)
    cat_w = np.array([0.30, 0.18, 0.32, 0.20])
    for _ in range(n_orders):
        date = days[rng.choice(len(days), p=day_weights)]
        region = rng.choice(list(REGIONS), p=list(REGIONS.values()))
        cat = rng.choice(cats, p=cat_w)
        # Demand shift: Electronics orders in West/North drop in September.
        if cat == "Electronics" and date.month == 9 and region in ("West", "North"):
            if rng.random() < 0.55:
                cat = rng.choice(["Office Supplies", "Apparel"])
        product = rng.choice(list(CATALOG[cat]))
        base_price = CATALOG[cat][product]
        price = round(base_price * rng.uniform(0.97, 1.03), 2)
        lo, hi = UNIT_RANGE[cat]
        units = int(rng.integers(lo, hi + 1))
        discount = float(rng.choice([0.0, 0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.35],
                                    p=[0.35, 0.15, 0.15, 0.12, 0.10, 0.07, 0.04, 0.02]))
        # Heavier promotions on Laptops in Sep (another real driver to find).
        if product == "Laptop Pro 14" and date.month == 9:
            discount = max(discount, 0.20)
        rows.append({
            "order_date": date.strftime("%Y-%m-%d"),
            "region": region,
            "category": cat,
            "product": product,
            "units": units,
            "unit_price": price,
            "discount": discount,
        })

    df = pd.DataFrame(rows).sort_values("order_date", kind="stable").reset_index(drop=True)

    # Realistic data-quality issues.
    nan_idx = rng.choice(len(df), size=12, replace=False)
    df.loc[nan_idx[:8], "discount"] = np.nan
    df.loc[nan_idx[8:], "region"] = np.nan
    dup_idx = rng.choice(len(df), size=10, replace=False)
    df = pd.concat([df, df.iloc[dup_idx]], ignore_index=True)
    df = df.sort_values("order_date", kind="stable").reset_index(drop=True)
    return df


if __name__ == "__main__":
    data = generate()
    data.to_csv(OUT, index=False)
    print(f"Wrote {len(data):,} rows to {OUT}")
