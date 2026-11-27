import pandas as pd

def load_bank(path):
    df = pd.read_csv(path, parse_dates=["date"])
    df["description"] = df["description"].str.strip().str.upper()
    df["amount"] = df["amount"].round(2)
    df["source"] = "BANK"
    return df

def load_gl(path):
    df = pd.read_csv(path, parse_dates=["date"])
    df["description"] = df["description"].str.strip().str.upper()
    df["debit"] = df["debit"].fillna(0)
    df["credit"] = df["credit"].fillna(0)
    df["amount"] = (df["debit"] - df["credit"]).round(2)
    df["source"] = "GL"
    return df[["date", "description", "amount", "source", "account"]]
