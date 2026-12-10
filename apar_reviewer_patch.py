"""v44 patch: add the Reviewer Agent to the AP/AR pages.

Run from the repo root:  python apar_reviewer_patch.py
Anchors on the AP/AR result block's Download button in
src/app.py (must appear exactly once, or the patch aborts
without writing). Adds a "Reviewer Agent" section under the
reconciliation results with a "Review this page" button that
runs src/reviewer.review_apar over the finished
reconciliation - amount minus paid equals remaining,
overpayments flagged, unmatched payments noted. Flags
only - the reviewer changes nothing.
"""

PATH = "src/app.py"

with open(PATH, "r", encoding="utf-8") as f:
    src = f.read()

original = src

old = """            key="apar_download",
        )

elif _page == "Payroll":
"""

new = """            key="apar_download",
        )

        # --- v44: Reviewer Agent - AP/AR reconciliation review ---
        _apar_st.divider()
        _apar_st.subheader("Reviewer Agent")
        _apar_st.caption(
            "A second pair of eyes. The Reviewer independently "
            "re-checks this reconciliation - invoice amount "
            "minus paid equals the remaining balance on every "
            "row, overpayments flagged, unmatched payments "
            "counted - and only flags problems. It changes "
            "nothing; you decide.")
        if _apar_st.button("Review this page", key="apar_review_btn"):
            try:
                from src.reviewer import review_apar as _rev_apar
                _apar_st.session_state["apar_review_findings"] = (
                    _rev_apar(_apar_d.to_dict("records"),
                              _apar_u.to_dict("records")))
            except Exception as _rev_exc:
                _apar_st.error("Review failed: " + str(_rev_exc))
        if "apar_review_findings" in _apar_st.session_state:
            _rev_findings = _apar_st.session_state[
                "apar_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                _apar_st.error(
                    "Reviewer found " + str(len(_rev_problems))
                    + " problem(s):")
                for _f in _rev_problems:
                    _apar_st.warning(_f["message"])
            else:
                _apar_st.success(
                    "Reviewer: everything verified - every "
                    "row of this reconciliation re-checked, "
                    "no problems found.")
            for _f in _rev_notes:
                _apar_st.info(_f["message"])

elif _page == "Payroll":
"""

assert src.count(old) == 1, "Anchor not found exactly once"
src = src.replace(old, new)

with open(PATH, "w", encoding="utf-8") as f:
    f.write(src)

print("PATCHED OK - app.py %d -> %d bytes" % (len(original), len(src)))
