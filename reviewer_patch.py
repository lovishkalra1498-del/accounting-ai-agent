"""v43 patch: add the Reviewer Agent to the Payroll ledger tab.

Run from the repo root:  python reviewer_patch.py
Anchors on the exact end of the ledger tab's Download button
block in src/app.py (must appear exactly once, or the patch
aborts without writing). Adds a "Reviewer Agent" section with
a "Review this page" button that runs
src/reviewer.review_payroll_ledger over every saved paycheck
in the ledger and shows the review note. Flags only - the
reviewer changes nothing.
"""

PATH = "src/app.py"

with open(PATH, "r", encoding="utf-8") as f:
    src = f.read()

original = src

old = """                key="pay_ledger_download")

    with _pay_tab_w2:
"""

new = """                key="pay_ledger_download")

        # --- v43: Reviewer Agent - payroll ledger review ---
        _pay_st.divider()
        _pay_st.subheader("Reviewer Agent")
        _pay_st.caption(
            "A second pair of eyes. The Reviewer independently "
            "re-checks every saved paycheck in the ledger - "
            "gross minus deductions equals net, Social Security "
            "and Medicare recomputed - and only flags problems. "
            "It changes nothing; you decide.")
        if len(_pay_ledger) == 0:
            _pay_st.caption(
                "Save a paycheck to the ledger first - the "
                "Reviewer checks saved paychecks.")
        elif _pay_st.button(
                "Review this page", key="pay_review_btn"):
            try:
                from src.reviewer import (
                    review_payroll_ledger as _rev_payroll)
                _pay_st.session_state["pay_review_findings"] = (
                    _rev_payroll(_pay_ledger.to_dict("records")))
            except Exception as _rev_exc:
                _pay_st.error("Review failed: " + str(_rev_exc))
        if "pay_review_findings" in _pay_st.session_state:
            _rev_findings = _pay_st.session_state[
                "pay_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                _pay_st.error(
                    "Reviewer found " + str(len(_rev_problems))
                    + " problem(s):")
                for _f in _rev_problems:
                    _pay_st.warning(_f["message"])
            elif len(_pay_ledger) > 0:
                _pay_st.success(
                    "Reviewer: everything verified - every "
                    "saved paycheck re-checked, no problems "
                    "found.")
            for _f in _rev_notes:
                _pay_st.info(_f["message"])

    with _pay_tab_w2:
"""

assert src.count(old) == 1, "Anchor not found exactly once"
src = src.replace(old, new)

with open(PATH, "w", encoding="utf-8") as f:
    f.write(src)

print("PATCHED OK - app.py %d -> %d bytes" % (len(original), len(src)))
