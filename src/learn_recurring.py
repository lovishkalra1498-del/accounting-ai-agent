"""Learn recurring tasks from bank history (v1.2 power-up 4).

Scans past bank transactions and finds items that repeat month
after month - rent, bank charges, subscriptions, payroll - and
suggests them as recurring tasks. The accountant reviews the
suggestions and decides which ones to add; nothing is added or
posted automatically.

v1.3 adds the approve flow: build_recurring_rows() turns the
items the accountant approved (with the debit and credit
accounts they chose) into recurring-list rows, and
append_to_recurring() writes them into the recurring list CSV
that src/recurring.py reads, skipping items already listed.
"""

import os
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


def build_recurring_rows(selections):
    """Turn approved selections into recurring-list rows.

    selections: a list of dicts with item, monthly_amount,
    account_debit and account_credit - the accounts the
    accountant chose on screen. Returns a DataFrame with
    columns item, monthly_amount, account_debit,
    account_credit, the format src/recurring.py reads.
    The amount is stored positive; the direction lives in
    the debit and credit accounts.
    """
    rows = []
    for sel in selections:
        rows.append({
            "item": str(sel["item"]).strip(),
            "monthly_amount": round(
                abs(float(sel["monthly_amount"])), 2
            ),
            "account_debit": str(sel["account_debit"]).strip(),
            "account_credit": str(sel["account_credit"]).strip(),
        })
    return pd.DataFrame(rows, columns=[
        "item", "monthly_amount", "account_debit",
        "account_credit",
    ])


def merge_recurring(existing, new_rows):
    """Add approved rows to a recurring list.

    New rows follow the existing columns; a "type" column is
    filled with "Learned". An item already in the list (same
    name, ignoring case, digits and punctuation) is skipped.
    Returns (combined_df, added_df, skipped_items).
    """
    columns = ["item", "monthly_amount", "account_debit",
               "account_credit"]
    if existing is None or "item" not in existing.columns:
        existing = pd.DataFrame(columns=columns)
    else:
        columns = list(existing.columns)
    have = {_normalise(name) for name in existing["item"]}
    added, skipped = [], []
    for _, row in new_rows.iterrows():
        if _normalise(row["item"]) in have:
            skipped.append(str(row["item"]))
            continue
        added.append({
            col: "Learned" if col == "type" else row.get(col, "")
            for col in columns})
        have.add(_normalise(row["item"]))
    added_df = pd.DataFrame(added, columns=columns)
    combined = (added_df if not len(existing) else existing
                if not len(added_df) else pd.concat(
                    [existing, added_df], ignore_index=True))
    return combined, added_df, skipped


def append_to_recurring(new_rows, path):
    """merge_recurring for a CSV file, for command-line use. The
    web app keeps the list in the user's session instead."""
    existing = None
    if os.path.exists(path) and os.path.getsize(path) > 0:
        try:
            existing = pd.read_csv(path)
        except Exception:
            existing = None
    combined, added, skipped = merge_recurring(existing, new_rows)
    if len(added):
        combined.to_csv(path, index=False)
    return added, skipped
