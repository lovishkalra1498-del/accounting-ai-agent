"""v79 saved workspaces: your work survives the tab.

Honest design for Streamlit Cloud: the server
filesystem is ephemeral and shared between
visitors, so Mira does NOT store your work on the
server - that would mix one visitor's numbers
with another's and vanish on reboot anyway.
Instead, one click downloads a workspace file
(JSON) to YOUR device, and one upload restores
it tomorrow: bank rec results, close checklist
state (owners, due dates, manual confirms, log),
Reviewer/radar flags, payroll ledger and the
proof-metrics run log. The file lives where you
put it; nothing is kept server-side.

Restore is defensive: size limit, schema tag and
version check, type checks on every section, row
caps, and plain JSON parsing only - a workspace
file can never execute code.
"""
import json
import math
from datetime import date, datetime

SCHEMA = "mira-workspace"
VERSION = 1
MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 20000
MAX_LOG = 500

# Session keys holding plain JSON-safe values.
_PLAIN_KEYS = (
    "proof_runs", "close_na", "close_assignments",
    "close_log", "close_review_findings",
    "close_radar_findings", "close_radar_reviewed",
    "pay_result", "pay_result_name", "radar_run_log",
    "recurring_csv",
)
# Session keys holding a dict of DataFrames.
_FRAME_DICT_KEYS = ("result", "demo_result")
# Session keys holding a single DataFrame.
_FRAME_KEYS = ("pay_ledger",)
# Reader results: {"frame": DataFrame, ...} - keep
# the frame so checklist evidence survives.
_READER_KEYS = ("rcpt_result", "inv_result")
# AP/AR result frames used by the checklist.
_APAR_FRAMES = ("detail", "open")


def _clean(value):
    """JSON-safe copy: dates to ISO, NaN/inf to
    None, tuples to lists, anything exotic to str."""
    if value is None or isinstance(
            value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _clean(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    # pandas Timestamp / numpy scalars land here.
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return iso()
        except Exception:
            pass
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _clean(item())
        except Exception:
            pass
    return str(value)


def _encode_frame(df):
    if df is None:
        return None
    try:
        cols = [str(c) for c in df.columns]
        rows = df.head(MAX_ROWS).to_dict("records")
    except Exception:
        return None
    return {"columns": cols,
            "rows": _clean(rows)}


def _decode_frame(data):
    import pandas as pd

    if not isinstance(data, dict):
        return None
    cols = data.get("columns")
    rows = data.get("rows")
    if (not isinstance(cols, list)
            or not isinstance(rows, list)
            or len(rows) > MAX_ROWS
            or not all(isinstance(c, str)
                       for c in cols)
            or not all(isinstance(r, dict)
                       for r in rows)):
        return None
    df = pd.DataFrame(rows, columns=cols)
    # Restore date columns the rec engine expects
    # as dates (ISO strings in the file).
    for col in df.columns:
        if "date" in str(col).lower():
            try:
                parsed = pd.to_datetime(
                    df[col], errors="coerce")
                if parsed.notna().any():
                    df[col] = parsed
            except Exception:
                pass
    return df


def build_workspace(session):
    """Snapshot the work-bearing session keys."""
    get = (session or {}).get
    ws = {
        "schema": SCHEMA,
        "version": VERSION,
        "saved_at": datetime.now().isoformat(
            timespec="seconds"),
        "plain": {},
        "frame_dicts": {},
        "frames": {},
        "readers": {},
        "apar": {},
    }
    for key in _PLAIN_KEYS:
        val = get(key)
        if val is not None:
            ws["plain"][key] = _clean(val)
    for key in _FRAME_DICT_KEYS:
        val = get(key) or {}
        frames = {}
        for name, df in val.items():
            enc = _encode_frame(df)
            if enc is not None:
                frames[str(name)] = enc
        if frames:
            ws["frame_dicts"][key] = frames
        # demo unexplained figure rides along.
        if key == "demo_result" and val.get(
                "unexplained") is not None:
            ws["plain"]["demo_unexplained"] = float(
                val["unexplained"])
    for key in _FRAME_KEYS:
        enc = _encode_frame(get(key))
        if enc is not None and enc["rows"]:
            ws["frames"][key] = enc
    for key in _READER_KEYS:
        val = get(key) or {}
        enc = _encode_frame(val.get("frame"))
        if enc is not None and enc["rows"]:
            ws["readers"][key] = enc
    apar = get("apar_result") or {}
    for name in _APAR_FRAMES:
        enc = _encode_frame(apar.get(name))
        if enc is not None:
            ws["apar"][name] = enc
    return ws


def workspace_bytes(session):
    return json.dumps(
        build_workspace(session)).encode("utf-8")


def parse_workspace(raw):
    """Validate an uploaded workspace file.
    Returns (workspace_dict, error_message)."""
    if raw is None:
        return None, "No file was read."
    if len(raw) > MAX_BYTES:
        return None, (
            "That file is over the 10 MB workspace "
            "limit, so it was not restored.")
    try:
        ws = json.loads(raw.decode("utf-8"))
    except Exception:
        return None, (
            "That file is not a Mira workspace "
            "file (it is not readable JSON).")
    if not isinstance(ws, dict):
        return None, "That file is not a Mira workspace."
    if ws.get("schema") != SCHEMA:
        return None, (
            "That file is not a Mira workspace "
            "file - save one from the Dashboard "
            "first, then restore that file.")
    if ws.get("version") != VERSION:
        return None, (
            "That workspace file is version "
            + str(ws.get("version"))
            + "; this Mira reads version "
            + str(VERSION) + ".")
    for section in ("plain", "frame_dicts",
                    "frames", "readers", "apar"):
        if not isinstance(ws.get(section, {}), dict):
            return None, (
                "That workspace file is damaged "
                "(bad " + section + " section).")
    return ws, None


def apply_workspace(session, ws):
    """Restore a validated workspace into the
    session. Returns a list of what came back,
    in plain words. Never raises on bad sections:
    they are skipped and reported."""
    restored = []
    plain = ws.get("plain") or {}
    for key in _PLAIN_KEYS:
        if key in plain:
            session[key] = plain[key]
            restored.append(key)
    for key in _FRAME_DICT_KEYS:
        frames = (ws.get("frame_dicts") or {}).get(
            key) or {}
        out = {}
        for name, enc in frames.items():
            df = _decode_frame(enc)
            if df is not None:
                out[name] = df
        if out:
            if key == "demo_result" and plain.get(
                    "demo_unexplained") is not None:
                out["unexplained"] = float(
                    plain["demo_unexplained"])
            session[key] = out
            restored.append(key)
    for key in _FRAME_KEYS:
        df = _decode_frame(
            (ws.get("frames") or {}).get(key))
        if df is not None and len(df):
            session[key] = df
            session["pay_ledger_loaded"] = True
            restored.append(key)
    for key in _READER_KEYS:
        df = _decode_frame(
            (ws.get("readers") or {}).get(key))
        if df is not None and len(df):
            session[key] = {"frame": df}
            restored.append(key)
    apar = {}
    for name in _APAR_FRAMES:
        df = _decode_frame(
            (ws.get("apar") or {}).get(name))
        if df is not None:
            apar[name] = df
    if apar:
        session["apar_result"] = apar
        restored.append("apar_result")
    return restored


_LABELS = {
    "proof_runs": "proof-metrics run log",
    "close_na": "close manual confirms",
    "close_assignments": "checklist owners/due dates",
    "close_log": "close checklist log",
    "close_review_findings": "Reviewer flags",
    "close_radar_findings": "anomaly flags",
    "close_radar_reviewed": "anomaly reviews",
    "pay_result": "last paycheck",
    "pay_result_name": "paycheck name",
    "radar_run_log": "radar run log",
    "recurring_csv": "recurring list",
    "result": "bank rec / close pack results",
    "demo_result": "demo rec result",
    "pay_ledger": "payroll ledger",
    "rcpt_result": "receipts read",
    "inv_result": "invoices read",
    "apar_result": "AP/AR reconciliation",
}


def describe_restored(keys):
    return [_LABELS.get(k, k) for k in keys]
