import pandas as pd
from rapidfuzz import fuzz

def row_amount(r):
    if "amount" in r and pd.notna(r["amount"]):
        return float(r["amount"])
    return float(r["debit"]) - float(r["credit"])

def explain_unmatched(unmatched_bank, unmatched_gl):
    rows = []
    for _, r in unmatched_bank.iterrows():
        amt = row_amount(r)
        desc = str(r["description"])
        low = desc.lower()
        if any(w in low for w in ["fee", "charge", "interest", "commission"]):
            what = "This looks like a bank charge or interest item. It is in the bank statement but not in the books."
            action = "Record it in the GL (bank charges as an expense, interest as income). It will then match on the next run."
        elif amt > 0:
            what = "Money came into the bank but it is not recorded in the books."
            action = "Check if it is a customer receipt or a direct credit, then record it in the GL."
        else:
            what = "Money left the bank but it is not recorded in the books."
            action = "Find what this payment was for, then record it in the GL."
        rows.append({"source": "Bank only", "date": r["date"], "description": desc,
                     "amount": amt, "what_this_means": what, "what_to_do": action})
    for _, r in unmatched_gl.iterrows():
        amt = row_amount(r)
        desc = str(r["description"])
        if amt > 0:
            what = "Recorded in the books but the bank does not show it yet - usually a deposit in transit, sent near month-end."
            action = "It should appear in next month's statement. If it is more than a few days old, check with the bank."
        else:
            what = "Recorded in the books but the bank does not show it yet - usually an outstanding check the receiver has not cashed."
            action = "Leave it as outstanding for now. If it is over 30 days old, follow up with the payee."
        rows.append({"source": "GL only", "date": r["date"], "description": desc,
                     "amount": amt, "what_this_means": what, "what_to_do": action})
    return pd.DataFrame(rows, columns=["source", "date", "description", "amount", "what_this_means", "what_to_do"])

def digits_of(n):
    # Work in cents: 45.10 and 45.30 are not the same digits.
    return sorted(str(int(round(abs(n) * 100))))

def find_near_misses(unmatched_bank, unmatched_gl):
    rows = []
    for _, b in unmatched_bank.iterrows():
        b_amt = row_amount(b)
        b_date = pd.to_datetime(b["date"])
        for _, g in unmatched_gl.iterrows():
            g_amt = row_amount(g)
            g_date = pd.to_datetime(g["date"])
            days = abs((b_date - g_date).days)
            if b_amt == g_amt and days > 3:
                reason = ("Same amount but the dates are " + str(days) + " days apart. "
                          "This may be the same item recorded on a different date - "
                          "check for a clearing delay or a wrong date in the books.")
            elif b_amt != 0 and round(b_amt + g_amt, 2) == 0:
                reason = ("Same amount but the opposite sign (" +
                          format(b_amt, ",.2f") + " vs " + format(g_amt, ",.2f") +
                          "). Check if the books have the debit and credit "
                          "the wrong way round.")
            elif b_amt != g_amt and digits_of(b_amt) == digits_of(g_amt):
                reason = ("Amounts differ by " + format(abs(b_amt - g_amt), ",.2f") +
                          " and use the same digits in a different order (" +
                          format(b_amt, ",.2f") + " vs " + format(g_amt, ",.2f") +
                          "). Classic sign of a transposed-digit typing error.")
            elif b_amt != g_amt and fuzz.token_set_ratio(str(b["description"]), str(g["description"])) >= 70:
                reason = ("Descriptions look like the same item but the amounts differ by " +
                          format(abs(b_amt - g_amt), ",.2f") +
                          ". Check for a partial payment or a typing error.")
            else:
                continue
            rows.append({"bank_date": b["date"], "bank_description": str(b["description"]),
                         "bank_amount": b_amt, "gl_date": g["date"],
                         "gl_description": str(g["description"]), "gl_amount": g_amt,
                         "possible_reason": reason})
    return pd.DataFrame(rows, columns=["bank_date", "bank_description", "bank_amount",
                                       "gl_date", "gl_description", "gl_amount", "possible_reason"])
