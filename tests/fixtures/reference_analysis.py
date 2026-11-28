"""Reference analysis script that follows the Coder contract (used by validator & sandbox tests).

NOT used by the application at runtime - the app only runs LLM-generated code.
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import StrMethodFormatter
import pandas as pd

DATA_PATH = Path("/data/sales_2026.csv")
OUTPUT_DIR = Path("/output")
CHARTS_DIR = OUTPUT_DIR / "charts"
CHARTS_DIR.mkdir(parents=True, exist_ok=True)

df = pd.read_csv(DATA_PATH)
n_dupes = int(df.duplicated().sum())
df = df.drop_duplicates().reset_index(drop=True)
missing_discount = int(df["discount"].isna().sum())
df["discount"] = df["discount"].fillna(0.0)
df["order_date"] = pd.to_datetime(df["order_date"], format="%Y-%m-%d")
df["month"] = df["order_date"].dt.to_period("M").astype(str)
df["revenue"] = df["units"] * df["unit_price"] * (1 - df["discount"])

by_cat = (df[df["month"].isin(["2026-08", "2026-09"])]
          .pivot_table(index="category", columns="month", values="revenue", aggfunc="sum", fill_value=0.0)
          .sort_index())
by_cat["change"] = by_cat["2026-09"] - by_cat["2026-08"]
by_cat["pct_change"] = by_cat["change"] / by_cat["2026-08"] * 100

fig, ax = plt.subplots(figsize=(10, 6))
by_cat[["2026-08", "2026-09"]].plot(kind="bar", ax=ax)
ax.set_title("Revenue by Category: August vs September 2026")
ax.set_xlabel("Category")
ax.set_ylabel("Revenue (USD)")
ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
ax.tick_params(axis="x", rotation=0)
fig.tight_layout()
fig.savefig(CHARTS_DIR / "category_trend.png", dpi=120)
plt.close(fig)

worst = by_cat["change"].idxmin()
results = {
    "question": "Why did revenue decline in September compared to August?",
    "metrics": {
        "revenue_usd_2026_08": round(float(by_cat["2026-08"].sum()), 2),
        "revenue_usd_2026_09": round(float(by_cat["2026-09"].sum()), 2),
        "largest_decline_category_change_usd": round(float(by_cat.loc[worst, "change"]), 2),
    },
    "tables": {
        "revenue_by_category": [
            {"category": str(k), "aug_usd": round(float(r["2026-08"]), 2), "sep_usd": round(float(r["2026-09"]), 2),
             "pct_change": round(float(r["pct_change"]), 2)}
            for k, r in by_cat.iterrows()
        ]
    },
    "data_quality": {"duplicates_removed": n_dupes, "missing_discount_rows": missing_discount,
                     "notes": ["Missing discount treated as 0."]},
    "charts": [{"file": "charts/category_trend.png", "title": "Revenue by Category: August vs September 2026"}],
}
with open(OUTPUT_DIR / "results.json", "w") as f:
    json.dump(results, f, indent=2, default=str)

print(f"Largest decline: {worst} ({results['metrics']['largest_decline_category_change_usd']:,.2f} USD)")
for row in results["tables"]["revenue_by_category"]:
    print(f"{row['category']}: Aug {row['aug_usd']:,.2f} -> Sep {row['sep_usd']:,.2f} ({row['pct_change']:+.2f}%)")
