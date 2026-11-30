"""Learn recurring tasks from bank history (v1.2 power-up 4).

Scans past bank transactions and finds items that repeat month
after month - rent, bank charges, subscriptions, payroll - and
suggests them as recurring tasks. The accountant reviews the
suggestions and decides which ones to add; nothing is added or
posted automatically.
"""

import re

import pandas as pd

CONFIDENCE_ORDER = {"High": 0, "Medium": 1, "Low": 2}


def _normalise(description):
    text = str(description).upper()
    text = re.sub(r"\d+", " ", text)
    text = re.sub(r"[^A-Z ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def learn_recurring(bank):
    """bank: DataFrame with date, description, amount columns.

    Returns a DataFrame of suggested recurring items with columns
    item, times_seen, months_seen, avg_amount, amount_type,
    typical_day, last_seen, confidence, suggestion - best first.
    An item must appear in at least 2 different months to count.
    """
    empty = pd.DataFrame(columns=[
        "item", "times_seen", "months_seen", "avg_amount",
        "amount_type", "typical_day", "last_seen", "confidence",
        "suggestion",
    ])
    if bank is None or len(bank) == 0:
        return empty
    df = bank.copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    df = df.dropna(subset=["date", "amount"])
    if len(df) == 0:
        return empty
    df["key"] = df["description"].map(_normalise)
    df = df[df["key"] != ""]
    if len(df) == 0:
        return empty
    df["month"] = df["date"].dt.to_period("M")

    rows = []
    for key, group in df.groupby("key"):
        months_seen = int(group["month"].nunique())
        if months_seen < 2:
            continue
        amounts = group["amount"].astype(float)
        avg = round(float(amounts.mean()), 2)
        spread = float(amounts.max() - amounts.min())
        tolerance = max(1.00, abs(avg) * 0.01)
        fixed = spread <= tolerance
        if months_seen >= 3 and fixed:
            confidence = "High"
        elif months_seen >= 3 or fixed:
            confidence = "Medium"
        else:
            confidence = "Low"
        item = str(group["description"].mode().iloc[0])
        typical_day = int(group["date"].dt.day.median())
        last_seen = group["date"].max().strftime("%Y-%m-%d")
        direction = "money out" if avg < 0 else "money in"
        suggestion = (
            "Suggested recurring task: " + item + " - about "
            + format(abs(avg), ",.2f") + " " + direction
            + " every month, usually around day "
            + str(typical_day)
            + ". Add it to your recurring tasks if it should be "
            "drafted every month."
        )
        rows.append({
            "item": item,
            "times_seen": int(len(group)),
            "months_seen": months_seen,
            "avg_amount": avg,
            "amount_type": "Fixed" if fixed else "Varies",
            "typical_day": typical_day,
            "last_seen": last_seen,
            "confidence": confidence,
            "suggestion": suggestion,
        })

    if not rows:
        return empty
    out = pd.DataFrame(rows)
    out["_rank"] = out["confidence"].map(CONFIDENCE_ORDER)
    out["_size"] = out["avg_amount"].abs()
    out = out.sort_values(
        ["_rank", "_size"], ascending=[True, False]
    )
    out = out.drop(columns=["_rank", "_size"]).reset_index(drop=True)
    return out
