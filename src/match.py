import pandas as pd

def match_exact(bank, gl):
    # Pair one bank line with one GL line. Two lines with the same date
    # and amount are numbered 1, 2, ... on each side, so two bank lines
    # against one GL line give one match and one open item.
    keys = ["date", "amount"]
    bank = bank.assign(_nth=bank.groupby(keys).cumcount())
    gl = gl.assign(_nth=gl.groupby(keys).cumcount())
    merged = bank.merge(gl, on=keys + ["_nth"], suffixes=("_bank", "_gl"), how="outer", indicator=True)
    merged = merged.drop(columns="_nth")
    matched = merged[merged["_merge"] == "both"]
    unmatched = merged[merged["_merge"] != "both"]
    return matched, unmatched

def run_match():
    from src.clean import load_bank, load_gl
    bank = load_bank("data/bank.csv")
    gl = load_gl("data/gl_cash.csv")
    matched, unmatched = match_exact(bank, gl)
    print("Matched:", len(matched))
    print("Unmatched:", len(unmatched))
    print(unmatched[["date", "amount", "_merge"]])
    return matched, unmatched

if __name__ == "__main__":
    run_match()
