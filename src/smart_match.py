import pandas as pd
from rapidfuzz import fuzz
from src.clean import load_bank, load_gl

def smart_match(bank, gl, day_tolerance=3, min_score=70):
    bank = bank.reset_index(drop=True).copy()
    gl = gl.reset_index(drop=True).copy()
    gl_used = set()
    matched_bank = set()
    results = []

    for i, b in bank.iterrows():
        for j, g in gl.iterrows():
            if j in gl_used:
                continue
            if b["date"] == g["date"] and b["amount"] == g["amount"]:
                gl_used.add(j)
                matched_bank.add(i)
                results.append({
                    "date_bank": b["date"], "description_bank": b["description"],
                    "amount": b["amount"],
                    "date_gl": g["date"], "description_gl": g["description"],
                    "match_type": "Exact", "confidence": 100,
                    "reason": "Same date and same amount",
                })
                break

    for i, b in bank.iterrows():
        if i in matched_bank:
            continue
        best_j, best_score = None, -1
        for j, g in gl.iterrows():
            if j in gl_used:
                continue
            if b["amount"] != g["amount"]:
                continue
            days = abs((b["date"] - g["date"]).days)
            if days > day_tolerance:
                continue
            score = fuzz.token_set_ratio(b["description"], g["description"])
            if score > best_score:
                best_j, best_score = j, score
        if best_j is not None and best_score >= min_score:
            g = gl.loc[best_j]
            days = abs((b["date"] - g["date"]).days)
            gl_used.add(best_j)
            matched_bank.add(i)
            results.append({
                "date_bank": b["date"], "description_bank": b["description"],
                "amount": b["amount"],
                "date_gl": g["date"], "description_gl": g["description"],
                "match_type": "Likely", "confidence": round(best_score),
                "reason": f"Same amount, dates {days} day(s) apart, descriptions {round(best_score)}% similar",
            })

    matched = pd.DataFrame(results, columns=[
        "date_bank", "description_bank", "amount", "date_gl",
        "description_gl", "match_type", "confidence", "reason"])
    unmatched_bank = bank.drop(index=list(matched_bank))
    unmatched_gl = gl.drop(index=list(gl_used))
    return matched, unmatched_bank, unmatched_gl

def run_smart():
    bank = load_bank("data/bank.csv")
    gl = load_gl("data/gl_cash.csv")
    matched, unmatched_bank, unmatched_gl = smart_match(bank, gl)
    print("Exact matches:", (matched["match_type"] == "Exact").sum())
    print("Likely matches:", (matched["match_type"] == "Likely").sum())
    print("Unmatched bank lines:", len(unmatched_bank))
    print("Unmatched GL lines:", len(unmatched_gl))
    print(matched[["description_bank", "amount", "match_type", "confidence", "reason"]].to_string())
    return matched, unmatched_bank, unmatched_gl

if __name__ == "__main__":
    run_smart()
