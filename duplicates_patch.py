"""v42 patch: wire duplicate-payment warnings into the AP/AR page.

Run from the repo root:  python duplicates_patch.py
Patches src/app.py in three places, each anchored on an exact
string that must appear exactly once, or the patch aborts
without writing anything:

1. In the Run AP/AR handler, after reconcile_ap_ar returns:
   compute duplicate warnings from the uploaded bills and
   payments frames (Accounts Payable side only), using
   src/duplicates.find_duplicate_warnings.
2. Store the warnings in session_state["apar_result"].
3. In the results block, show them as st.warning lines under
   a "Duplicate-payment warnings" subheader. Warnings only -
   nothing is changed, blocked, or deleted.
"""
import sys

PATH = "src/app.py"

with open(PATH, "r", encoding="utf-8") as f:
    src = f.read()

original = src

# ---------- Anchor 1: compute warnings after the reconcile ----------
a1_old = """                _apar_detail, _apar_open, _apar_unmatched = _apar_reconcile(
                    _apar_inv, _apar_pay
                )
"""
a1_new = """                _apar_detail, _apar_open, _apar_unmatched = _apar_reconcile(
                    _apar_inv, _apar_pay
                )
                # --- v42: duplicate-payment warnings (AP side) ---
                _apar_dup_warnings = []
                if _apar_side == "Accounts Payable":
                    try:
                        from src.duplicates import (
                            find_duplicate_warnings as _dup_find)


                        def _dup_records(_frame, _kind):
                            _recs = []
                            _cols = list(_frame.columns)

                            def _pick(_names):
                                for _n in _names:
                                    if _n in _cols:
                                        return _n
                                return None

                            _c_party = _pick(["party", "vendor", "name"])
                            _c_amt = _pick(["amount", "invoice_amount"])
                            _c_date = _pick(
                                ["date", "invoice_date", "bill_date"])
                            _c_inv = _pick(
                                ["invoice_no", "invoice", "invoice_number"])
                            for _i, _row in _frame.iterrows():
                                _recs.append({
                                    "vendor": (_row.get(_c_party)
                                               if _c_party else ""),
                                    "amount": (_row.get(_c_amt)
                                               if _c_amt else None),
                                    "date": (_row.get(_c_date)
                                             if _c_date else None),
                                    "invoice_no": (
                                        (_row.get(_c_inv) if _c_inv else "")
                                        if _kind == "bill" else ""),
                                    "ref": (
                                        ("Bill" if _kind == "bill"
                                         else "Payment")
                                        + " (row " + str(len(_recs) + 2) + ")"),
                                })
                            return _recs


                        _apar_dup_warnings = _dup_find(
                            _dup_records(_apar_inv, "bill"))
                        _apar_dup_warnings += _dup_find(
                            _dup_records(_apar_pay, "payment"))
                    except Exception:
                        _apar_dup_warnings = []
"""
assert src.count(a1_old) == 1, "Anchor 1 not found exactly once"
src = src.replace(a1_old, a1_new)

# ---------- Anchor 2: store warnings in the result dict ----------
a2_old = """                    "xlsx": _apar_buf.getvalue(),
"""
a2_new = """                    "xlsx": _apar_buf.getvalue(),
                    "dup_warnings": _apar_dup_warnings,
"""
assert src.count(a2_old) == 1, "Anchor 2 not found exactly once"
src = src.replace(a2_old, a2_new)

# ---------- Anchor 3: render warnings in the results block ----------
a3_old = """        _apar_st.subheader("All " + _apar_doc_word.lower() + "s — paid, partial, unpaid")
"""
a3_new = """        _apar_dups = _apar_r.get("dup_warnings") or []
        if _apar_dups:
            _apar_st.subheader("Duplicate-payment warnings")
            for _w in _apar_dups:
                _apar_st.warning(_w["message"])
            _apar_st.caption(
                "Warnings only - nothing was changed or blocked. "
                "If a pair is a genuine repeat payment, you can "
                "ignore its warning."
            )
        _apar_st.subheader("All " + _apar_doc_word.lower() + "s — paid, partial, unpaid")
"""
assert src.count(a3_old) == 1, "Anchor 3 not found exactly once"
src = src.replace(a3_old, a3_new)

with open(PATH, "w", encoding="utf-8") as f:
    f.write(src)

print("PATCHED OK - app.py %d -> %d bytes" % (len(original), len(src)))
