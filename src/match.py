import pandas as pd

def match_exact(bank, gl):
    merged = bank.merge(gl, on=["date", "amount"], suffixes=("_bank", "_gl"), how="outer", indicator=True)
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
