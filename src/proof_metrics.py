"""v78 proof metrics: honest, session-scoped run counts.

Every reconciliation run (real close run or the labeled
practice demo) appends one entry to the session's run log.
The Dashboard strip reads only this log - nothing is
seeded, backfilled or invented. A fresh visitor sees
zeros until a run actually happens in their session;
the one-click demo is the fastest honest way to see
real numbers. Minutes saved is an estimate and is
labelled as one wherever it is shown: roughly one
minute of manual ticking-and-checking per matched line.
"""

LOG_KEY = "proof_runs"
MINUTES_PER_MATCHED_LINE_EST = 1.0


def record_run(session, kind, matched, unmatched_bank,
               unmatched_gl, unexplained, demo=False):
    """Append one run to the session log. Never raises:
    metrics must not break the accounting work."""
    try:
        log = session.get(LOG_KEY)
        if log is None:
            log = []
            session[LOG_KEY] = log
        log.append({
            "kind": str(kind),
            "matched": int(matched),
            "unmatched_bank": int(unmatched_bank),
            "unmatched_gl": int(unmatched_gl),
            # None = not verified (no balances entered).
            "unexplained": (
                None if unexplained is None
                else round(float(unexplained), 2)),
            "demo": bool(demo),
        })
    except Exception:
        pass


def summarize(session):
    """Totals from the session run log only."""
    log = []
    try:
        log = list((session or {}).get(LOG_KEY) or [])
    except Exception:
        log = []
    real = [r for r in log if not r.get("demo")]
    demo = [r for r in log if r.get("demo")]
    matched = sum(r.get("matched", 0) for r in log)
    last = log[-1] if log else None
    return {
        "recs_drafted": len(log),
        "real_runs": len(real),
        "demo_runs": len(demo),
        "transactions_matched": matched,
        "last_unexplained": (last.get("unexplained")
                             if last else None),
        "minutes_saved_est": round(
            matched * MINUTES_PER_MATCHED_LINE_EST),
    }
