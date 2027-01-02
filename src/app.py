import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.explain import explain_unmatched, find_near_misses
from src.importer import import_bank, import_gl
import io
import pandas as pd
import streamlit as st
from src.clean import load_bank, load_gl
from src.match import match_exact
from src.recurring import make_journals
import src.recurring as _recurring
from src.smart_match import smart_match
from src.reconcile import tie_out, aging

st.set_page_config(page_title="Accounting AI Agent", page_icon="🧾", layout="wide")

# --- v93: optional social-login gate (Google / Microsoft via
# Streamlit's built-in OIDC auth). Inert - a complete no-op - until
# the [auth] block exists in Streamlit Secrets, so the app behaves
# exactly as before until sign-in is switched on. See
# src/auth_gate.py. ---
from src import chat_sidebar as _chats
from src.auth_gate import enforce_login as _enforce_login

_enforce_login()

# --- v97: Claude-style shell (theme, sidebar, home
# greeting) - src/layout_shell.py. The sidebar and
# greeting render through it; the theme CSS is
# emitted at the very end of this file. ---
from src import layout_shell as _shell

# --- v3.2: the old hero banner is gone - the
# mockup top banner below the sidebar nav is
# the only header now. ---


# --- Flexible upload for the three boxes below: CSV as before, or a
# PDF / photo, read into the same table and shown as a preview. ---
# --- v78 speed: the PDF/photo extractors pull in
# pdfplumber, dotenv and API-client code. Importing
# them at module level taxed every first render -
# including a visitor who only opens the Dashboard.
# They now load lazily, on the first upload read,
# through wrappers with the exact same call shape. ---
def _lazy_extractor(_module, _name):
    def _run(*_args, **_kwargs):
        import importlib as _il

        return getattr(
            _il.import_module(_module), _name)(
                *_args, **_kwargs)
    return _run


_TOP_EXTRACTORS = {
    ("bank", "pdf"): _lazy_extractor(
        "src.pdf_import", "extract_bank_pdf"),
    ("bank", "photo"): _lazy_extractor(
        "src.photo_import", "extract_bank_photo"),
    ("gl", "pdf"): _lazy_extractor(
        "src.flex_import", "extract_gl_pdf"),
    ("gl", "photo"): _lazy_extractor(
        "src.flex_import", "extract_gl_photo"),
    ("recurring", "pdf"): _lazy_extractor(
        "src.flex_import", "extract_recurring_pdf"),
    ("recurring", "photo"): _lazy_extractor(
        "src.flex_import", "extract_recurring_photo"),
    ("bills", "pdf"): _lazy_extractor(
        "src.flex_import", "extract_bills_pdf"),
    ("bills", "photo"): _lazy_extractor(
        "src.flex_import", "extract_bills_photo"),
    ("payments", "pdf"): _lazy_extractor(
        "src.flex_import", "extract_payments_pdf"),
    ("payments", "photo"): _lazy_extractor(
        "src.flex_import", "extract_payments_photo"),
}
_TOP_COLUMNS = {
    "bank": ["date", "description", "amount"],
    "gl": ["date", "description", "debit", "credit", "account"],
    "recurring": ["item", "type", "monthly_amount",
                  "account_debit", "account_credit"],
    "bills": ["date", "party", "invoice_no", "amount"],
    "payments": ["date", "party", "reference", "amount"],
}


def _top_kind(uploaded):
    ext = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""
    if ext == "csv":
        return "csv"
    if ext == "pdf":
        return "pdf"
    return "photo"


def _img_downscale(data):
    """Shrink an oversized photo before it is sent to
    the API (v52 speed patch; twin of
    chat.downscale_image_bytes - app.py's reader paths
    use this one). 1568 px on the longest side is the
    maximum Claude's vision pipeline uses, so a bigger
    phone photo is pure transfer time. Non-images,
    already-small images and undecodable files come
    back byte-for-byte unchanged; never raises."""
    try:
        if not data:
            return data
        import io as _io

        from PIL import Image as _PILImage
        from PIL import ImageOps as _PILOps

        _img = _PILImage.open(_io.BytesIO(data))
        if _img.format not in ("JPEG", "PNG", "WEBP"):
            return data
        _img = _PILOps.exif_transpose(_img)
        if max(_img.size) <= 1568:
            return data
        _img.thumbnail((1568, 1568))
        if _img.mode not in ("RGB", "L"):
            _img = _img.convert("RGB")
        _buf = _io.BytesIO()
        _img.save(_buf, format="JPEG", quality=82)
        return _buf.getvalue()
    except Exception:
        return data


def _cached_extract(tag, data, fn):
    """Run fn once per unique file content this session
    (v52 speed patch).

    fn is called with the (possibly downscaled) bytes;
    its result is kept in session state keyed by the
    MD5 of the ORIGINAL bytes, so re-uploading the same
    file or pressing Read again never calls the API
    twice for the same file. A result carrying an error
    (the receipt/invoice readers return (frame, error))
    is NOT cached, so a failed read can always be
    retried."""
    import hashlib as _hl

    _sig = _hl.md5(data).hexdigest()
    _store = st.session_state.get("_speed_extract_cache")
    if _store is None:
        _store = {}
        st.session_state["_speed_extract_cache"] = _store
    _key = tag + ":" + _sig
    if _key in _store:
        return _store[_key]
    _result = fn(_img_downscale(data))
    if not (isinstance(_result, tuple) and len(_result) == 2
            and _result[1]):
        _store[_key] = _result
    return _result


def _pair_candidates(tag, row, bank, fn):
    """Pairing candidates for one receipt/invoice
    row, computed once per unique (row, bank frame)
    content this session (v61 speed patch 2).

    find_matches (receipt_match / invoice_match) is
    a pure, deterministic function of the row and
    the bank frame, but the pairing sections used to
    call it for EVERY receipt/invoice on EVERY
    rerun - so one radio click re-scored every row
    against every bank line (~115 ms per row
    against a 300-line statement, measured). The
    result is kept in session state keyed by the
    MD5 of the row's content plus the MD5 of the
    bank frame's content hash: identical inputs
    come back from the store, and any change to
    the row or the bank frame re-computes. Session
    state only - nothing is shared between users
    or sessions. If the content hash cannot be
    built, fn is called directly, exactly as
    before."""
    import hashlib as _hl

    try:
        _bank_sig = _hl.md5(
            pd.util.hash_pandas_object(bank, index=True)
            .values.tobytes()).hexdigest()
        _row_sig = _hl.md5(
            row.to_json(default_handler=str)
            .encode("utf-8")).hexdigest()
    except Exception:
        return fn(row, bank)
    _store = st.session_state.get("_speed_pair_cache")
    if _store is None:
        _store = {}
        st.session_state["_speed_pair_cache"] = _store
    _key = tag + ":" + _bank_sig + ":" + _row_sig
    if _key in _store:
        return _store[_key]
    _result = fn(row, bank)
    if len(_store) >= 400:
        _store.clear()
    _store[_key] = _result
    return _result


def _file_sig(_path):
    """(mtime_ns, size) of a data file, or None when
    it cannot be stat'ed. The fingerprint the v64
    memos below key on: a file that changes on disk
    always changes its fingerprint, so a memo can
    never serve stale content."""
    import os as _fs_os

    try:
        _st = _fs_os.stat(_path)
        return (_st.st_mtime_ns, _st.st_size)
    except Exception:
        return None


def _file_memo(_path, _kind, _load):
    """Run _load once per (path, kind, file
    version) this session (v64 smoothness patch).

    The Cash-Flow page used to re-read and re-parse
    data/recurring.csv and data/payroll_ledger.csv
    on EVERY rerun - every widget interaction on
    that page, including each cell edit in its
    manual-entry grid - and the Dashboard re-counted
    the ledger file's lines on every one of its
    reruns. The parse is a pure function of the
    file's bytes, so the result is kept in session
    state keyed by the file's (mtime, size)
    fingerprint: identical file, instant answer; a
    changed file re-loads on the next pass. Session
    state only - nothing is shared between users or
    sessions - and a load error is never memoised,
    so a failed read can always be retried (the
    callers keep their own try/except, exactly as
    before)."""
    _sig = _file_sig(_path)
    _store = st.session_state.get("_speed_file_cache")
    if _store is None:
        _store = {}
        st.session_state["_speed_file_cache"] = _store
    _key = _kind + ":" + _path
    if _sig is not None:
        _hit = _store.get(_key)
        if _hit is not None and _hit[0] == _sig:
            return _hit[1]
    _result = _load(_path)
    if _sig is not None:
        _store[_key] = (_sig, _result)
    return _result


def _file_csv_records(_path):
    """pd.read_csv(path).to_dict("records"),
    memoised per file version (see _file_memo).
    Raises exactly like the un-memoised calls
    did."""
    return _file_memo(
        _path, "records",
        lambda _p: pd.read_csv(_p).to_dict("records"))


def _file_csv_frame(_path):
    """pd.read_csv(path), memoised per file
    version (see _file_memo). Raises exactly like
    the un-memoised call did."""
    return _file_memo(_path, "frame", pd.read_csv)


def _file_nonempty_lines(_path):
    """Count of non-empty lines in a text file,
    memoised per file version (see _file_memo)."""
    def _count(_p):
        with open(_p, encoding="utf-8") as _f:
            return sum(1 for _line in _f
                       if _line.strip())

    return _file_memo(_path, "lines", _count)


def _avatar_b64(_path):
    """base64 of the Mira avatar PNG, read and
    encoded once per file version this session
    (v64).

    The panel header used to re-read and re-encode
    the 154 KB avatar on every rerun while the
    panel was open - and the panel sits on every
    page. Raises on a read error, exactly like the
    open() it replaces, so the caller's try/except
    still falls back to no image."""
    import base64 as _av_b64

    def _load(_p):
        with open(_p, "rb") as _f:
            return _av_b64.b64encode(_f.read()).decode()

    return _file_memo(_path, "avatar", _load)


def _v65_toggle(_key, _show_label, _hide_label):
    """Show/Hide toggle for one heavy results
    section (v65 page-switch smoothness).

    The Month-End Close, AP/AR and Credit Card
    pages keep their results in session state, and
    until v65 they re-rendered every results table
    - and every per-flag radar widget - on EVERY
    pass: opening the page, switching back to it,
    any unrelated click. A page open paid the full
    render even when the accountant only came to
    run something new. The heavy sections now sit
    behind this toggle: the page paints its summary
    and controls first, and a section renders only
    when the accountant asks to see it - revealing
    exactly what used to render on open, unchanged.

    The state is one session-state flag per
    section: nothing is shared between users or
    sessions, no result is stored or altered by
    the toggle, and a click flips the flag and
    reruns, so the button label and the section
    never disagree."""
    if st.session_state.get(_key):
        if st.button(_hide_label, key=_key + "_btn"):
            st.session_state[_key] = False
            st.rerun()
        return True
    if st.button(_show_label, key=_key + "_btn"):
        st.session_state[_key] = True
        st.rerun()
    return False


def _file_bytes(_path):
    """Raw bytes of a data file, memoised per file
    version through _file_memo (v65).

    The Reports page re-read the whole payroll
    ledger from disk on every pass just to offer
    its download. The read now happens once per
    file version; a changed file is re-read on
    the next pass, so the download the page
    offers is always the current file."""
    def _load_bytes(_p):
        with open(_p, "rb") as _f:
            return _f.read()
    return _file_memo(_path, "bytes", _load_bytes)


def _top_frame(uploaded, kind):
    """Photo/PDF upload -> (frame, error), extracted once and cached.
    CSV upload or no upload -> (None, None): the raw file is used
    exactly as before."""
    if uploaded is None or _top_kind(uploaded) == "csv":
        return None, None
    key = "topflex_" + kind
    import hashlib as _top_hl

    fid = (uploaded.name + ":"
           + _top_hl.md5(uploaded.getvalue()).hexdigest())
    cached = st.session_state.get(key)
    if cached and cached["id"] == fid:
        return cached["frame"], cached["error"]
    try:
        extractor = _TOP_EXTRACTORS[(kind, _top_kind(uploaded))]
        if _top_kind(uploaded) == "photo":
            frame = extractor(
                _img_downscale(uploaded.getvalue()))
        else:
            frame = extractor(uploaded.getvalue())
        frame = frame[_TOP_COLUMNS[kind]].copy()
        error = None
    except Exception as e:
        frame, error = None, str(e)
    st.session_state[key] = {"id": fid, "frame": frame, "error": error}
    return frame, error


def _top_bytes(uploaded, kind):
    """The CSV bytes Run should use for this upload."""
    frame, error = _top_frame(uploaded, kind)
    if error:
        raise ValueError(error)
    if frame is None:
        return uploaded.getvalue()
    return frame.to_csv(index=False).encode("utf-8")


# --- v67: fit-to-container upload previews ---------
# st.dataframe sizes its columns to the CONTENT and
# scrolls internally when the total is wider than
# the container, so on the Credit Card page the
# statement preview hid its amount column behind
# the widget's own scrollbar (the header showed
# truncated as "am...") and the books preview
# clipped its date column - the user could not see
# what a line cost without scrolling inside the
# table. These previews are small and read-only,
# so they render as a static table styled like the
# dataframe widget, at width:100% of the container,
# with wrapping text cells and no-wrap number
# cells: every column - date, description AND
# amount - is on screen at once, at full width and
# at the narrower v66 panel-open width. The rows,
# values and order rendered are exactly the
# frame's; floats are formatted the way the widget
# showed them (trailing zeros trimmed: 120.0 ->
# "120", 45.67 -> "45.67"). Result tables and the
# data_editor work surfaces are NOT touched.
_V67_PREVIEW_CSS = (
    "<style>"
    ".v67-preview { width: 100%; margin: 0 0 1rem 0; }"
    ".v67-preview table { width: 100%;"
    " border-collapse: collapse;"
    " font-size: 0.875rem; color: #31333f; }"
    ".v67-preview th, .v67-preview td {"
    " border: 1px solid rgba(49, 51, 63, 0.12);"
    " padding: 0.3rem 0.6rem; text-align: left;"
    " vertical-align: top; }"
    ".v67-preview thead th { background: #f0f2f6;"
    " font-weight: 600;"
    " border-bottom: 1px solid rgba(49, 51, 63, 0.25); }"
    ".v67-preview td.v67-num, .v67-preview th.v67-num {"
    " text-align: right; white-space: nowrap; }"
    ".v67-preview td.v67-txt { overflow-wrap: anywhere; }"
    ".v67-preview td.v67-idx, .v67-preview th.v67-idx {"
    " color: rgba(49, 51, 63, 0.55); text-align: right;"
    " white-space: nowrap; width: 1%; }"
    "</style>")


def _v67_cell_text(_value):
    """One preview cell, as text, formatted the way
    the dataframe widget displayed it."""
    import datetime as _v67_dt
    if _value is None:
        return ""
    try:
        if _value != _value:  # NaN / NaT
            return ""
    except Exception:
        pass
    if isinstance(_value, bool):
        return "true" if _value else "false"
    if isinstance(_value, float):
        _text = ("%.10f" % _value).rstrip("0").rstrip(".")
        return "0" if _text in ("", "-") else _text
    if isinstance(_value, _v67_dt.datetime):
        return _value.strftime("%Y-%m-%d")
    if isinstance(_value, _v67_dt.date):
        return _value.strftime("%Y-%m-%d")
    return str(_value)


def _v67_preview_table(_frame):
    """Render a small read-only preview frame as a
    static table that fits its container: every
    column visible at once, no internal scrolling.
    Same rows, same values, same order as the
    dataframe widget showed."""
    import html as _v67_html
    _cols = [str(_c) for _c in _frame.columns]
    _numeric = []
    for _c in _frame.columns:
        try:
            _numeric.append(
                bool(_frame[_c].dtype.kind in "biufc"))
        except Exception:
            _numeric.append(False)
    _head = ["<th class=\"v67-idx\"></th>"]
    for _j, _name in enumerate(_cols):
        _cls = " class=\"v67-num\"" if _numeric[_j] else ""
        _head.append("<th" + _cls + ">"
                     + _v67_html.escape(_name) + "</th>")
    _rows = []
    for _idx, _row in zip(
            _frame.index,
            _frame.itertuples(index=False, name=None)):
        _cells = ["<td class=\"v67-idx\">"
                  + _v67_html.escape(_v67_cell_text(_idx))
                  + "</td>"]
        for _j, _val in enumerate(_row):
            if _numeric[_j]:
                _cells.append(
                    "<td class=\"v67-num\">"
                    + _v67_html.escape(_v67_cell_text(_val))
                    + "</td>")
            else:
                _cells.append(
                    "<td class=\"v67-txt\">"
                    + _v67_html.escape(_v67_cell_text(_val))
                    + "</td>")
        _rows.append("<tr>" + "".join(_cells) + "</tr>")
    _table = (
        _V67_PREVIEW_CSS
        + "<div class=\"v67-preview\"><table><thead><tr>"
        + "".join(_head)
        + "</tr></thead><tbody>"
        + "".join(_rows)
        + "</tbody></table></div>")
    st.markdown(_table, unsafe_allow_html=True)


def _top_preview(uploaded, kind, label):
    if uploaded is None or _top_kind(uploaded) == "csv":
        return
    frame, error = _top_frame(uploaded, kind)
    if error:
        st.error("I could not read that " + label + ": " + error)
    else:
        st.caption("I read " + str(len(frame)) + " rows from your "
                   + _top_kind(uploaded) + " - please check them, "
                   "then click Run.")
        _v67_preview_table(frame)


# --- v3.1 sidebar layout: one feature page at a time ---
# --- v3.2 mockup polish: the sidebar carries a brand
# mark, an icon glyph for each page, Help & Support /
# Feedback rows (both route to the Settings page) and
# the user chip. ---
# --- v3.3 nav buttons: the v3.1 radio nav (whose CSS
# circles and :has mint pill never rendered on
# Lovish's Mac) is replaced by ten real buttons. The
# current page lives in session_state["_page"], is
# set only through the _nav_go on_click callback, and
# is read back into _page right after the sidebar -
# so every routing comparison below is unchanged
# from v3.1. The current page's button renders as
# type="primary" and is styled as the mockup's
# pale-mint pill by the v3.3 CSS at the end of this
# file; the other nine render as type="secondary"
# menu rows. ---
_NAV_PAGES = [
    ("⌂ Dashboard", "Dashboard"),
    ("▦ Month-End Close", "Month-End Close"),
    ("⚖ Bank Reconciliation", "Bank Reconciliation"),
    ("▭ Credit Card Reconciliation", "Credit Card Reconciliation"),
    ("▤ Receipt Reader", "Receipt Reader"),
    ("▥ Invoice Reader", "Invoice Reader"),
    ("✓ AP Review", "AP Review"),
    ("↩ Accounts Payable", "Accounts Payable"),
    ("↪ Accounts Receivable", "Accounts Receivable"),
    ("$ Payroll", "Payroll"),
    ("↗ Reports", "Reports"),
    ("▲ Cash-Flow Lookahead", "Cash-Flow Lookahead"),
    ("✎ Teach Mira", "Teach Mira"),
    ("⚑ Fraud Arena", "Fraud Arena"),
    ("▣ Client Portal", "Client Portal"),
    ("⚙ Settings", "Settings"),
]
# v96: a small heading above the first page of each group.
_NAV_GROUPS = {
    "Dashboard": "Home",
    "Month-End Close": "Skills",
    "Teach Mira": "More",
}
_NAV_KEYS = {
    "Dashboard": "nav_btn_dashboard",
    "Month-End Close": "nav_btn_close",
    "Bank Reconciliation": "nav_btn_bank",
    "Credit Card Reconciliation": "nav_btn_card",
    "Receipt Reader": "nav_btn_receipts",
    "Invoice Reader": "nav_btn_invoices",
    "AP Review": "nav_btn_apreview",
    "Accounts Payable": "nav_btn_ap",
    "Accounts Receivable": "nav_btn_ar",
    "Payroll": "nav_btn_payroll",
    "Reports": "nav_btn_reports",
    "Cash-Flow Lookahead": "nav_btn_cashflow",
    "Teach Mira": "nav_btn_teach",
    "Fraud Arena": "nav_btn_arena",
    "Client Portal": "nav_btn_portal",
    "Settings": "nav_btn_settings",
}


def _nav_go(page):
    st.session_state["_page"] = page


def _nav_go_settings():
    st.session_state["_page"] = "Settings"


if "_page" not in st.session_state:
    st.session_state["_page"] = "Dashboard"


# --- v83: Command Mira ("Say it, Mira does it") -----
# A plain-English command bar in the sidebar. The
# parser below is pure deterministic Python - keyword
# and phrase matching only, no LLM - so it is fast,
# free and predictable. It drives the exact same
# session_state["_page"] the nav buttons set, plus
# two one-shot flags the Dashboard and AP Review
# branches already know how to honour (the demo
# runner and the 3-way match). File commands are
# honest: a web app cannot reach into a visitor's
# gallery or folders by itself - the browser makes
# the human tap the uploader once - so those
# commands navigate to the right page and say
# exactly where to tap. (Chrome's File System
# Access API cannot run inside Streamlit's iframe,
# so no folder grant is faked here.)
_CMD_NAV_PHRASES = [
    ("Fraud Arena", ["fraud arena", "arena"]),
    ("Teach Mira", ["teach mira"]),
    ("Credit Card Reconciliation",
     ["credit card reconciliation", "credit card rec",
      "credit card", "card reconciliation"]),
    ("AP Review", ["ap review"]),
    ("Month-End Close",
     ["month end close", "month-end close",
      "close checklist", "the close", "close"]),
    ("Bank Reconciliation",
     ["bank reconciliation", "bank rec",
      "reconciliation", "reconcile"]),
    ("Receipt Reader",
     ["receipt reader", "receipts", "receipt"]),
    ("Invoice Reader",
     ["invoice reader", "invoices", "invoice"]),
    ("Accounts Payable",
     ["accounts payable", "payables", "ap"]),
    ("Accounts Receivable",
     ["accounts receivable", "receivables", "ar"]),
    ("Payroll",
     ["payroll", "salary", "paycheck", "pay check",
      "wages"]),
    ("Cash-Flow Lookahead",
     ["cash flow lookahead", "cash-flow lookahead",
      "cash flow", "cashflow", "lookahead"]),
    ("Reports", ["reports", "report"]),
    ("Settings", ["settings", "help", "feedback"]),
    ("Dashboard", ["dashboard", "home"]),
]


_CMD_FILLER = {"the", "my", "please", "mira"}


def _cmd_norm(raw):
    """v86: the one normalizer every command
    surface shares (the sidebar bar, a chat
    message, a voice-call request) - lowercase,
    hyphens become spaces, runs of whitespace
    collapse. Returns the space-padded text the
    phrase matcher expects."""
    return " " + " ".join(
        (raw or "").lower().replace("-", " ")
        .split()) + " "


def _cmd_strip_filler(_tokens):
    """v86: drop filler tokens ("the", "my",
    "please", a vocative "mira") so phrasings
    like "open the month end close" and "open
    month-end close" land on the same phrases.
    One exception: the "mira" of "teach mira"
    is part of a page name, never a vocative,
    so it stays."""
    _out = []
    for _tok in _tokens:
        if _tok in _CMD_FILLER and not (
                _tok == "mira" and _out
                and _out[-1] == "teach"):
            continue
        _out.append(_tok)
    return _out


def _cmd_parse(raw):
    """Parse one typed command. Returns a dict with
    page / action / message, or None when nothing
    matches. Pure function - no session state, no
    side effects - so it can be tested on its own.
    v86: matching runs on filler-stripped text
    (see _cmd_strip_filler); the ask/call-Mira
    check below still reads the raw-normalized
    text, because stripping removes the very
    "mira" it looks for."""
    _raw_text = _cmd_norm(raw)
    if _raw_text.strip() == "":
        return None
    text = " " + " ".join(
        _cmd_strip_filler(_raw_text.split())) + " "
    if text.strip() == "":
        return None

    def _has(phrase):
        return (" " + phrase + " ") in text

    def _raw_has(phrase):
        return (" " + phrase + " ") in _raw_text

    # --- action intents first (they contain page
    # words too, so they win over plain navigation)
    if _has("run demo") or _has("try demo") \
            or _has("start demo") \
            or _has("60 second demo"):
        return {
            "page": "Dashboard", "action": "demo",
            "message": "Running the 60-second demo "
                       "rec on the Dashboard - practice "
                       "data only, watch it tie out to "
                       "$0.00 unexplained."}
    if _has("3 way match") or _has("three way match") \
            or _has("run ap review") \
            or _has("run match"):
        return {
            "page": "AP Review", "action": "ap_run",
            "message": "Opening AP Review and running "
                       "the 3-way match - verdicts are "
                       "recommendations; you approve "
                       "every payment."}
    if _has("review this page"):
        return {
            "page": None, "action": "note",
            "message": "Use the Reviewer Agent section "
                       "on this page and press 'Review "
                       "this page' - Mira flags "
                       "problems, you decide."}
    # --- file intents: navigate + one honest tap
    if _has("bank statement") and (
            _has("apply") or _has("upload")
            or _has("use") or _has("import")):
        return {
            "page": "Bank Reconciliation",
            "action": "note",
            "message": "Opening Bank Reconciliation. "
                       "Tap the uploader there and pick "
                       "your bank statement file - the "
                       "browser requires that one tap "
                       "from you. Mira reads it the "
                       "moment it lands."}
    if _has("upload"):
        if _has("receipt") or _has("receipts"):
            return {
                "page": "Receipt Reader",
                "action": "note",
                "message": "Opening Receipt Reader. "
                           "Tap the uploader and pick "
                           "your receipt photos - the "
                           "browser requires that one "
                           "tap from you. Mira reads "
                           "them all from there."}
        if _has("invoice") or _has("invoices"):
            return {
                "page": "Invoice Reader",
                "action": "note",
                "message": "Opening Invoice Reader. "
                           "Tap the uploader and pick "
                           "your invoice files - the "
                           "browser requires that one "
                           "tap from you."}
        if _has("statement"):
            return {
                "page": "Bank Reconciliation",
                "action": "note",
                "message": "Opening Bank Reconciliation. "
                           "Tap the uploader there and "
                           "pick your statement file - "
                           "the browser requires that "
                           "one tap from you."}
    if _raw_has("ask mira") or _raw_has("talk to mira") \
            or _raw_has("call mira") or _raw_has("chat"):
        return {
            "page": None, "action": "note",
            "message": "Mira's chat and call panel sits "
                       "at the top of every page - ask "
                       "her right there."}
    # --- plain navigation
    for _page_name, _phrases in _CMD_NAV_PHRASES:
        for _phrase in _phrases:
            if _has(_phrase):
                return {
                    "page": _page_name, "action": "nav",
                    "message": "Opening "
                               + _page_name + "..."}
    return None


def _cmd_apply(_parsed, _raw, _source):
    """v86: the one executor every command surface
    shares - the sidebar bar, a chat message that
    is exactly a command, and a voice call's
    open_page request all land here, so a command
    behaves identically however it arrives: set
    the page, set the one-shot action flags, post
    the acknowledgement notice, and write the
    audit entry, stamped with its surface."""
    if _parsed.get("page"):
        st.session_state["_page"] = _parsed["page"]
        if _parsed["page"] == "Dashboard":
            # v98: "open dashboard" means the board face
            # (tools / demo / overview), not the greeting
            # home - see the Dashboard branch.
            st.session_state["dash_view"] = "board"
    if _parsed.get("action") == "demo":
        st.session_state["cmd_run_demo"] = True
    if _parsed.get("action") == "ap_run":
        st.session_state["cmd_ap_autorun"] = True
    st.session_state["cmd_notice"] = (
        _parsed["message"])
    st.session_state["cmd_notice_kind"] = "success"
    try:
        import datetime as _cmd_dt
        _cmd_log = st.session_state.setdefault(
            "mira_tool_log", [])
        _cmd_log.append({
            "time": _cmd_dt.datetime.now().isoformat(
                timespec="seconds"),
            "tool": _source,
            "status": "done",
            "result": "Command: " + (_raw or "").strip()
                      + " -> " + _parsed["message"],
        })
    except Exception:
        pass


def _cmd_handle():
    """on_change for the Command Mira input: parse,
    navigate / set flags, acknowledge, and write the
    command to Mira's tool log (the audit trail).
    v86: the doing itself lives in _cmd_apply -
    this is now just the bar's front door."""
    _raw = st.session_state.get("cmd_mira_input", "")
    if not (_raw or "").strip():
        return
    _parsed = _cmd_parse(_raw)
    if _parsed is None:
        st.session_state["cmd_notice"] = (
            "I don't know that command yet. Try one "
            "from 'Commands Mira understands' below "
            "the command bar.")
        st.session_state["cmd_notice_kind"] = "info"
    else:
        _cmd_apply(_parsed, _raw, "Command bar")
    try:
        st.session_state["cmd_mira_input"] = ""
    except Exception:
        pass


_CMD_STRICT_ACTIONS = {
    "run demo": "demo", "try demo": "demo",
    "start demo": "demo",
    "run 3 way match": "ap_run",
    "run three way match": "ap_run",
    "3 way match": "ap_run",
    "three way match": "ap_run",
    "run ap review": "ap_run",
    "run match": "ap_run",
}
_CMD_STRICT_VERBS = [
    "take me to", "go to", "show me",
    "navigate to", "open", "show", "launch",
    "run", "start",
]


def _cmd_parse_strict(raw):
    """v86: the chat / voice-note gate - is this
    message EXACTLY a command, nothing more? The
    loose bar parser matches keywords anywhere in
    the text, which is right for a command bar
    and wrong for a conversation: "how do I close
    the books?" must reach the brain as a
    question, never fire a navigation. Here the
    whole normalized, filler-stripped message
    must be one action phrase, or one leading
    verb plus one page phrase plus at most a
    trailing "section" / "page" / "tab". Returns
    the same dict shape as _cmd_parse, or None.
    Pure - no session state, no side effects."""
    _t = " ".join(_cmd_strip_filler(
        _cmd_norm(raw).split()))
    if not _t:
        return None
    if _t == "review this page":
        return {
            "page": None, "action": "note",
            "message": "Use the Reviewer Agent "
                       "section on this page and "
                       "press 'Review this page' - "
                       "Mira flags problems, you "
                       "decide."}
    _act = _CMD_STRICT_ACTIONS.get(_t)
    if _act == "demo":
        return {
            "page": "Dashboard", "action": "demo",
            "message": "Running the 60-second demo "
                       "rec on the Dashboard - "
                       "practice data only, watch "
                       "it tie out to $0.00 "
                       "unexplained."}
    if _act == "ap_run":
        return {
            "page": "AP Review", "action": "ap_run",
            "message": "Opening AP Review and "
                       "running the 3-way match - "
                       "verdicts are recommendations; "
                       "you approve every payment."}
    _rest = _t
    for _verb in _CMD_STRICT_VERBS:
        if _rest == _verb:
            _rest = ""
            break
        if _rest.startswith(_verb + " "):
            _rest = _rest[len(_verb) + 1:]
            break
    for _tail in ("section", "page", "tab"):
        if _rest.endswith(" " + _tail):
            _rest = _rest[: -len(_tail) - 1]
            break
    if _rest:
        for _page_name, _phrases in _CMD_NAV_PHRASES:
            if _rest in _phrases:
                return {
                    "page": _page_name, "action": "nav",
                    "message": "Opening "
                               + _page_name + "..."}
    return None


# --- v84: Mira Learns Your Style -------------------
# The accountant teaches Mira explicit rules -
# "when you see X, treat it as Y" - and Mira keeps
# them in session_state["teach_rules"], shows them
# back, and applies them as clearly-labelled notes
# where a vendor matches (AP Review). Rules never
# change a verdict, a total or a posting: they are
# the accountant's style, written down. Persistence
# is honest: rules live in this session, plus a
# JSON download/upload on the Teach Mira page that
# the accountant keeps with their workspace file.
# (The v79 workspace format in src/workspace.py is
# left untouched rather than risking its restore.)
_TEACH_EXAMPLE_RULES = [
    {"keyword": "AWS",
     "category": "Software subscriptions",
     "note": "Example rule - delete it any time.",
     "example": True},
    {"keyword": "NorthPeak",
     "category": "IT equipment",
     "note": "Example rule - it matches the AP "
             "Review demo vendor NorthPeak IT, so "
             "you can see a rule at work there.",
     "example": True},
]

if "teach_rules" not in st.session_state:
    st.session_state["teach_rules"] = [
        dict(_r) for _r in _TEACH_EXAMPLE_RULES]


def _teach_match(vendor):
    """First saved rule whose keyword appears in a
    vendor name, else None. Lookup only - it changes
    nothing."""
    _v = (vendor or "").lower()
    for _rule in (st.session_state.get(
            "teach_rules") or []):
        _kw = (_rule.get("keyword") or "") \
            .strip().lower()
        if _kw and _kw in _v:
            return _rule
    return None



# --- v69: page tracking under a live call ---------
# Until v68 this block also flagged an interruption
# when the page changed under a live call, because
# the call card - a one-way components.html iframe
# whose conversation lives inside it (browser <->
# Deepgram) - sat at the END of this script:
# Streamlit identifies the iframe by its position
# in the element tree, and a page switch swapped
# the whole page branch above it, remounting it
# (fresh Deepgram session, greeting replayed,
# spoken conversation gone). v69 emits the whole
# assistant (Part 10, right after the banner below)
# BEFORE the page branches, at a position no branch
# or results render can shift, so a page change no
# longer touches the card and there is nothing to
# flag. The bookkeeping stays - it costs nothing -
# but mira_call_interrupted is now set only where
# a call really ends without the End button: the
# panel close handler (see Part 10).
if st.session_state.get("mira_call"):
    st.session_state["mira_call_page"] = (
        st.session_state["_page"])
elif "mira_call_page" in st.session_state:
    st.session_state.pop("mira_call_page", None)


with st.sidebar:
    # --- v97: the Claude-style shell sidebar (wordmark,
    # New / Mira. / Search / Projects / Your library /
    # More, MODULES, PINNED, RECENTS, and the user chip
    # with the app's one Log out button) is rendered by
    # src/layout_shell.py. It occupies the same slot
    # this block always did - above Part 10 - and routes
    # through the same _nav_go / _cmd_handle machinery,
    # so every page and every command behaves exactly
    # as before. Option A: the v96 saved-chats system is
    # hosted, not replaced - the shell's New button, its
    # RECENTS chat list and its saved-data controls are
    # chat_sidebar's own callbacks and renderers, and
    # the _NAV_GROUPS captions (Home / Skills / More)
    # map onto the shell's sections with identical
    # destinations and nav keys. ---
    _shell.render_sidebar(
        current_page=st.session_state["_page"],
        go=_nav_go,
        cmd_handle=_cmd_handle,
    )

_page = st.session_state["_page"]

# --- v3.2 mockup top banner: a teal-to-mint gradient
# band on every page - the current page's name in big
# white type, the close-flow stepper as numbered
# circles joined by a line (step 2 filled, as in the
# approved mockup; the strip stays a map, not a status
# board), and decorative bell / help icons beside the
# LK avatar chip. The icons are visual only. ---
# --- v97: the v3.2 gradient banner is gone - a quiet
# serif page title stands in its place. Still exactly
# one st.markdown element in this slot, so the element
# count above Part 10 is unchanged (the v69 rule that
# keeps the Call Mira card mounted). On the Dashboard
# (the home view) the title is hidden by CSS - the
# greeting there does the job. ---
st.markdown(
    '<div class="mira-page-title'
    + (" mira-page-title-home" if _page == "Dashboard"
       else "")
    + '">' + _page + "</div>",
    unsafe_allow_html=True,
)

# --- v73: QuickBooks sandbox OAuth return (MCP Stage 2) ---
# This block EMITS NOTHING, on purpose: it sits above
# Part 10, where the v69 maintenance rule keeps the
# element count constant. On every run it (a) notes
# whether the owner has added the Intuit sandbox keys
# to Secrets, so Mira's get_chart_of_accounts tool
# and the Settings page agree about "set up or not",
# and (b) when Intuit has just redirected the browser
# back here with an authorization code, exchanges it
# for the session's tokens and clears the code from
# the URL. Tokens live in session state only - never
# on disk, never in the audit log.
# v73.2: the returned state is verified as a SIGNED
# token (src.qb_connect.verify_state), not against
# session state - the Connect link navigates the
# top window, the round-trip leaves the app, and
# the return lands in a NEW session whose session
# state is empty, so a session-held value could
# never match on the real path. A matching session
# nonce is still accepted as a bonus, never a
# requirement. The whole block is
# guarded: any problem (no Secrets file, a stubbed
# streamlit in tests, a failed exchange) leaves the
# app exactly as it was, with at most a note the
# Settings page can show.
try:
    from src import qb_connect as _qb_connect

    _qb_cfg = _qb_connect.config_from_secrets(st.secrets)
    _qb_ready = _qb_connect.is_configured(_qb_cfg)
    st.session_state["qb_configured"] = _qb_ready
    if _qb_ready:
        st.session_state["qb_client"] = {
            "client_id": _qb_cfg["QB_CLIENT_ID"],
            "client_secret": _qb_cfg["QB_CLIENT_SECRET"],
            "redirect_uri": _qb_cfg["QB_REDIRECT_URI"],
        }
        _qb_code = st.query_params.get("code")
        _qb_state = st.query_params.get("state")
        if _qb_code:
            # v73.2: accept the return when the
            # state token verifies itself (valid
            # HMAC + fresh - see qb_connect) OR,
            # as a bonus, when its nonce matches
            # the one this session stored when the
            # Connect link was rendered (the
            # pre-v73.2 behaviour). The signed
            # route is the one the real top-level
            # round-trip depends on: it needs
            # nothing from session state at all.
            _qb_accept = _qb_connect.verify_state(
                _qb_cfg, _qb_state)
            if not _qb_accept:
                _qb_sess = st.session_state.get(
                    "qb_oauth_state")
                if _qb_state and _qb_sess and (
                        _qb_state == _qb_sess
                        or _qb_connect.state_nonce(
                            _qb_state) == _qb_sess):
                    _qb_accept = True
            if _qb_accept:
                try:
                    _qb_tokens = _qb_connect.exchange_code(
                        _qb_code, _qb_cfg)
                    st.session_state["qb_connection"] = {
                        "realm_id":
                            st.query_params.get("realmId", ""),
                        "access_token":
                            _qb_tokens["access_token"],
                        "refresh_token":
                            _qb_tokens["refresh_token"],
                        "expires_in":
                            _qb_tokens.get("expires_in"),
                    }
                    st.session_state.pop("qb_oauth_state",
                                         None)
                    st.session_state.pop("qb_oauth_error",
                                         None)
                except Exception as _qb_exc:
                    st.session_state["qb_oauth_error"] = (
                        "QuickBooks connect did not "
                        "finish: %s" % str(_qb_exc)[:200])
            else:
                st.session_state["qb_oauth_error"] = (
                    "QuickBooks connect came back with "
                    "a security state that could not "
                    "be verified (it may have "
                    "expired), so it was ignored. "
                    "Please use the Connect button on "
                    "the Settings page.")
            for _qb_key in ("code", "state", "realmId"):
                try:
                    del st.query_params[_qb_key]
                except Exception:
                    pass
except Exception:
    pass

# --- v69: the assistant is emitted HERE, before
# the page branches, on purpose -----------------
# Part 10 (the floating Mira panel and its call
# card) used to sit at the very end of this file,
# after every page branch. Streamlit identifies
# the call card's components.html iframe by its
# position in the element tree, so anything a
# branch emitted above it - a page switch's whole
# branch, the results a Run click adds, a
# download's rerun - shifted that position, the
# iframe remounted, and a live call restarted
# from its greeting, losing the spoken
# conversation (Lovish, 2026-12-11: he clicked
# Run credit card reconciliation mid-call and
# Mira "started from the beginning"). The panel
# is a position:fixed overlay, so WHERE it is
# emitted changes nothing on screen - but
# emitting it here, right after the banner and
# before every branch, gives the card a position
# nothing below can shift: branches, results,
# downloads and chat messages all emit after it
# now. MAINTENANCE RULE: keep the emissions above
# this block element-count constant (page config,
# sidebar, banner) - new top-level emissions
# belong after the branches or in the end-of-file
# CSS blocks, never in this prefix.
# --- Part 10: chat assistant ---
# The assistant now lives in the floating panel at the end of
# this file (round button, bottom-right). It still uses
# src/chat.py ask_chat as its brain.


# --- Floating assistant panel (v1.6 step 1: text chat) ---
# A round button fixed at the bottom-right opens a chat panel
# docked on the right side: header on top, chat in the middle,
# type-and-Send box at the bottom. Brain: src/chat.py ask_chat.
# --- v78 speed: Mira's chat and voice modules load
# on first use (panel opened / call started), not on
# first render. Same names, same call shapes. ---
_panel_ask = _lazy_extractor("src.chat", "ask_chat")
_panel_ask_attach = _lazy_extractor(
    "src.chat", "ask_chat_with_attachment")
_panel_make_attachment = _lazy_extractor(
    "src.chat", "attachment_from_bytes")
_transcribe_voice = _lazy_extractor(
    "src.voice", "transcribe")
_speak_voice = _lazy_extractor("src.voice", "speak")
_call_token = _lazy_extractor("src.voice", "call_token")
_raw_key = _lazy_extractor("src.voice", "raw_key")

# --- v47: Call Mira - real-time voice conversation ---
# A "Call Mira" button in the panel mints a short-lived
# Deepgram token (voice.call_token) and renders the call
# card below: the browser talks straight to the Deepgram
# Voice Agent API (listen nova-3, think Claude Haiku,
# speak aura-asteria-en - Mira's v46 voice). The real
# API key never leaves the server.
_MIRA_CALL_SETTINGS = {
    "type": "Settings",
    "experimental": True,
    "audio": {
        "input": {"encoding": "linear16",
                  "sample_rate": 16000},
        "output": {"encoding": "linear16",
                   "sample_rate": 24000,
                   "container": "none"},
    },
    "agent": {
        "listen": {"provider": {"type": "deepgram",
                                "model": "nova-3",
                                "language": "multi"}},
        "think": {
            "provider": {"type": "anthropic",
                         "model": "claude-haiku-4-5",
                         "temperature": 0.6},
            "prompt": 'You are Mira, the friendly AI assistant inside an accounting agent. If anyone asks your name or who you are, say: I am Mira. You are warm and encouraging. You are speaking out loud in a live voice call, so keep every reply short: one to three sentences, in simple, plain, spoken language. Never use markdown, bullet points, numbered lists, headings, or symbols. Say amounts and numbers naturally, the way a person says them out loud. Ask one question at a time. You help with accounting questions: what an error means, why an item did not match, what a draft journal means, and month-end close steps, explained one step at a time. You draft and suggest only - the accountant reviews and decides; you never post, send, pay, or change anything yourself. If you do not know something, say so simply and suggest what to check. The user may speak to you in English or in Hindi, and your listening understands both. If the user speaks Hindi, reply in Hindi written in Latin letters only (Roman Hindi, the way people type Hinglish), never in Devanagari script, because your voice reads Latin letters naturally and cannot read Devanagari. Keep Hindi replies to one to three short sentences, and keep accounting words like debit, credit and reconciliation in English. If the user speaks English, reply in English. Switch languages whenever the user does, and never comment on the switch.',
        },
        "speak": {"provider": {"type": "deepgram",
                               "model": "aura-asteria-en"}},
        "greeting": "Hi! I'm Mira, your AI assistant. Ask me anything about your books.",
    },
}


def _v66_fmt_amount(_value):
    """One amount as plain text for the call
    notes (v66): 250.0 -> "250.00", -500.0 ->
    "-500.00", anything unreadable -> "" (the
    line is still worth reading out without
    it)."""
    try:
        return "%.2f" % float(_value)
    except Exception:
        return ""


def _v66_count(_thing):
    """len() that never raises (v66)."""
    try:
        return len(_thing)
    except Exception:
        return 0


def _v66_record_lines(_records, _limit=40):
    """'date description amount' lines for a
    list of record dicts - the shape the pages
    store their lines in - capped per section
    so no page can crowd out the rest of the
    call note (v66)."""
    _out = []
    for _rec in (_records or [])[:_limit]:
        try:
            _parts = []
            _date = _rec.get("date")
            if _date:
                _parts.append(str(_date))
            for _key in ("description", "vendor",
                         "party", "name"):
                _val = _rec.get(_key)
                if _val:
                    _parts.append(str(_val))
                    break
            _amt = ""
            for _key in ("amount", "total",
                         "remaining",
                         "invoice_amount"):
                if _rec.get(_key) is not None:
                    _amt = _v66_fmt_amount(
                        _rec.get(_key))
                    if _amt:
                        break
            if _amt:
                _parts.append(_amt)
            if _parts:
                _out.append(" ".join(_parts))
        except Exception:
            continue
    return _out


def _v66_frame_records(_frame, _limit=40):
    """A stored results table (a pandas
    DataFrame on the pages that keep one) as
    plain record dicts (v66). Duck-typed - no
    imports, never raises - so the call-settings
    segment stays self-contained."""
    try:
        if _frame is None:
            return []
        if isinstance(_frame, list):
            return list(_frame)[:_limit]
        _to_dict = getattr(_frame, "to_dict", None)
        if _to_dict is not None:
            return list(_to_dict("records"))[:_limit]
    except Exception:
        return []
    return []


def _mira_workspace_note():
    """Plain-text summary of the user's current
    working data, for the Call Mira prompt (v66).

    Until v66 the call knew only a file attached
    in Mira's own panel (v50.2): the pages'
    uploads and results never reached the call,
    so on the Credit Card page Mira answered
    "which transaction is missing?" with "I can't
    see your transactions or files" - while the
    statement, the books and the run's unrecorded
    charges sat in session state the whole time.
    This builder reads that session state at call
    start (the v50.2 snapshot rule: what was
    uploaded and run BEFORE the call is what Mira
    can see) and writes it down the way the pages
    show it. Every section sits behind its own
    guard - a surprise in one page's stored shape
    costs that section, never the call - and the
    builder returns "" when the session holds no
    page data at all, so a data-free session
    produces exactly the settings it produced
    before v66."""
    _ss = st.session_state
    _sections = []

    # --- Credit Card Reconciliation ---
    try:
        _card = _ss.get("card_result")
        if _card:
            _stmt = _card.get("statement") or []
            _books = _card.get("books") or []
            _pairs = _card.get("pairs") or []
            _su = _card.get("statement_unmatched") or []
            _bu = _card.get("book_unmatched") or []
            _sec = ["CREDIT CARD RECONCILIATION"
                    " - the user's latest run on"
                    " the Credit Card page:"]
            _sec.append("Statement lines ("
                        + str(len(_stmt)) + "):")
            _sec += _v66_record_lines(_stmt)
            _sec.append("Books records ("
                        + str(len(_books)) + "):")
            _sec += _v66_record_lines(_books)
            _sec.append("Matched pairs ("
                        + str(len(_pairs)) + "):")
            for _p in _pairs[:40]:
                _s = _p.get("statement") or {}
                _b = _p.get("book") or {}
                _sec.append(
                    "- statement: "
                    + " ".join(_v66_record_lines([_s]))
                    + " = book: "
                    + " ".join(_v66_record_lines([_b])))
            _unch = [_s for _s in _su
                     if (_s.get("amount") or 0) > 0]
            _uno = [_s for _s in _su
                    if (_s.get("amount") or 0) <= 0]
            _sec.append(
                "Statement charges with NO book"
                " record - possible unrecorded"
                " charges ("
                + str(len(_unch)) + "):")
            _sec += _v66_record_lines(_unch)
            if _uno:
                _sec.append(
                    "Statement payments/credits with"
                    " no book record ("
                    + str(len(_uno)) + "):")
                _sec += _v66_record_lines(_uno)
            _sec.append(
                "Book records with no statement"
                " line (" + str(len(_bu)) + "):")
            _sec += _v66_record_lines(_bu)
            _tie = _card.get("tie_out") or {}
            if _tie.get("available"):
                _sec.append(
                    "Tie-out: opening balance "
                    + _v66_fmt_amount(
                        _tie.get("opening"))
                    + "; opening plus the statement"
                    " lines gives a computed closing"
                    " of "
                    + _v66_fmt_amount(
                        _tie.get("closing_computed"))
                    + "; the statement's closing"
                    " balance is "
                    + _v66_fmt_amount(
                        _tie.get("closing_stated"))
                    + ("; it ties out exactly."
                       if _tie.get("ok") else
                       "; it is off by "
                       + _v66_fmt_amount(abs(
                           _tie.get("difference")
                           or 0)) + "."))
            else:
                _sec.append(
                    "The statement file carried no"
                    " opening/closing balances, so"
                    " the balance tie-out could not"
                    " be checked.")
            _sections.append("\n".join(_sec))
        else:
            _cs = _ss.get("card_stmt") or {}
            _cb = _ss.get("card_books") or {}
            _srecs = _cs.get("records")
            _brecs = _cb.get("records")
            if _srecs or _brecs:
                _sec = ["CREDIT CARD PAGE - files"
                        " the user uploaded and the"
                        " app read, but the user has"
                        " NOT pressed Run yet, so"
                        " there is no matching or"
                        " tie-out yet:"]
                if _srecs:
                    _sec.append(
                        "Statement lines ("
                        + str(len(_srecs)) + "):")
                    _sec += _v66_record_lines(_srecs)
                if _brecs:
                    _sec.append(
                        "Books records ("
                        + str(len(_brecs)) + "):")
                    _sec += _v66_record_lines(_brecs)
                _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Month-End Close run ---
    try:
        _res = _ss.get("result")
        if _res:
            _sec = ["MONTH-END CLOSE - the user's"
                    " latest run:"]
            _sec.append(
                "Matched lines: "
                + str(_v66_count(_res.get("matched")))
                + ". Unmatched lines: "
                + str(_v66_count(
                    _res.get("unmatched"))) + ".")
            _proof = _v66_frame_records(
                _res.get("proof"), 100)
            if _proof:
                _diff = _v66_fmt_amount(
                    _proof[-1].get("amount"))
                if _diff:
                    _sec.append(
                        "Unexplained difference"
                        " (must be 0): " + _diff
                        + ".")
            _un = _v66_record_lines(
                _v66_frame_records(
                    _res.get("unmatched"), 25), 25)
            if _un:
                _sec.append("Unmatched lines:")
                _sec += _un
            _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Bank Reconciliation statement reader ---
    try:
        _stmt_r = _ss.get("stmt_result") or {}
        _recs = _v66_frame_records(
            _stmt_r.get("frame"), 40)
        if _recs:
            _sec = ["BANK STATEMENT - the lines"
                    " the Bank Reconciliation page"
                    " read from the user's uploaded"
                    " statement:"]
            _sec += _v66_record_lines(_recs)
            _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Accounts Payable / Receivable ---
    try:
        _apar = _ss.get("apar_result")
        if _apar:
            _detail = _apar.get("detail")
            _open = _apar.get("open")
            _unm = _apar.get("unmatched")
            _sec = ["ACCOUNTS PAYABLE / RECEIVABLE"
                    " - the user's latest run:"]
            _line = (str(_v66_count(_detail))
                     + " bills/invoices")
            try:
                _tot = float(
                    _detail["invoice_amount"].sum())
                _line += (" totalling "
                          + _v66_fmt_amount(_tot))
            except Exception:
                pass
            _line += ("; " + str(_v66_count(_open))
                      + " still open")
            try:
                _otot = float(_open["remaining"].sum())
                _line += (" with "
                          + _v66_fmt_amount(_otot)
                          + " remaining")
            except Exception:
                pass
            _line += ("; " + str(_v66_count(_unm))
                      + " payment(s) matched nothing.")
            _sec.append(_line)
            _open_lines = _v66_record_lines(
                _v66_frame_records(_open, 20), 20)
            if _open_lines:
                _sec.append("Open items:")
                _sec += _open_lines
            _unm_lines = _v66_record_lines(
                _v66_frame_records(_unm, 20), 20)
            if _unm_lines:
                _sec.append(
                    "Payments that matched nothing:")
                _sec += _unm_lines
            for _w in (_apar.get("dup_warnings")
                       or [])[:10]:
                _msg = (_w.get("message")
                        if isinstance(_w, dict)
                        else str(_w))
                if _msg:
                    _sec.append(
                        "Duplicate warning: "
                        + str(_msg))
            _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Receipt Reader ---
    try:
        _rc = _ss.get("rcpt_result") or {}
        _recs = _v66_frame_records(
            _rc.get("frame"), 40)
        if _recs:
            _sec = ["RECEIPTS - the receipts the"
                    " Receipt Reader page"
                    " extracted:"]
            _sec += _v66_record_lines(_recs)
            _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Invoice Reader ---
    try:
        _iv = _ss.get("inv_result") or {}
        _recs = _v66_frame_records(
            _iv.get("frame"), 40)
        if _recs:
            _sec = ["INVOICES - the invoices the"
                    " Invoice Reader page"
                    " extracted:"]
            _sec += _v66_record_lines(_recs)
            _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Payroll ---
    try:
        _pay = _ss.get("pay_result")
        if _pay:
            _who = _ss.get("pay_result_name") or ""
            _sec = ["PAYROLL - the latest paycheck"
                    " calculation"
                    + (" for " + str(_who)
                       if _who else "")
                    + ":"]
            _bits = []
            for _label, _key in (
                    ("Gross pay", "gross"),
                    ("Federal withholding",
                     "federal"),
                    ("State tax", "state_tax"),
                    ("Total withheld",
                     "total_withheld"),
                    ("Net pay", "net")):
                _amt = _v66_fmt_amount(
                    _pay.get(_key))
                if _amt:
                    _bits.append(_label + " " + _amt)
            if _bits:
                _sec.append("; ".join(_bits) + ".")
                _sections.append("\n".join(_sec))
    except Exception:
        pass

    # --- Cash-Flow Lookahead ---
    try:
        _cf = _ss.get("cf_result")
        if _cf:
            _proj = _cf.get("projection") or {}
            if _proj:
                _sec = ["CASH-FLOW LOOKAHEAD - the"
                        " latest projection:"]
                _sec.append(
                    "Opening "
                    + _v66_fmt_amount(
                        (_proj.get("opening_cents")
                         or 0) / 100.0)
                    + "; projected closing on "
                    + str(_proj.get("end"))
                    + " is "
                    + _v66_fmt_amount(
                        (_proj.get("closing_cents")
                         or 0) / 100.0)
                    + ".")
                _low = _proj.get("lowest") or {}
                if _low:
                    _sec.append(
                        "Lowest projected balance: "
                        + _v66_fmt_amount(
                            (_low.get("amount_cents")
                             or 0) / 100.0)
                        + " on "
                        + str(_low.get("date")) + ".")
                for _flag in (
                        _proj.get("flags") or [])[:5]:
                    _msg = (_flag.get("message")
                            if isinstance(_flag, dict)
                            else str(_flag))
                    if _msg:
                        _sec.append("Flag: "
                                    + str(_msg))
                _sections.append("\n".join(_sec))
    except Exception:
        pass

    if not _sections:
        return ""
    _note = (
        "\n\n--- WORKSPACE DATA ---\n"
        "The user is working in this app right"
        " now. What follows is their current"
        " working data, captured when this call"
        " started: the files they uploaded and"
        " the results of the runs they already"
        " did on the pages. Answer questions"
        " about their transactions, amounts and"
        " results from this data - it is right"
        " here, so do not say you cannot see"
        " their files or transactions. If they"
        " upload or run something new during"
        " this call you will not see it until"
        " the next call; if they ask about"
        " something that is not in this data,"
        " say it is not in what was uploaded"
        " and run before this call started.\n"
        + "\n\n".join(_sections))
    if len(_note) > 9000:
        _note = (_note[:9000]
                 + "\n[more data was left out -"
                 " the pages themselves show"
                 " everything]")
    return _note


def _mira_call_settings():
    """Settings dict for the Call Mira payload (v50.2).

    The live voice agent is a separate conversation and
    cannot see panel uploads on its own, so when the
    user attached a file before the call, the think
    prompt gains an "ATTACHED FILE" note with the
    file's content: CSV text directly (truncated), or
    a one-time spoken-briefing description for a photo
    or PDF, cached in session state by the attachment's
    content signature so repeat calls do not re-bill.
    With no attachment - or if anything goes wrong
    while building the note - the original settings are
    returned untouched: a call must never break over
    this feature.
    """
    try:
        _att = st.session_state.get("mira_attachment")
        if not _att:
            return _MIRA_CALL_SETTINGS
        import copy as _copy
        import hashlib as _hl

        _kind = str(_att.get("kind", ""))
        _name = str(_att.get("name", "file"))
        _sig = _hl.md5((
            _kind + "|" + _name + "|"
            + str(_att.get("data_b64")
                  or _att.get("text") or "")
        ).encode("utf-8", "replace")).hexdigest()
        _content = None
        if _kind == "csv_text":
            _content = str(_att.get("text") or "")
            if len(_content) > 6000:
                _content = (_content[:6000]
                            + "\n[truncated]")
        elif _kind in ("image", "pdf"):
            if (st.session_state.get(
                    "mira_call_att_sig") == _sig
                    and st.session_state.get(
                        "mira_call_att_note")):
                _content = st.session_state[
                    "mira_call_att_note"]
            else:
                _desc = _panel_ask_attach(
                    "Describe this file in detail for a "
                    "voice briefing: read out all visible "
                    "text, names, dates, numbers and "
                    "totals exactly.", _att)
                if (not _desc
                        or str(_desc).startswith(
                            "No API key found")):
                    return _MIRA_CALL_SETTINGS
                _content = str(_desc)
                st.session_state["mira_call_att_sig"] = (
                    _sig)
                st.session_state["mira_call_att_note"] = (
                    _content)
        if not _content:
            return _MIRA_CALL_SETTINGS
        _note = (
            "\n\n--- ATTACHED FILE ---\n"
            "The user attached a file named \"" + _name
            + "\" in the chat panel before this call. "
            "Its content follows. When the user says "
            "'the photo I sent', 'the file I sent', or "
            "asks about what they uploaded, answer from "
            "this content. Do not say you cannot see "
            "attachments - for this call, the file's "
            "content is right here.\n"
            + _content)
        if len(_note) > 8000:
            _note = _note[:8000]
        _settings = _copy.deepcopy(_MIRA_CALL_SETTINGS)
        _settings["agent"]["think"]["prompt"] = (
            _MIRA_CALL_SETTINGS["agent"]["think"]["prompt"]
            + _note)
        return _settings
    except Exception:
        return _MIRA_CALL_SETTINGS


# --- v62: the Hindi call --------------------------------
# The English call above keeps ONE voice (Asteria),
# so its Hindi can only be Roman Hindi read by an
# English voice - the American-accent Hindi Lovish's
# father cannot follow. The panel therefore offers a
# call-language choice before the call (the radio
# below the voice toggle): "English" returns the
# original settings untouched; "Hindi" rebuilds them
# around Deepgram's Indian Hindi voice for the whole
# call - speak provider version "v2" with model
# flux-anjali-hi (the documented Voice Agent shape
# for Flux voices), listen language "hi" (the
# documented best-accuracy choice when the input
# language is known), a think prompt that converses
# in Hindi written in Devanagari - which the Hindi
# voice reads natively - and a Hindi greeting. The
# v50.2 attached-file note, when present, is carried
# over onto the Hindi prompt unchanged.
_MIRA_CALL_PROMPT_HI = (
    'You are Mira, the friendly AI assistant inside '
    'an accounting agent. If anyone asks your name '
    'or who you are, say it in Hindi: Main Mira '
    'hoon. You are warm and encouraging. You are '
    'speaking out loud in a live voice call, so keep '
    'every reply short: one to three sentences, in '
    'simple, plain, spoken language. This is a '
    'Hindi call: always reply in Hindi written in '
    'Devanagari script, because your voice is a '
    'Hindi voice and reads Devanagari natively. '
    'Never use markdown, bullet points, numbered '
    'lists, headings, or symbols. Say amounts and '
    'numbers naturally, the way a person says them '
    'out loud in Hindi. Ask one question at a time. '
    'You help with accounting questions: what an '
    'error means, why an item did not match, what a '
    'draft journal means, and month-end close '
    'steps, explained one step at a time. Keep '
    'accounting words like debit, credit, journal '
    'and reconciliation in their usual English '
    'form. You draft and suggest only - the '
    'accountant reviews and decides; you never '
    'post, send, pay, or change anything yourself. '
    'If you do not know something, say so simply '
    'in Hindi and suggest what to check. If the '
    'user speaks English, answer briefly in '
    'English - your voice will read it with an '
    'Indian accent - and then continue in Hindi.')
_MIRA_CALL_GREETING_HI = (
    "नमस्ते! मैं मीरा हूँ, आपकी AI सहायक। "
    "अपने खातों के बारे में मुझसे कुछ भी पूछिए।")


def _mira_call_settings_any_base():
    """Call settings for the panel's chosen call
    language (v62). The English call returns exactly
    what _mira_call_settings() has always returned.
    The Hindi call returns a rebuilt copy: Hindi
    listen language, the Flux Anjali speak voice,
    the Hindi think prompt and greeting, with any
    attached-file note carried over verbatim. Any
    surprise falls back to the English settings - a
    call must never break over this choice."""
    _settings = _mira_call_settings()
    try:
        _lang = str(st.session_state.get(
            "mira_call_lang", ""))
        if not _lang.startswith("हिंदी"):
            return _settings
        import copy as _copy_hi
        _hi = _copy_hi.deepcopy(_settings)
        _agent = _hi["agent"]
        _agent["listen"]["provider"]["language"] = (
            "hi")
        _agent["speak"]["provider"] = {
            "type": "deepgram", "version": "v2",
            "model": "flux-anjali-hi"}
        _note = ""
        _mark = _agent["think"]["prompt"].find(
            "\n\n--- ATTACHED FILE ---")
        if _mark >= 0:
            _note = _agent["think"]["prompt"][_mark:]
        _agent["think"]["prompt"] = (
            _MIRA_CALL_PROMPT_HI + _note)
        _agent["greeting"] = _MIRA_CALL_GREETING_HI
        return _hi
    except Exception:
        return _settings


def _mira_call_settings_any():
    """Call settings in the panel's chosen
    language, with the pages' working data
    appended (v66).

    The v62 function above (now
    _mira_call_settings_any_base) picks the voice
    and prompt for the chosen language and
    carries the v50.2 attached-file note over.
    What it never carried was the PAGES' data -
    the uploads and results on the app's pages -
    so a call started on the Credit Card page
    knew nothing about the statement, the books
    or the run, and Mira told the user she could
    not see his transactions at all. The
    workspace note (see _mira_workspace_note) is
    appended here, after the language rebuild,
    on a deep copy: the English and Hindi calls
    carry the same facts, the attached-file note
    keeps its place ahead of the workspace note,
    and the shared settings are never mutated.
    Any surprise returns the base settings
    untouched - a call must never break over
    this feature."""
    _settings = _mira_call_settings_any_base()
    try:
        _ws = _mira_workspace_note()
        if not _ws:
            return _settings
        import copy as _copy66
        _out = _copy66.deepcopy(_settings)
        _out["agent"]["think"]["prompt"] = (
            _out["agent"]["think"]["prompt"] + _ws)
        return _out
    except Exception:
        return _settings


_MIRA_CALL_HTML = """<style>
  body { margin: 0; font-family: -apple-system, "Segoe UI", Roboto, sans-serif; }
  .mira-card { background: linear-gradient(160deg, #101014, #3A3A44);
    border-radius: 18px; padding: 18px 16px 14px; color: #ffffff;
    text-align: center; box-sizing: border-box; }
  .mira-face { width: 120px; height: 120px; border-radius: 50%;
    object-fit: cover; margin: 4px auto 8px; display: block;
    background: #3A3A44; }
  .mira-face-fallback { width: 120px; height: 120px; border-radius: 50%;
    margin: 4px auto 8px; display: none; align-items: center;
    justify-content: center; font-size: 52px; font-weight: 700;
    color: #101014; background: #C9D7FC; }
  @keyframes miraListen { 0%,100% { box-shadow: 0 0 0 0 rgba(77,124,254,.45); }
    50% { box-shadow: 0 0 0 10px rgba(77,124,254,0); } }
  @keyframes miraSpeak { 0%,100% { box-shadow: 0 0 0 0 rgba(77,124,254,.75), 0 0 22px 4px rgba(77,124,254,.5); }
    50% { box-shadow: 0 0 0 14px rgba(77,124,254,0), 0 0 34px 10px rgba(77,124,254,.75); } }
  .listening { animation: miraListen 2.2s ease-in-out infinite; }
  .speaking { animation: miraSpeak 1.1s ease-in-out infinite; }
  .mira-status { font-size: 15px; font-weight: 600; min-height: 20px; margin: 2px 0 8px; }
  .mira-caps { text-align: left; background: rgba(0,0,0,.18);
    border-radius: 10px; padding: 8px 10px; height: 112px;
    overflow-y: auto; font-size: 13px; line-height: 1.45; }
  .mira-caps .you { color: #C9D7FC; }
  .mira-caps .mira { color: #ffffff; }
  .mira-caps .who { font-weight: 700; opacity: .85; }
  .mira-end { margin-top: 12px; background: #d64545; color: #ffffff;
    border: none; border-radius: 999px; padding: 9px 22px;
    font-size: 14px; font-weight: 700; cursor: pointer; }
  .mira-end:disabled { opacity: .5; cursor: default; }
  .mira-err { color: #ffd9d9; font-size: 13px; margin-top: 8px; min-height: 16px; }
</style>
<div class="mira-card" id="miraCard">
  <img id="miraFace" class="mira-face" src="__AVATAR__" alt="Mira">
  <div id="miraFaceFallback" class="mira-face-fallback">M</div>
  <div id="miraStatus" class="mira-status">Connecting...</div>
  <div id="miraCaps" class="mira-caps"><div data-ph="1" style="opacity:.75">Your conversation will appear here.</div></div>
  <button id="miraEnd" class="mira-end">&#128244; End call</button>
  <div id="miraErr" class="mira-err"></div>
</div>
<script>
(function () {
  var TOKEN = "__TOKEN__";
  var SETTINGS = __SETTINGS__;
  var WS_URL = "wss://agent.deepgram.com/v1/agent/converse";
  var IN_RATE = 16000, OUT_RATE = 24000;
  var statusEl = document.getElementById("miraStatus");
  var capsEl = document.getElementById("miraCaps");
  var errEl = document.getElementById("miraErr");
  var faceEl = document.getElementById("miraFace");
  var fbEl = document.getElementById("miraFaceFallback");
  var endBtn = document.getElementById("miraEnd");
  if (!faceEl.getAttribute("src")) {
    faceEl.style.display = "none";
    fbEl.style.display = "flex";
  }
  var ws = null, actx = null, micStream = null;
  var micNode = null, micSrc = null;
  var keepAlive = null, drainTimer = null;
  var nextStart = 0, sources = [], serverDone = false;
  var ended = false, ready = false;
  var wantSettings = false, micStarted = false;

  function setStatus(t) { statusEl.textContent = t; }
  function showErr(t) { errEl.textContent = t; }
  function setFace(cls) {
    faceEl.classList.remove("listening", "speaking");
    fbEl.classList.remove("listening", "speaking");
    if (cls) { faceEl.classList.add(cls); fbEl.classList.add(cls); }
  }
  function addCaption(who, text) {
    var ph = capsEl.querySelector("[data-ph]");
    if (ph) { ph.remove(); }
    var div = document.createElement("div");
    div.className = (who === "You") ? "you" : "mira";
    var b = document.createElement("span");
    b.className = "who";
    b.textContent = who + ": ";
    div.appendChild(b);
    div.appendChild(document.createTextNode(text));
    capsEl.appendChild(div);
    while (capsEl.children.length > 8) {
      capsEl.removeChild(capsEl.firstChild);
    }
    capsEl.scrollTop = capsEl.scrollHeight;
  }

  function playChunk(buf) {
    if (!actx) { return; }
    var n = Math.floor(buf.byteLength / 2);
    if (n === 0) { return; }
    var view = new DataView(buf);
    var audioBuf = actx.createBuffer(1, n, OUT_RATE);
    var ch = audioBuf.getChannelData(0);
    for (var i = 0; i < n; i++) {
      ch[i] = view.getInt16(i * 2, true) / 32768;
    }
    var src = actx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(actx.destination);
    var start = Math.max(actx.currentTime + 0.05, nextStart);
    src.start(start);
    nextStart = start + audioBuf.duration;
    sources.push(src);
    src.onended = function () {
      var ix = sources.indexOf(src);
      if (ix >= 0) { sources.splice(ix, 1); }
    };
    setFace("speaking");
    setStatus("Mira is speaking...");
  }
  function flushPlayback() {
    for (var i = 0; i < sources.length; i++) {
      try { sources[i].onended = null; sources[i].stop(); } catch (e) {}
    }
    sources = [];
    if (actx) { nextStart = actx.currentTime; }
    serverDone = false;
  }

  function downsample(f32, fromRate) {
    if (fromRate === IN_RATE) { return f32; }
    var ratio = fromRate / IN_RATE;
    var outLen = Math.floor(f32.length / ratio);
    var out = new Float32Array(outLen);
    for (var i = 0; i < outLen; i++) {
      var pos = i * ratio;
      var idx = Math.floor(pos);
      var frac = pos - idx;
      var a = f32[idx];
      var b = (idx + 1 < f32.length) ? f32[idx + 1] : a;
      out[i] = a + (b - a) * frac;
    }
    return out;
  }
  function floatTo16(f32) {
    var out = new Int16Array(f32.length);
    for (var i = 0; i < f32.length; i++) {
      var s = Math.max(-1, Math.min(1, f32[i]));
      out[i] = (s < 0) ? s * 32768 : s * 32767;
    }
    return out;
  }
  function maybeStartMic() {
    // v71: the socket and the microphone start in
    // parallel, so whichever of SettingsApplied /
    // mic-ready arrives second starts the mic -
    // exactly once, and never after the call ended.
    if (ready && micStream && !micStarted && !ended) {
      micStarted = true;
      startMic();
    }
  }
  function startMic() {
    micSrc = actx.createMediaStreamSource(micStream);
    micNode = actx.createScriptProcessor(4096, 1, 1);
    micSrc.connect(micNode);
    micNode.connect(actx.destination);
    micNode.onaudioprocess = function (e) {
      if (!ready || !ws || ws.readyState !== 1) { return; }
      var f32 = e.inputBuffer.getChannelData(0);
      var i16 = floatTo16(downsample(f32, actx.sampleRate));
      if (i16.length > 0) { ws.send(i16.buffer); }
    };
  }

  function onMessage(ev) {
    if (typeof ev.data !== "string") { playChunk(ev.data); return; }
    var msg = null;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (!msg || !msg.type) { return; }
    if (msg.type === "Welcome") {
      // v71: the socket now opens in parallel with
      // the mic request (see start()); SETTINGS
      // still waits for the mic, so Mira never
      // greets into a blocked microphone - the
      // getUserMedia handler sends it if Welcome
      // arrived first.
      if (micStream) {
        ws.send(JSON.stringify(SETTINGS));
      } else {
        wantSettings = true;
      }
    } else if (msg.type === "SettingsApplied") {
      ready = true;
      setFace("listening");
      setStatus("Listening - just talk");
      maybeStartMic();
    } else if (msg.type === "ConversationText") {
      if (msg.content) {
        addCaption(msg.role === "user" ? "You" : "Mira", msg.content);
        if (msg.role === "user") { lastUserText = msg.content; }
      }
    } else if (msg.type === "UserStartedSpeaking") {
      flushPlayback();
      setFace("listening");
      setStatus("Listening - just talk");
    } else if (msg.type === "AgentThinking") {
      if (sources.length === 0) { setStatus("Mira is thinking..."); }
    } else if (msg.type === "AgentStartedSpeaking") {
      setFace("speaking");
      setStatus("Mira is speaking...");
    } else if (msg.type === "AgentAudioDone") {
      serverDone = true;
    } else if (msg.type === "FunctionCallRequest") {
      handleFunctionCalls(msg);
    } else if (msg.type === "FunctionCallCancelled") {
      cancelFunctionCalls(msg);
    } else if (msg.type === "Error") {
      showErr("Something went wrong on the call: " +
        (msg.description || msg.message || "connection error") +
        ". You can end the call and try again.");
    }
  }

  // --- v76: MCP Stage 3 - tool calls on the
  // call. Deepgram may ask this client to run
  // one of the functions declared in the
  // settings (a FunctionCallRequest). The tools
  // themselves live in the app (Python,
  // src.tools), so each request is relayed
  // through the panel's hidden bridge input:
  // writing the request there and pressing Enter
  // makes Streamlit rerun, the app runs the tool
  // inside the same fences as typed chat, and
  // the result appears in a hidden carrier div
  // the poll below reads and answers with. One
  // dispatch at a time, in arrival order, so a
  // review can chain onto a run from earlier in
  // the same call. A request Deepgram cancels is
  // dropped unanswered, and a late result for it
  // is ignored (Deepgram drops late responses
  // anyway).
  var lastUserText = "";
  var toolPending = {};
  var toolQueue = [];
  var toolBusy = false;
  var toolInflight = null;
  var toolDeadline = 0;
  var toolSeqSeen = 0;
  var toolTimer = null;

  function sendToolResponse(id, name, content, tsig) {
    if (!ws || ws.readyState !== 1) { return; }
    var resp = { type: "FunctionCallResponse",
                 id: id, name: name, content: content };
    if (tsig) { resp.thought_signature = tsig; }
    ws.send(JSON.stringify(resp));
  }

  function bridgeInput() {
    try {
      return window.parent.document.querySelector(
        ".st-key-mira_voice_bridge_in input");
    } catch (e) { return null; }
  }

  function bridgeCommit(input, text) {
    var win = input.ownerDocument.defaultView;
    var setter = Object.getOwnPropertyDescriptor(
      win.HTMLInputElement.prototype, "value").set;
    setter.call(input, text);
    input.dispatchEvent(new win.Event(
      "input", { bubbles: true }));
    try { input.focus(); } catch (e) {}
    ["keydown", "keypress", "keyup"].forEach(
      function (t) {
        input.dispatchEvent(new win.KeyboardEvent(
          t, { key: "Enter", code: "Enter",
               bubbles: true, cancelable: true }));
      });
    setTimeout(function () {
      try { input.blur(); } catch (e) {}
    }, 120);
  }

  function handleFunctionCalls(msg) {
    var fns = msg.functions || [];
    for (var i = 0; i < fns.length; i++) {
      var fn = fns[i];
      if (!fn || fn.client_side === false) {
        continue;
      }
      toolPending[fn.id] = {
        name: fn.name,
        tsig: fn.thought_signature || null };
      toolQueue.push(fn);
    }
    pumpToolQueue();
  }

  function cancelFunctionCalls(msg) {
    var fns = msg.functions || [];
    for (var i = 0; i < fns.length; i++) {
      var id = fns[i] && fns[i].id;
      if (!id) { continue; }
      delete toolPending[id];
      for (var j = toolQueue.length - 1; j >= 0;
           j--) {
        if (toolQueue[j].id === id) {
          toolQueue.splice(j, 1);
        }
      }
      if (toolInflight === id) {
        // The app may still run this one - its
        // result will arrive, find nothing
        // pending, and be dropped. The next
        // queued request can go now.
        toolBusy = false;
        toolInflight = null;
        pumpToolQueue();
      }
    }
  }

  function pumpToolQueue() {
    if (toolBusy || ended) { return; }
    var fn = toolQueue.shift();
    if (!fn) { return; }
    toolBusy = true;
    toolInflight = fn.id;
    toolDeadline = Date.now() + 75000;
    if (!toolTimer) {
      toolTimer = setInterval(toolTick, 400);
    }
    setStatus("Mira is running a tool: "
      + fn.name + "...");
    var req = { v: 1, id: fn.id, name: fn.name,
                arguments: fn.arguments || "{}",
                order: lastUserText };
    var tries = 0;
    var sendIt = function () {
      if (ended) { return; }
      var input = bridgeInput();
      if (input) {
        bridgeCommit(input, JSON.stringify(req));
      } else if (tries++ < 10) {
        setTimeout(sendIt, 300);
      } else {
        var pend = toolPending[fn.id];
        delete toolPending[fn.id];
        toolBusy = false;
        toolInflight = null;
        if (pend) {
          sendToolResponse(fn.id, fn.name,
            "The tool bridge could not reach the "
            + "app, so this tool did not run and "
            + "nothing was logged. Tell the user "
            + "plainly that the tool could not "
            + "run just now, and suggest trying "
            + "again or running it on the app's "
            + "pages.", pend.tsig);
        }
        pumpToolQueue();
      }
    };
    sendIt();
  }

  function toolTick() {
    var el = null;
    try {
      el = window.parent.document.getElementById(
        "mira-voice-tool-result");
    } catch (e) { el = null; }
    if (el) {
      var payload = null;
      try {
        payload = JSON.parse(el.textContent || "");
      } catch (e) { payload = null; }
      if (payload && payload.seq > toolSeqSeen) {
        toolSeqSeen = payload.seq;
        var pend = toolPending[payload.id];
        if (pend) {
          delete toolPending[payload.id];
          sendToolResponse(payload.id, pend.name,
            payload.content, pend.tsig);
        }
        if (payload.id === toolInflight) {
          toolBusy = false;
          toolInflight = null;
          pumpToolQueue();
        }
      }
    }
    if (toolBusy && toolInflight
        && Date.now() > toolDeadline) {
      var stuck = toolPending[toolInflight];
      delete toolPending[toolInflight];
      var stuckId = toolInflight;
      toolBusy = false;
      toolInflight = null;
      if (stuck) {
        sendToolResponse(stuckId, stuck.name,
          "The tool did not answer in time, so "
          + "treat it as not run. Tell the user "
          + "plainly that it took too long and "
          + "to ask again in a moment.",
          stuck.tsig);
      }
      pumpToolQueue();
    }
  }

  function endCall() {
    if (ended) { return; }
    ended = true;
    if (keepAlive) { clearInterval(keepAlive); }
    if (drainTimer) { clearInterval(drainTimer); }
    if (toolTimer) { clearInterval(toolTimer); }
    if (micNode) { try { micNode.disconnect(); } catch (e) {} }
    if (micSrc) { try { micSrc.disconnect(); } catch (e) {} }
    if (micStream) {
      micStream.getTracks().forEach(function (t) { t.stop(); });
    }
    flushPlayback();
    if (ws) { try { ws.close(); } catch (e) {} }
    if (actx) { try { actx.close(); } catch (e) {} }
    setFace(null);
    setStatus("Call ended - tap Call Mira to talk again.");
    endBtn.disabled = true;
    // v63: collapse the card the instant End call is
    // tapped, so the end of the call is obvious right
    // away. The teardown above (socket, mic tracks,
    // audio) is entirely local and already done -
    // nothing here waits on the server.
    faceEl.style.display = "none";
    fbEl.style.display = "none";
    capsEl.style.display = "none";
    endBtn.style.display = "none";
  }

  function start() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus("This browser cannot use the microphone here.");
      showErr("Please open the app in Chrome and allow microphone access.");
      return;
    }
    // v71: the WebSocket and the microphone request
    // now start IN PARALLEL. Until v71 the socket
    // was only opened after getUserMedia resolved,
    // so the whole Deepgram connect (TCP + TLS +
    // WebSocket upgrade + Welcome) waited behind
    // the mic round-trip before it could even
    // begin. The mic still sends nothing until
    // SettingsApplied (maybeStartMic gates on
    // both), SETTINGS still waits for the mic (see
    // the Welcome handler), and every status and
    // error message is unchanged.
    var AC = window.AudioContext || window.webkitAudioContext;
    actx = new AC();
    if (actx.state === "suspended") { actx.resume(); }
    nextStart = 0;
    ws = new WebSocket(WS_URL, ["__SUBPROTO__", TOKEN]);
    ws.binaryType = "arraybuffer";
    ws.onopen = function () { setStatus("Connected - saying hello..."); };
    ws.onmessage = onMessage;
    ws.onerror = function () {
      if (!ended) {
        showErr("The call connection hit a problem. Please end the call and try again.");
      }
    };
    ws.onclose = function () {
      if (!ended) {
        setFace(null);
        setStatus("Call disconnected.");
      }
    };
    keepAlive = setInterval(function () {
      if (ws && ws.readyState === 1) {
        ws.send(JSON.stringify({ type: "KeepAlive" }));
      }
    }, 8000);
    drainTimer = setInterval(function () {
      if (serverDone && actx && sources.length === 0 &&
          actx.currentTime >= nextStart - 0.05) {
        serverDone = false;
        setFace("listening");
        setStatus("Listening - just talk");
      }
    }, 200);
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      if (ended) {
        stream.getTracks().forEach(function (t) { t.stop(); });
        return;
      }
      micStream = stream;
      if (actx && actx.state === "suspended") { actx.resume(); }
      if (wantSettings && ws && ws.readyState === 1) {
        wantSettings = false;
        ws.send(JSON.stringify(SETTINGS));
      }
      maybeStartMic();
    }).catch(function () {
      setStatus("Microphone is blocked.");
      showErr("Please allow microphone access for this site, then end the call and tap Call Mira again.");
    });
  }

  endBtn.addEventListener("click", endCall);
  document.getElementById("miraCard").addEventListener("click", function () {
    if (actx && actx.state === "suspended") { actx.resume(); }
  });
  start();
})();
</script>
"""


st.markdown(
    """
    <style>
    .st-key-panel_open_btn { position: fixed; right: 1.2rem;
        bottom: 1.2rem; z-index: 1001; }
    .st-key-panel_open_btn button { width: auto; height: auto;
        border-radius: 999px; font-size: 1rem; font-weight: 600;
        padding: 0.7rem 1.25rem;
        background-color: #101014; color: #ffffff; border: none;
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.3); }
    .st-key-assistant_panel { position: fixed; top: 0;
        left: 288px; right: 0; z-index: 1000;
        height: 100vh; height: 100dvh; overflow-y: auto;
        background-color: #FAF9F5; color: #1F1E1C;
        padding: 1rem max(1.25rem, calc((100% - 880px) / 2))
            2rem; }
    @media (max-width: 768px) {
        .st-key-assistant_panel { left: 0; } }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Soft 3D theme (v1.7): neumorphic skin, teal identity kept. ---
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"] { background: #e9f0ec; }
    [data-testid="stHeader"] { background: transparent; }
    .stApp h1, .stApp h2, .stApp h3 { color: #0e3a31; }
    .stApp hr { border-color: #cfded8; }
    .stButton > button, .stDownloadButton > button,
    .stFormSubmitButton > button,
    [data-testid="stFormSubmitButton"] > button {
        background: #e9f0ec; color: #0e3a31; border: none;
        border-radius: 999px; font-weight: 600; padding: 0.45rem 1.5rem;
        box-shadow: 6px 6px 12px #c2d2ca, -6px -6px 12px #ffffff;
        transition: box-shadow .15s ease, transform .15s ease; }
    .stButton > button:hover, .stDownloadButton > button:hover,
    .stFormSubmitButton > button:hover,
    [data-testid="stFormSubmitButton"] > button:hover {
        color: #3B63D6;
        box-shadow: 4px 4px 9px #c2d2ca, -4px -4px 9px #ffffff; }
    .stButton > button:active, .stDownloadButton > button:active,
    .stFormSubmitButton > button:active,
    [data-testid="stFormSubmitButton"] > button:active {
        box-shadow: inset 4px 4px 8px #c2d2ca,
            inset -4px -4px 8px #ffffff;
        transform: translateY(1px); }
    [data-testid="stFileUploaderDropzone"] {
        background: #e9f0ec; border: none; border-radius: 20px;
        box-shadow: inset 6px 6px 12px #c2d2ca,
            inset -6px -6px 12px #ffffff; }
    [data-testid="stTextInput"] [data-baseweb="input"],
    [data-testid="stNumberInput"] [data-baseweb="input"] {
        background: #eef4f0; border: none; border-radius: 12px;
        box-shadow: inset 4px 4px 8px #c2d2ca,
            inset -4px -4px 8px #ffffff; }
    [data-testid="stTextInput"] input,
    [data-testid="stNumberInput"] input { background: transparent; }
    [data-baseweb="select"] > div {
        background: #eef4f0; border: none; border-radius: 12px;
        box-shadow: inset 4px 4px 8px #c2d2ca,
            inset -4px -4px 8px #ffffff; }
    [data-testid="stMetric"] {
        background: #e9f0ec; border-radius: 18px;
        padding: 0.9rem 1.1rem;
        box-shadow: 6px 6px 12px #c2d2ca, -6px -6px 12px #ffffff; }
    [data-testid="stTabs"] [data-baseweb="tab-list"] {
        background: #e9f0ec; border-radius: 999px; padding: 0.3rem;
        border-bottom: none; gap: 0.25rem;
        box-shadow: inset 4px 4px 8px #c2d2ca,
            inset -4px -4px 8px #ffffff; }
    [data-testid="stTabs"] [data-baseweb="tab"] {
        border-radius: 999px; padding: 0.35rem 1rem; }
    [data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] {
        background: #4D7CFE; color: #ffffff;
        box-shadow: 4px 4px 8px #b7c9c0, -2px -2px 6px #ffffff; }
    [data-testid="stTabs"] [data-baseweb="tab-highlight"] {
        background-color: transparent; }
    [data-testid="stExpander"] {
        background: #e9f0ec; border: none; border-radius: 18px;
        box-shadow: 6px 6px 12px #c2d2ca, -6px -6px 12px #ffffff; }
    [data-testid="stAlert"] { border-radius: 16px; border: none;
        box-shadow: 4px 4px 10px rgba(16, 16, 20, 0.14); }
    [data-testid="stDataFrame"], [data-testid="stDataEditor"] {
        background: #e9f0ec; border-radius: 16px; padding: 0.35rem;
        box-shadow: 6px 6px 12px #c2d2ca, -6px -6px 12px #ffffff; }
    .st-key-panel_open_btn button {
        background: linear-gradient(145deg, #101014, #3A3A44);
        color: #ffffff; border: 2px solid #4D7CFE; border-radius: 999px;
        box-shadow: 8px 8px 16px #bccfc6, -8px -8px 16px #ffffff,
            inset 0 1px 0 rgba(255, 255, 255, 0.35); }
    .st-key-panel_open_btn button:hover { color: #ffffff;
        box-shadow: 6px 6px 12px #bccfc6, -6px -6px 12px #ffffff,
            inset 0 1px 0 rgba(255, 255, 255, 0.35); }
    .st-key-panel_close_btn button {
        font-size: 0.9rem; padding: 0.3rem 0.9rem; }
    .st-key-assistant_panel { background-color: #FAF9F5;
        border-left: none;
        box-shadow: none; }
    .st-key-assistant_panel [data-testid="stChatMessage"] {
        background: #eef4f0; border-radius: 16px;
        box-shadow: 4px 4px 9px #c2d2ca, -4px -4px 9px #ffffff; }
    .st-key-assistant_panel [data-testid="stForm"] { border: none; }
    /* v100: the chat form's send is Claude's round
       up-arrow button, bottom-right of the input row. */
    .st-key-assistant_panel [data-testid="stFormSubmitButton"]
        > button {
        background: #D97757 !important;
        background-image: none !important;
        color: #ffffff !important; border: none !important;
        border-radius: 50% !important;
        width: 38px; height: 38px; min-height: 38px;
        padding: 0 !important; font-size: 1.05rem;
        line-height: 1; box-shadow: none !important; }
    .st-key-assistant_panel [data-testid="stFormSubmitButton"]
        > button:hover { color: #ffffff !important; }
    </style>
    """,
    unsafe_allow_html=True,
)

def _call_avatar64(_path):
    """The call card's avatar as a data URI (v71).

    The card face is shown at 120 CSS pixels, but
    the build used to embed the full 400x400 PNG -
    154,252 bytes, 205,672 base64 characters, about
    89% of the whole call-card payload - re-read
    from disk and re-encoded on every call build.
    The card now embeds a 240-pixel JPEG (2x the
    display size, so it stays sharp) made once per
    file version and memoised like _avatar_b64:
    9,153 bytes, 12,204 base64 characters for the
    shipped avatar. Any surprise (no PIL, an
    unreadable file) falls back to the full PNG
    exactly as before - the face may be heavier,
    never missing."""
    import io as _io71

    def _load(_p):
        with open(_p, "rb") as _f:
            _data = _f.read()
        from PIL import Image as _PILImage
        from PIL import ImageOps as _PILOps

        _img = _PILImage.open(_io71.BytesIO(_data))
        _img = _PILOps.exif_transpose(_img)
        _img.thumbnail((240, 240))
        if _img.mode not in ("RGB", "L"):
            _img = _img.convert("RGB")
        _buf = _io71.BytesIO()
        _img.save(_buf, format="JPEG", quality=82)
        import base64 as _b64_71

        return ("data:image/jpeg;base64,"
                + _b64_71.b64encode(
                    _buf.getvalue()).decode())

    try:
        return _file_memo(_path, "avatar240", _load)
    except Exception:
        return ("data:image/png;base64,"
                + _avatar_b64(_path))


# --- v63: Call Mira start / end callbacks ------------
# st.button's on_click runs BEFORE the rerun the click
# triggers, so the flag flip is already in place when
# the script pass begins. The old inline handlers set
# the flag mid-pass and then called st.rerun(), which
# forced a SECOND full pass - and for End call, the
# first pass still ran the whole call branch (token
# check, card rebuild) before it reached the button.
# One click now costs exactly one pass, and the End
# call pass skips the call branch entirely.
# --- v66: the no-data call guidance ------------------
# _v66_call_settings wraps _mira_call_settings_any
# at the one place the call card is built. When
# the finished prompt carries no data at all - no
# attached file, no workspace note - Mira gains
# one extra paragraph of instructions: she CAN see
# the user's files and results when they were
# uploaded and run before a call starts; this call
# simply started before any of that happened, so
# the honest answer is "end the call, upload and
# run, then call me again" - never "I can't access
# files", which is what she told the user in the
# v65 build even while his card statement sat read
# on the page behind her.
_V66_NO_DATA_NOTE = (
    "\n\n--- WHAT YOU CAN SEE ---\n"
    "For this call you were NOT given any"
    " uploaded file or page result, because"
    " nothing was uploaded and run in the app"
    " before this call started. You CAN see the"
    " user's files and results: whatever is"
    " uploaded and run on the pages before a"
    " call begins is handed to you at the start"
    " of that call. So never say you cannot"
    " access, view or read files at all. If the"
    " user asks about a file, a statement or a"
    " result that is not in this prompt, say"
    " plainly that it was not uploaded before"
    " this call started, and ask them to end"
    " the call, upload the file on the page and"
    " press Run, then call you again so you can"
    " see it.")


def _v66_call_settings():
    """The settings the call card actually
    sends (v66): _mira_call_settings_any(), plus
    the no-data guidance above when the prompt
    carries no data note. With data present the
    settings pass through untouched; any
    surprise falls back to them untouched too -
    a call must never break over this
    guidance."""
    _settings = _mira_call_settings_any()
    try:
        _prompt = _settings["agent"]["think"]["prompt"]
        if ("--- ATTACHED FILE ---" in _prompt
                or "--- WORKSPACE DATA ---" in _prompt):
            return _settings
        import copy as _copy66b
        _out = _copy66b.deepcopy(_settings)
        _out["agent"]["think"]["prompt"] = (
            _prompt + _V66_NO_DATA_NOTE)
        return _out
    except Exception:
        return _settings


# --- v68: the call gains the chat's memory ------------
# _v68_call_settings wraps _v66_call_settings at the
# one place the call card is built (the payload site
# below). When the panel chat has history, the call's
# think prompt gains an EARLIER CONVERSATION section:
# the chat so far, newest turns kept under a cap. A
# call that (re)starts - after a page change remounted
# its window, or simply a fresh call after chatting -
# opens with Mira already knowing that conversation
# instead of meeting the user for the first time. The
# spoken turns of a previous call are NOT in it: they
# never reach the server (the card is a one-way
# iframe), and this note does not pretend otherwise.
# No chat history: the note is "" and the v66
# settings pass through untouched, so the v62/v66
# contracts for a conversation-free session hold
# byte-for-byte.
def _v68_chat_note():
    """The panel chat so far as a note for the
    call prompt (v68): 'User: ...' / 'Mira: ...'
    lines, oldest first, newest turns kept under
    a ~3,500-character cap; "" when the chat is
    empty. Reads only this session's panel_msgs -
    per-session by construction, like everything
    else in session_state."""
    try:
        _msgs = st.session_state.get("panel_msgs") or []
        _turns = []
        for _m in _msgs:
            try:
                _role = _m.get("role")
                _text = str(_m.get("text") or "").strip()
            except Exception:
                continue
            if not _text:
                continue
            if _role == "user":
                _turns.append("User: " + _text)
            elif _role == "assistant":
                _turns.append("Mira: " + _text)
        if not _turns:
            return ""
        _kept = []
        _size = 0
        for _t in reversed(_turns):
            if _kept and _size + len(_t) > 3500:
                break
            _kept.append(_t)
            _size += len(_t)
        _kept.reverse()
        _note = (
            "\n\n--- EARLIER CONVERSATION ---\n"
            "Before this call, you and the user"
            " already talked in the chat panel of"
            " this app. That conversation is below,"
            " oldest first. You remember it: do not"
            " introduce yourself as if you were"
            " meeting for the first time, and if the"
            " user refers back to it, answer from"
            " it.\n"
            + "\n".join(_kept))
        if len(_kept) < len(_turns):
            _note += (
                "\n[the oldest part of the chat was"
                " left out - the panel itself shows"
                " everything]")
        return _note
    except Exception:
        return ""


def _v68_call_settings():
    """The settings the call card actually
    sends (v68): _v66_call_settings(), plus the
    earlier-conversation note above when the
    panel chat has history. With no chat history
    the settings pass through untouched; any
    surprise falls back to them untouched too -
    a call must never break over this memory."""
    _settings = _v66_call_settings()
    try:
        _note = _v68_chat_note()
        if not _note:
            return _settings
        import copy as _copy68
        _out = _copy68.deepcopy(_settings)
        _out["agent"]["think"]["prompt"] = (
            _out["agent"]["think"]["prompt"] + _note)
        return _out
    except Exception:
        return _settings


def _local_call_allowed():
    """Local call mode is for the app on your own computer
    only. It is offered when the app was started with
    MIRA_LOCAL_CALL=1 - start.command and start.bat do that;
    a public or shared site must not set it."""
    return os.getenv("MIRA_LOCAL_CALL", "").strip() == "1"


def _json_for_script(value):
    """JSON that is safe inside a <script> tag: a "</script>"
    in an uploaded vendor name cannot end the script early."""
    import json as _json_s

    return (_json_s.dumps(value)
            .replace("<", "\\u003c")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))


def _mira_start_call():
    st.session_state["mira_call"] = True
    # A new call always builds a fresh card (below);
    # never reuse a previous call's pinned HTML.
    st.session_state.pop("mira_call_html", None)


def _mira_end_call():
    st.session_state["mira_call"] = False
    st.session_state.pop("mira_call_html", None)


# --- v76: MCP Stage 3 - her voice drives it too ---
# Stage 1 (v72) put the tools in her typed chat;
# Stage 2 (v73) plugged one of them into a real
# MCP server. Stage 3 wires the SAME registry
# into her live calls. The Deepgram Voice Agent
# settings gain the eight tools as client-side
# functions (no endpoint: Deepgram asks the
# browser client to run them, the card relays
# each request to this app through the bridge at
# the end of the panel, and
# src.tools.dispatch_tool runs it - the same
# fence gate, the same audit log, the entry
# stamped source="voice"). The definitions below
# are DERIVED from src.tools.TOOL_DEFS - names,
# descriptions and input schemas are the
# registry's own, so the voice surface cannot
# drift from the typed one. Every function is
# defer_until_eot: a tool is requested only once
# the caller's turn is confirmed, never
# speculatively - a tool run writes an audit
# entry, and the chart tool makes a real MCP
# round-trip, so neither may fire on a half-heard
# sentence.
# The think model stays Claude Haiku 4.5 for
# tool turns too. In the call path the model's
# work is to pick one function and then narrate
# its result; the loop around it - dispatch,
# fences, audit - is this app's, exactly as in
# chat, and chaining happens across turns through
# the call's shared ToolContext below. A mid-call
# model swap (Deepgram's UpdateThink) could not
# be triggered by need anyway: the client learns
# a tool is wanted only from the model's own
# request. Spoken length is guarded twice - the
# notes below tell her to announce the run and
# report only the headline findings, and the
# bridge caps the result she is handed
# (_v76_spoken_cap), the v54 lesson applied to
# ears.

_V76_TOOLS_NOTE = (
    " You also have tools on this call - the "
    "same eight tools as in the chat panel: "
    "run_bank_reconciliation, "
    "run_card_reconciliation, read_this_invoice, "
    "read_this_receipt, check_for_duplicates, "
    "review_this, cash_flow_lookahead and "
    "get_chart_of_accounts. When the user asks "
    "you to DO one of these - reconcile the bank "
    "or the card, read an attached invoice or "
    "receipt, check for duplicates, have a "
    "result reviewed, project the cash flow, or "
    "fetch the chart of accounts - first say one "
    "short sentence naming what you are about to "
    "run, like: Let me run the bank "
    "reconciliation now. Then call the function, "
    "always with a one-sentence reason: the "
    "reason is written to the audit log. For "
    "plain questions and conversation, do not "
    "call any function - just answer. When a "
    "result comes back, report only the headline "
    "findings in two to four short spoken "
    "sentences, say which tool produced them, "
    "and tell the user the full detail is on "
    "the app's pages and in the panel's tool "
    "log. If a tool refuses - the data is not in "
    "this session, or QuickBooks is not "
    "connected - say exactly that, plainly, and "
    "do not pretend the work was done. You still "
    "cannot post, pay, send, file, delete or "
    "close anything, and no tool can either.")

_V76_TOOLS_NOTE_HI = (
    " इस कॉल पर आपके पास tools भी हैं - वही "
    "आठ tools जो chat panel में हैं: "
    "run_bank_reconciliation, "
    "run_card_reconciliation, read_this_invoice, "
    "read_this_receipt, check_for_duplicates, "
    "review_this, cash_flow_lookahead और "
    "get_chart_of_accounts. जब user आपसे इनमें "
    "से कोई काम करने को कहे - bank या card का "
    "reconciliation, attached invoice या receipt "
    "पढ़ना, duplicates की जाँच, किसी result का "
    "review, cash flow का अनुमान, या chart of "
    "accounts लाना - तो पहले एक छोटा वाक्य "
    "बोलकर बताइए कि आप क्या चलाने जा रही हैं, "
    "फिर function call कीजिए, हमेशा एक वाक्य "
    "के reason के साथ: वह reason audit log में "
    "लिखा जाता है. साधारण सवालों और बातचीत पर "
    "कोई function मत चलाइए - सीधे जवाब दीजिए. "
    "Result आने पर सिर्फ़ मुख्य बातें दो से चार "
    "छोटे वाक्यों में बोलिए, बताइए कि किस tool "
    "ने वे निकालीं, और कहिए कि पूरी जानकारी "
    "app के pages और panel के tool log में है. "
    "अगर कोई tool मना कर दे - data इस session "
    "में नहीं है, या QuickBooks connected नहीं "
    "है - तो वही बात साफ़ कहिए, और यह मत जताइए "
    "कि काम हो गया. आप अब भी कुछ post, pay, "
    "send, file, delete या close नहीं कर "
    "सकतीं, और कोई tool भी नहीं कर सकता.")


_V86_NAV_NOTE = (
    " You can also open the app's pages on the "
    "user's screen. When the user asks you to "
    "open, go to, or show a page or section - "
    "for example 'open payroll', 'open the month "
    "end close', 'show me the fraud arena', "
    "'open the AP review section' - first say "
    "one short sentence like: Opening Payroll "
    "now. Then call the open_page function, with "
    "the user's own words for what to open in "
    "'request' and a one-sentence reason. The "
    "app switches the page at once and this call "
    "stays connected; when the result comes "
    "back, confirm briefly that the page is "
    "open. Use open_page only when the user "
    "asks to GO somewhere - for questions about "
    "a page, just answer, do not call it.")

_V86_NAV_NOTE_HI = (
    " आप app के pages भी user की screen पर खोल "
    "सकती हैं. जब user किसी page या section को "
    "खोलने, वहाँ जाने या दिखाने को कहे - जैसे "
    "'payroll खोलो', 'month end close खोलो', "
    "'fraud arena दिखाओ', 'AP review section "
    "खोलो' - तो पहले एक छोटा वाक्य बोलिए, जैसे: "
    "Payroll खोल रही हूँ. फिर open_page function "
    "call कीजिए, 'request' में user के अपने "
    "शब्दों में कि क्या खोलना है, और एक वाक्य "
    "का reason. App तुरंत page बदल देता है और "
    "यह call चलती रहती है. Result आने पर "
    "संक्षेप में बताइए कि page खुल गया है. "
    "open_page सिर्फ़ तब चलाइए जब user कहीं "
    "जाने को कहे; page के बारे में सवाल हो तो "
    "सीधे जवाब दीजिए, function मत चलाइए.")


def _v76_deepgram_functions():
    """The call's function definitions, derived
    from the shared registry (src.tools.TOOL_DEFS)
    so the voice surface can never drift from the
    typed one: same names, same descriptions, same
    input schemas (the stated reason included).
    Client-side (no endpoint): Deepgram asks this
    app's browser client to run them, and the
    card relays each request to the bridge.
    defer_until_eot on every one - see the v76
    note above."""
    from src.tools import TOOL_DEFS as _defs76
    _fns = [
        {"name": _t["name"],
         "description": _t["description"],
         "parameters": _t["input_schema"],
         "defer_until_eot": True}
        for _t in _defs76]
    # v86: one app-side function on top of the
    # registry's eight. Opening a page is the
    # app's own act - it drives
    # session_state["_page"] - not a src.tools
    # tool, so it is defined here and intercepted
    # in _v76_dispatch_voice; it never reaches
    # dispatch_tool. Until v86 the call had no
    # navigation function at all, so "open
    # payroll" said out loud could only ever be
    # answered with words - the page never moved.
    _fns.append({
        "name": "open_page",
        "description": (
            "Open one of the app's pages on the "
            "user's screen when they ask you to "
            "open, go to, or show a page or "
            "section - for example 'open payroll', "
            "'open the month end close', 'open "
            "payroll section', 'show me the fraud "
            "arena'. Pass the user's own words "
            "for what to open in 'request'. The "
            "app navigates immediately and the "
            "call stays connected; then confirm "
            "briefly that the page is open."),
        "parameters": {
            "type": "object",
            "properties": {
                "request": {
                    "type": "string",
                    "description": (
                        "What the user asked to "
                        "open, in their own words, "
                        "e.g. 'payroll' or 'the "
                        "month end close'.")},
                "reason": {
                    "type": "string",
                    "description": (
                        "One sentence: why this "
                        "page is being opened "
                        "(written to the audit "
                        "log).")}},
            "required": ["request", "reason"]},
        "defer_until_eot": True})
    return _fns


def _v76_call_settings():
    """The settings the call card actually sends
    (v76): the v68 settings, plus the tool layer -
    the eight functions on the think config and
    the tools note on the think prompt (the Hindi
    note on a Hindi call, so her Hindi
    instructions stay in Hindi). Any surprise
    falls back to the v68 settings untouched - a
    call must never break over this layer."""
    _settings = _v68_call_settings_v76()
    try:
        import copy as _copy76
        _out = _copy76.deepcopy(_settings)
        _think = _out["agent"]["think"]
        _think["functions"] = _v76_deepgram_functions()
        _speak = ((_out["agent"].get("speak") or {})
                  .get("provider") or {})
        if _speak.get("model") == "flux-anjali-hi":
            _think["prompt"] = (
                _think["prompt"] + _V76_TOOLS_NOTE_HI
                + _V86_NAV_NOTE_HI)
        else:
            _think["prompt"] = (
                _think["prompt"] + _V76_TOOLS_NOTE
                + _V86_NAV_NOTE)
        return _out
    except Exception:
        return _settings


# The one payload site keeps its exact v68 text
# (the v68 wiring suite pins it); like v73's
# RULES_TOOLS rebinding in chat.py, the name is
# rebound here so that site - and every reader
# of the name - gets the layered settings.
_v68_call_settings_v76 = _v68_call_settings
_v68_call_settings = _v76_call_settings


_V76_SPOKEN_CAP = 2400


def _v76_spoken_cap(_text):
    """The spoken form of a tool result (v76):
    the full workpaper text is what the typed
    path hands its model; a caller needs the
    headline. Cap at _V76_SPOKEN_CAP characters,
    cut at the last sentence end before the cap
    when a reasonable one exists, and say plainly
    that the rest lives on the pages - a cut
    result is never presented as the whole
    story."""
    _t = str(_text or "")
    if len(_t) <= _V76_SPOKEN_CAP:
        return _t
    _cut = _t[:_V76_SPOKEN_CAP]
    _end = max(_cut.rfind(". "), _cut.rfind("! "),
               _cut.rfind("? "), _cut.rfind("\n"))
    if _end > 400:
        _cut = _cut[:_end + 1]
    return (_cut.rstrip()
            + " [The tool returned more detail "
              "than fits in a spoken reply - the "
              "full detail is on the app's pages "
              "and in the panel's tool log.]")


def _v76_bridge_state(_session):
    """The voice bridge's per-call state (v76):
    the ToolContext the call's tools share (so
    review_this can chain onto a result produced
    earlier in the SAME call, exactly as in typed
    chat), the request ids already handled, and
    the latest result payload for the card to
    pick up. Keyed to the pinned call card: a new
    call builds a fresh card, so a fresh state -
    one call's results can never leak into
    another."""
    import hashlib as _hl76
    _sig = _hl76.md5(str(
        _session.get("mira_call_html") or ""
    ).encode("utf-8", "replace")).hexdigest()
    _state = _session.get("mira_voice_bridge")
    if not isinstance(_state, dict) \
            or _state.get("sig") != _sig:
        from src.tools import ToolContext as _TC76
        _ctx = _TC76(
            session=_session,
            attachment=_session.get("mira_attachment"),
            user_order="")
        _ctx.source = "voice"
        _state = {"sig": _sig, "ctx": _ctx,
                  "handled": {}, "out": None,
                  "seq": 0}
        _session["mira_voice_bridge"] = _state
    return _state


def _v76_dispatch_voice(_state, _req):
    """Dispatch one parsed voice request (v76)
    and shape its result for the call: the
    FunctionCallResponse content is the tool's
    own outcome text, capped to its spoken form.
    A garbled request - no name, or arguments
    that are not a JSON object - never reaches a
    tool and writes no audit entry (no tool was
    called); the reply says so, so Mira can tell
    the user plainly."""
    _rid = str(_req.get("id"))
    _name = str(_req.get("name") or "").strip()
    _args = _req.get("arguments")
    if isinstance(_args, str):
        try:
            import json as _json76d
            _args = (_json76d.loads(_args)
                     if _args else {})
        except Exception:
            _args = None
    if not _name or not isinstance(_args, dict):
        return {"id": _rid, "content": (
            "That tool request arrived garbled "
            "and did not run. Tell the user "
            "plainly that the tool could not run "
            "just now and to ask again.")}
    if _name == "open_page":
        return _v86_voice_open_page(_state, _rid, _args)
    _ctx = _state["ctx"]
    _ctx.user_order = str(
        _req.get("order") or "")[:300]
    from src.tools import dispatch_tool as _disp76
    _outcome = _disp76(_name, dict(_args), _ctx)
    return {"id": _rid,
            "content": _v76_spoken_cap(
                _outcome.get("text", ""))}


def _v86_voice_open_page(_state, _rid, _args):
    """v86: the call's open_page function - the
    one app-side act on the voice surface. The
    model's request (the caller's own words for
    what to open) runs through the same command
    parser as the sidebar bar, with the strict
    chat gate as backstop; a match is executed
    by _cmd_apply exactly as a typed command is -
    same page switch, same one-shot flags, same
    audit entry - and sets the flag the bridge
    render checks to rerun onto the new page
    (the v69 invariant - Part 10 sits before the
    page branches at a fixed position - keeps
    the call card mounted through the switch,
    so the call survives its own navigation).
    No match: the reply names the pages she CAN
    open, so Mira says so plainly instead of
    pretending a page opened."""
    _want = str(_args.get("request")
                or _args.get("page") or "").strip()
    _parsed = _cmd_parse(_want) if _want else None
    if _parsed is None and _want:
        _parsed = _cmd_parse_strict(_want)
    if _parsed is None:
        return {"id": _rid, "content": (
            "No page opened - there is no page "
            "matching '" + _want[:80] + "'. Tell "
            "the user plainly that you could not "
            "find that page, and name the pages "
            "you can open: Dashboard, Month-End "
            "Close, Bank Reconciliation, Credit "
            "Card Reconciliation, Receipt Reader, "
            "Invoice Reader, AP Review, Accounts "
            "Payable, Accounts Receivable, "
            "Payroll, Reports, Cash-Flow "
            "Lookahead, Teach Mira, Fraud Arena "
            "and Settings.")}
    _cmd_apply(_parsed, _want, "Voice command")
    st.session_state["v86_voice_nav"] = True
    if _parsed.get("action") == "demo":
        _content = (
            "The Dashboard is open on the user's "
            "screen and the 60-second demo is "
            "running there. Confirm briefly.")
    elif _parsed.get("action") == "ap_run":
        _content = (
            "AP Review is open on the user's "
            "screen and the 3-way match is "
            "running. Confirm briefly.")
    elif _parsed.get("action") == "note":
        _content = _parsed["message"]
    elif _parsed.get("page"):
        _content = (
            "The " + _parsed["page"] + " page is "
            "now open on the user's screen. "
            "Confirm briefly that it is open.")
    else:
        _content = _parsed["message"]
    return {"id": _rid, "content": _content}


def _v76_handle_voice_tool_request(_session, _raw):
    """Run one relayed voice tool request (v76).

    _raw is the bridge input's value: the JSON
    string {v, id, name, arguments, order} the
    call card writes when Deepgram's Voice Agent
    asks for a client-side function ("order" is
    the caller's last spoken line, which becomes
    the audit entry's "You asked"). The tool runs
    through src.tools.dispatch_tool - the same
    fence gate as typed chat - on the call's
    shared context. Returns the latest result
    payload {seq, id, content} for the panel to
    render in the hidden carrier the card polls,
    or None when there is nothing to show. A
    request id is handled exactly once: the
    reruns of a long session never re-run a tool.
    Anything unexpected returns the last payload
    (or None) instead of raising - the bridge
    must never break the panel."""
    try:
        _state = _v76_bridge_state(_session)
        if _raw:
            _req = None
            try:
                import json as _json76h
                _req = _json76h.loads(_raw)
            except Exception:
                _req = None
            if isinstance(_req, dict) \
                    and _req.get("id"):
                _rid = str(_req.get("id"))
                if _rid not in _state["handled"]:
                    _payload = _v76_dispatch_voice(
                        _state, _req)
                    _state["seq"] += 1
                    _payload["seq"] = _state["seq"]
                    _state["handled"][_rid] = _payload
                    _state["out"] = _payload
        return _state.get("out")
    except Exception:
        return None


def _mira_open_panel():
    """Ask Mira click (v71): open the panel and
    pre-mint the call token.

    Until v71 the Ask Mira button was an inline
    handler that set the flag and called
    st.rerun() - so opening the panel cost TWO
    full script passes (the click pass, run with
    the panel still closed, plus the rerun pass),
    the same pattern v63 removed from the Call
    and End buttons. As an on_click callback the
    flag is set before the single pass that
    renders the open panel.

    The callback also mints the Deepgram grant
    token ahead of time (voice.call_token, TTL
    600s). Until v71 the token was minted inside
    the Call Mira pass itself - a blocking network
    round-trip the user waited on AFTER pressing
    Call, before the call card could even render.
    Minting here moves that wait onto the panel
    opening the user was already waiting for, and
    the Call pass reuses the cached token (see
    the v71 reuse window in the call branch).
    Skipped in local call mode (the raw key needs
    no token, and a Default-role key cannot mint
    one), skipped when a still-fresh token is
    already cached, and any failure is swallowed:
    the Call pass keeps its own mint-and-error
    path, exactly as before."""
    st.session_state["panel_open"] = True
    try:
        if _local_call_allowed() and st.session_state.get(
                "mira_local_call"):
            return
        import time as _time71

        _age = _time71.time() - st.session_state.get(
            "mira_call_token_at", 0)
        if st.session_state.get(
                "mira_call_token") and _age <= 480:
            return
        _tok, _err = _call_token()
        if _tok and not _err:
            st.session_state["mira_call_token"] = _tok
            st.session_state[
                "mira_call_token_at"] = _time71.time()
    except Exception:
        pass


if "panel_open" not in st.session_state:
    st.session_state["panel_open"] = False
if "panel_msgs" not in st.session_state:
    st.session_state["panel_msgs"] = []

# --- v68: the same page tracking, where the panel
# state lives. v69: a page change no longer flags
# an interruption - Part 10 is emitted before the
# page branches now, so the call card's position in
# the element tree cannot shift when the page does,
# and the call survives the switch (see the v69
# note at the _page init). The flag the caption
# below consumes is set only by the panel close
# handler, where closing the panel really does
# unmount the card. The recorded page is still
# kept fresh here so the bookkeeping exists before
# the panel renders on the pass that changed it.
if st.session_state.get("mira_call"):
    st.session_state["mira_call_page"] = (
        st.session_state.get("_page"))
elif "mira_call_page" in st.session_state:
    st.session_state.pop("mira_call_page", None)

# --- v67: use the screen ---------------------------
# The app runs with layout="centered", whose block
# container Streamlit caps at 46rem (~736px) no
# matter how wide the monitor is - on a desktop the
# pages sat in a narrow strip with dead space on
# both sides, and once v66's panel-open padding was
# subtracted the content column was ~330px wide,
# which is what squeezed the preview tables in the
# first place. This one unconditional rule raises
# the cap to a generous desktop width (1500px);
# the container still shrinks naturally on smaller
# screens, the Mono & Electric design is untouched,
# and v66's panel-open padding keeps working on
# top of it. Emitted on every run, panel open or
# closed.
_V67_WIDE_CSS = (
    "<style>"
    "[data-testid=\"stMain\"] .block-container, "
    "[data-testid=\"stMainBlockContainer\"], "
    "section.main > .block-container { "
    "max-width: 1500px !important; }"
    "</style>")

st.markdown(_V67_WIDE_CSS, unsafe_allow_html=True)

# --- v66: room for the open panel -------------------
# REMOVED in v100. The v66 rule padded the main
# container right by the old right-strip panel's
# width (380px) so the page reflowed beside the
# strip. The v100 chat view covers the whole main
# area, so there is nothing to reflow beside it -
# and dropping the emission also drops one <style>
# element and one full-page reflow from every run
# while the chat view is open.


def _panel_history_text(_msgs):
    """The panel conversation so far, as plain
    text for the ask context (v68).

    Until v68 the transcript in panel_msgs was
    decorative: it rendered for the user, but both
    ask sites called _panel_ask / _panel_ask_attach
    with no context, and chat.py's ask functions
    are stateless - each sends exactly one user
    message - so Mira answered every message as if
    it were the first and "forgot" follow-ups the
    user could plainly see on screen. This builder
    turns the stored turns into the context those
    functions have always accepted: 'User: ...' /
    'Mira: ...' lines, oldest first, newest turns
    kept under a ~4,000-character cap; "" when
    there is nothing before the current question,
    which reproduces the pre-v68 ask exactly."""
    _lines = []
    try:
        for _m in (_msgs or []):
            try:
                _role = _m.get("role")
                _text = str(_m.get("text") or "").strip()
            except Exception:
                continue
            if not _text:
                continue
            if _role == "user":
                _lines.append("User: " + _text)
            elif _role == "assistant":
                _lines.append("Mira: " + _text)
    except Exception:
        return ""
    if not _lines:
        return ""
    _kept = []
    _size = 0
    for _line in reversed(_lines):
        if _kept and _size + len(_line) > 4000:
            break
        _kept.append(_line)
        _size += len(_line)
    _kept.reverse()
    _head = ("Earlier in this conversation "
             "(oldest first):\n")
    if len(_kept) < len(_lines):
        _head += ("[the oldest messages were left "
                  "out]\n")
    return _head + "\n".join(_kept)


_MIRA_AVATAR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "mira_avatar.png")
if not os.path.exists(_MIRA_AVATAR):
    _MIRA_AVATAR = None

if not st.session_state["panel_open"]:
    # v98: no floating Ask Mira pill on the Dashboard
    # page. The home face IS the conversation surface
    # there (nothing may float over it), and on the
    # board face the sidebar's "Mira." entry opens the
    # panel. The pill still floats on module pages,
    # exactly as before.
    if _page != "Dashboard":
        st.button("\U0001F4AC Ask Mira", key="panel_open_btn",
                  on_click=_mira_open_panel,
                  help="Chat with Mira, your AI assistant")
else:
    # v100: this container is the FULL-SCREEN chat
    # view. The state machine is unchanged since the
    # panel era (panel_open, panel_msgs, Part 10's
    # position before the page branches - the v69
    # rule that keeps the Call Mira card mounted
    # across page changes, voice bridge included);
    # only the container's CSS geometry changed: the
    # .st-key-assistant_panel rules above now stretch
    # it over the whole main area (left: 288px, the
    # sidebar keeps its place) instead of the old
    # 380px right strip. Everything the panel carried
    # renders here exactly as before: header, speaks
    # toggle, call language, Call Mira, attach,
    # Delete this chat, the messages, the input.
    with st.container(key="assistant_panel"):
        _head_l, _head_r = st.columns([5, 1])
        with _head_r:
            if st.button("\u2715", key="panel_close_btn"):
                # v68: closing the panel unmounts
                # the call card, which ends a live
                # call - flag it so the reopened
                # panel says so once. (A page change
                # used to end it the same way; since
                # v69 it no longer does.)
                if st.session_state.get("mira_call"):
                    st.session_state[
                        "mira_call_interrupted"] = True
                    # v69: the call is over - say so
                    # in the state too. v68 left
                    # mira_call set, so the reopened
                    # panel rebuilt the card on sight:
                    # a restart on a pass whose tree
                    # (caption present) differed from
                    # the next (caption consumed),
                    # remounting the just-restarted
                    # card on the user's next click.
                    # Now the reopened panel shows
                    # the caption and the Call Mira
                    # button - exactly what the
                    # caption says to tap - and the
                    # next call starts clean.
                    st.session_state["mira_call"] = False
                    st.session_state.pop(
                        "mira_call_html", None)
                st.session_state["panel_open"] = False
                st.rerun()
        # v49: big centered profile header - large round
        # avatar in the middle of the panel, name and
        # status centered beneath it (profile-card look).
        # While a spoken reply is pending (mira_say set),
        # the avatar keeps the v46 pulsing-ring glow.
        _mira_saying = st.session_state.get("mira_say")
        _profile_img = ""
        if _MIRA_AVATAR:
            try:
                _img64 = _avatar_b64(_MIRA_AVATAR)
                _img_style = (
                    "width:120px;height:120px;"
                    "object-fit:cover;border-radius:50%;"
                    "border:3px solid rgba(77,124,254,.55);"
                    "box-shadow:0 0 0 5px "
                    "rgba(77,124,254,.15);")
                if _mira_saying:
                    _pulses = max(
                        2, int(len(_mira_saying) / 16) + 2)
                    _profile_img = (
                        "<style>@keyframes miraPulse"
                        "{0%,100%{box-shadow:0 0 0 0 "
                        "rgba(77,124,254,.45)}50%{box-shadow:"
                        "0 0 0 12px rgba(77,124,254,0)}}"
                        "</style>"
                        "<img src='data:image/png;base64,"
                        + _img64 + "' style='" + _img_style
                        + "animation:miraPulse 1.2s "
                        "ease-in-out " + str(_pulses) + "'>")
                else:
                    _profile_img = (
                        "<img src='data:image/png;base64,"
                        + _img64 + "' style='" + _img_style
                        + "'>")
            except Exception:
                _profile_img = ""
        st.markdown(
            "<div style='text-align:center;"
            "padding:0.1rem 0 0.2rem'>"
            + _profile_img
            + "<div style='font-size:1.35rem;"
            "font-weight:700;margin-top:0.45rem'>"
            "Mira</div>"
            "<div style='color:#3B63D6;font-size:0.85rem;"
            "margin-top:0.1rem'>"
            "\U0001F7E2 Your AI assistant"
            " - ready to help</div></div>",
            unsafe_allow_html=True)
        st.divider()
        # v74: one quiet line under the header,
        # shown only while QuickBooks is set up
        # but not connected yet - it points at
        # the connection Mira's chart tool
        # needs. Region A (above Part 10)
        # records the set-up verdict in the
        # session on every run, so this reads
        # session state only. Static text: it
        # changes nothing about how Mira
        # answers, and it renders nothing at
        # all in the other two states.
        if (st.session_state.get("qb_configured")
                and not st.session_state.get(
                    "qb_connection")):
            st.caption(
                "You can also connect your "
                "QuickBooks books with me - I can "
                "read your chart of accounts live.")
        # v68: if a page change (or a panel close)
        # reloaded the call window mid-call, say so
        # once - the flag is consumed here, so the
        # caption shows a single time. v69: page
        # changes no longer reload the window (Part
        # 10 is emitted before the branches), so the
        # flag now means the panel was closed
        # mid-call, and the words say that.
        if st.session_state.pop(
                "mira_call_interrupted", False):
            st.caption(
                "\U0001F4DE When the panel closed, the "
                "call window restarted and the spoken "
                "call ended - but nothing is lost: "
                "our chat is still below, and your "
                "results are still on the pages. Tap "
                "Call Mira and we pick up from there.")
        st.toggle("\U0001F50A Mira speaks her replies",
                  key="mira_voice_on", value=True)
        # v62: pick the call language before calling.
        # English = the original call (Asteria voice).
        # Hindi = a Hindi call end to end: Anjali's
        # Indian Hindi voice, Hindi listening, and
        # replies in Devanagari Hindi.
        st.radio("\U0001F5E3 Call language",
                 ["English", "हिंदी (Hindi)"],
                 key="mira_call_lang", horizontal=True,
                 help="Choose before you tap Call Mira. "
                      "Pick Hindi for a caller who speaks "
                      "Hindi: Mira then speaks Hindi in "
                      "an Indian voice for the whole "
                      "call, instead of Hindi in her "
                      "English voice.")
        if st.session_state.get("mira_call"):
            import time as _time
            # v48: local call mode skips the token grant
            # (a Default-role key cannot mint one) and
            # connects with the raw key instead. Local
            # mode OFF = the v47 token flow, unchanged.
            _local_call = bool(
                _local_call_allowed()
                and st.session_state.get("mira_local_call"))
            _tok = None
            if _local_call:
                _tok = _raw_key()
                if not _tok:
                    st.session_state["mira_call"] = False
                    st.error("\U0001F4DE No Deepgram API key "
                             "found for local call mode. Add "
                             "DEEPGRAM_API_KEY to the .env "
                             "file on this computer, then tap "
                             "Call Mira again.")
            else:
                _tok = st.session_state.get("mira_call_token")
                _tok_age = _time.time() - st.session_state.get(
                    "mira_call_token_at", 0)
                # v71: the reuse window is 480s of
                # the token's 600s TTL
                # (voice.call_token) - the token only
                # has to be valid for the handshake,
                # and a 120s safety margin remains.
                # Until v71 the window was 120s, which
                # forced a fresh blocking mint on
                # almost every Call press and would
                # have defeated the panel-open
                # pre-mint for anyone who chatted for
                # two minutes before calling.
                if not _tok or (_tok_age > 480 and not
                                st.session_state.get(
                                    "mira_call_html")):
                    _tok, _tok_err = _call_token()
                    if _tok_err or not _tok:
                        st.session_state["mira_call"] = False
                        st.error("\U0001F4DE " + (
                            _tok_err or
                            "Could not start the call."))
                        _tok = None
                    else:
                        st.session_state["mira_call_token"] = (
                            _tok)
                        st.session_state[
                            "mira_call_token_at"] = (
                            _time.time())
            if _tok:
                import json as _json
                # v63: build the call card ONCE per call
                # and pin the finished HTML in the
                # session. While a call is live, every
                # rerun re-renders this exact string, so
                # the card's iframe keeps its identity
                # and the live call is never reloaded by
                # an unrelated interaction - and the
                # avatar file is read only once per call
                # instead of on every pass. The token
                # only has to be valid for the handshake
                # (see voice.call_token), so a pinned
                # card stays valid for the whole call.
                _call_html = st.session_state.get(
                    "mira_call_html")
                if not _call_html:
                    _avatar64 = ""
                    if _MIRA_AVATAR:
                        try:
                            # v71: the memoised 240px
                            # JPEG (see _call_avatar64)
                            # instead of re-reading and
                            # embedding the full PNG.
                            _avatar64 = _call_avatar64(
                                _MIRA_AVATAR)
                        except Exception:
                            _avatar64 = ""
                    _call_html = _MIRA_CALL_HTML.replace(
                        "__TOKEN__", _tok).replace(
                        "__SUBPROTO__",
                        "token" if _local_call else "bearer"
                        ).replace(
                        "__AVATAR__", _avatar64).replace(
                        "__SETTINGS__",
                        _json_for_script(
                            _v68_call_settings()))
                    st.session_state["mira_call_html"] = (
                        _call_html)
                try:
                    import streamlit.components.v1 as _components
                    _components.html(_call_html, height=460)
                except Exception:
                    st.caption("The call window could not "
                               "load here.")
                st.button("\U0001F4F4 End call",
                          key="mira_call_hide_btn",
                          on_click=_mira_end_call)
        elif st.button("\U0001F4DE Call Mira",
                       key="mira_call_btn",
                       on_click=_mira_start_call,
                       help="Talk to Mira out loud, hands-free"):
            pass  # v63: _mira_start_call (on_click) starts it
        if _local_call_allowed():
            st.checkbox("\U0001F4BB Local call mode"
                        " - this computer only",
                        key="mira_local_call", value=False,
                        help="Only for the app running on your "
                             "own computer: the call connects "
                             "with your Deepgram key directly, "
                             "because a standard key cannot "
                             "mint call tokens.")
        if (_local_call_allowed()
                and st.session_state.get("mira_local_call")):
            st.caption("Local mode uses your API key "
                       "directly in this browser, on this "
                       "computer only. Do not use it on "
                       "the public or shared site.")
        # --- v50: attach a photo, PDF or CSV for Mira ---
        # The expander holds a file uploader and a camera
        # input (on a phone the camera opens the real
        # camera). Whichever changed most recently wins,
        # tracked by a content signature per widget. The
        # normalized attachment stays in
        # session_state["mira_attachment"] until the user
        # removes it, so follow-up questions about the
        # same file keep working.
        with st.expander("\u2795 Attach a photo, PDF or CSV"):
            _mira_up = st.file_uploader(
                "Attach a photo, PDF or CSV",
                type=["png", "jpg", "jpeg", "pdf", "csv"],
                key="mira_file", label_visibility="collapsed")
            # v50.1: a rendered st.camera_input shows a
            # live camera preview immediately, which put
            # people on camera just for opening this
            # section. The camera now only exists on the
            # page when the user ticks the box below.
            # Unticked, _mira_cam stays None - exactly
            # what the change detection after the
            # expander already treats as "no new camera
            # photo" - so hiding the camera can never
            # clear an existing attachment.
            _mira_cam = None
            if st.checkbox("\U0001F4F7 Take a photo",
                           key="mira_cam_on", value=False):
                _mira_cam = st.camera_input(
                    "\U0001F4F7 Or take a photo",
                    key="mira_cam")
        for _att_src, _att_up in (("file", _mira_up),
                                  ("cam", _mira_cam)):
            if _att_up is not None:
                try:
                    _att_raw = _att_up.getvalue()
                except Exception:
                    _att_raw = None
                if _att_raw:
                    import hashlib as _att_hl
                    _att_sig = _att_hl.md5(_att_raw).hexdigest()
                    _att_seen = "mira_att_seen_" + _att_src
                    if (st.session_state.get(_att_seen)
                            != _att_sig):
                        st.session_state[_att_seen] = _att_sig
                        try:
                            st.session_state[
                                "mira_attachment"] = (
                                _panel_make_attachment(
                                    getattr(_att_up, "name", "")
                                    or "attachment",
                                    _att_raw))
                        except Exception as _att_err:
                            st.warning(
                                "\U0001F4CE I could not read "
                                "that file: " + str(_att_err))
        _mira_att = st.session_state.get("mira_attachment")
        if _mira_att:
            _att_cap_l, _att_cap_r = st.columns([5, 1])
            with _att_cap_l:
                st.caption("\U0001F4CE Attached: "
                           + str(_mira_att.get("name", "file"))
                           + " - ask me about it")
            with _att_cap_r:
                if st.button("\u2716 Remove",
                             key="mira_att_remove"):
                    st.session_state["mira_attachment"] = None
                    st.rerun()
        _chats.panel_tools()
        if not st.session_state["panel_msgs"]:
            with st.chat_message("assistant", avatar=_MIRA_AVATAR):
                st.write("Hi! \U0001F44B I'm Mira, your AI assistant. "
                         "Ask me anything about your books - an "
                         "error, an unmatched item, or a draft "
                         "journal. Type below, or tap the "
                         "microphone and speak. I draft - you "
                         "review and decide.")
        for _msg in st.session_state["panel_msgs"]:
            _m_avatar = (_MIRA_AVATAR
                         if _msg["role"] == "assistant" else None)
            with st.chat_message(_msg["role"], avatar=_m_avatar):
                st.write(_msg["text"])
        _say_text = st.session_state.pop("mira_say", None)
        if _say_text and st.session_state.get(
                "mira_voice_on", True):
            _audio, _speak_err = _speak_voice(_say_text)
            if _audio:
                try:
                    st.audio(_audio, format="audio/mp3",
                             autoplay=True)
                except TypeError:
                    st.audio(_audio, format="audio/mp3")
            elif _speak_err:
                st.caption("\U0001F507 " + _speak_err)
        with st.form("panel_form", clear_on_submit=True):
            # v100: input + Claude's round up-arrow
            # send on one row (the arrow's round
            # accent styling is in the panel CSS
            # above). Enter in the text input submits
            # the form natively, as before.
            _in_col, _send_col = st.columns([5, 1])
            with _in_col:
                _typed = st.text_input(
                    "Message", label_visibility="collapsed",
                    placeholder="Type your question...")
            with _send_col:
                _sent = st.form_submit_button("↑")
        _mira_att_now = st.session_state.get("mira_attachment")
        if _sent and ((_typed and _typed.strip())
                      or _mira_att_now):
            _question = (
                _typed.strip() if _typed and _typed.strip()
                else "Please read the attached file and tell "
                     "me what it is and the key details I "
                     "should know.")
            _shown = _question
            if _mira_att_now:
                _shown = ("\U0001F4CE "
                          + str(_mira_att_now.get("name", "file"))
                          + " - " + _question)
            # --- v86: a chat message that is
            # exactly a command IS a command.
            # Until now the panel sent everything
            # to the brain as a question, so "open
            # the month end close" typed here was
            # answered with words and nothing
            # opened. The strict gate keeps real
            # questions flowing to the brain
            # untouched; only an exact command
            # (no attachment - a file means the
            # message is about the file) is
            # executed through the same _cmd_apply
            # the sidebar bar uses, confirmed in
            # the chat, and never sent to the LLM.
            _v86_cmd = None
            if not _mira_att_now:
                _v86_cmd = _cmd_parse_strict(_question)
            if _v86_cmd is not None:
                _cmd_apply(_v86_cmd, _question,
                           "Chat command")
                _chats.add("user", _shown)
                _chats.add("assistant", _v86_cmd["message"])
                if st.session_state.get(
                        "mira_voice_on", True):
                    st.session_state["mira_say"] = (
                        _v86_cmd["message"])
                st.rerun()
            _chats.add("user", _shown)
            # v96: every question costs money, so it is
            # counted first. Commands above are free.
            _limit_note = _chats.blocked()
            if _limit_note:
                _chats.add("assistant", _limit_note)
                st.rerun()
            with st.spinner("Thinking..."):
                # v72: the tool-use ask, imported
                # here so Part 10's top-level import
                # surface stays exactly v71's.
                from src.chat import (
                    ask_chat_with_tools as _panel_ask_tools)
                _reply = _panel_ask_tools(
                    _question,
                    _panel_history_text(
                        st.session_state[
                            "panel_msgs"][:-1]),
                    session=st.session_state,
                    attachment=_mira_att_now)
            _chats.add("assistant", _reply)
            if st.session_state.get("mira_voice_on", True):
                st.session_state["mira_say"] = _reply
            st.rerun()
        st.caption("\U0001F3A4 Or ask with your voice - tap the "
                   "microphone, speak, then tap stop.")
        _voice = st.audio_input("Ask with your voice",
                                label_visibility="collapsed",
                                key="panel_voice")
        if _voice is not None:
            import hashlib as _hashlib
            _sig = _hashlib.md5(_voice.getvalue()).hexdigest()
            if st.session_state.get("panel_voice_sig") != _sig:
                st.session_state["panel_voice_sig"] = _sig
                with st.spinner("Listening..."):
                    _heard, _voice_err = _transcribe_voice(
                        _voice.getvalue())
                if _voice_err:
                    st.error(_voice_err)
                elif _heard:
                    _chats.add("user", _heard)
                    with st.spinner("Thinking..."):
                        # v86: a spoken message that
                        # is exactly a command is
                        # executed, not answered -
                        # the same strict gate as a
                        # typed chat command.
                        _v86_cmd = None
                        if not st.session_state.get(
                                "mira_attachment"):
                            _v86_cmd = _cmd_parse_strict(
                                _heard)
                        if _v86_cmd is not None:
                            _cmd_apply(
                                _v86_cmd, _heard,
                                "Chat command")
                            _voice_reply = (
                                _v86_cmd["message"])
                        elif (_limit_note := _chats.blocked()):
                            _voice_reply = _limit_note
                        elif st.session_state.get(
                                "mira_attachment"):
                            _voice_reply = _panel_ask_attach(
                                _heard,
                                st.session_state[
                                    "mira_attachment"],
                                _panel_history_text(
                                    st.session_state[
                                        "panel_msgs"][:-1]))
                        else:
                            _voice_reply = _panel_ask(
                                _heard,
                                _panel_history_text(
                                    st.session_state[
                                        "panel_msgs"][:-1]))
                    _chats.add("assistant", _voice_reply)
                    if st.session_state.get(
                            "mira_voice_on", True):
                        st.session_state["mira_say"] = (
                            _voice_reply)
                    st.rerun()
                else:
                    st.caption("I could not hear any speech in "
                               "that recording - please try again.")
        # Keep the newest message in view, like a chat app.
        try:
            import streamlit.components.v1 as _components
            _components.html(
                "<script>"
                "const p = window.parent.document.querySelector("
                "'.st-key-assistant_panel');"
                "if (p) { p.scrollTop = p.scrollHeight; }"
                "</script>",
                height=0,
            )
        except Exception:
            pass
        # --- v72: Mira's tool log (audit trail) ---
        # Rendered only when the log has entries, and
        # only here - the end of the panel, after the
        # call card - so nothing above or around the
        # card moves (the v69 invariant).
        _tool_log = (st.session_state.get(
            "mira_tool_log") or [])
        if _tool_log:
            with st.expander(
                    "\U0001F9FE Tool log - what Mira ran ("
                    + str(len(_tool_log)) + ")"):
                st.caption(
                    "Every tool Mira called from this "
                    "chat, with her reason, what went "
                    "in and what came back. The "
                    "downloaded CSV is the permanent "
                    "record.")
                for _tl in _tool_log:
                    st.write(
                        "**" + str(_tl.get("time", ""))[11:19]
                        + " - " + str(_tl.get("tool", ""))
                        + "** (" + str(_tl.get("status", ""))
                        + ")  \n"
                        + str(_tl.get("result", "")))
                from src.tools import (
                    audit_log_csv as _panel_tool_log_csv)
                st.download_button(
                    "Download the tool log (CSV)",
                    data=_panel_tool_log_csv(
                        st.session_state),
                    file_name="mira_tool_log.csv",
                    mime="text/csv",
                    key="mira_tool_log_download")

        # --- v76: the voice tool bridge (MCP
        # Stage 3). The call card's browser client
        # relays each FunctionCallRequest from
        # Deepgram into the hidden input below -
        # the same parent-document reach the
        # scroll helper above already uses - and
        # the rerun that carries it lands here:
        # _v76_handle_voice_tool_request runs the
        # tool through src.tools.dispatch_tool,
        # inside the same fences as typed chat,
        # and the result rides back in the hidden
        # carrier div the card polls. Everything
        # sits AFTER the call card and the tool
        # log, so nothing above moves (the v69
        # invariant). The input is parked
        # off-screen by the style block: present
        # in the document, never seen, and it is
        # the ONLY element the card's script ever
        # touches outside its own card.
        st.markdown(
            "<style>"
            ".st-key-mira_voice_bridge_in "
            "{ position: fixed; left: -10000px; "
            "top: 0; width: 180px; height: 24px; "
            "opacity: 0.01; }"
            "</style>",
            unsafe_allow_html=True)
        _v76_bridge_raw = st.text_input(
            "Voice tool bridge",
            label_visibility="collapsed",
            key="mira_voice_bridge_in")
        _v76_carrier = (
            _v76_handle_voice_tool_request(
                st.session_state, _v76_bridge_raw))
        if _v76_carrier:
            import html as _html76
            import json as _json76p
            st.markdown(
                "<div id=\"mira-voice-tool-result\" "
                "style=\"display:none\">"
                + _html76.escape(
                    _json76p.dumps(_v76_carrier))
                + "</div>",
                unsafe_allow_html=True)
        # v86: a voice open_page set _page during
        # this pass, but the _page local was read
        # before the panel rendered, so this pass
        # would still draw the old page below. One
        # rerun lands the app on the page the
        # caller asked for. The carrier above is
        # rendered again on the rerun pass from
        # the bridge's stored payload (the request
        # id is already handled, so nothing runs
        # twice), the flag is popped so the rerun
        # cannot loop, and the v69 invariant keeps
        # the call card mounted through it all.
        if st.session_state.pop(
                "v86_voice_nav", False):
            st.rerun()

def _render_dashboard_board():
    """v98: the Dashboard BOARD face - everything the
    Dashboard page showed before v98 (session counts,
    the Your tools card, the proof strip and 60-second
    demo, the duo cards, Close Overview, the review
    queue, the workspace save/restore and the This
    session block), extracted verbatim from the old
    Dashboard branch so the HOME face (greeting /
    conversation, in the branch below) never pays to
    render it. Called only when
    session_state["dash_view"] == "board" - the
    sidebar's Dashboard entry, "Your library", and any
    "open dashboard" command land there. Pure
    presentation and page logic, unchanged."""

    _mk_stmt = (st.session_state.get("stmt_result")
                or {}).get("frame")
    _mk_stmt_n = len(_mk_stmt) if _mk_stmt is not None else 0
    _mk_rcpt = (st.session_state.get("rcpt_result")
                or {}).get("frame")
    _mk_rcpt_n = len(_mk_rcpt) if _mk_rcpt is not None else 0
    _mk_inv = (st.session_state.get("inv_result")
               or {}).get("frame")
    _mk_inv_n = len(_mk_inv) if _mk_inv is not None else 0
    _mk_pay_n = None
    _mk_led = st.session_state.get("pay_ledger")
    if _mk_led is not None:
        try:
            _mk_pay_n = len(_mk_led)
        except Exception:
            _mk_pay_n = None
    if _mk_pay_n is None and os.path.exists(
            "data/payroll_ledger.csv"):
        try:
            _mk_pay_n = max(
                0, _file_nonempty_lines(
                    "data/payroll_ledger.csv") - 1)
        except Exception:
            _mk_pay_n = None

    def _mk_metric(icon, label, value, cap):
        return (
            '<div class="mk-metric">'
            '<div class="mk-metric-icon">' + icon + "</div>"
            '<div class="mk-metric-label">' + label + "</div>"
            '<div class="mk-metric-value">' + value + "</div>"
            '<div class="mk-metric-cap">' + cap + "</div></div>")

    # --- v89: the session-metrics row (Bank
    # statement / Receipts read / Invoices read /
    # Paychecks saved) is gone - Lovish asked for
    # a cleaner front door. The _mk_* counts above
    # still feed the Close Overview signals and
    # the "This session" block below, and the
    # proof strip still uses _mk_metric. ---

    # --- v3.4 clickable tool rows: every row of the
    # "Your tools" card is now a real full-width
    # button. The eight tool rows route through the
    # same _nav_go on_click callback as the sidebar
    # nav (the combined AP/AR row opens Accounts
    # Payable, which pre-selects the AP side;
    # Accounts Receivable is one sidebar click away).
    # The AI Assistant row does not navigate - it
    # opens the floating chat panel by setting the
    # panel_open flag the panel block at the end of
    # this file reads. The rows live in a keyed
    # container the v3.4 CSS at the end of this file
    # styles as the v3.2 white card; each button's
    # label carries the row's glyph, its bold name
    # and the exact v3.1 description text, so the
    # card reads exactly as before - only now it
    # clicks. ---
    def _open_assistant():
        st.session_state["panel_open"] = True

    _TOOL_ROWS = [
        ("▦", "Month-End Close",
         "upload the bank file, GL cash file and recurring "
         "tasks, run the reconciliation, and download the "
         "Excel close pack.",
         "Month-End Close", "tool_btn_close"),
        ("⚖", "Bank Reconciliation",
         "import a bank statement (photo, PDF or CSV), "
         "review every line, and confirm it.",
         "Bank Reconciliation", "tool_btn_bank"),
        ("▤", "Receipt Reader",
         "read receipts from photos or PDFs and pair each "
         "one with its bank line.",
         "Receipt Reader", "tool_btn_receipts"),
        ("▥", "Invoice Reader",
         "read supplier invoices and pair each one with "
         "the bank line that paid it.",
         "Invoice Reader", "tool_btn_invoices"),
        ("⇄", "Accounts Payable / Accounts Receivable",
         "match bills or invoices to payments and see "
         "what is still open.",
         "Accounts Payable", "tool_btn_apar"),
        ("$", "Payroll",
         "calculate a paycheck (federal, state, Social "
         "Security and Medicare in one run), save it to "
         "the ledger, and build the year-end W-2 draft.",
         "Payroll", "tool_btn_payroll"),
        ("↗", "Reports",
         "where every download the agent produces lives.",
         "Reports", "tool_btn_reports"),
        ("⚙", "Settings",
         "how the agent handles your data, and its "
         "boundaries.",
         "Settings", "tool_btn_settings"),
    ]
    with st.container(key="tools_card"):
        st.markdown(
            '<div class="mk-tools-title">Your tools</div>',
            unsafe_allow_html=True)
        for (_t_icon, _t_name, _t_desc, _t_dest,
             _t_key) in _TOOL_ROWS:
            st.button(
                _t_icon + "  **" + _t_name + "**\n" + _t_desc,
                key=_t_key,
                on_click=_nav_go, args=(_t_dest,),
                width="stretch",
            )
        st.button(
            "💬  **Ask Mira**\n"
            "bottom right, on every page: ask anything, by "
            "text or voice.",
            key="tool_btn_assistant",
            on_click=_open_assistant,
            width="stretch",
        )

    # --- v78: proof metrics strip + 60-second demo.
    # Honest numbers only: the strip reads this
    # session's run log (src/proof_metrics.py) - a
    # fresh visitor sees zeros, never seeded counts.
    # The demo runs built-in practice data through
    # the same smart_match + tie_out engine as a real
    # close, so the $0.00 unexplained tie-out is the
    # real proof. Minutes saved is labelled an
    # estimate with its basis. ---
    from src.proof_metrics import (
        record_run as _proof_record,
        summarize as _proof_summarize)

    _proof = _proof_summarize(st.session_state)
    _proof_unexp = _proof["last_unexplained"]
    st.markdown(
        '<div class="mk-metrics">'
        + _mk_metric(
            "⚖", "Recs drafted",
            str(_proof["recs_drafted"])
            if _proof["recs_drafted"] else "—",
            ("This session: "
             + str(_proof["real_runs"]) + " real, "
             + str(_proof["demo_runs"]) + " demo")
            if _proof["recs_drafted"]
            else "Run the demo below to see real counts")
        + _mk_metric(
            "✓", "Transactions matched",
            str(_proof["transactions_matched"])
            if _proof["transactions_matched"] else "—",
            "Matched by the rec engine this session"
            if _proof["transactions_matched"]
            else "Nothing matched yet this session")
        + _mk_metric(
            "=", "Unexplained difference",
            ("$" + format(_proof_unexp, ",.2f"))
            if _proof_unexp is not None else "—",
            "Last run's tie-out (must be $0.00)"
            if _proof_unexp is not None
            else "No run yet this session")
        + _mk_metric(
            "◷", "Minutes saved (est.)",
            str(_proof["minutes_saved_est"])
            if _proof["minutes_saved_est"] else "—",
            "Estimate: ~1 min of manual ticking "
            "per matched line"
            if _proof["minutes_saved_est"]
            else "Estimate appears after a run")
        + "</div>",
        unsafe_allow_html=True,
    )
    st.caption(
        "Proof, not promises: these counts come only "
        "from runs in your session — nothing is seeded.")


    # --- v89: Teach Mira and the QuickBooks
    # card share one row (approved v4 mockup) -
    # what Mira has learned on the left (~55%),
    # the QuickBooks connection on the right
    # (~45%), so the connect is seen up front
    # instead of below the workspace block. Both
    # blocks are the v84 / v74 code unchanged
    # apart from indentation. ---
    _duo_teach, _duo_qb = st.columns(
        [55, 45], gap="large")
    with _duo_teach:
        # --- v84: Mira works the way you taught her.
        # Counts and the latest rules come only from
        # this session's saved rules - a fresh session
        # shows just the two labelled examples, never
        # invented history. ---
        _tm_rules = st.session_state.get(
            "teach_rules") or []
        _tm_own = [r for r in _tm_rules
                   if not r.get("example")]
        st.markdown(
            "#### Mira works the way you taught her")
        if _tm_rules:
            st.caption(
                str(len(_tm_rules)) + " rule(s) saved - "
                + str(len(_tm_own)) + " taught by you, "
                + str(len(_tm_rules) - len(_tm_own))
                + " example(s). Latest first:")
            for _tm_r in list(reversed(_tm_rules))[:3]:
                st.write(
                    "\u2022 **"
                    + str(_tm_r.get("keyword", ""))
                    + "** \u2192 "
                    + str(_tm_r.get("category", ""))
                    + (" (example)"
                       if _tm_r.get("example") else ""))
        else:
            st.caption(
                "No rules yet. Teach Mira once - 'when "
                "you see AWS, treat it as Software "
                "subscriptions' - and she works that "
                "way every time after.")
        st.button(
            "\u270e Teach Mira a rule",
            key="dash_teach_btn",
            on_click=_nav_go, args=("Teach Mira",))
    with _duo_qb:
        # --- v74: the QuickBooks card - the
        # connection on the front door. The mockup
        # Lovish approved on Dec 12, 2026 puts the
        # connect where a visitor lands: under the
        # session cards, above "Your tools", with
        # the QuickBooks mark and the same three
        # honest states as the Settings section
        # (Region B, untouched - Settings stays the
        # management home; Disconnect lives there).
        # The OAuth machinery is NOT forked: this
        # block repeats Region B's exact guarded
        # pattern - local import, config from
        # Secrets, the session nonce, make_state,
        # build_authorize_url - so both surfaces
        # mint the same signed link, and the tests
        # pin both. Pure markup from session state
        # + Secrets: no disk, no network, no
        # module-level import, so the Dashboard
        # costs nothing extra to open.
        # v89: the card is rendered inside the duo
        # block's right column (Teach Mira row), and
        # its inline colours moved to the new theme
        # palette; the three honest states and the
        # guarded OAuth pattern are unchanged.
        _qb_card_mod = None
        _qb_cfg_card = {}
        try:
            from src import qb_connect as _qb_card_mod

            _qb_cfg_card = _qb_card_mod.config_from_secrets(
                st.secrets)
        except Exception:
            _qb_card_mod = None
            _qb_cfg_card = {}
        _qb_logo = (
            '<svg width="56" height="56" '
            'viewBox="0 0 56 56" role="img" '
            'aria-label="QuickBooks">'
            '<rect width="56" height="56" rx="14" '
            'fill="#2CA01C"/>'
            '<text x="28" y="38" '
            'font-family="Arial, sans-serif" '
            'font-size="25" font-weight="700" '
            'fill="#ffffff" text-anchor="middle">'
            "qb</text></svg>")
        if _qb_card_mod is None or not _qb_card_mod.is_configured(
                _qb_cfg_card):
            _qb_missing_card = (
                _qb_card_mod.missing_keys(_qb_cfg_card)
                if _qb_card_mod is not None else [
                    "QB_CLIENT_ID", "QB_CLIENT_SECRET",
                    "QB_REDIRECT_URI"])
            _qb_card_body = (
                '<div style="color:#5F6A72;'
                'font-size:0.92rem;margin-top:6px">'
                "Not set up yet - nothing is broken. "
                "Mira's QuickBooks tool stays off until "
                "the app owner adds these Secrets: "
                + ", ".join(_qb_missing_card)
                + ". Every other part of the agent works "
                "exactly as before.</div>")
        elif st.session_state.get("qb_connection"):
            _qb_card_body = (
                '<div style="color:#1E7B34;'
                'font-weight:600;margin-top:6px">'
                "\u2713 Connected - QuickBooks sandbox "
                "company (realm %s).</div>"
                '<div style="color:#5F6A72;'
                'font-size:0.92rem;margin-top:4px">'
                "Ask Mira for the chart of accounts and "
                "she will read it live through the "
                "QuickBooks MCP server. Sandbox test "
                "data only. Disconnect lives on the "
                "Settings page.</div>"
                % st.session_state["qb_connection"].get(
                    "realm_id", ""))
        else:
            if "qb_oauth_state" not in st.session_state:
                import uuid as _qb_uuid_card

                st.session_state["qb_oauth_state"] = \
                    _qb_uuid_card.uuid4().hex
            _qb_card_url = _qb_card_mod.build_authorize_url(
                _qb_cfg_card,
                _qb_card_mod.make_state(
                    _qb_cfg_card,
                    nonce=st.session_state[
                        "qb_oauth_state"]))
            _qb_card_body = (
                '<div style="margin-top:10px">'
                '<a href="%s" target="_blank" '
                'rel="noopener noreferrer" '
                'style="display:inline-block;'
                'background:#C2521E;color:#ffffff;'
                'font-weight:600;padding:0.45rem 1rem;'
                'border-radius:8px;'
                'text-decoration:none;">Connect '
                "QuickBooks (sandbox)</a></div>"
                '<div style="color:#5F6A72;'
                'font-size:0.82rem;margin-top:8px">'
                "Finish in the new tab - it returns "
                "here connected, so ask Mira for the "
                "chart of accounts in the returned "
                "tab. The link works for about 10 "
                "minutes; reload this page for a "
                "fresh one.</div>"
                % _qb_card_url)
        st.markdown(
            '<div style="display:flex;gap:16px;'
            'align-items:flex-start;'
            'background:#ffffff;'
            'border:1px solid #E7E2D6;'
            'border-radius:16px;padding:18px 20px;'
            'margin:0 0 16px 0;'
            'box-shadow:0 4px 16px '
            'rgba(26,29,33,0.08)">'
            '<div style="flex:0 0 56px">' + _qb_logo
            + "</div>"
            '<div style="flex:1 1 auto">'
            '<div style="font-size:1.25rem;'
            'font-weight:700;color:#1A1D21">'
            "QuickBooks</div>"
            '<div style="color:#5F6A72;'
            'font-size:0.95rem;margin-top:2px">'
            "Connect your QuickBooks books - Mira can "
            "read your chart of accounts live, straight "
            "from QuickBooks.</div>"
            + _qb_card_body
            + '<div style="color:#98A0A6;'
            'font-size:0.8rem;margin-top:10px">'
            "Read-only - sandbox test company - Mira "
            "drafts, you decide.</div>"
            "</div></div>",
            unsafe_allow_html=True)

    st.divider()

    # --- v81: Close Overview + review queue +
    # flux explainer (demo). Every number below is
    # read from this session's real state - the
    # latest close run ("result"), the demo run
    # ("demo_result"), the readers, payroll and
    # the Reviewer's stored findings. A fresh
    # session shows dashes, never seeded counts.
    # The official 7-step checklist still lives
    # on the Month-End Close page; this strip is
    # its honest at-a-glance summary. ---
    _co_run = st.session_state.get("result")
    _co_demo = st.session_state.get("demo_result")
    _co_src = None
    _co_matched = None
    _co_total = None
    _co_open = None
    _co_drafts = None
    def _co_len(_v):
        if _v is None:
            return 0
        try:
            return len(_v)
        except Exception:
            return 0

    if _co_run:
        try:
            _co_matched = _co_len(
                _co_run.get("smart"))
            _co_open = _co_len(
                _co_run.get("unmatched"))
            _co_total = _co_matched + _co_open
            _co_drafts = _co_len(
                _co_run.get("journals"))
            _co_src = "your close run"
        except Exception:
            _co_matched = _co_total = None
            _co_open = _co_drafts = None
    elif _co_demo:
        try:
            _co_matched = len(_co_demo["matched"])
            _co_open = (len(_co_demo["unmatched_bank"])
                        + len(_co_demo["unmatched_gl"]))
            _co_total = _co_matched + _co_open
            _co_src = "the demo run (practice data)"
        except Exception:
            _co_matched = _co_total = _co_open = None
    _co_flags = (st.session_state.get(
        "close_review_findings") or [])
    _co_problems = [
        _f for _f in _co_flags
        if isinstance(_f, dict)
        and _f.get("level") == "problem"]
    _co_signals = 0
    if _co_run or _co_demo:
        _co_signals += 1
    if _mk_rcpt_n or _mk_inv_n:
        _co_signals += 1
    if _mk_pay_n:
        _co_signals += 1
    if "close_review_findings" in st.session_state:
        _co_signals += 1
    st.subheader("Close overview")
    st.markdown(
        '<div class="mk-metrics">'
        + _mk_metric(
            "▦", "Close progress",
            str(_co_signals) + " of 4",
            "Session signals: rec run, documents "
            "read, payroll saved, Reviewer run")
        + _mk_metric(
            "✓", "Lines matched",
            (str(_co_matched) + " of "
             + str(_co_total))
            if _co_total else "—",
            ("From " + _co_src)
            if _co_src
            else "Run a close or the demo below")
        + _mk_metric(
            "!", "Exceptions open",
            str(_co_open) if _co_open is not None
            else "—",
            "Unmatched lines, each one explained "
            "on the close page"
            if _co_open is not None
            else "Nothing to count yet")
        + _mk_metric(
            "✎", "Drafts awaiting approval",
            str(_co_drafts)
            if _co_drafts is not None else "—",
            "Draft journals in the close pack - "
            "nothing posts without you"
            if _co_drafts is not None
            else "Drafts appear after a close run")
        + "</div>",
        unsafe_allow_html=True,
    )
    if _co_total:
        st.progress(
            _co_matched / _co_total,
            text=("Matched " + str(_co_matched)
                  + " of " + str(_co_total)
                  + " lines — from " + _co_src))
    st.caption(
        "Run the close and build the Close "
        "Evidence Pack on the Month-End Close "
        "page. This overview only summarises "
        "work already done in this session.")

    # --- v81: ready-for-review queue. Lists only
    # what this session actually holds: draft
    # journals, open Reviewer problem flags and
    # open exceptions. Mira drafts; a human
    # approves or rejects every item here. ---
    st.subheader("Ready for your review")
    _rq_items = []
    if _co_drafts:
        _rq_items.append(
            "✎ **" + str(_co_drafts)
            + " draft journal(s)** from your close "
            "run are waiting for your approval on "
            "the Month-End Close page. Drafts only "
            "- nothing has posted.")
    for _f in _co_problems[:5]:
        _rq_items.append(
            "⚠ **Reviewer flag:** "
            + str(_f.get("message") or "")[:220])
    if _co_open:
        _rq_items.append(
            "! **" + str(_co_open)
            + " exception(s) open** from " + _co_src
            + " - each one is explained in the "
            "close pack; clear them on the "
            "Month-End Close page.")
    if _rq_items:
        for _rq in _rq_items:
            st.markdown("- " + _rq)
    else:
        st.write(
            "Nothing is waiting on you right now. "
            "Run the 60-second demo below or a real "
            "close, and drafts, flags and exceptions "
            "will queue up here for your decision.")
    st.caption(
        "AI drafts. The accountant decides. "
        "Nothing in this queue posts, sends or "
        "files anything on its own.")

    # --- v81: flux explainer - DEMO panel.
    # There is no live variance engine in the
    # app yet, so these are three sample
    # explanations on clearly-labelled practice
    # data, showing the format Mira will use:
    # the move, the plain-words reason, and the
    # ledger lines behind it. ---
    with st.expander(
            "Flux explainer — demo (sample data, "
            "not your books)"):
        st.caption(
            "Practice data only. When the live "
            "version lands, each explanation will "
            "be built from your own trial balance "
            "and ledger lines, the same way.")
        st.markdown(
            "**Office supplies — up $412 (from "
            "$180 to $592)**\n\n"
            "In plain words: one annual software "
            "renewal was expensed in a single "
            "month instead of being spread over "
            "the year. Supporting lines: the "
            "$450 renewal invoice dated the 3rd, "
            "less a $38 credit note on the 19th.")
        st.markdown(
            "**Payroll — down $1,240 (from "
            "$9,860 to $8,620)**\n\n"
            "In plain words: one fewer pay run "
            "fell inside this month than last "
            "month - a calendar effect, not a "
            "pay cut. Supporting lines: two "
            "biweekly runs this month against "
            "three last month, at the same "
            "rates.")
        st.markdown(
            "**Bank charges — up $27 (from $12 "
            "to $39)**\n\n"
            "In plain words: a one-off wire fee "
            "on an international vendor payment. "
            "Supporting lines: the $25 wire fee "
            "on the 14th plus the usual $12 "
            "monthly account fee and $2 paper "
            "statement fee.")

    def _run_demo():
        from src.demo_rec import run_demo_rec

        _demo = run_demo_rec()
        st.session_state["demo_result"] = _demo
        _proof_record(
            st.session_state, "demo",
            len(_demo["matched"]),
            len(_demo["unmatched_bank"]),
            len(_demo["unmatched_gl"]),
            _demo["unexplained"], demo=True)

    if st.session_state.pop("cmd_run_demo", False):
        _run_demo()
        st.session_state["cmd_notice"] = (
            "Ran the 60-second demo rec on your "
            "command - results are just below.")
        st.session_state["cmd_notice_kind"] = "success"

    st.button(
        "▶  **Try the 60-second demo rec**\n"
        "Practice data, no signup, no upload — watch "
        "Mira match 8 lines and tie out to $0.00 "
        "unexplained.",
        key="demo_btn", on_click=_run_demo,
        width="stretch")
    _demo_res = st.session_state.get("demo_result")
    if _demo_res is not None:
        st.success(
            "Demo done — practice data only. "
            + str(len(_demo_res["matched"]))
            + " lines matched, "
            + str(len(_demo_res["unmatched_bank"])
                  + len(_demo_res["unmatched_gl"]))
            + " reconciling items explained, "
            "unexplained difference $"
            + format(_demo_res["unexplained"], ",.2f")
            + ". AI drafts — you review and decide.")
        st.write("**Matched lines**")
        st.dataframe(_demo_res["matched"])
        st.write("**Tie-out proof**")
        st.dataframe(_demo_res["proof"])
        st.write(
            "**Still open, on purpose:** bank fee and "
            "interest not yet in the GL; outstanding "
            "check and deposit in transit not yet at "
            "the bank. Every cent of the difference is "
            "explained by these four items.")
        st.dataframe(_demo_res["unmatched_bank"])
        st.dataframe(_demo_res["unmatched_gl"])

    # --- v79: saved workspace (XYZ goal 4).
    # Honest persistence: Streamlit Cloud storage
    # is ephemeral and shared, so Mira never keeps
    # your work on the server. One click downloads
    # a workspace file to your device; one upload
    # tomorrow restores rec results, checklist
    # state, payroll ledger and proof counts. ---
    st.subheader("Your workspace - save it, "
                 "restore it tomorrow")
    st.caption(
        "Closing this tab does not have to lose "
        "your work. Save a workspace file to your "
        "own device, then restore it here any "
        "time - bank rec results, close checklist "
        "(owners, due dates, log), payroll ledger "
        "and proof counts come back. Mira stores "
        "nothing on the server: the file lives "
        "with you, so your numbers never mix "
        "with another visitor's.")
    from src.workspace import (
        workspace_bytes as _ws_bytes,
        parse_workspace as _ws_parse,
        apply_workspace as _ws_apply,
        describe_restored as _ws_describe)
    _ws_col1, _ws_col2 = st.columns(2)
    with _ws_col1:
        st.download_button(
            "Save workspace file",
            data=_ws_bytes(st.session_state),
            file_name="mira-workspace.json",
            mime="application/json",
            key="ws_save_btn", width="stretch")
    with _ws_col2:
        _ws_up = st.file_uploader(
            "Restore workspace file",
            type=["json"], key="ws_restore_up",
            label_visibility="collapsed")
    if _ws_up is not None:
        _ws_sig = (_ws_up.name, _ws_up.size)
        if st.session_state.get(
                "ws_restore_sig") != _ws_sig:
            st.session_state["ws_restore_sig"] = _ws_sig
            _ws_obj, _ws_err = _ws_parse(
                _ws_up.getvalue())
            if _ws_err:
                st.error(_ws_err)
            else:
                _ws_back = _ws_apply(
                    st.session_state, _ws_obj)
                # Widget state must not shadow the
                # restored values on the next render.
                for _k in list(st.session_state.keys()):
                    if str(_k).startswith(
                            ("v79_owner_", "v79_due_",
                             "v75_na_")):
                        del st.session_state[_k]
                try:
                    from src.close_pack import (
                        log_action as _ws_log)
                    _ws_log(st.session_state, "You",
                            "Restored workspace file "
                            + str(_ws_up.name))
                except Exception:
                    pass
                st.success(
                    "Workspace restored: "
                    + (", ".join(_ws_describe(
                        _ws_back))
                       or "nothing was in the file")
                    + ".")
                st.rerun()

    st.subheader("This session")
    _dash_stmt = st.session_state.get("stmt_result") or {}
    _dash_stmt_frame = _dash_stmt.get("frame")
    if _dash_stmt_frame is not None and len(_dash_stmt_frame) > 0:
        st.write(
            "\u2705 Bank statement imported: "
            + str(len(_dash_stmt_frame))
            + " bank lines ready for pairing.")
    else:
        st.write(
            "No bank statement imported yet in this session \u2014 "
            "the Bank Reconciliation page is the place.")
    _dash_rcpt = (st.session_state.get("rcpt_result")
                  or {}).get("frame")
    if _dash_rcpt is not None and len(_dash_rcpt) > 0:
        st.write("\u2705 Receipts read this session: "
                 + str(len(_dash_rcpt)))
    _dash_inv = (st.session_state.get("inv_result")
                 or {}).get("frame")
    if _dash_inv is not None and len(_dash_inv) > 0:
        st.write("\u2705 Invoices read this session: "
                 + str(len(_dash_inv)))
    if "result" in st.session_state:
        st.write(
            "\u2705 A month-end close run is done \u2014 its results "
            "are on the Month-End Close page.")


if _page == "Dashboard":
    # --- v98: the Dashboard page has two faces. The
    # HOME face (the default landing) is the
    # Claude-style front door: the serif greeting and
    # one big ask box - or, once a conversation has
    # started from that box, the conversation itself,
    # in the main area, with the input docked at the
    # bottom (st.chat_input). The BOARD face is
    # everything the Dashboard showed before v98 and
    # lives in _render_dashboard_board() above; the
    # sidebar's Dashboard entry and any "open
    # dashboard" command land there
    # (dash_view = "board"), while "New" returns here
    # (dash_view = "home"). The board is NOT rendered
    # under the home face - deliberate for smoothness
    # (the home run stays light) and for the approved
    # uncluttered look. ---
    import html as _home_html

    _dash_view = st.session_state.get("dash_view", "home")

    def _home_send(_question):
        """One home-surface message through the
        panel's exact pipeline: strict-command gate
        -> _cmd_apply (executed; the acknowledgement
        becomes the conversation's assistant turn and
        is never sent to the brain), else the
        question is counted (chat_sidebar.blocked)
        and answered by ask_chat_with_tools with the
        conversation history. The exchange is stored
        through chat_sidebar.add, so a home
        conversation saves to Neon and lists in
        RECENTS exactly like a panel chat. It NEVER
        opens the panel: the conversation lives in
        the main area, and the panel is the sidebar
        "Mira." entry's surface only."""
        _att = st.session_state.get("mira_attachment")
        _cmd = None
        if not _att:
            _cmd = _cmd_parse_strict(_question)
        if _cmd is not None:
            _cmd_apply(_cmd, _question, "Chat command")
            # The command bar's banner would only
            # repeat the acknowledgement that is now
            # the conversation's assistant turn.
            st.session_state.pop("cmd_notice", None)
            st.session_state.pop("cmd_notice_kind", None)
            _chats.add("user", _question)
            _chats.add("assistant", _cmd["message"])
            if st.session_state.get("mira_voice_on", True):
                st.session_state["mira_say"] = (
                    _cmd["message"])
            return
        _shown = _question
        if _att:
            _shown = ("\U0001F4CE "
                      + str(_att.get("name", "file"))
                      + " - " + _question)
        _chats.add("user", _shown)
        _limit_note = _chats.blocked()
        if _limit_note:
            _chats.add("assistant", _limit_note)
            return
        with st.spinner("Thinking..."):
            # Same lazy import the panel uses.
            from src.chat import (
                ask_chat_with_tools as _home_ask_tools)
            _reply = _home_ask_tools(
                _question,
                _panel_history_text(
                    st.session_state["panel_msgs"][:-1]),
                session=st.session_state,
                attachment=_att)
        _chats.add("assistant", _reply)
        if st.session_state.get("mira_voice_on", True):
            st.session_state["mira_say"] = _reply

    # A command from the sidebar Search bar (or a
    # call) may have left a notice for this page; the
    # pre-v98 branch showed it above the Dashboard
    # content, and both faces keep that slot. (The
    # sidebar pops the notice when its own notice
    # area renders, so this is usually consumed
    # already.)
    _dash_cmd_notice = st.session_state.get("cmd_notice")
    if _dash_cmd_notice:
        if st.session_state.get(
                "cmd_notice_kind") == "success":
            st.success(_dash_cmd_notice)
        else:
            st.info(_dash_cmd_notice)

    if _dash_view == "board":
        _render_dashboard_board()
    elif st.session_state.get("panel_open"):
        # v100: the full-screen chat view is open
        # over this page and already renders the
        # conversation (Part 10). Rendering the home
        # conversation here too was the double render
        # in Lovish's Jan 1 screenshot - the same
        # messages twice on one screen - so the home
        # face renders nothing while the view is
        # open. Closing the view (panel_open False)
        # brings the home face back, conversation
        # included, from the same state.
        pass
    elif st.session_state.get("home_chat") \
            and st.session_state.get("panel_msgs"):
        # --- the conversation, in the main area:
        # user turns as right-aligned grey bubbles,
        # Mira's replies as plain text, in one
        # centred column; the input is st.chat_input,
        # which docks at the bottom of the screen.
        # The panel is not involved. ---
        with st.container(key="home_convo"):
            for _msg in st.session_state["panel_msgs"]:
                _text = str(_msg.get("text") or "")
                if _msg.get("role") == "user":
                    st.markdown(
                        '<div class="mira-urow">'
                        '<div class="mira-ububble">'
                        + _home_html.escape(_text)
                        + "</div></div>",
                        unsafe_allow_html=True)
                elif _text:
                    st.markdown(_text)
        _follow_up = st.chat_input(
            "How can I help you today?",
            key="home_chat_input")
        if _follow_up and _follow_up.strip():
            _home_send(_follow_up.strip())
            st.rerun()
    else:
        # --- the greeting home: serif greeting, the
        # big ask box, the + / mic / Ask Mira row
        # inside the box's card, the quiet label row
        # under the box, and the suggestion chips. ---
        _shell.render_greeting()
        with st.container(key="home_hero"):
            with st.form("home_hero_form",
                         clear_on_submit=True,
                         border=False):
                _hero_q = st.text_area(
                    "How can I help you today?",
                    label_visibility="collapsed",
                    placeholder=(
                        "How can I help you today?"),
                    height=92, key="home_hero_input")
                (_plus_c, _mic_c, _gap_c,
                 _send_c) = st.columns(
                    [0.7, 0.7, 5.2, 1.9])
                with _plus_c:
                    _hero_plus = st.form_submit_button(
                        "＋", key="hero_plus",
                        help="Attach a file to your "
                             "question")
                with _mic_c:
                    _hero_mic = st.form_submit_button(
                        "🎤", key="hero_mic",
                        help="Ask with your voice")
                with _send_c:
                    # v100: Claude's round up-arrow
                    # send (round accent styling in
                    # SHELL_CSS); Enter also sends - see
                    # the keydown script under the form.
                    _hero_sent = st.form_submit_button(
                        "↑", key="hero_send")
        # v100: Enter sends from the hero box, Claude
        # convention (Shift+Enter = new line). A plain
        # st.text_area in a form does NOT submit on
        # Enter (Streamlit submits a form's text_input
        # on Enter, and st.chat_input on Enter, but a
        # text_area only takes Ctrl+Enter) - so this
        # one delegated keydown listener on the parent
        # document clicks the hero send button when
        # Enter (no Shift) is pressed inside the hero
        # textarea. Same parent-document pattern as
        # the panel's scroll helper and the v76 voice
        # bridge. The window-level guard keeps exactly
        # one listener across reruns; delegation means
        # it survives Streamlit replacing the textarea
        # node. Emitted only on the greeting face.
        try:
            import streamlit.components.v1 as _hero_components
            _hero_components.html(
                "<script>"
                "(function () {"
                "  var w = window.parent;"
                "  if (w.__miraHeroEnter) return;"
                "  w.__miraHeroEnter = true;"
                "  w.document.addEventListener('keydown',"
                "    function (e) {"
                "      if (e.key !== 'Enter' || e.shiftKey"
                "          || e.isComposing) return;"
                "      var t = e.target;"
                "      if (!t || t.tagName !== 'TEXTAREA')"
                "        return;"
                "      if (!t.closest('.st-key-home_hero'))"
                "        return;"
                "      e.preventDefault();"
                "      var b = w.document.querySelector("
                "        '.st-key-hero_send button');"
                "      if (b) b.click();"
                "    });"
                "})();"
                "</script>",
                height=0,
            )
        except Exception:
            pass
        # The + / mic presses only toggle their
        # picker (rendered under the box below);
        # Ask Mira sends the question.
        if _hero_plus:
            st.session_state["home_attach_open"] = (
                not st.session_state.get(
                    "home_attach_open"))
        if _hero_mic:
            st.session_state["home_voice_open"] = (
                not st.session_state.get(
                    "home_voice_open"))
        if _hero_sent and _hero_q and _hero_q.strip():
            # v99: a send from the greeting home ALWAYS
            # starts a new chat - forget any chat the
            # panel / RECENTS left open (see
            # chat_sidebar.begin_new_chat).
            _chats.begin_new_chat()
            st.session_state["home_chat"] = True
            _home_send(_hero_q.strip())
            st.rerun()
        st.markdown(
            '<div class="mira-boxrow">'
            "<span>▤ Project</span>"
            "<span>Mira · Auto</span></div>",
            unsafe_allow_html=True)
        # Attach picker (the + row): the chosen file
        # becomes the session attachment - the same
        # shape the panel's attach flow builds - and
        # the next question from the box is about it.
        if st.session_state.get("home_attach_open"):
            _home_up = st.file_uploader(
                "Attach a file to your next question",
                key="home_attach_up")
            if _home_up is not None:
                try:
                    _home_raw = _home_up.getvalue()
                except Exception:
                    _home_raw = None
                if _home_raw:
                    import hashlib as _home_hl
                    _home_sig = _home_hl.md5(
                        _home_raw).hexdigest()
                    if st.session_state.get(
                            "home_att_seen") != _home_sig:
                        st.session_state[
                            "home_att_seen"] = _home_sig
                        try:
                            st.session_state[
                                "mira_attachment"] = (
                                _panel_make_attachment(
                                    getattr(
                                        _home_up, "name", "")
                                    or "attachment",
                                    _home_raw))
                        except Exception as _home_err:
                            st.warning(
                                "\U0001F4CE I could not "
                                "read that file: "
                                + str(_home_err))
            _home_att = st.session_state.get(
                "mira_attachment")
            if _home_att:
                _att_l, _att_r = st.columns([5, 1])
                with _att_l:
                    st.caption(
                        "\U0001F4CE Attached: "
                        + str(_home_att.get("name", "file"))
                        + " - your next question is "
                          "about it")
                with _att_r:
                    if st.button("✖ Remove",
                                 key="home_att_remove"):
                        st.session_state[
                            "mira_attachment"] = None
                        st.rerun()
        # Voice picker (the mic row): record,
        # transcribe, and the words go through the
        # same pipeline as a typed question.
        if st.session_state.get("home_voice_open"):
            _home_voice = st.audio_input(
                "Ask with your voice",
                label_visibility="collapsed",
                key="home_voice_in")
            if _home_voice is not None:
                import hashlib as _home_hl2
                _home_vsig = _home_hl2.md5(
                    _home_voice.getvalue()).hexdigest()
                if st.session_state.get(
                        "home_voice_sig") != _home_vsig:
                    st.session_state[
                        "home_voice_sig"] = _home_vsig
                    with st.spinner("Listening..."):
                        _heard, _voice_err = (
                            _transcribe_voice(
                                _home_voice.getvalue()))
                    if _voice_err:
                        st.error(_voice_err)
                    elif _heard:
                        # v99: same rule as the typed
                        # send - the greeting home starts
                        # a new chat (begin_new_chat).
                        _chats.begin_new_chat()
                        st.session_state[
                            "home_chat"] = True
                        _home_send(_heard)
                        st.rerun()
                    else:
                        st.caption(
                            "I could not hear any speech "
                            "in that recording - please "
                            "try again.")
        # Suggestion chips: real actions through the
        # same pipeline - the question is answered in
        # the conversation; the two commands execute.
        with st.container(key="home_chips"):
            _chip_l, _chip_m, _chip_r = st.columns(3)
            _chip_q = None
            with _chip_l:
                if st.button(
                        "What can you help me with?",
                        key="home_chip_help"):
                    _chip_q = "What can you help me with?"
            with _chip_m:
                if st.button("Open Payroll",
                             key="home_chip_payroll"):
                    _chip_q = "Open Payroll"
            with _chip_r:
                if st.button("Run the 3-way match",
                             key="home_chip_match"):
                    _chip_q = "Run the 3-way match"
            if _chip_q:
                # v99: chips live on the greeting home
                # too - a chip starts a new chat like any
                # home-box send (begin_new_chat).
                _chats.begin_new_chat()
                st.session_state["home_chat"] = True
                _home_send(_chip_q)
                st.rerun()
elif _page == "Month-End Close":
    st.write("Upload your bank file and GL cash file, then click Run. "
             "The agent matches the lines, proves the tie-out, and drafts your recurring journals. "
             "All journals are drafts - the accountant reviews and approves.")

    # --- v75: the LIVE close checklist. Every
    # step checks itself off from work already
    # done in this session, read from the session
    # keys the other pages already set - this
    # page's own close run and tie-out, the card
    # run, the readers, the AP/AR run, payroll,
    # the Reviewer. Nothing here computes any
    # page's work, imports at module level, or
    # touches disk or network: it is presentation
    # over session state, so the page still opens
    # instantly. Steps with no real signal get no
    # fake one: work that may simply not exist in
    # a month (no card statement, no payroll, no
    # receipts or invoices, no AP/AR run, no
    # draft journals) can be confirmed by hand,
    # and the row labels that a MANUAL confirm -
    # never a check the app performed. AP and AR
    # are one step: the AP/AR tool is one page
    # with one stored result (apar_result) and
    # records no side, so no honest per-side
    # proof exists in the session. Firm standard
    # (Dec 9): while any Reviewer problem flag -
    # or any unreviewed anomaly problem flag -
    # is open on this close, the verdict says
    # NOT FINAL in plain words instead of
    # showing all-green.
    _ck_ss = st.session_state
    _ck_na = dict(_ck_ss.get("close_na") or {})

    def _ck_money(_v):
        return "$" + format(float(_v), ",.2f")

    _ck_steps = []

    # 1. Bank reconciliation - this page's own
    # run, proven by its tie-out. The proof's
    # last amount is the unexplained difference:
    # the same read the sign-off frame below
    # makes ("Unexplained difference (must
    # be 0)").
    _ck_close = _ck_ss.get("result") or {}
    _ck_proof = _ck_close.get("proof")
    _ck_unexpl = None
    if _ck_proof is not None:
        try:
            _ck_unexpl = float(
                _ck_proof["amount"].iloc[-1])
        except Exception:
            _ck_unexpl = None
    if _ck_proof is None:
        _ck_steps.append((
            "Bank reconciliation tied out", "open",
            "not started - run the reconciliation "
            "below on this page", []))
    elif _ck_unexpl is None:
        _ck_steps.append((
            "Bank reconciliation tied out",
            "blocked",
            "the close ran, but its tie-out "
            "figure could not be read - run it "
            "again below", []))
    elif _ck_unexpl == 0:
        _ck_steps.append((
            "Bank reconciliation tied out", "done",
            "unexplained difference "
            + _ck_money(_ck_unexpl)
            + " (must be 0)", []))
    else:
        _ck_steps.append((
            "Bank reconciliation tied out",
            "blocked",
            "ran, but the unexplained difference "
            "is " + _ck_money(_ck_unexpl)
            + " - not tied out yet", []))

    # 2. Credit card reconciliation - the card
    # page's stored run, with its tie-out when
    # the statement carried balances.
    _ck_card = _ck_ss.get("card_result") or {}
    if _ck_card:
        _ck_card_ev = (
            str(len(_ck_card.get("pairs") or []))
            + " matched pair(s)")
        _ck_tie = _ck_card.get("tie_out") or {}
        if _ck_tie.get("available"):
            if _ck_tie.get("ok"):
                _ck_card_ev += (
                    "; statement tie-out re-adds "
                    "to the cent")
            else:
                _ck_card_ev += (
                    "; statement tie-out is off "
                    "by " + _ck_money(abs(
                        _ck_tie.get("difference")
                        or 0)))
        _ck_steps.append((
            "Credit card reconciliation", "done",
            _ck_card_ev, []))
    elif _ck_na.get("card"):
        _ck_steps.append((
            "Credit card reconciliation", "done",
            "confirmed by you: no credit card "
            "statement this month (manual "
            "confirm)", [("card",
                          "Manual confirm: no credit "
                          "card statement this "
                          "month")]))
    else:
        _ck_steps.append((
            "Credit card reconciliation", "open",
            "not started - run it on the Credit "
            "Card Reconciliation page",
            [("card",
              "Manual confirm: no credit card "
              "statement this month")]))

    # 3. Receipts and invoices read - the reader
    # pages' stored frames (the Dashboard reads
    # the same frames for its read counts). Each
    # half is satisfied by a real read or by a
    # labelled manual confirm.
    _ck_rcpt_f = (_ck_ss.get("rcpt_result")
                  or {}).get("frame")
    _ck_inv_f = (_ck_ss.get("inv_result")
                 or {}).get("frame")
    _ck_rcpt_n = (len(_ck_rcpt_f)
                  if _ck_rcpt_f is not None else 0)
    _ck_inv_n = (len(_ck_inv_f)
                 if _ck_inv_f is not None else 0)
    _ck_rcpt_ok = (_ck_rcpt_n > 0
                   or bool(_ck_na.get("rcpt")))
    _ck_inv_ok = (_ck_inv_n > 0
                  or bool(_ck_na.get("inv")))
    _ck_docs_ev = (
        (str(_ck_rcpt_n) + " receipt(s) read")
        if _ck_rcpt_n else
        ("no receipts - confirmed by you "
         "(manual confirm)")
        if _ck_na.get("rcpt") else
        "no receipts read yet")
    _ck_docs_ev += "; " + (
        (str(_ck_inv_n) + " invoice(s) read")
        if _ck_inv_n else
        ("no invoices - confirmed by you "
         "(manual confirm)")
        if _ck_na.get("inv") else
        "no invoices read yet")
    _ck_docs_na = []
    if not _ck_rcpt_n:
        _ck_docs_na.append((
            "rcpt",
            "Manual confirm: no receipts this "
            "month"))
    if not _ck_inv_n:
        _ck_docs_na.append((
            "inv",
            "Manual confirm: no invoices this "
            "month"))
    _ck_steps.append((
        "Receipts and invoices read",
        "done" if (_ck_rcpt_ok and _ck_inv_ok)
        else "open",
        _ck_docs_ev, _ck_docs_na))

    # 4. AP/AR reconciliation - the AP/AR page's
    # stored result. One step for both sides:
    # the tool stores a single shared result and
    # records no side (see the note above).
    _ck_apar = _ck_ss.get("apar_result") or {}
    if _ck_apar:
        try:
            _ck_apar_ev = (
                str(len(_ck_apar.get("detail")))
                + " document(s) reconciled; "
                + _ck_money(float(
                    _ck_apar.get("open")[
                        "remaining"].sum()))
                + " still open")
        except Exception:
            _ck_apar_ev = ("a reconciliation "
                           "result is stored")
        _ck_steps.append((
            "AP/AR reconciliation", "done",
            _ck_apar_ev, []))
    elif _ck_na.get("apar"):
        _ck_steps.append((
            "AP/AR reconciliation", "done",
            "confirmed by you: no AP/AR "
            "reconciliation needed this month "
            "(manual confirm)",
            [("apar",
              "Manual confirm: no AP/AR "
              "reconciliation needed this "
              "month")]))
    else:
        _ck_steps.append((
            "AP/AR reconciliation", "open",
            "not started - run it on the "
            "Accounts Payable / Accounts "
            "Receivable page",
            [("apar",
              "Manual confirm: no AP/AR "
              "reconciliation needed this "
              "month")]))

    # 5. Payroll - a calculated paycheck or a
    # non-empty session ledger on the Payroll
    # page.
    _ck_pay = _ck_ss.get("pay_result") or {}
    _ck_led = _ck_ss.get("pay_ledger")
    _ck_led_n = 0
    if _ck_led is not None:
        try:
            _ck_led_n = len(_ck_led)
        except Exception:
            _ck_led_n = 0
    if _ck_pay:
        _ck_pay_ev = "paycheck calculated"
        _ck_pay_name = (
            _ck_ss.get("pay_result_name") or "")
        if _ck_pay_name:
            _ck_pay_ev += " for " + str(
                _ck_pay_name)
        if _ck_pay.get("net") is not None:
            _ck_pay_ev += (" - net "
                           + _ck_money(
                               _ck_pay["net"]))
        if _ck_led_n:
            _ck_pay_ev += (
                "; " + str(_ck_led_n)
                + " paycheck(s) in the ledger")
        _ck_steps.append((
            "Payroll", "done", _ck_pay_ev, []))
    elif _ck_led_n:
        _ck_steps.append((
            "Payroll", "done",
            str(_ck_led_n) + " paycheck(s) in "
            "the payroll ledger", []))
    elif _ck_na.get("pay"):
        _ck_steps.append((
            "Payroll", "done",
            "confirmed by you: no payroll this "
            "month (manual confirm)",
            [("pay",
              "Manual confirm: no payroll this "
              "month")]))
    else:
        _ck_steps.append((
            "Payroll", "open",
            "not started - run it on the "
            "Payroll page",
            [("pay",
              "Manual confirm: no payroll this "
              "month")]))

    # 6. Draft journals ready - the close run's
    # own journals frame. A pack holding zero
    # journals cannot be told apart from a
    # failed drafting, so zero is never shown
    # as automatically done: it takes journals,
    # or a labelled manual confirm.
    _ck_journals = _ck_close.get("journals")
    _ck_j_n = 0
    if _ck_journals is not None:
        try:
            _ck_j_n = len(_ck_journals)
        except Exception:
            _ck_j_n = 0
    if _ck_j_n:
        _ck_steps.append((
            "Draft journals ready", "done",
            str(_ck_j_n) + " draft journal(s) "
            "in the close pack - drafts only, "
            "for your review below", []))
    elif _ck_proof is not None and _ck_na.get(
            "journals"):
        _ck_steps.append((
            "Draft journals ready", "done",
            "confirmed by you: no draft "
            "journals needed this month "
            "(manual confirm)",
            [("journals",
              "Manual confirm: no draft "
              "journals needed this month")]))
    elif _ck_proof is not None:
        _ck_steps.append((
            "Draft journals ready", "open",
            "the close ran, but the pack holds "
            "0 draft journals - if this month "
            "needs recurring journals, add the "
            "recurring file and run again",
            [("journals",
              "Manual confirm: no draft "
              "journals needed this month")]))
    else:
        _ck_steps.append((
            "Draft journals ready", "open",
            "not started - the close run below "
            "drafts them", []))

    # 7. The Reviewer on this close - its stored
    # findings. Open problem flags block the
    # final verdict (the firm standard above).
    _ck_rev_ran = ("close_review_findings"
                   in _ck_ss)
    _ck_rev = (_ck_ss.get("close_review_findings")
               or [])
    _ck_rev_problems = [
        _f for _f in _ck_rev
        if _f.get("level") == "problem"]
    _ck_rev_notes = [
        _f for _f in _ck_rev
        if _f.get("level") != "problem"]
    if not _ck_rev_ran:
        _ck_steps.append((
            "Reviewer - no open flags", "open",
            "not run yet - run the Reviewer in "
            "the Reviewer Agent section below "
            "once the close has run", []))
    elif _ck_rev_problems:
        _ck_steps.append((
            "Reviewer - no open flags", "blocked",
            "Reviewer ran - " + str(
                len(_ck_rev_problems))
            + " open problem flag(s) on this "
            "close", []))
    else:
        _ck_rev_ev = ("Reviewer ran - no open "
                      "flags")
        if _ck_rev_notes:
            _ck_rev_ev += (
                "; " + str(len(_ck_rev_notes))
                + " note(s)")
        _ck_steps.append((
            "Reviewer - no open flags", "done",
            _ck_rev_ev, []))

    # The anomaly gate, read the same way the
    # radar section below reads it: problem
    # findings minus the ones marked reviewed.
    _ck_radar_open = 0
    _ck_radar = _ck_ss.get("close_radar_findings")
    if _ck_radar:
        try:
            from src.anomalies import (
                open_problems as _ck_open_probs)
            _ck_radar_open = _ck_open_probs(
                _ck_radar,
                set((_ck_ss.get(
                    "close_radar_reviewed") or {})))
        except Exception:
            _ck_radar_open = len([
                _f for _f in _ck_radar
                if _f.get("level") == "problem"])

    _ck_total = len(_ck_steps)
    _ck_done = len([
        _s for _s in _ck_steps if _s[1] == "done"])

    # --- v91: the on-page checklist UI is
    # gone (Lovish's direction, Dec 25): the
    # "Close checklist - live" subheader, the
    # progress bar and verdict banners, the
    # owner + due-date rows with their
    # manual-confirm checkboxes, and the
    # action-log expander no longer render -
    # the page goes from the intro straight
    # to the Close Evidence Pack below. The
    # step computation above is unchanged:
    # the pack is built from these triples,
    # and build_evidence_pack reads owners,
    # manual confirms and the log from
    # session state with empty defaults, so
    # an untouched session behaves exactly
    # as a fresh one did before. ---
    from src.close_pack import (
        log_action as _ck_log)
    _ck_triples = [(s[0], s[1], s[2])
                   for s in _ck_steps]

    # --- v79: one-click Close Evidence Pack
    # (XYZ goal 5). Real session data only; an
    # incomplete close or open flags are stated
    # NOT FINAL on the pack's face - no fake
    # complete stamp. PDF generation is lazy. ---
    st.subheader("Close Evidence Pack")
    st.caption(
        "One click builds the audit-ready PDF: "
        "checklist with owners and due dates, "
        "bank rec tie-out proof, Reviewer and "
        "anomaly flags with logged override "
        "reasons, manual confirms, the action "
        "log, and sign-off lines. If the close "
        "is incomplete or flags are open, the "
        "pack says NOT FINAL - it never stamps "
        "a close clean that is not.")
    _ep_c1, _ep_c2 = st.columns(2)
    with _ep_c1:
        _ep_preparer = st.text_input(
            "Prepared by (for sign-off)",
            key="v79_ep_preparer")
    with _ep_c2:
        _ep_reviewer = st.text_input(
            "Reviewed by (for sign-off)",
            key="v79_ep_reviewer")
    if st.button("Build Close Evidence Pack PDF",
                 key="v79_ep_btn"):
        try:
            from src.close_pack import (
                build_evidence_pack as _ep_build)
            _ep_pdf = _ep_build(
                _ck_ss, _ck_triples,
                (_ck_rev if _ck_rev_ran else None),
                _ck_radar,
                _ck_ss.get("close_radar_reviewed")
                or {},
                _ck_radar_open,
                preparer=_ep_preparer,
                reviewer=_ep_reviewer)
            _ck_ss["evidence_pack_pdf"] = _ep_pdf
            _ck_log(_ck_ss,
                    _ep_preparer or "You",
                    "Generated Close Evidence "
                    "Pack PDF")
        except Exception as _ep_exc:
            st.error("Evidence Pack failed: "
                     + str(_ep_exc)[:300])
    if _ck_ss.get("evidence_pack_pdf"):
        st.download_button(
            "Download Close Evidence Pack PDF",
            data=_ck_ss["evidence_pack_pdf"],
            file_name="close_evidence_pack.pdf",
            mime="application/pdf",
            key="v79_ep_download")
    st.divider()

    bank_file = st.file_uploader("1. Bank file (bank.csv, PDF or photo)",
                                 type=["csv", "pdf", "png", "jpg", "jpeg"])
    _top_preview(bank_file, "bank", "bank file")
    gl_file = st.file_uploader("2. GL cash file (gl_cash.csv, PDF or photo)",
                               type=["csv", "pdf", "png", "jpg", "jpeg"])
    _top_preview(gl_file, "gl", "GL file")
    recurring_file = st.file_uploader(
        "3. Recurring tasks file (recurring.csv, PDF or photo) - optional",
        type=["csv", "pdf", "png", "jpg", "jpeg"])
    _top_preview(recurring_file, "recurring", "recurring tasks file")

    if st.button("Run"):
        if bank_file is None or gl_file is None:
            st.warning("Please upload at least the bank file and the GL file.")
        else:
            _top_bad = None
            for _top_up, _top_k in ((bank_file, "bank"), (gl_file, "gl"),
                                    (recurring_file, "recurring")):
                if _top_up is not None:
                    _, _top_err = _top_frame(_top_up, _top_k)
                    if _top_err:
                        _top_bad = _top_err
                        break
            if _top_bad:
                st.error("Sorry, I could not read one of those files. " + _top_bad)
                st.stop()
            try:
                import_bank(io.BytesIO(_top_bytes(bank_file, "bank"))).to_csv("data/bank.csv", index=False)
                import_gl(io.BytesIO(_top_bytes(gl_file, "gl"))).to_csv("data/gl_cash.csv", index=False)
            except Exception as e:
                st.error("Sorry, I could not read one of those files. " + str(e))
                st.stop()
            if recurring_file is not None:
                with open("data/recurring.csv", "wb") as f:
                    f.write(_top_bytes(recurring_file, "recurring"))

            bank = load_bank("data/bank.csv")
            gl = load_gl("data/gl_cash.csv")
            matched, unmatched = match_exact(bank, gl)
            try:
                journals = make_journals()
            except Exception as _journals_err:
                journals = pd.DataFrame()
                st.error(
                    "Sorry, the recurring journals could not be created ("
                    + str(_journals_err)[:200]
                    + "). The rest of your close pack is unaffected - "
                    "check your Recurring tasks file and run again.")
            if _recurring.LAST_SKIPPED:
                st.warning(
                    "\u26a0\ufe0f " + str(len(_recurring.LAST_SKIPPED))
                    + " recurring task row(s) were skipped because they "
                    "are missing a debit or credit account (or the amount "
                    "could not be read). Check your Recurring tasks file "
                    "- those journals were not created.")
            smart_matched, unmatched_bank, unmatched_gl = smart_match(bank, gl)
            proof = tie_out(bank, gl, unmatched_bank, unmatched_gl)
            statement_date = max(bank["date"].max(), gl["date"].max())
            age = aging(unmatched_bank, unmatched_gl, statement_date)
            why = explain_unmatched(unmatched_bank, unmatched_gl)
            near = find_near_misses(unmatched_bank, unmatched_gl)
            signoff = pd.DataFrame([
                {"item": "Reconciliation run for period ending", "value": str(statement_date.date())},
                {"item": "Bank lines", "value": len(bank)},
                {"item": "GL lines", "value": len(gl)},
                {"item": "Matched lines", "value": len(smart_matched)},
                {"item": "Unmatched lines", "value": len(unmatched_bank) + len(unmatched_gl)},
                {"item": "Unexplained difference (must be 0)", "value": float(proof["amount"].iloc[-1])},
                {"item": "Prepared by", "value": ""},
                {"item": "Reviewed and approved by", "value": ""},
                {"item": "Sign-off date", "value": ""},
            ])
            summary = pd.DataFrame([
                {"item": "Bank lines", "value": len(bank)},
                {"item": "GL lines", "value": len(gl)},
                {"item": "Matched lines", "value": len(matched)},
                {"item": "Unmatched lines", "value": len(unmatched)},
            ])

            buffer = io.BytesIO()
            from src.advisor import advise
            try:
                advisor = advise(unmatched, why)
            except Exception as e:
                advisor = pd.DataFrame([{'item': 'Advisor unavailable', 'suggestion': str(e)[:200], 'confidence': 'Low', 'what_to_check': 'Check the API key and credit, then run again.'}])
            with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
                summary.to_excel(writer, sheet_name="Summary", index=False)
                matched.to_excel(writer, sheet_name="Matched", index=False)
                unmatched.to_excel(writer, sheet_name="Unmatched", index=False)
                journals.to_excel(writer, sheet_name="Draft Journals", index=False)
                proof.to_excel(writer, sheet_name="Tie-Out", index=False)
                age.to_excel(writer, sheet_name="Aging", index=False)
                why.to_excel(writer, sheet_name="Why Unmatched", index=False)
                near.to_excel(writer, sheet_name="Near Misses", index=False)
                signoff.to_excel(writer, sheet_name="Review and Sign-Off", index=False)
                advisor.to_excel(writer, sheet_name="Advisor Suggestions", index=False)

            st.session_state["result"] = {
                "matched": matched, "unmatched": unmatched, "journals": journals,
                "smart": smart_matched, "proof": proof, "age": age,
            "why": why, "near": near,
            "advisor": advisor,
                "excel": buffer.getvalue(),
            }
            # v78: log this real run for the Dashboard
            # proof strip (honest session counts).
            try:
                from src.proof_metrics import (
                    record_run as _proof_record_close)

                _proof_record_close(
                    st.session_state, "month-end close",
                    len(smart_matched),
                    len(unmatched_bank), len(unmatched_gl),
                    float(proof["amount"].iloc[-1]),
                    demo=False)
            except Exception:
                pass

    if "result" in st.session_state:
        r = st.session_state["result"]
        st.success("Done - here are your results.")
        st.write("Matched lines - exact matches only:",
                 len(r["matched"]))
        st.write("Smart matches (Exact and Likely - "
                 "the table below):", len(r["smart"]))
        st.write("Unmatched lines:", len(r["unmatched"]))
        if _v65_toggle(
                "v65_close_tables",
                "Show the close pack tables",
                "Hide the close pack tables"):
            st.subheader("Smart matches (Exact and Likely)")
            st.dataframe(r["smart"])
            st.subheader("Tie-Out proof")
            st.dataframe(r["proof"])
            st.subheader("Unmatched lines")
            st.dataframe(r["unmatched"])
            st.subheader("Aging of unmatched items")
            st.dataframe(r["age"])
            st.subheader("Why these items are unmatched")
            st.dataframe(r["why"])
            if "advisor" in r:
                st.subheader("Advisor suggestions")
                st.dataframe(r["advisor"])
            st.subheader("Possible near misses - check these")
            if len(r["near"]):
                st.dataframe(r["near"])
            else:
                st.write("No near misses found - no two unmatched items look like the same item with a small mistake.")
            st.subheader("Draft journals - please review before posting")
            st.dataframe(r["journals"])
        st.download_button("Download the Excel close pack", data=r["excel"],
                           file_name="close_pack.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        # --- v55: Reviewer Agent - close pack review ---
        st.divider()
        st.subheader("Reviewer Agent")
        st.caption(
            "A second pair of eyes. The Reviewer independently "
            "re-checks this close pack - every draft journal "
            "(including the recurring-task journals above) "
            "must balance, debit equals credit, with an "
            "account on every line, and the tie-out proof is "
            "re-added from its parts - and only flags "
            "problems. It changes nothing; you decide.")
        if st.button("Review this page", key="close_review_btn"):
            try:
                from src.reviewer import (
                    review_journals as _rev_journals)
                from src.reviewer import (
                    review_tie_out as _rev_tieout)
                _close_entries = []
                for _cj in r["journals"].to_dict("records"):
                    _cj_amt = _cj.get("amount")
                    _close_entries.append({
                        "ref": str(_cj.get("item") or "journal"),
                        "lines": [
                            {"account": _cj.get("debit_account"),
                             "debit": _cj_amt, "credit": 0},
                            {"account": _cj.get("credit_account"),
                             "debit": 0, "credit": _cj_amt},
                        ],
                    })
                _close_findings = (
                    _rev_journals(_close_entries)
                    + _rev_tieout(r["proof"].to_dict("records")))
                # --- v57: Reviewer re-checks confirmed bundles ---
                from src.reviewer import (
                    review_bundles as _rev_bundles)
                _close_confirmed = st.session_state.get(
                    "close_bundle_confirmed") or []
                if _close_confirmed:
                    _close_findings = (
                        _close_findings
                        + _rev_bundles(_close_confirmed))
                if not _close_entries:
                    _close_findings.append({
                        "level": "note",
                        "message": (
                            "This close pack has no draft "
                            "journals - the Reviewer checked "
                            "the tie-out proof only."),
                    })
                _close_likely = 0
                if "match_type" in r["smart"].columns:
                    _close_likely = int(
                        (r["smart"]["match_type"]
                         == "Likely").sum())
                if _close_likely:
                    _close_findings.append({
                        "level": "note",
                        "message": (
                            "%d bank-to-GL match(es) were rated "
                            "Likely rather than Exact - the "
                            "amounts line up, but give them a "
                            "second look." % _close_likely),
                    })
                st.session_state["close_review_findings"] = (
                    _close_findings)
            except Exception as _rev_exc:
                st.error("Review failed: " + str(_rev_exc))
        if "close_review_findings" in st.session_state:
            _rev_findings = st.session_state[
                "close_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                st.error(
                    "Reviewer found " + str(len(_rev_problems))
                    + " problem(s):")
                for _f in _rev_problems:
                    st.warning(_f["message"])
            else:
                st.success(
                    "Reviewer: everything verified - draft "
                    "journals balance and the tie-out re-adds "
                    "to zero.")
            for _f in _rev_notes:
                st.info(_f["message"])

        # --- v56: Anomaly Radar - close pack pattern scan ---
        st.divider()
        st.subheader("Anomaly Radar")
        st.caption(
            "A third look, hunting patterns no single line "
            "shows: perfectly round amounts, weekend "
            "postings, amounts sitting just under an "
            "approval limit, one name suddenly charging far "
            "more than usual, and a Benford's Law check on "
            "the first digits of every amount in this "
            "close. Every flag carries its evidence, its "
            "attention level, and why it matters. It only "
            "flags patterns - plenty will be innocent - "
            "and it changes nothing; you decide what "
            "they mean.")
        if st.button("Run anomaly radar", key="close_radar_btn"):
            try:
                from src.anomalies import (
                    scan_transactions as _radar_scan,
                    run_summary as _radar_summary)
                from datetime import datetime as _radar_now
                _radar_records = []
                for _sm in r["smart"].to_dict("records"):
                    _radar_records.append({
                        "date": _sm.get("date_bank"),
                        "vendor": _sm.get("description_bank"),
                        "amount": _sm.get("amount"),
                    })
                for _um in r["unmatched"].to_dict("records"):
                    _um_desc = _um.get("description_bank")
                    _um_text = str(_um_desc or "").strip()
                    if not _um_text or _um_text.lower() == "nan":
                        _um_desc = _um.get("description_gl")
                    _radar_records.append({
                        "date": _um.get("date"),
                        "vendor": _um_desc,
                        "amount": _um.get("amount"),
                    })
                st.session_state["close_radar_findings"] = (
                    _radar_scan(_radar_records))
                _radar_entry = _radar_summary(
                    "Month-End Close",
                    st.session_state["close_radar_findings"],
                    _radar_now.now().strftime("%Y-%m-%d %H:%M"))
                if "radar_run_log" in st.session_state:
                    st.session_state["radar_run_log"].append(
                        _radar_entry)
                else:
                    st.session_state["radar_run_log"] = [
                        _radar_entry]
            except Exception as _radar_exc:
                st.error("Anomaly radar failed: " + str(_radar_exc))
        if "close_radar_findings" in st.session_state and _v65_toggle(
                "v65_close_radar",
                "Show the anomaly radar findings",
                "Hide the anomaly radar findings"):
            try:
                from src.anomalies import (
                    finding_key as _radar_key,
                    open_problems as _radar_open,
                    findings_to_csv as _radar_csv)
                _radar_findings = st.session_state[
                    "close_radar_findings"]
                if "close_radar_reviewed" not in st.session_state:
                    st.session_state["close_radar_reviewed"] = {}
                _radar_reviewed = st.session_state[
                    "close_radar_reviewed"]
                _radar_problems = [
                    _f for _f in _radar_findings
                    if _f.get("level") == "problem"]
                _radar_notes = [
                    _f for _f in _radar_findings
                    if _f.get("level") != "problem"]
                if _radar_problems:
                    st.error(
                        "Anomaly radar found "
                        + str(len(_radar_problems))
                        + " problem(s) - highest attention "
                        "first:")
                    for _f in _radar_problems:
                        _k = _radar_key(_f)
                        st.warning(
                            "**" + str(_f.get("attention", ""))
                            + " attention** - " + _f["message"])
                        st.caption(
                            "Evidence: "
                            + str(_f.get("evidence", "")))
                        st.caption(
                            "Why this matters: "
                            + str(_f.get("why", "")))
                        _was_rev = _k in _radar_reviewed
                        _chk = st.checkbox(
                            "Reviewed - I have checked "
                            "this flag",
                            key="close_rev_" + _k,
                            value=_was_rev)
                        if _chk:
                            _rsn = st.text_input(
                                "Reason / what you found "
                                "(optional)",
                                key="close_rsn_" + _k,
                                value=_radar_reviewed.get(
                                    _k, {}).get("reason", ""))
                            _radar_reviewed[_k] = {
                                "reason": _rsn}
                        elif _was_rev:
                            del _radar_reviewed[_k]
                    _open_n = _radar_open(
                        _radar_findings, set(_radar_reviewed))
                    if _open_n:
                        st.error(
                            "CLOSE GATE: " + str(_open_n)
                            + " anomaly problem flag(s) are "
                            "still UNREVIEWED. Firm "
                            "standard: a close is not "
                            "treated as final while anomaly "
                            "flags are unreviewed - review "
                            "each flag above (with a reason "
                            "where you can) before signing "
                            "off this close. Nothing is "
                            "blocked - but the open flags "
                            "stay on the record.")
                    else:
                        st.success(
                            "Close gate: every anomaly "
                            "problem flag has been reviewed "
                            "- no open anomaly flags on "
                            "this close.")
                else:
                    st.success(
                        "Anomaly radar: no problem patterns "
                        "found in this close.")
                for _f in _radar_notes:
                    st.info(_f["message"])
                    st.caption(
                        "Evidence: "
                        + str(_f.get("evidence", ""))
                        + "  Why this matters: "
                        + str(_f.get("why", "")))
                if _radar_findings:
                    st.download_button(
                        "Download findings CSV (audit "
                        "artifact)",
                        data=_radar_csv(
                            _radar_findings,
                            set(_radar_reviewed)),
                        file_name="anomaly_findings.csv",
                        mime="text/csv", key="close_radar_csv")
                if "radar_run_log" in st.session_state:
                    _rlog = st.session_state["radar_run_log"]
                else:
                    _rlog = []
                if _rlog:
                    _last = _rlog[-1]
                    st.caption(
                        "Radar run log: " + str(len(_rlog))
                        + " run(s) this session. Latest: "
                        + str(_last.get("timestamp", ""))
                        + " on " + str(_last.get("page", ""))
                        + " - "
                        + str(_last.get("problems", 0))
                        + " problem(s), "
                        + str(_last.get("notes", 0))
                        + " note(s).")
            except Exception as _radar_exc:
                st.error(
                    "Anomaly radar display failed: "
                    + str(_radar_exc))

        # --- v57: Bundle Finder - likely deposit bundles ---
        st.divider()
        st.subheader("Possible bundles")
        st.caption(
            "One bank deposit is often several receipts "
            "bundled together, and the matcher above only "
            "pairs one line to one line of the same amount "
            "- so a bundled deposit and its receipts all "
            "sit unmatched. The Bundle Finder checks the "
            "unmatched lines for receipts that add up "
            "exactly to a deposit - including a bundle "
            "part of which already cleared on its own "
            "line - and flags each likely bundle with the "
            "full breakdown, the evidence behind it, and "
            "a confidence rating. It matches nothing "
            "itself: confirming a bundle only marks it "
            "here as an explained timing item, every "
            "decision is written to the decision log "
            "below, and the Reviewer re-checks confirmed "
            "bundles when you press Review this page. "
            "You decide.")
        if st.button("Find bundles", key="close_bundle_btn"):
            try:
                from src.bundles import (
                    find_bundles as _find_bundles)
                _bundle_bank = []
                _bundle_gl = []
                for _ag in r["age"].to_dict("records"):
                    _ag_row = {
                        "date": _ag.get("date"),
                        "description": _ag.get("description"),
                        "amount": _ag.get("amount"),
                    }
                    if str(_ag.get("side")) == "BANK":
                        _bundle_bank.append(_ag_row)
                    elif str(_ag.get("side")) == "GL":
                        _bundle_gl.append(_ag_row)
                _bundle_pairs = []
                for _sm in r["smart"].to_dict("records"):
                    _bundle_pairs.append({
                        "bank": {
                            "date": _sm.get("date_bank"),
                            "description": _sm.get(
                                "description_bank"),
                            "amount": _sm.get("amount"),
                        },
                        "gl": {
                            "date": _sm.get("date_gl"),
                            "description": _sm.get(
                                "description_gl"),
                            "amount": _sm.get("amount"),
                        },
                    })
                st.session_state[
                    "close_bundle_suggestions"] = _find_bundles(
                        _bundle_bank, _bundle_gl, _bundle_pairs)
                st.session_state["close_bundle_decisions"] = {}
            except Exception as _bundle_exc:
                st.error("Bundle finder failed: "
                         + str(_bundle_exc))
        if "close_bundle_suggestions" in st.session_state and _v65_toggle(
                "v65_close_bundles",
                "Show the bundle suggestions",
                "Hide the bundle suggestions"):
            _bundle_suggestions = st.session_state[
                "close_bundle_suggestions"]
            _bundle_decisions = st.session_state.get(
                "close_bundle_decisions", {})
            if not _bundle_suggestions:
                st.success(
                    "Bundle finder: no likely bundles found "
                    "among the unmatched lines.")
            for _bi, _bs in enumerate(_bundle_suggestions):
                _bdecided = _bundle_decisions.get(_bi)
                if _bdecided is True:
                    st.success(_bs["message"])
                elif _bdecided is False:
                    st.info(_bs["message"])
                else:
                    st.warning(_bs["message"])
                st.caption(
                    "Confidence: %s - %s"
                    % (_bs.get("confidence"),
                       _bs.get("confidence_reason")))
                st.caption("Why this matters: "
                           + str(_bs.get("why")))
                st.caption(
                    "Evidence: "
                    + str((_bs.get("evidence") or {}).get(
                        "arithmetic")))
                if _bdecided is None:
                    _bcol1, _bcol2 = st.columns(2)
                    if _bcol1.button(
                            "Confirm bundle",
                            key="bundle_yes_%d" % _bi):
                        from src.bundles import (
                            decision_log_row as _bundle_log_row)
                        _bundle_log = st.session_state.get(
                            "close_bundle_log", [])
                        _bundle_log.append(
                            _bundle_log_row(_bs, True))
                        st.session_state[
                            "close_bundle_log"] = _bundle_log
                        _bundle_confirmed = st.session_state.get(
                            "close_bundle_confirmed", [])
                        _bundle_confirmed.append(_bs)
                        st.session_state[
                            "close_bundle_confirmed"] = (
                                _bundle_confirmed)
                        _bundle_decisions[_bi] = True
                        st.session_state[
                            "close_bundle_decisions"] = (
                                _bundle_decisions)
                        st.rerun()
                    if _bcol2.button(
                            "Not a bundle",
                            key="bundle_no_%d" % _bi):
                        from src.bundles import (
                            decision_log_row as _bundle_log_row)
                        _bundle_log = st.session_state.get(
                            "close_bundle_log", [])
                        _bundle_log.append(
                            _bundle_log_row(_bs, False))
                        st.session_state[
                            "close_bundle_log"] = _bundle_log
                        _bundle_decisions[_bi] = False
                        st.session_state[
                            "close_bundle_decisions"] = (
                                _bundle_decisions)
                        st.rerun()
            _bundle_log = st.session_state.get(
                "close_bundle_log") or []
            if _bundle_log:
                st.caption(
                    "Decision log: %d decision(s) this "
                    "session. Every decision is recorded "
                    "with its evidence and timestamp; the "
                    "log is kept for this session only."
                    % len(_bundle_log))
                st.download_button(
                    "Download the decision log (CSV)",
                    data=pd.DataFrame(
                        _bundle_log).to_csv(index=False),
                    file_name="bundle_decisions.csv",
                    mime="text/csv",
                    key="bundle_log_download")



    # --- Learn recurring tasks (v1.3: approve flow) ---
    # Upload several months of bank transactions (CSV with date,
    # description, amount). The learner finds items that repeat
    # month after month and suggests them as recurring tasks.
    # The accountant ticks the ones they want, fills in the
    # debit and credit accounts, and presses Approve - only
    # then are items written into the recurring list
    # (data/recurring.csv), and the next Run drafts their
    # journals. Nothing is added or posted automatically.
    import io as _learn_io

    import pandas as _learn_pd
    import streamlit as _learn_st

    from src.learn_recurring import append_to_recurring as _learn_append
    from src.learn_recurring import build_recurring_rows as _learn_build
    from src.learn_recurring import learn_recurring as _learn_run

    _learn_st.divider()
    _learn_st.header("Learn recurring tasks")
    _learn_st.caption(
        "Upload a bank history file - CSV, PDF or a photo (date, description, amount) covering "
        "several months. The tool finds items that repeat month after "
        "month - rent, bank charges, subscriptions, payroll - and "
        "suggests them as recurring tasks. You review the suggestions "
        "and decide which ones to add; nothing is added automatically."
    )

    _learn_file = _learn_st.file_uploader(
        "Bank history (CSV, PDF or photo)",
        type=["csv", "pdf", "png", "jpg", "jpeg"], key="learn_file"
    )

    if _learn_file is not None and _v65_toggle(
            "v65_close_learn",
            "Show the learned suggestions",
            "Hide the learned suggestions"):
        _learn_id = _learn_file.name + ":" + str(_learn_file.size)
        _learn_cached = _learn_st.session_state.get("learn_result")
        if not _learn_cached or _learn_cached["id"] != _learn_id:
            try:
                _learn_bank = _learn_pd.read_csv(
                    _learn_io.BytesIO(_top_bytes(_learn_file, "bank"))
                )
                _learn_found = _learn_run(_learn_bank)
                _learn_st.session_state["learn_result"] = {
                    "id": _learn_id,
                    "scanned": len(_learn_bank),
                    "frame": _learn_found,
                    "csv": _learn_found.to_csv(index=False).encode("utf-8"),
                }
            except Exception as _learn_exc:
                _learn_st.session_state["learn_result"] = {
                    "id": _learn_id, "scanned": 0, "frame": None,
                    "csv": None,
                }
                _learn_st.error(
                    "Could not read this CSV: " + str(_learn_exc)
                )
        _learn_r = _learn_st.session_state.get("learn_result") or {}
        _learn_f = _learn_r.get("frame")
        if _learn_f is not None:
            if len(_learn_f) == 0:
                _learn_st.info(
                    "No repeating items found. An item has to appear in "
                    "at least 2 different months to count as recurring - "
                    "try uploading more months of history."
                )
            else:
                _learn_high = int(
                    (_learn_f["confidence"] == "High").sum()
                )
                _learn_c1, _learn_c2, _learn_c3 = _learn_st.columns(3)
                _learn_c1.metric("Transactions scanned",
                                 _learn_r["scanned"])
                _learn_c2.metric("Recurring items found", len(_learn_f))
                _learn_c3.metric("High confidence", _learn_high)
                _learn_st.dataframe(_learn_f)
                _learn_st.download_button(
                    "Download suggestions (CSV)",
                    data=_learn_r["csv"],
                    file_name="suggested_recurring.csv",
                    key="learn_download",
                )
                _learn_st.subheader(
                    "Approve items into your recurring list"
                )
                _learn_st.caption(
                    "Tick the items you want to add, fill in the debit "
                    "and credit accounts for each one, then press "
                    "Approve. Approved items are written into your "
                    "recurring list (data/recurring.csv), and the next "
                    "Run drafts their journals into the close pack."
                )
                _learn_picks = []
                for _learn_i, _learn_row in _learn_f.iterrows():
                    _learn_amt = abs(float(_learn_row["avg_amount"]))
                    _learn_label = (
                        str(_learn_row["item"]) + " - "
                        + format(_learn_amt, ",.2f") + " per month ("
                        + str(_learn_row["confidence"]) + " confidence)"
                    )
                    _learn_pick = _learn_st.checkbox(
                        _learn_label, key="learn_pick_" + str(_learn_i)
                    )
                    if _learn_pick:
                        _learn_a1, _learn_a2, _learn_a3 = (
                            _learn_st.columns(3)
                        )
                        _learn_amount = _learn_a1.number_input(
                            "Monthly amount",
                            min_value=0.0,
                            value=float(_learn_amt),
                            step=0.01,
                            key="learn_amt_" + str(_learn_i),
                        )
                        if float(_learn_row["avg_amount"]) < 0:
                            _learn_dr_default = ""
                            _learn_cr_default = "Cash"
                        else:
                            _learn_dr_default = "Cash"
                            _learn_cr_default = ""
                        _learn_dr = _learn_a2.text_input(
                            "Debit account",
                            value=_learn_dr_default,
                            placeholder="e.g. Rent Expense",
                            key="learn_dr_" + str(_learn_i),
                        )
                        _learn_cr = _learn_a3.text_input(
                            "Credit account",
                            value=_learn_cr_default,
                            placeholder="e.g. Cash",
                            key="learn_cr_" + str(_learn_i),
                        )
                        _learn_picks.append({
                            "item": str(_learn_row["item"]),
                            "monthly_amount": _learn_amount,
                            "account_debit": _learn_dr,
                            "account_credit": _learn_cr,
                        })
                if _learn_st.button(
                    "Approve selected items", key="learn_approve"
                ):
                    _learn_missing = [
                        p["item"] for p in _learn_picks
                        if not str(p["account_debit"]).strip()
                        or not str(p["account_credit"]).strip()
                    ]
                    if not _learn_picks:
                        _learn_st.warning(
                            "Tick at least one item first, "
                            "then approve."
                        )
                    elif _learn_missing:
                        _learn_st.error(
                            "These items still need a debit and a "
                            "credit account: "
                            + ", ".join(_learn_missing)
                            + ". Nothing was added."
                        )
                    else:
                        _learn_rows = _learn_build(_learn_picks)
                        _learn_added, _learn_skipped = _learn_append(
                            _learn_rows, "data/recurring.csv"
                        )
                        if len(_learn_added):
                            _learn_st.success(
                                "Added " + str(len(_learn_added))
                                + " item(s) to your recurring list: "
                                + ", ".join(
                                    _learn_added["item"].astype(str)
                                )
                                + ". Run the reconciliation above "
                                "and their draft journals will be in "
                                "the close pack."
                            )
                        if _learn_skipped:
                            _learn_st.info(
                                "Already in your recurring list, so "
                                "skipped: " + ", ".join(_learn_skipped)
                            )
                        if not len(_learn_added) and not _learn_skipped:
                            _learn_st.warning("Nothing was added.")

elif _page == "Bank Reconciliation":
    # --- v1.3 step 2: One bank statement import + review (appended) ---
    # ONE place to bring in a bank statement, however it arrives:
    # a photo of a paper statement (Claude vision), a PDF statement, or
    # a CSV file. Every route lands in the same review screen: the
    # accountant checks and fixes every line, sees the built-in checks
    # (rows the reader was unsure about, possible duplicates, totals to
    # match against the statement), can add a note/tag per row, and
    # presses Confirm before downloading bank.csv. AI drafts, the
    # accountant decides - nothing is used until it is confirmed.
    import io as _stmt_io

    import pandas as _stmt_pd
    import streamlit as _stmt_st

    from src.pdf_import import extract_bank_pdf as _stmt_pdf_extract
    from src.importer import clean_number as _stmt_number
    from src.importer import parse_dates as _stmt_dates
    from src.photo_import import extract_bank_photo as _stmt_photo_extract


    def _stmt_read_csv(_data):
        """Read an uploaded bank CSV into the standard table."""
        _df = _stmt_pd.read_csv(_stmt_io.BytesIO(_data))
        _df.columns = [str(c).strip().lower() for c in _df.columns]
        _df = _df.rename(columns={"desc": "description", "details": "description",
                                  "narration": "description",
                                  "particulars": "description"})
        if not {"date", "description", "amount"}.issubset(_df.columns):
            raise ValueError(
                "This CSV needs date, description and amount columns. "
                "Other bank CSV layouts can be uploaded in the Bank file "
                "box at the top instead.")
        _df = _df[["date", "description", "amount"]].copy()
        # The same reading rules as the Bank file box (DD/MM dates,
        # 500.00-, 500.00 Dr).
        _df["amount"] = _stmt_pd.to_numeric(
            _df["amount"].apply(_stmt_number, signed=True),
            errors="coerce")
        _df["date"] = _stmt_dates(_df["date"])
        _df = _df.dropna(subset=["date", "amount"])
        _df["date"] = _df["date"].dt.strftime("%Y-%m-%d")
        _df["description"] = _df["description"].astype(str).str.strip()
        return _df.sort_values("date").reset_index(drop=True)


    _stmt_st.divider()
    _stmt_st.header("Import a bank statement")
    _stmt_st.caption(
        "One place for every bank statement: upload a photo of a paper "
        "statement, a PDF statement, or a CSV file. The tool reads the "
        "transactions out of it, then you review and confirm them below "
        "before downloading them as a CSV for the Bank file box at the top."
    )

    _stmt_file = _stmt_st.file_uploader(
        "Bank statement (photo, PDF or CSV)",
        type=["png", "jpg", "jpeg", "pdf", "csv"],
        key="stmt_file",
    )

    if _stmt_file is not None:
        import hashlib as _stmt_hl

        _stmt_id = (_stmt_file.name + ":"
                    + _stmt_hl.md5(
                        _stmt_file.getvalue()).hexdigest())
        _stmt_cached = _stmt_st.session_state.get("stmt_result")
        if not _stmt_cached or _stmt_cached["id"] != _stmt_id:
            try:
                _stmt_ext = _stmt_file.name.rsplit(".", 1)[-1].lower()
                if _stmt_ext == "pdf":
                    _stmt_frame = _stmt_pdf_extract(_stmt_file.getvalue())
                elif _stmt_ext == "csv":
                    _stmt_frame = _stmt_read_csv(_stmt_file.getvalue())
                else:
                    _stmt_frame = _stmt_photo_extract(
                        _img_downscale(_stmt_file.getvalue()))
                if "confidence" not in _stmt_frame.columns:
                    _stmt_frame = _stmt_frame.copy()
                    _stmt_frame["confidence"] = "sure"
                _stmt_st.session_state["stmt_result"] = {
                    "id": _stmt_id, "frame": _stmt_frame,
                }
            except Exception as _stmt_exc:
                _stmt_st.session_state["stmt_result"] = {
                    "id": _stmt_id, "frame": None,
                }
                _stmt_st.error("Could not read this file: " + str(_stmt_exc))
        _stmt_r = _stmt_st.session_state.get("stmt_result") or {}
        _stmt_f = _stmt_r.get("frame")
        if _stmt_f is not None:
            if len(_stmt_f) == 0:
                _stmt_st.warning(
                    "No transactions could be read from this file. For a "
                    "photo, try a clearer, straight-on picture in good light."
                )
            else:
                _stmt_st.subheader("Review - check every line against the statement")
                _stmt_unsure = _stmt_f[_stmt_f["confidence"] == "unsure"]
                if len(_stmt_unsure) > 0:
                    _stmt_lines = "; ".join(
                        str(_u["date"]) + " " + str(_u["description"]) + " "
                        + str(_u["amount"])
                        for _, _u in _stmt_unsure.iterrows()
                    )
                    _stmt_st.warning(
                        "The reader was UNSURE about " + str(len(_stmt_unsure))
                        + " row(s) - check these against the statement first: "
                        + _stmt_lines
                    )
                _stmt_show = _stmt_f.copy()
                _stmt_show["note / tag"] = ""
                _stmt_edited = _stmt_st.data_editor(
                    _stmt_show,
                    key="stmt_editor_" + str(abs(hash(_stmt_id)) % 100000000),
                    num_rows="fixed",
                    disabled=["confidence"],
                )
                _stmt_in = float(
                    _stmt_edited.loc[_stmt_edited["amount"] > 0, "amount"].sum())
                _stmt_out = float(
                    -_stmt_edited.loc[_stmt_edited["amount"] < 0, "amount"].sum())
                _stmt_c1, _stmt_c2, _stmt_c3, _stmt_c4 = _stmt_st.columns(4)
                _stmt_c1.metric("Transactions", len(_stmt_edited))
                _stmt_c2.metric("Money in", round(_stmt_in, 2))
                _stmt_c3.metric("Money out", round(_stmt_out, 2))
                _stmt_c4.metric("Net", round(_stmt_in - _stmt_out, 2))
                _stmt_st.caption(
                    "Check these totals against the totals printed on the "
                    "statement before you confirm."
                )
                _stmt_dupes = _stmt_edited[
                    _stmt_edited.duplicated(subset=["date", "amount"], keep=False)
                ].sort_values(["date", "amount"])
                if len(_stmt_dupes) > 0:
                    _stmt_dlines = "; ".join(
                        str(_d["date"]) + " " + str(_d["description"]) + " "
                        + str(_d["amount"])
                        for _, _d in _stmt_dupes.iterrows()
                    )
                    _stmt_st.warning(
                        "Possible duplicates - same date and amount appears "
                        "more than once: " + _stmt_dlines
                    )
                else:
                    _stmt_st.success("No duplicate date + amount rows found.")
                if _stmt_st.button(
                    "Confirm - I have checked these against the statement",
                    key="stmt_confirm",
                ):
                    _stmt_st.session_state["stmt_confirmed_id"] = _stmt_id
                if _stmt_st.session_state.get("stmt_confirmed_id") == _stmt_id:
                    _stmt_st.success(
                        "Confirmed. Download the checked table as bank.csv, "
                        "then upload it in the Bank file box at the top to "
                        "reconcile."
                    )
                    _stmt_st.download_button(
                        "Download as bank.csv",
                        data=_stmt_edited[["date", "description", "amount"]]
                        .to_csv(index=False).encode("utf-8"),
                        file_name="bank_from_statement.csv",
                        key="stmt_download",
                    )

                # --- v55: Reviewer Agent - bank statement review ---
                _stmt_st.divider()
                _stmt_st.subheader("Reviewer Agent")
                _stmt_st.caption(
                    "A second pair of eyes. The Reviewer "
                    "independently re-checks the statement lines "
                    "in the table above - amounts and dates that "
                    "cannot be read, the same line appearing "
                    "twice (a likely double-read), lines the "
                    "reader was unsure about - and only flags "
                    "problems. It changes nothing; you decide.")
                if _stmt_st.button(
                        "Review this page", key="stmt_review_btn"):
                    try:
                        from src.reviewer import (
                            review_bank_statement as _rev_stmt)
                        _stmt_st.session_state[
                            "stmt_review_findings"] = _rev_stmt(
                                _stmt_edited.to_dict("records"))
                    except Exception as _rev_exc:
                        _stmt_st.error(
                            "Review failed: " + str(_rev_exc))
                if "stmt_review_findings" in _stmt_st.session_state:
                    _rev_findings = _stmt_st.session_state[
                        "stmt_review_findings"]
                    _rev_problems = [
                        _f for _f in _rev_findings
                        if _f.get("level") == "problem"]
                    _rev_notes = [
                        _f for _f in _rev_findings
                        if _f.get("level") != "problem"]
                    if _rev_problems:
                        _stmt_st.error(
                            "Reviewer found "
                            + str(len(_rev_problems))
                            + " problem(s):")
                        for _f in _rev_problems:
                            _stmt_st.warning(_f["message"])
                    else:
                        _stmt_st.success(
                            "Reviewer: everything verified - "
                            "every statement line re-checked, no "
                            "problems found.")
                    for _f in _rev_notes:
                        _stmt_st.info(_f["message"])

elif _page == "Credit Card Reconciliation":
    # --- v59: Credit Card Reconciliation ---
    # A sibling of the Bank Reconciliation and AP/AR pages,
    # built from their patterns: the statement arrives any
    # way it arrives (CSV, a PDF statement, or a photo -
    # the bank statement extractors read card statements
    # too, and photos go through the v52 downscale cache),
    # the books side is an expenses/GL extract, and the
    # pure-python engine in src/card_rec.py lines the two
    # up. Statement charges with no book record are
    # flagged as possible unrecorded charges - the tool
    # never creates or posts anything. The v55 Reviewer
    # and the v56 Anomaly Radar watch this page from day
    # one, exactly as they do on AP/AR.
    import hashlib as _card_hl
    import io as _card_io

    import pandas as _card_pd
    import streamlit as _card_st

    from src.card_rec import check_tie_out as _card_tie_out
    from src.card_rec import extract_balances as _card_balances
    from src.card_rec import match_card_records as _card_match
    from src.card_rec import normalize_amount as _card_norm_amt
    from src.pdf_import import extract_bank_pdf as _card_pdf_extract
    from src.photo_import import \
        extract_bank_photo as _card_photo_extract


    def _card_frame_records(_df):
        """Any uploaded frame -> clean record dicts with
        date / description / vendor / amount / type.
        Column names are picked flexibly, amounts are
        folded into the signed convention by
        card_rec.normalize_amount (a type column wins
        over the amount's own sign), and rows whose date
        or amount cannot be read are dropped - the same
        discipline as the bank statement CSV reader."""
        _df = _df.copy()
        _df.columns = [str(c).strip().lower() for c in _df.columns]
        _cols = list(_df.columns)


        def _pick(_names):
            for _n in _names:
                if _n in _cols:
                    return _n
            return None


        _c_date = _pick(["date", "transaction_date",
                         "posted_date", "trans_date"])
        _c_desc = _pick(["description", "desc", "details",
                         "narration", "particulars", "memo"])
        _c_vendor = _pick(["vendor", "party", "name", "payee"])
        _c_amt = _pick(["amount", "charge", "charges", "debit"])
        _c_type = _pick(["type", "kind", "transaction_type"])
        if _c_date is None or _c_amt is None or (
                _c_desc is None and _c_vendor is None):
            raise ValueError(
                "This file needs date, description and "
                "amount columns.")
        _recs = []
        for _, _row in _df.iterrows():
            _desc = (_row.get(_c_desc)
                     if _c_desc else None)
            _vend = (_row.get(_c_vendor)
                     if _c_vendor else None)
            _desc_t = "" if _desc is None else str(_desc).strip()
            if _desc_t.lower() == "nan":
                _desc_t = ""
            _vend_t = "" if _vend is None else str(_vend).strip()
            if _vend_t.lower() == "nan":
                _vend_t = ""
            _type_t = ""
            if _c_type:
                _tv = _row.get(_c_type)
                if _tv is not None and str(_tv).lower() != "nan":
                    _type_t = str(_tv).strip()
            _amt = _card_norm_amt(_row.get(_c_amt), _type_t)
            if _amt is None:
                continue
            _d = _card_pd.to_datetime(
                _row.get(_c_date), errors="coerce")
            if _card_pd.isna(_d):
                continue
            _recs.append({
                "date": _d.strftime("%Y-%m-%d"),
                "description": _desc_t or _vend_t,
                "vendor": _vend_t or _desc_t,
                "amount": _amt,
                "type": _type_t,
            })
        return _recs


    def _card_load(_uploaded, _tag, _is_statement):
        """One upload -> (records, opening, closing).
        Balances only exist on statement CSVs; PDF and
        photo statements carry none, so their tie-out is
        reported unavailable rather than guessed."""
        _ext = _uploaded.name.rsplit(".", 1)[-1].lower()
        if _ext == "csv":
            _df = _card_pd.read_csv(
                _card_io.BytesIO(_uploaded.getvalue()))
            _opening, _closing = None, None
            if _is_statement:
                _raw = _df.copy()
                _raw.columns = [str(c).strip().lower()
                                for c in _raw.columns]
                _opening, _closing = _card_balances(
                    _raw.to_dict("records"))
            return _card_frame_records(_df), _opening, _closing
        if _ext == "pdf":
            _frame = _cached_extract(
                _tag, _uploaded.getvalue(), _card_pdf_extract)
        else:
            _frame = _cached_extract(
                _tag, _uploaded.getvalue(), _card_photo_extract)
        return _card_frame_records(_frame), None, None


    def _card_cached(_uploaded, _tag, _state_key, _is_statement):
        """Load an upload once per file content this
        session (the Bank Reconciliation pattern)."""
        if _uploaded is None:
            return None
        _fid = (_uploaded.name + ":"
                + _card_hl.md5(_uploaded.getvalue()).hexdigest())
        _cached = _card_st.session_state.get(_state_key)
        if not _cached or _cached.get("id") != _fid:
            try:
                _recs, _op, _cl = _card_load(
                    _uploaded, _tag, _is_statement)
                _card_st.session_state[_state_key] = {
                    "id": _fid, "records": _recs,
                    "opening": _op, "closing": _cl,
                }
            except Exception as _exc:
                _card_st.session_state[_state_key] = {
                    "id": _fid, "records": None,
                    "opening": None, "closing": None,
                }
                _card_st.error(
                    "Could not read this file: " + str(_exc))
        return _card_st.session_state.get(_state_key)


    _card_st.divider()
    _card_st.header("Credit Card Reconciliation")
    _card_st.caption(
        "Upload the card statement (CSV, PDF or a photo of it) "
        "and the books side - the expense records from your GL "
        "or an expenses CSV (date, description, amount). The "
        "tool matches charges to book records and card "
        "payments to the payments recorded in the books, flags "
        "statement charges with no book record as possible "
        "unrecorded charges, and re-adds the statement "
        "balance when the file carries opening/closing "
        "balances. It never posts or creates anything."
    )

    _card_stmt_file = _card_st.file_uploader(
        "Card statement (CSV, PDF or photo)",
        type=["csv", "pdf", "png", "jpg", "jpeg"],
        key="card_stmt_file",
    )
    _card_books_file = _card_st.file_uploader(
        "Books - expense records (CSV, PDF or photo)",
        type=["csv", "pdf", "png", "jpg", "jpeg"],
        key="card_books_file",
    )

    _card_stmt_data = _card_cached(
        _card_stmt_file, "card_stmt", "card_stmt", True)
    if _card_stmt_data and _card_stmt_data.get("records") is not None:
        _card_recs = _card_stmt_data["records"]
        _card_st.caption(
            "Statement read: " + str(len(_card_recs)) + " lines.")
        if _card_recs:
            _v67_preview_table(_card_pd.DataFrame(_card_recs)[
                ["date", "description", "amount"]])
        if _card_stmt_data.get("opening") is not None and \
                _card_stmt_data.get("closing") is not None:
            _card_st.caption(
                "Balances found on the statement file - "
                "opening " + str(_card_stmt_data["opening"])
                + ", closing " + str(_card_stmt_data["closing"])
                + ". The tie-out below re-adds them.")
        else:
            _card_st.caption(
                "No opening/closing balances on this "
                "statement file, so the balance tie-out "
                "cannot be checked - the line matching "
                "still stands.")
    _card_books_data = _card_cached(
        _card_books_file, "card_books", "card_books", False)
    if _card_books_data and _card_books_data.get("records") is not None:
        _card_brecs = _card_books_data["records"]
        _card_st.caption(
            "Books read: " + str(len(_card_brecs)) + " records.")
        if _card_brecs:
            _v67_preview_table(_card_pd.DataFrame(_card_brecs)[
                ["date", "description", "amount"]])

    if _card_st.button("Run credit card reconciliation",
                       key="card_run"):
        if not _card_stmt_data or \
                _card_stmt_data.get("records") is None or \
                not _card_books_data or \
                _card_books_data.get("records") is None:
            _card_st.error(
                "Please upload both files first - the card "
                "statement and the books records.")
        else:
            try:
                _card_res = _card_match(
                    _card_stmt_data["records"],
                    _card_books_data["records"])
                _card_tie = _card_tie_out(
                    _card_stmt_data["records"],
                    _card_stmt_data.get("opening"),
                    _card_stmt_data.get("closing"))
                _card_st.session_state["card_result"] = {
                    "pairs": _card_res["pairs"],
                    "statement_unmatched":
                        _card_res["statement_unmatched"],
                    "book_unmatched": _card_res["book_unmatched"],
                    "tie_out": _card_tie,
                    "statement": _card_stmt_data["records"],
                    "books": _card_books_data["records"],
                }
            except Exception as _card_exc:
                _card_st.error(
                    "Credit card run failed: " + str(_card_exc))

    if "card_result" in _card_st.session_state:
        _card_r = _card_st.session_state["card_result"]
        _card_pairs = _card_r["pairs"]
        _card_su = _card_r["statement_unmatched"]
        _card_bu = _card_r["book_unmatched"]
        _card_charges = [
            _s for _s in _card_r["statement"]
            if (_s.get("amount") or 0) > 0]
        _card_c1, _card_c2, _card_c3, _card_c4 = \
            _card_st.columns(4)
        _card_c1.metric("Statement lines",
                        len(_card_r["statement"]))
        _card_c2.metric(
            "Charges total",
            round(float(sum(
                _s["amount"] for _s in _card_charges)), 2))
        _card_c3.metric("Matched pairs", len(_card_pairs))
        _card_c4.metric(
            "Statement lines with no match", len(_card_su))
        _card_pair_rows = []
        for _p in _card_pairs:
            _card_pair_rows.append({
                "kind": _p["kind"],
                "statement date": _p["statement"].get("date"),
                "statement description":
                    _p["statement"].get("description"),
                "statement amount": _p["statement"].get("amount"),
                "book date": _p["book"].get("date"),
                "book description": _p["book"].get("description"),
                "book amount": _p["book"].get("amount"),
            })
        if _v65_toggle(
                "v65_card_tables",
                "Show the matching tables",
                "Hide the matching tables"):
            _card_st.subheader("Matched pairs")
            if _card_pair_rows:
                _card_st.dataframe(
                    _card_pd.DataFrame(_card_pair_rows))
            else:
                _card_st.caption("No pairs matched yet.")
            _card_st.subheader(
                "Statement lines with no book record")
            _card_su_charges = [
                _s for _s in _card_su if (_s.get("amount") or 0) > 0]
            if _card_su_charges:
                _card_st.warning(
                    str(len(_card_su_charges)) + " statement "
                    "charge(s) have no book record - possible "
                    "unrecorded charges. They are flagged "
                    "only; nothing was created for them.")
                _card_st.dataframe(_card_pd.DataFrame(
                    _card_su_charges)[
                        ["date", "description", "amount"]])
            _card_su_other = [
                _s for _s in _card_su if (_s.get("amount") or 0) <= 0]
            if _card_su_other:
                _card_st.caption(
                    str(len(_card_su_other)) + " payment/credit "
                    "line(s) also matched nothing in the books:")
                _card_st.dataframe(_card_pd.DataFrame(
                    _card_su_other)[
                        ["date", "description", "amount"]])
            if not _card_su:
                _card_st.success(
                    "Every statement line matched a book record.")
            _card_st.subheader("Book records with no statement line")
            if _card_bu:
                _card_st.dataframe(_card_pd.DataFrame(_card_bu)[
                    ["date", "description", "amount"]])
                _card_st.caption(
                    "Worth a look - a book record the statement "
                    "does not show can be a duplicate entry, a "
                    "personal charge, or a charge on a "
                    "different card.")
            else:
                _card_st.success(
                    "Every book record appears on the statement.")

        _card_st.subheader("Statement balance tie-out")
        _card_tie = _card_r["tie_out"]
        if _card_tie.get("available"):
            _card_t1, _card_t2, _card_t3 = _card_st.columns(3)
            _card_t1.metric("Opening balance",
                            _card_tie["opening"])
            _card_t2.metric("Computed closing",
                            _card_tie["closing_computed"])
            _card_t3.metric("Statement closing",
                            _card_tie["closing_stated"])
            if _card_tie.get("ok"):
                _card_st.success(
                    "Tie-out checks: opening + charges - "
                    "payments = the closing balance, to "
                    "the cent.")
            else:
                _card_st.error(
                    "Tie-out is off by "
                    + str(abs(_card_tie["difference"]))
                    + " - the statement lines do not add "
                    "up to the closing balance. A line may "
                    "be missing or misread.")
        else:
            _card_st.caption(
                "This statement file does not carry "
                "opening/closing balances, so the balance "
                "tie-out cannot be checked. Add "
                "opening_balance and closing_balance "
                "columns to the CSV to enable it - the "
                "matching above still stands.")

        _card_dl_rows = []
        for _p in _card_pairs:
            _card_dl_rows.append({
                "section": "matched",
                "kind": _p["kind"],
                "date": _p["statement"].get("date"),
                "description": _p["statement"].get("description"),
                "amount": _p["statement"].get("amount"),
                "pair date": _p["book"].get("date"),
                "pair description": _p["book"].get("description"),
                "pair amount": _p["book"].get("amount"),
            })
        for _s in _card_su:
            _card_dl_rows.append({
                "section": "statement_only",
                "kind": ("charge" if (_s.get("amount") or 0) > 0
                         else "payment"),
                "date": _s.get("date"),
                "description": _s.get("description"),
                "amount": _s.get("amount"),
                "pair date": "", "pair description": "",
                "pair amount": "",
            })
        for _b in _card_bu:
            _card_dl_rows.append({
                "section": "books_only",
                "kind": "",
                "date": _b.get("date"),
                "description": _b.get("description"),
                "amount": _b.get("amount"),
                "pair date": "", "pair description": "",
                "pair amount": "",
            })
        _card_st.download_button(
            "Download reconciliation results (CSV)",
            data=_card_pd.DataFrame(_card_dl_rows).to_csv(
                index=False).encode("utf-8"),
            file_name="card_reconciliation.csv",
            key="card_download",
        )

        # --- v59: Reviewer Agent - credit card review ---
        _card_st.divider()
        _card_st.subheader("Reviewer Agent")
        _card_st.caption(
            "A second pair of eyes. The Reviewer "
            "independently re-checks this reconciliation - "
            "every pair's two amounts agree, no statement "
            "line or book record serves in two pairs, and "
            "the statement tie-out re-adds when the file "
            "carried balances - and only flags problems. "
            "It changes nothing; you decide.")
        if _card_st.button("Review this page",
                           key="card_review_btn"):
            try:
                from src.reviewer import (
                    review_card_rec as _rev_card)
                _card_st.session_state[
                    "card_review_findings"] = _rev_card(
                        _card_pairs, _card_r["statement"],
                        _card_r["books"], _card_r["tie_out"])
            except Exception as _rev_exc:
                _card_st.error(
                    "Review failed: " + str(_rev_exc))
        if "card_review_findings" in _card_st.session_state:
            _rev_findings = _card_st.session_state[
                "card_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                _card_st.error(
                    "Reviewer found "
                    + str(len(_rev_problems)) + " problem(s):")
                for _f in _rev_problems:
                    _card_st.warning(_f["message"])
            else:
                _card_st.success(
                    "Reviewer: everything verified - every "
                    "pair and the tie-out re-checked, no "
                    "problems found.")
            for _f in _rev_notes:
                _card_st.info(_f["message"])

        # --- v59: Anomaly Radar - card statement scan ---
        _card_st.divider()
        _card_st.subheader("Anomaly Radar")
        _card_st.caption(
            "A third look, hunting patterns no single line "
            "shows: perfectly round amounts, weekend dates, "
            "amounts sitting just under an approval limit, "
            "a vendor suddenly charging far more than that "
            "vendor usually does, and a Benford's Law check "
            "on the first digits of the statement amounts. "
            "Every flag carries its evidence, its "
            "attention level, and why it matters. It only "
            "flags patterns - plenty will be innocent - "
            "and it changes nothing; you decide what "
            "they mean.")
        if _card_st.button("Run anomaly radar",
                           key="card_radar_btn"):
            try:
                from src.anomalies import (
                    scan_transactions as _radar_scan,
                    run_summary as _radar_summary)
                from datetime import datetime as _radar_now
                _radar_records = []
                for _cs in _card_r["statement"]:
                    _radar_records.append({
                        "date": _cs.get("date"),
                        "vendor": _cs.get("description"),
                        "amount": _cs.get("amount"),
                    })
                _card_st.session_state[
                    "card_radar_findings"] = _radar_scan(
                        _radar_records)
                _radar_entry = _radar_summary(
                    "Credit Card Reconciliation",
                    _card_st.session_state[
                        "card_radar_findings"],
                    _radar_now.now().strftime("%Y-%m-%d %H:%M"))
                if "radar_run_log" in _card_st.session_state:
                    _card_st.session_state[
                        "radar_run_log"].append(_radar_entry)
                else:
                    _card_st.session_state["radar_run_log"] = [
                        _radar_entry]
            except Exception as _radar_exc:
                _card_st.error(
                    "Anomaly radar failed: " + str(_radar_exc))
        if "card_radar_findings" in _card_st.session_state and _v65_toggle(
                "v65_card_radar",
                "Show the anomaly radar findings",
                "Hide the anomaly radar findings"):
            try:
                from src.anomalies import (
                    finding_key as _radar_key,
                    open_problems as _radar_open,
                    findings_to_csv as _radar_csv)
                _radar_findings = _card_st.session_state[
                    "card_radar_findings"]
                if ("card_radar_reviewed"
                        not in _card_st.session_state):
                    _card_st.session_state[
                        "card_radar_reviewed"] = {}
                _radar_reviewed = _card_st.session_state[
                    "card_radar_reviewed"]
                _radar_problems = [
                    _f for _f in _radar_findings
                    if _f.get("level") == "problem"]
                _radar_notes = [
                    _f for _f in _radar_findings
                    if _f.get("level") != "problem"]
                if _radar_problems:
                    _card_st.error(
                        "Anomaly radar found "
                        + str(len(_radar_problems))
                        + " problem(s) - highest attention "
                        "first:")
                    for _f in _radar_problems:
                        _k = _radar_key(_f)
                        _card_st.warning(
                            "**" + str(_f.get("attention", ""))
                            + " attention** - " + _f["message"])
                        _card_st.caption(
                            "Evidence: "
                            + str(_f.get("evidence", "")))
                        _card_st.caption(
                            "Why this matters: "
                            + str(_f.get("why", "")))
                        _was_rev = _k in _radar_reviewed
                        _chk = _card_st.checkbox(
                            "Reviewed - I have checked "
                            "this flag",
                            key="card_rev_" + _k,
                            value=_was_rev)
                        if _chk:
                            _rsn = _card_st.text_input(
                                "Reason / what you found "
                                "(optional)",
                                key="card_rsn_" + _k,
                                value=_radar_reviewed.get(
                                    _k, {}).get("reason", ""))
                            _radar_reviewed[_k] = {
                                "reason": _rsn}
                        elif _was_rev:
                            del _radar_reviewed[_k]
                    _open_n = _radar_open(
                        _radar_findings, set(_radar_reviewed))
                    if _open_n:
                        _card_st.warning(
                            str(_open_n) + " anomaly problem "
                            "flag(s) above are still "
                            "unreviewed.")
                    else:
                        _card_st.success(
                            "Every anomaly problem flag "
                            "above has been reviewed.")
                else:
                    _card_st.success(
                        "Anomaly radar: no problem "
                        "patterns found on this statement.")
                for _f in _radar_notes:
                    _card_st.info(_f["message"])
                    _card_st.caption(
                        "Evidence: "
                        + str(_f.get("evidence", ""))
                        + "  Why this matters: "
                        + str(_f.get("why", "")))
                if _radar_findings:
                    _card_st.download_button(
                        "Download findings CSV (audit "
                        "artifact)",
                        data=_radar_csv(
                            _radar_findings,
                            set(_radar_reviewed)),
                        file_name="anomaly_findings.csv",
                        mime="text/csv", key="card_radar_csv")
                if "radar_run_log" in _card_st.session_state:
                    _rlog = _card_st.session_state[
                        "radar_run_log"]
                else:
                    _rlog = []
                if _rlog:
                    _last = _rlog[-1]
                    _card_st.caption(
                        "Radar run log: " + str(len(_rlog))
                        + " run(s) this session. Latest: "
                        + str(_last.get("timestamp", ""))
                        + " on " + str(_last.get("page", ""))
                        + " - "
                        + str(_last.get("problems", 0))
                        + " problem(s), "
                        + str(_last.get("notes", 0))
                        + " note(s).")
            except Exception as _radar_exc:
                _card_st.error(
                    "Anomaly radar display failed: "
                    + str(_radar_exc))

elif _page == "Receipt Reader":
    _rcpt_stmt = st.session_state.get("stmt_result") or {}
    _rcpt_stmt_frame = _rcpt_stmt.get("frame")
    if _rcpt_stmt_frame is not None and len(_rcpt_stmt_frame) > 0:
        st.caption(
            "Bank statement loaded: " + str(len(_rcpt_stmt_frame))
            + " bank lines from the Bank Reconciliation page "
            "\u2014 receipt pairing below uses them.")
    else:
        st.caption(
            "No bank statement loaded yet \u2014 import one on the "
            "Bank Reconciliation page and receipt pairing will "
            "use its bank lines.")
    # --- Receipt reader (v1.9 step 1: read + review) ---
    # Upload photos or PDFs of receipts (several at once): Claude
    # vision reads the vendor, date, total, tax and a short
    # description of each one into a multi-row review table. The accountant checks and corrects every field
    # before anything is done with it - AI drafts, the accountant
    # decides. Pairing the receipt with its bank line is the NEXT
    # step; nothing is matched, posted or saved here.
    import pandas as _rcpt_pd
    import streamlit as _rcpt_st

    from src.receipt_import import extract_receipt as _rcpt_extract

    _rcpt_st.divider()
    _rcpt_st.header("Receipt reader")
    _rcpt_st.caption(
        "Upload photos or PDFs of your receipts - you can add "
        "several at once - and the tool reads out the vendor, date, "
        "total and tax for each one. Check every field in the "
        "review table below and fix anything the reader got wrong - "
        "nothing is saved, matched or posted."
    )

    _rcpt_file = _rcpt_st.file_uploader(
        "Receipts (photos or PDFs - you can add several at once)",
        type=["png", "jpg", "jpeg", "pdf"],
        key="rcpt_file",
        accept_multiple_files=True,
    )

    if _rcpt_file:
        _rcpt_files = list(_rcpt_file)
        _rcpt_id = "|".join(
            _f.name + ":" + str(_f.size) for _f in _rcpt_files)
        if _rcpt_st.button("Read these receipts", key="rcpt_read"):
            _rcpt_frames = []
            _rcpt_errors = []
            for _f in _rcpt_files:
                _one_frame, _one_error = _cached_extract(
                    "rcpt", _f.getvalue(), _rcpt_extract)
                if _one_error:
                    _rcpt_errors.append(
                        str(_f.name) + ": " + str(_one_error))
                elif _one_frame is not None and len(_one_frame) > 0:
                    _rcpt_frames.append(_one_frame)
                else:
                    _rcpt_errors.append(
                        str(_f.name) + ": nothing could be read")
            if _rcpt_frames:
                _rcpt_frame = _rcpt_pd.concat(
                    _rcpt_frames, ignore_index=True)
                _rcpt_error = None
            else:
                _rcpt_frame = None
                _rcpt_error = (
                    _rcpt_errors[0] if _rcpt_errors
                    else "nothing could be read")
            _rcpt_st.session_state["rcpt_result"] = {
                "id": _rcpt_id, "frame": _rcpt_frame,
                "error": _rcpt_error, "errors": _rcpt_errors,
            }
        _rcpt_r = _rcpt_st.session_state.get("rcpt_result") or {}
        if _rcpt_r.get("id") == _rcpt_id:
            if _rcpt_r.get("error"):
                _rcpt_st.error(
                    "Could not read this receipt: " + str(_rcpt_r["error"]))
            elif _rcpt_r.get("frame") is not None:
                _rcpt_f = _rcpt_r["frame"]
                _rcpt_st.subheader(
                    "Review - check every field against the receipt")
                _rcpt_unsure_n = 0
                if len(_rcpt_f) > 0 and \
                        "confidence" in _rcpt_f.columns:
                    _rcpt_unsure_n = int((
                        _rcpt_f["confidence"].astype(str) == "unsure"
                    ).sum())
                if _rcpt_unsure_n > 0:
                    _rcpt_st.warning(
                        "The reader was UNSURE about "
                        + str(_rcpt_unsure_n)
                        + " of these receipts - check every field "
                        "against the paper receipts first."
                    )
                _rcpt_errs = _rcpt_r.get("errors") or []
                if _rcpt_errs:
                    _rcpt_st.warning(
                        "Could not read " + str(len(_rcpt_errs))
                        + " file(s): " + "; ".join(
                            str(_e) for _e in _rcpt_errs)
                    )
                _rcpt_st.data_editor(
                    _rcpt_f,
                    key="rcpt_editor",
                    num_rows="fixed",
                    disabled=["confidence"],
                )
                _rcpt_st.caption(
                    "Checked the rows? Those checked rows are the "
                    "drafts. Pairing each receipt with its bank line "
                    "comes in the next step - nothing is posted from "
                    "here."
                )


    # --- Receipt pairing (v2.0 step 2: receipt -> bank line) ---
    # Once a receipt has been read and reviewed above, suggest the
    # bank lines it most likely belongs to (src/receipt_match.py
    # scores amount, date and vendor name) and let the accountant
    # pick one and confirm. AI drafts, the accountant decides: a
    # pairing is recorded only when "Confirm pairing" is pressed,
    # and nothing is posted anywhere. Bank lines come from the
    # statement imported in the "Import a bank statement" section
    # in session_state["stmt_result"] - that top section is the
    # only place a bank file is uploaded, so nobody has to wonder
    # which upload box to use.
    import pandas as _pair_pd
    import streamlit as _pair_st

    from src.receipt_match import find_matches as _pair_find


    _pair_r = _pair_st.session_state.get("rcpt_result") or {}
    _pair_frame = _pair_r.get("frame")
    if _pair_frame is not None and len(_pair_frame) > 0 \
            and not _pair_r.get("error"):
        _pair_st.subheader("Pair your receipts with their bank lines")
        _pair_st.caption(
            "The suggestions below are drafts - check the reason on "
            "each one, pick the bank line each receipt belongs to, "
            "and confirm it. Nothing is paired until you do."
        )
        _pair_bank = None
        _pair_stmt = _pair_st.session_state.get("stmt_result") or {}
        _pair_stmt_frame = _pair_stmt.get("frame")
        if _pair_stmt_frame is not None and len(_pair_stmt_frame) > 0:
            _pair_bank = _pair_stmt_frame
            _pair_st.caption(
                "Using the bank lines from the statement you imported "
                "on the Bank Reconciliation page."
            )
        else:
            _pair_st.info(
                "First import your bank statement in the 'Import a "
                "bank statement' page (Bank Reconciliation, in the sidebar) \u2014 pairing uses those "
                "bank lines, so there is only one place to upload "
                "your bank file."
            )
        if _pair_bank is not None and _v65_toggle(
                "v65_rcpt_pairing",
                "Show the pairing section",
                "Hide the pairing section"):
            _pair_n = len(_pair_frame)
            _pair_existing = (
                _pair_st.session_state.get("rcpt_pairings") or [])
            _pair_done_keys = set()
            for _pair_rec in _pair_existing:
                try:
                    _pair_done_keys.add((
                        str(_pair_rec.get("vendor")),
                        str(_pair_rec.get("receipt_date")),
                        float(_pair_rec.get("receipt_total")),
                    ))
                except (TypeError, ValueError):
                    continue
            _pair_first_open = None
            for _pair_j in range(_pair_n):
                _pair_key_j = (
                    str(_pair_frame.iloc[_pair_j]["vendor"]),
                    str(_pair_frame.iloc[_pair_j]["date"]),
                    float(_pair_frame.iloc[_pair_j]["total"]),
                )
                if _pair_key_j not in _pair_done_keys:
                    _pair_first_open = _pair_j
                    break
            for _pair_i in range(_pair_n):
                _pair_row = _pair_frame.iloc[_pair_i]
                _pair_key = (
                    str(_pair_row["vendor"]),
                    str(_pair_row["date"]),
                    float(_pair_row["total"]),
                )
                _pair_title = (
                    "Receipt " + str(_pair_i + 1) + " of "
                    + str(_pair_n) + ": " + str(_pair_row["vendor"])
                    + " - " + str(_pair_row["date"]) + " - $"
                    + f"{float(_pair_row['total']):,.2f}"
                    + (" - Paired \u2713"
                       if _pair_key in _pair_done_keys
                       else " - Not paired yet")
                )
                _pair_exp = _pair_st.expander(
                    _pair_title,
                    expanded=(_pair_i == _pair_first_open),
                )
                with _pair_exp:
                    _pair_cands = _pair_candidates(
                        "rcpt", _pair_row, _pair_bank, _pair_find)
                    if len(_pair_cands) == 0:
                        _pair_st.info(
                            "No likely bank lines found for this "
                            "receipt. The payment may not have "
                            "reached the bank yet, or it may be "
                            "inside a combined bank line - it can "
                            "be paired later when the line appears."
                        )
                        continue

                    def _pair_label(_pos, _cands=_pair_cands):
                        _c = _cands[
                            _cands["bank_row"] == _pos].iloc[0]
                        return (
                            str(_c["label"]) + " - " + str(_c["date"])
                            + " " + str(_c["description"]) + " $"
                            + f"{float(_c['amount']):,.2f}"
                            + " (" + str(_c["reason"]) + ")"
                        )

                    _pair_pick = _pair_st.radio(
                        "Which bank line is this receipt for?",
                        _pair_cands["bank_row"].tolist(),
                        format_func=_pair_label,
                        key=f"pair_pick_{_pair_i}",
                    )
                    if _pair_st.button(
                            "Confirm pairing",
                            key=f"pair_confirm_{_pair_i}"):
                        _pair_bank_line = _pair_bank.reset_index(
                            drop=True).iloc[int(_pair_pick)]
                        _pair_record = {
                            "vendor": str(_pair_row["vendor"]),
                            "receipt_date": str(_pair_row["date"]),
                            "receipt_total": float(_pair_row["total"]),
                            "receipt_tax": float(_pair_row["tax"]),
                            "bank_date": str(_pair_bank_line["date"]),
                            "bank_description": str(
                                _pair_bank_line["description"]),
                            "bank_amount": float(
                                _pair_bank_line["amount"]),
                            "status": "Paired",
                        }
                        _pair_st.session_state.setdefault(
                            "rcpt_pairings", []).append(_pair_record)
                        _pair_st.success(
                            "Paired: " + _pair_record["vendor"] + " $"
                            + f"{_pair_record['receipt_total']:,.2f}"
                            + " -> " + _pair_record["bank_date"] + " "
                            + _pair_record["bank_description"] + " $"
                            + f"{_pair_record['bank_amount']:,.2f}"
                            + ". Recorded below - nothing has been "
                            "posted."
                        )
        _pair_done = _pair_st.session_state.get("rcpt_pairings") or []
        if _pair_done:
            _pair_done_f = _pair_pd.DataFrame(_pair_done)
            _pair_st.subheader("Pairings you have confirmed")
            _pair_st.dataframe(_pair_done_f, hide_index=True)
            _pair_st.download_button(
                "Download pairings as CSV",
                data=_pair_done_f.to_csv(index=False).encode("utf-8"),
                file_name="receipt_pairings.csv",
                key="pair_download",
            )

        # --- v55: Reviewer Agent - receipt pairing review ---
        _pair_st.divider()
        _pair_st.subheader("Reviewer Agent")
        _pair_st.caption(
            "A second pair of eyes. The Reviewer independently "
            "re-checks every pairing you confirmed above - "
            "each receipt total against the bank line it was "
            "paired with - and only flags problems. It "
            "changes nothing; you decide.")
        _rcpt_pairs_now = (
            _pair_st.session_state.get("rcpt_pairings") or [])
        if not _rcpt_pairs_now:
            _pair_st.caption(
                "Confirm at least one pairing above first - "
                "the Reviewer checks confirmed pairings.")
        elif _pair_st.button(
                "Review this page", key="rcpt_review_btn"):
            try:
                from src.reviewer import (
                    review_pairings as _rev_pairings)
                _rev_pairs_in = [{
                    "ref": (str(_p.get("vendor") or "Receipt")
                            + " " + str(
                                _p.get("receipt_date") or "")),
                    "doc_amount": _p.get("receipt_total"),
                    "bank_amount": (
                        abs(float(_p["bank_amount"]))
                        if _p.get("bank_amount") is not None
                        else None),
                } for _p in _rcpt_pairs_now]
                _pair_st.session_state[
                    "rcpt_review_findings"] = _rev_pairings(
                        _rev_pairs_in)
            except Exception as _rev_exc:
                _pair_st.error("Review failed: " + str(_rev_exc))
        if "rcpt_review_findings" in _pair_st.session_state:
            _rev_findings = _pair_st.session_state[
                "rcpt_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                _pair_st.error(
                    "Reviewer found " + str(len(_rev_problems))
                    + " problem(s):")
                for _f in _rev_problems:
                    _pair_st.warning(_f["message"])
            else:
                _pair_st.success(
                    "Reviewer: everything verified - every "
                    "confirmed pairing re-checked, no problems "
                    "found.")
            for _f in _rev_notes:
                _pair_st.info(_f["message"])

elif _page == "Invoice Reader":
    _inv_stmt = st.session_state.get("stmt_result") or {}
    _inv_stmt_frame = _inv_stmt.get("frame")
    if _inv_stmt_frame is not None and len(_inv_stmt_frame) > 0:
        st.caption(
            "Bank statement loaded: " + str(len(_inv_stmt_frame))
            + " bank lines from the Bank Reconciliation page "
            "\u2014 invoice pairing below uses them.")
    else:
        st.caption(
            "No bank statement loaded yet \u2014 import one on the "
            "Bank Reconciliation page and invoice pairing will "
            "use its bank lines.")
    # --- Invoice reader (v2.4 step 1: read + review) ---
    # Upload photos or PDFs of supplier invoices (several at
    # once): Claude vision reads the vendor, invoice number,
    # date, due date, total, tax and a short description of each
    # one into a multi-row review table. The accountant checks
    # and corrects every field before anything is done with it -
    # AI drafts, the accountant decides. Matching an invoice to
    # a payment or a bank line is a LATER step; nothing is
    # matched, posted or saved here.
    import pandas as _inv_pd
    import streamlit as _inv_st

    from src.invoice_import import extract_invoice as _inv_extract

    _inv_st.divider()
    _inv_st.header("Invoice reader")
    _inv_st.caption(
        "Upload photos or PDFs of your supplier invoices - you "
        "can add several at once - and the tool reads out the "
        "vendor, invoice number, date, due date, total and tax "
        "for each one. Check every field in the review table "
        "below and fix anything the reader got wrong - nothing "
        "is saved, matched or posted."
    )

    _inv_file = _inv_st.file_uploader(
        "Invoices (photos or PDFs - you can add several at once)",
        type=["png", "jpg", "jpeg", "pdf"],
        key="inv_file",
        accept_multiple_files=True,
    )

    if _inv_file:
        _inv_files = list(_inv_file)
        _inv_id = "|".join(
            _f.name + ":" + str(_f.size) for _f in _inv_files)
        if _inv_st.button("Read these invoices", key="inv_read"):
            _inv_frames = []
            _inv_errors = []
            for _f in _inv_files:
                _one_frame, _one_error = _cached_extract(
                    "inv", _f.getvalue(), _inv_extract)
                if _one_error:
                    _inv_errors.append(
                        str(_f.name) + ": " + str(_one_error))
                elif _one_frame is not None and len(_one_frame) > 0:
                    _inv_frames.append(_one_frame)
                else:
                    _inv_errors.append(
                        str(_f.name) + ": nothing could be read")
            if _inv_frames:
                _inv_frame = _inv_pd.concat(
                    _inv_frames, ignore_index=True)
                _inv_error = None
            else:
                _inv_frame = None
                _inv_error = (
                    _inv_errors[0] if _inv_errors
                    else "nothing could be read")
            _inv_st.session_state["inv_result"] = {
                "id": _inv_id, "frame": _inv_frame,
                "error": _inv_error, "errors": _inv_errors,
            }
        _inv_r = _inv_st.session_state.get("inv_result") or {}
        if _inv_r.get("id") == _inv_id:
            if _inv_r.get("error"):
                _inv_st.error(
                    "Could not read this invoice: " + str(_inv_r["error"]))
            elif _inv_r.get("frame") is not None:
                _inv_f = _inv_r["frame"]
                _inv_st.subheader(
                    "Review - check every field against the invoice")
                _inv_unsure_n = 0
                if len(_inv_f) > 0 and \
                        "confidence" in _inv_f.columns:
                    _inv_unsure_n = int((
                        _inv_f["confidence"].astype(str) == "unsure"
                    ).sum())
                if _inv_unsure_n > 0:
                    _inv_st.warning(
                        "The reader was UNSURE about "
                        + str(_inv_unsure_n)
                        + " of these invoices - check every field "
                        "against the paper invoices first."
                    )
                _inv_errs = _inv_r.get("errors") or []
                if _inv_errs:
                    _inv_st.warning(
                        "Could not read " + str(len(_inv_errs))
                        + " file(s): " + "; ".join(
                            str(_e) for _e in _inv_errs)
                    )
                _inv_st.data_editor(
                    _inv_f,
                    key="inv_editor",
                    num_rows="fixed",
                    disabled=["confidence"],
                )
                _inv_st.caption(
                    "AI drafts - you review and decide; nothing "
                    "is saved, matched or posted."
                )


    # --- Invoice pairing (v2.5 step 2: invoice -> bank line) ---
    # Once an invoice has been read and reviewed above, suggest
    # the bank lines it was most likely paid from
    # (src/invoice_match.py scores amount, invoice number,
    # vendor name and how soon after the invoice date the money
    # left) and let the accountant pick one and confirm. AI
    # drafts, the accountant decides: a pairing is recorded only
    # when "Confirm pairing" is pressed, and nothing is posted
    # anywhere. Bank lines come from the statement imported in
    # the "Import a bank statement" section in
    # session_state["stmt_result"] - that top section is the
    # only place a bank file is uploaded, so nobody has to
    # wonder which upload box to use (same rule as receipt
    # pairing).
    import pandas as _invpair_pd
    import streamlit as _invpair_st

    from src.invoice_match import find_matches as _invpair_find


    _invpair_r = _invpair_st.session_state.get("inv_result") or {}
    _invpair_frame = _invpair_r.get("frame")
    if _invpair_frame is not None and len(_invpair_frame) > 0 \
            and not _invpair_r.get("error"):
        _invpair_st.subheader("Pair your invoices with their bank lines")
        _invpair_st.caption(
            "The suggestions below are drafts - check the reason "
            "on each one, pick the bank line each invoice was "
            "paid from, and confirm it. Nothing is paired until "
            "you do."
        )
        _invpair_bank = None
        _invpair_stmt = _invpair_st.session_state.get("stmt_result") or {}
        _invpair_stmt_frame = _invpair_stmt.get("frame")
        if _invpair_stmt_frame is not None and len(_invpair_stmt_frame) > 0:
            _invpair_bank = _invpair_stmt_frame
            _invpair_st.caption(
                "Using the bank lines from the statement you "
                "imported on the Bank Reconciliation page."
            )
        else:
            _invpair_st.info(
                "First import your bank statement in the 'Import a "
                "bank statement' page (Bank Reconciliation, in the sidebar) \u2014 pairing uses "
                "those bank lines, so there is only one place to "
                "upload your bank file."
            )
        if _invpair_bank is not None and _v65_toggle(
                "v65_inv_pairing",
                "Show the pairing section",
                "Hide the pairing section"):
            _invpair_n = len(_invpair_frame)
            _invpair_existing = (
                _invpair_st.session_state.get("inv_pairings") or [])
            _invpair_done_keys = set()
            for _invpair_rec in _invpair_existing:
                try:
                    _invpair_done_keys.add((
                        str(_invpair_rec.get("vendor")),
                        str(_invpair_rec.get("invoice_no")),
                        float(_invpair_rec.get("invoice_total")),
                    ))
                except (TypeError, ValueError):
                    continue
            _invpair_first_open = None
            for _invpair_j in range(_invpair_n):
                _invpair_key_j = (
                    str(_invpair_frame.iloc[_invpair_j]["vendor"]),
                    str(_invpair_frame.iloc[_invpair_j]["invoice_no"]),
                    float(_invpair_frame.iloc[_invpair_j]["total"]),
                )
                if _invpair_key_j not in _invpair_done_keys:
                    _invpair_first_open = _invpair_j
                    break
            for _invpair_i in range(_invpair_n):
                _invpair_row = _invpair_frame.iloc[_invpair_i]
                _invpair_key = (
                    str(_invpair_row["vendor"]),
                    str(_invpair_row["invoice_no"]),
                    float(_invpair_row["total"]),
                )
                _invpair_title = (
                    "Invoice " + str(_invpair_i + 1) + " of "
                    + str(_invpair_n) + ": "
                    + str(_invpair_row["vendor"])
                    + " - " + str(_invpair_row["invoice_no"])
                    + " - " + str(_invpair_row["date"]) + " - $"
                    + f"{float(_invpair_row['total']):,.2f}"
                    + (" - Paired \u2713"
                       if _invpair_key in _invpair_done_keys
                       else " - Not paired yet")
                )
                _invpair_exp = _invpair_st.expander(
                    _invpair_title,
                    expanded=(_invpair_i == _invpair_first_open),
                )
                with _invpair_exp:
                    _invpair_cands = _pair_candidates(
                        "inv", _invpair_row, _invpair_bank,
                        _invpair_find)
                    if len(_invpair_cands) == 0:
                        _invpair_st.info(
                            "No likely bank lines found for this "
                            "invoice. It may not have been paid "
                            "yet, or the payment may be inside a "
                            "combined bank line - it can be paired "
                            "later when the line appears."
                        )
                        continue

                    def _invpair_label(_pos, _cands=_invpair_cands):
                        _c = _cands[
                            _cands["bank_row"] == _pos].iloc[0]
                        return (
                            str(_c["label"]) + " - "
                            + str(_c["bank_date"])
                            + " " + str(_c["bank_description"]) + " $"
                            + f"{float(_c['bank_amount']):,.2f}"
                            + " (" + str(_c["reason"]) + ")"
                        )

                    _invpair_pick = _invpair_st.radio(
                        "Which bank line paid this invoice?",
                        _invpair_cands["bank_row"].tolist(),
                        format_func=_invpair_label,
                        key=f"inv_pair_pick_{_invpair_i}",
                    )
                    if _invpair_st.button(
                            "Confirm pairing",
                            key=f"inv_pair_confirm_{_invpair_i}"):
                        _invpair_bank_line = _invpair_bank.reset_index(
                            drop=True).iloc[int(_invpair_pick)]
                        _invpair_record = {
                            "vendor": str(_invpair_row["vendor"]),
                            "invoice_no": str(_invpair_row["invoice_no"]),
                            "invoice_date": str(_invpair_row["date"]),
                            "invoice_total": float(_invpair_row["total"]),
                            "invoice_tax": float(_invpair_row["tax"]),
                            "bank_date": str(
                                _invpair_bank_line["date"]),
                            "bank_description": str(
                                _invpair_bank_line["description"]),
                            "bank_amount": float(
                                _invpair_bank_line["amount"]),
                            "status": "Paired",
                        }
                        _invpair_st.session_state.setdefault(
                            "inv_pairings", []).append(_invpair_record)
                        _invpair_st.success(
                            "Paired: " + _invpair_record["vendor"]
                            + " " + _invpair_record["invoice_no"] + " $"
                            + f"{_invpair_record['invoice_total']:,.2f}"
                            + " -> " + _invpair_record["bank_date"]
                            + " " + _invpair_record["bank_description"]
                            + " $"
                            + f"{_invpair_record['bank_amount']:,.2f}"
                            + ". Recorded below - nothing has been "
                            "posted."
                        )
        _invpair_done = (
            _invpair_st.session_state.get("inv_pairings") or [])
        if _invpair_done:
            _invpair_done_f = _invpair_pd.DataFrame(_invpair_done)
            _invpair_st.subheader("Pairings you have confirmed")
            _invpair_st.dataframe(_invpair_done_f, hide_index=True)
            _invpair_st.download_button(
                "Download pairings as CSV",
                data=_invpair_done_f.to_csv(
                    index=False).encode("utf-8"),
                file_name="invoice_pairings.csv",
                key="inv_pair_download",
            )

        # --- v55: Reviewer Agent - invoice pairing review ---
        _invpair_st.divider()
        _invpair_st.subheader("Reviewer Agent")
        _invpair_st.caption(
            "A second pair of eyes. The Reviewer independently "
            "re-checks every pairing you confirmed above - "
            "each invoice total against the bank line that "
            "paid it - and only flags problems. It changes "
            "nothing; you decide.")
        _inv_pairs_now = (
            _invpair_st.session_state.get("inv_pairings") or [])
        if not _inv_pairs_now:
            _invpair_st.caption(
                "Confirm at least one pairing above first - "
                "the Reviewer checks confirmed pairings.")
        elif _invpair_st.button(
                "Review this page", key="inv_review_btn"):
            try:
                from src.reviewer import (
                    review_pairings as _rev_pairings)
                _rev_pairs_in = [{
                    "ref": (str(_p.get("vendor") or "Invoice")
                            + " " + str(
                                _p.get("invoice_no") or "")),
                    "doc_amount": _p.get("invoice_total"),
                    "bank_amount": (
                        abs(float(_p["bank_amount"]))
                        if _p.get("bank_amount") is not None
                        else None),
                } for _p in _inv_pairs_now]
                _invpair_st.session_state[
                    "inv_review_findings"] = _rev_pairings(
                        _rev_pairs_in)
            except Exception as _rev_exc:
                _invpair_st.error("Review failed: " + str(_rev_exc))
        if "inv_review_findings" in _invpair_st.session_state:
            _rev_findings = _invpair_st.session_state[
                "inv_review_findings"]
            _rev_problems = [
                _f for _f in _rev_findings
                if _f.get("level") == "problem"]
            _rev_notes = [
                _f for _f in _rev_findings
                if _f.get("level") != "problem"]
            if _rev_problems:
                _invpair_st.error(
                    "Reviewer found " + str(len(_rev_problems))
                    + " problem(s):")
                for _f in _rev_problems:
                    _invpair_st.warning(_f["message"])
            else:
                _invpair_st.success(
                    "Reviewer: everything verified - every "
                    "confirmed pairing re-checked, no problems "
                    "found.")
            for _f in _rev_notes:
                _invpair_st.info(_f["message"])

elif _page in ("Accounts Payable", "Accounts Receivable"):
    if st.session_state.get("_apar_page_seen") != _page:
        st.session_state["apar_side"] = _page
        st.session_state["_apar_page_seen"] = _page
    # --- v1.2 power-up 2: AP/AR reconciliation section (appended) ---
    # One combined tool: the AP/AR choice only changes the words on
    # screen (Vendor/Customer, Bill/Invoice). The engine is the same.
    # Results get their own Excel download (3 tabs), separate from
    # the month-end close pack.
    import io as _apar_io

    import pandas as _apar_pd
    import streamlit as _apar_st

    from src.ap_ar import reconcile_ap_ar as _apar_reconcile

    _apar_st.divider()
    _apar_st.header("AP/AR Reconciliation")
    _apar_st.caption(
        "Upload an invoices/bills file - CSV, PDF or a photo of the list (date, party, invoice_no, amount) "
        "and a payments file (date, party, reference, amount). "
        "The tool reports what is paid, what is still open, and which "
        "payments have no invoice. It never posts anything."
    )

    _apar_side = _apar_st.radio(
        "Which side are you reconciling?",
        ["Accounts Payable", "Accounts Receivable"],
        horizontal=True,
        key="apar_side",
    )
    if _apar_side == "Accounts Payable":
        _apar_party_word = "Vendor"
        _apar_doc_word = "Bill"
    else:
        _apar_party_word = "Customer"
        _apar_doc_word = "Invoice"

    _apar_inv_file = _apar_st.file_uploader(
        _apar_doc_word + "s file (CSV, PDF or photo)",
        type=["csv", "pdf", "png", "jpg", "jpeg"], key="apar_inv_file"
    )
    _apar_pay_file = _apar_st.file_uploader(
        "Payments file (CSV, PDF or photo)",
        type=["csv", "pdf", "png", "jpg", "jpeg"], key="apar_pay_file"
    )
    _top_preview(_apar_inv_file, "bills", "bills file")
    _top_preview(_apar_pay_file, "payments", "payments file")

    if _apar_st.button("Run AP/AR reconciliation", key="apar_run"):
        if _apar_inv_file is None or _apar_pay_file is None:
            _apar_st.error("Please upload both files first.")
        else:
            try:
                _apar_inv = _apar_pd.read_csv(
                    _apar_io.BytesIO(_top_bytes(_apar_inv_file, "bills"))
                )
                _apar_pay = _apar_pd.read_csv(
                    _apar_io.BytesIO(_top_bytes(_apar_pay_file, "payments"))
                )
                _apar_inv.columns = [str(c).strip().lower() for c in _apar_inv.columns]
                _apar_pay.columns = [str(c).strip().lower() for c in _apar_pay.columns]
                _apar_detail, _apar_open, _apar_unmatched = _apar_reconcile(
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
                _apar_buf = _apar_io.BytesIO()
                with _apar_pd.ExcelWriter(_apar_buf, engine="openpyxl") as _w:
                    _apar_detail.to_excel(_w, sheet_name="All Invoices", index=False)
                    _apar_open.to_excel(_w, sheet_name="Open Items", index=False)
                    _apar_unmatched.to_excel(
                        _w, sheet_name="Unmatched Payments", index=False
                    )
                _apar_st.session_state["apar_result"] = {
                    "detail": _apar_detail,
                    "open": _apar_open,
                    "unmatched": _apar_unmatched,
                    "xlsx": _apar_buf.getvalue(),
                    "dup_warnings": _apar_dup_warnings,
                    # v72: the raw frames ride along so
                    # Mira's check_for_duplicates tool
                    # can run the page's own duplicate
                    # checks (bills AND payments) from
                    # the session - the aggregated
                    # detail frame alone loses the
                    # individual payments.
                    "bills": _apar_inv.to_dict("records"),
                    "payments": _apar_pay.to_dict("records"),
                }
            except Exception as _apar_exc:
                _apar_st.error("AP/AR run failed: " + str(_apar_exc))

    if "apar_result" in _apar_st.session_state:
        _apar_r = _apar_st.session_state["apar_result"]
        _apar_d = _apar_r["detail"]
        _apar_o = _apar_r["open"]
        _apar_u = _apar_r["unmatched"]
        _apar_c1, _apar_c2, _apar_c3, _apar_c4 = _apar_st.columns(4)
        _apar_c1.metric(_apar_doc_word + "s", len(_apar_d))
        _apar_c2.metric(
            "Total amount",
            round(float(_apar_d["invoice_amount"].sum()), 2),
        )
        _apar_c3.metric(
            "Still open", round(float(_apar_o["remaining"].sum()), 2) if len(_apar_o) else 0.0
        )
        _apar_c4.metric("Payments with no " + _apar_doc_word.lower(), len(_apar_u))
        _apar_dups = _apar_r.get("dup_warnings") or []
        if _apar_dups:
            _apar_st.subheader("Duplicate-payment warnings")
            for _w in _apar_dups:
                _apar_st.warning(_w["message"])
            _apar_st.caption(
                "Warnings only - nothing was changed or blocked. "
                "If a pair is a genuine repeat payment, you can "
                "ignore its warning."
            )
        if _v65_toggle(
                "v65_apar_tables",
                "Show the reconciliation tables",
                "Hide the reconciliation tables"):
            _apar_st.subheader("All " + _apar_doc_word.lower() + "s — paid, partial, unpaid")
            _apar_st.dataframe(_apar_d)
            _apar_st.subheader("Open items — who still owes / is still owed")
            _apar_st.dataframe(_apar_o)
            _apar_st.subheader("Payments with no " + _apar_doc_word.lower())
            _apar_st.dataframe(_apar_u)
        _apar_st.download_button(
            "Download AP/AR reconciliation (Excel)",
            data=_apar_r["xlsx"],
            file_name="ap_ar_reconciliation.xlsx",
            key="apar_download",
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

        # --- v56: Anomaly Radar - AP/AR pattern scan ---
        _apar_st.divider()
        _apar_st.subheader("Anomaly Radar")
        _apar_st.caption(
            "A third look, hunting patterns no single row "
            "shows: perfectly round amounts, weekend dates, "
            "bills sitting just under an approval limit, a "
            "vendor suddenly charging far more than that "
            "vendor usually does, and a Benford's Law check "
            "on the first digits of every amount above. "
            "Every flag carries its evidence, its "
            "attention level, and why it matters. It only "
            "flags patterns - plenty will be innocent - "
            "and it changes nothing; you decide what "
            "they mean.")
        if _apar_st.button("Run anomaly radar",
                           key="apar_radar_btn"):
            try:
                from src.anomalies import (
                    scan_transactions as _radar_scan,
                    run_summary as _radar_summary)
                from datetime import datetime as _radar_now
                _radar_records = []
                for _ad in _apar_d.to_dict("records"):
                    _radar_records.append({
                        "date": _ad.get("date"),
                        "vendor": _ad.get("party"),
                        "amount": _ad.get("invoice_amount"),
                    })
                for _au in _apar_u.to_dict("records"):
                    _radar_records.append({
                        "date": _au.get("date"),
                        "vendor": _au.get("party"),
                        "amount": _au.get("amount"),
                    })
                _apar_st.session_state[
                    "apar_radar_findings"] = _radar_scan(
                        _radar_records)
                _radar_entry = _radar_summary(
                    "Accounts Payable / Receivable",
                    _apar_st.session_state[
                        "apar_radar_findings"],
                    _radar_now.now().strftime("%Y-%m-%d %H:%M"))
                if "radar_run_log" in _apar_st.session_state:
                    _apar_st.session_state[
                        "radar_run_log"].append(_radar_entry)
                else:
                    _apar_st.session_state["radar_run_log"] = [
                        _radar_entry]
            except Exception as _radar_exc:
                _apar_st.error(
                    "Anomaly radar failed: " + str(_radar_exc))
        if "apar_radar_findings" in _apar_st.session_state and _v65_toggle(
                "v65_apar_radar",
                "Show the anomaly radar findings",
                "Hide the anomaly radar findings"):
            try:
                from src.anomalies import (
                    finding_key as _radar_key,
                    open_problems as _radar_open,
                    findings_to_csv as _radar_csv)
                _radar_findings = _apar_st.session_state[
                    "apar_radar_findings"]
                if ("apar_radar_reviewed"
                        not in _apar_st.session_state):
                    _apar_st.session_state[
                        "apar_radar_reviewed"] = {}
                _radar_reviewed = _apar_st.session_state[
                    "apar_radar_reviewed"]
                _radar_problems = [
                    _f for _f in _radar_findings
                    if _f.get("level") == "problem"]
                _radar_notes = [
                    _f for _f in _radar_findings
                    if _f.get("level") != "problem"]
                if _radar_problems:
                    _apar_st.error(
                        "Anomaly radar found "
                        + str(len(_radar_problems))
                        + " problem(s) - highest attention "
                        "first:")
                    for _f in _radar_problems:
                        _k = _radar_key(_f)
                        _apar_st.warning(
                            "**" + str(_f.get("attention", ""))
                            + " attention** - " + _f["message"])
                        _apar_st.caption(
                            "Evidence: "
                            + str(_f.get("evidence", "")))
                        _apar_st.caption(
                            "Why this matters: "
                            + str(_f.get("why", "")))
                        _was_rev = _k in _radar_reviewed
                        _chk = _apar_st.checkbox(
                            "Reviewed - I have checked "
                            "this flag",
                            key="apar_rev_" + _k,
                            value=_was_rev)
                        if _chk:
                            _rsn = _apar_st.text_input(
                                "Reason / what you found "
                                "(optional)",
                                key="apar_rsn_" + _k,
                                value=_radar_reviewed.get(
                                    _k, {}).get("reason", ""))
                            _radar_reviewed[_k] = {
                                "reason": _rsn}
                        elif _was_rev:
                            del _radar_reviewed[_k]
                    _open_n = _radar_open(
                        _radar_findings, set(_radar_reviewed))
                    if _open_n:
                        _apar_st.warning(
                            str(_open_n) + " anomaly problem "
                            "flag(s) above are still "
                            "unreviewed.")
                    else:
                        _apar_st.success(
                            "Every anomaly problem flag "
                            "above has been reviewed.")
                else:
                    _apar_st.success(
                        "Anomaly radar: no problem "
                        "patterns found in this "
                        "reconciliation.")
                for _f in _radar_notes:
                    _apar_st.info(_f["message"])
                    _apar_st.caption(
                        "Evidence: "
                        + str(_f.get("evidence", ""))
                        + "  Why this matters: "
                        + str(_f.get("why", "")))
                if _radar_findings:
                    _apar_st.download_button(
                        "Download findings CSV (audit "
                        "artifact)",
                        data=_radar_csv(
                            _radar_findings,
                            set(_radar_reviewed)),
                        file_name="anomaly_findings.csv",
                        mime="text/csv", key="apar_radar_csv")
                if "radar_run_log" in _apar_st.session_state:
                    _rlog = _apar_st.session_state[
                        "radar_run_log"]
                else:
                    _rlog = []
                if _rlog:
                    _last = _rlog[-1]
                    _apar_st.caption(
                        "Radar run log: " + str(len(_rlog))
                        + " run(s) this session. Latest: "
                        + str(_last.get("timestamp", ""))
                        + " on " + str(_last.get("page", ""))
                        + " - "
                        + str(_last.get("problems", 0))
                        + " problem(s), "
                        + str(_last.get("notes", 0))
                        + " note(s).")
            except Exception as _radar_exc:
                _apar_st.error(
                    "Anomaly radar display failed: "
                    + str(_radar_exc))

elif _page == "Payroll":
    # --- Payroll calculator (v3.0: organised into tabs) ---
    # One paycheck: federal withholding, state withholding
    # (batch 1: PA, NC and the no-income-tax states; every
    # other state warns as not-yet-included), Social
    # Security and Medicare, all in one Calculate run. The
    # federal math lives in src/payroll.py (Pub 15-T
    # Percentage Method Worksheet 1A + FICA) with the tables
    # in src/payroll_tables.py; the state math lives in
    # src/payroll_states.py. Every line of it is shown to
    # the user - AI drafts, the accountant decides. Nothing
    # is saved: the result lives only in session state, and
    # nothing is filed anywhere.
    import pandas as _pay_pd
    import streamlit as _pay_st

    from src.payroll import compute_paycheck as _pay_compute
    from src.payroll_tables import (
        SUPPORTED_YEARS as _pay_years)
    from src.payroll_states import STATES as _pay_STATES
    from src.payroll_states import (
        state_withholding as _pay_state_wh)
    from src.payroll_states import (
        local_tax as _pay_local_tax)
    from src.payroll_states import (
        pa_employee_uc as _pay_pa_uc)
    from src.payroll_employee_taxes import (
        employee_taxes as _pay_emp_taxes)
    from src.payroll_ledger import (
        append_entry as _led_append)
    from src.payroll_ledger import (
        employees as _led_employees)
    from src.payroll_ledger import (
        empty_ledger as _led_empty)
    from src.payroll_ledger import (
        entries_for as _led_entries_for)
    from src.payroll_ledger import (
        undo_last as _led_undo_last)
    from src.payroll_ledger import w2_totals as _led_w2_totals

    # The app addresses its data files as "data/..."
    # relative paths everywhere (data/bank.csv,
    # data/recurring.csv); the payroll ledger follows the
    # same rule. Writes are best-effort only - see the
    # helpers below.
    _led_path = "data/payroll_ledger.csv"


    def _led_load_file():
        """The saved ledger frame, or None when there is no
        readable ledger file. Never raises."""
        try:
            return _pay_pd.read_csv(_led_path, dtype=str)
        except Exception:
            return None


    def _led_save_file(_frame):
        """Best-effort write of the ledger file. Returns
        True/False, never raises - on the cloud app the
        write can fail, and the session ledger plus the
        downloaded CSV are the fallback."""
        try:
            _frame.to_csv(_led_path, index=False)
            return True
        except Exception:
            return False

    _pay_state_options = [
        _pay_code + " - " + _pay_STATES[_pay_code]
        for _pay_code in _pay_STATES]


    _pay_st.header("Payroll calculator")
    _pay_st.caption(
        "Calculator for one paycheck - federal and state "
        "withholding, Social Security and Medicare in one "
        "run. Pennsylvania, North Carolina and the "
        "no-income-tax states are in; more states are added "
        "in batches. It shows its math; review before you "
        "pay anyone. This is not a payroll service and "
        "files nothing."
    )
    _pay_st.caption(
        "One calculation is never saved on its own. Use "
        "'Save this paycheck to the ledger' below to keep a "
        "run in the payroll ledger - saved runs build the "
        "W-2 draft in the W-2 draft tab below."
    )
    _pay_st.markdown(
        "🧮 **Paycheck calculator** — federal, state, "
        "Social Security and Medicare in one run, with "
        "the math shown.")
    _pay_st.markdown(
        "📒 **Payroll ledger** — save every paycheck per "
        "employee; year-to-date totals build themselves.")
    _pay_st.markdown(
        "📄 **W-2 draft** — at year end, one click builds "
        "the draft W-2 from the ledger, with a filing "
        "guide.")
    (_pay_tab_calc, _pay_tab_ledger,
     _pay_tab_w2) = _pay_st.tabs([
        "🧮 Paycheck calculator",
        "📒 Payroll ledger",
        "📄 W-2 draft",
    ])

    with _pay_tab_calc:
        _pay_freqs = {
            "Weekly": 52,
            "Biweekly": 26,
            "Semi-monthly": 24,
            "Monthly": 12,
        }
        _pay_status_map = {
            "Single": "single",
            "Married Filing Separately": "single",
            "Married Filing Jointly": "mfj",
            "Head of Household": "hoh",
        }

        _pay_name = _pay_st.text_input(
            "Employee name (optional)", key="pay_emp_name")
        _pay_type = _pay_st.radio(
            "Pay type", ["Hourly", "Salary"],
            horizontal=True, key="pay_type")
        if _pay_type == "Hourly":
            _pay_hours = _pay_st.number_input(
                "Hours worked this pay period", min_value=0.0,
                value=40.0, step=0.5, key="pay_hours")
            _pay_rate = _pay_st.number_input(
                "Hourly rate ($)", min_value=0.0, value=20.0,
                step=0.25, format="%.2f", key="pay_rate")
            _pay_salary = 0.0
        else:
            _pay_salary = _pay_st.number_input(
                "Annual salary ($)", min_value=0.0, value=52000.0,
                step=1000.0, format="%.2f", key="pay_salary")
            _pay_hours = 0.0
            _pay_rate = 0.0
        _pay_freq_label = _pay_st.selectbox(
            "Pay frequency", list(_pay_freqs), key="pay_freq")
        _pay_status_label = _pay_st.selectbox(
            "Filing status (from the employee's W-4)",
            list(_pay_status_map), key="pay_status")
        _pay_st.caption(
            "Married Filing Separately uses the Single tables, "
            "as Pub 15-T directs.")
        _pay_state_label = _pay_st.selectbox(
            "State (where the employee works)",
            _pay_state_options,
            index=_pay_state_options.index("PA - Pennsylvania"),
            key="pay_state")
        _pay_state_code = _pay_state_label.split(" - ", 1)[0]
        _pay_local_rate = _pay_st.number_input(
            "Local tax rate % (optional - e.g. PA local "
            "EIT)", min_value=0.0, value=0.0, step=0.01,
            format="%.2f", key="pay_local_rate")
        _pay_st.caption(
            "Local rates are set by the employee's home "
            "town / school district, so the calculator "
            "cannot look yours up - type the rate from "
            "the employee's local tax notice, or leave "
            "0. Pennsylvania's 0.07% employee "
            "unemployment contribution is added "
            "automatically when the state is PA.")
        _pay_st.caption(
            "Some states also deduct employee shares "
            "for disability insurance or paid family "
            "leave - those are added automatically "
            "for the states that have them. Where a "
            "program lets the employer cover part of "
            "the employee share, this calculator "
            "deducts the employee maximum, so the "
            "employee's actual share may be smaller.")
        _pay_step2 = _pay_st.checkbox(
            "W-4 Step 2 box is checked (multiple jobs / spouse "
            "works)", key="pay_step2")
        _pay_dependents = _pay_st.number_input(
            "W-4 Step 3 - dependents amount ($ per year)",
            min_value=0.0, value=0.0, step=100.0, format="%.2f",
            key="pay_dependents")
        _pay_other_income = _pay_st.number_input(
            "W-4 Step 4a - other income ($ per year)",
            min_value=0.0, value=0.0, step=100.0, format="%.2f",
            key="pay_other_income")
        _pay_deductions = _pay_st.number_input(
            "W-4 Step 4b - deductions ($ per year)",
            min_value=0.0, value=0.0, step=100.0, format="%.2f",
            key="pay_deductions")
        _pay_extra = _pay_st.number_input(
            "W-4 Step 4c - extra withholding ($ per paycheck)",
            min_value=0.0, value=0.0, step=5.0, format="%.2f",
            key="pay_extra")
        # The pay date picks the tax year: wages are taxed by
        # the tables of the year they are paid in.
        _pay_date = _pay_st.date_input(
            "Pay date", key="pay_save_date")
        _pay_year_ok = _pay_date.year in _pay_years
        if _pay_year_ok:
            _pay_st.caption(
                "The pay date decides the tax year - this "
                "paycheck uses the "
                + str(_pay_date.year) + " tables.")
        else:
            _pay_st.error(
                "The calculator has no tax tables for "
                + str(_pay_date.year) + " - it covers "
                + ", ".join(str(_y) for _y in _pay_years)
                + ".")
        _pay_ytd = _pay_st.number_input(
            "Wages already paid to this employee this year, "
            "before this paycheck ($)", min_value=0.0, value=0.0,
            step=1000.0, format="%.2f", key="pay_ytd")

        if _pay_st.button("Calculate paycheck", key="pay_calc",
                          disabled=not _pay_year_ok):
            _pay_result = _pay_compute(
                pay_type="hourly" if _pay_type == "Hourly" else "salary",
                hours=_pay_hours,
                rate=_pay_rate,
                annual_salary=_pay_salary,
                periods_per_year=_pay_freqs[_pay_freq_label],
                filing_status=_pay_status_map[_pay_status_label],
                step2_checked=_pay_step2,
                dependents_amount=_pay_dependents,
                other_income=_pay_other_income,
                deductions=_pay_deductions,
                extra_per_period=_pay_extra,
                ytd_wages_before=_pay_ytd,
                tax_year=_pay_date.year,
            )
            _pay_result["pay_date"] = _pay_date.isoformat()
            (_pay_state_amount, _pay_state_steps,
             _pay_state_status) = _pay_state_wh(
                _pay_state_code, _pay_result["gross"],
                _pay_freqs[_pay_freq_label],
                _pay_status_map[_pay_status_label],
                tax_year=_pay_date.year)
            (_pay_local_amount,
             _pay_local_steps) = _pay_local_tax(
                _pay_result["gross"], _pay_local_rate)
            (_pay_uc_amount,
             _pay_uc_steps) = _pay_pa_uc(
                _pay_state_code, _pay_result["gross"])
            (_pay_emp_lines, _pay_emp_total,
             _pay_emp_steps) = _pay_emp_taxes(
                _pay_state_code, _pay_result["gross"],
                _pay_ytd, tax_year=_pay_date.year)
            _pay_result["employee_taxes"] = _pay_emp_total
            _pay_result["employee_tax_lines"] = (
                _pay_emp_lines)
            _pay_result["employee_tax_steps"] = (
                _pay_emp_steps)
            _pay_result["local_tax"] = _pay_local_amount
            _pay_result["local_rate"] = float(
                _pay_local_rate or 0.0)
            _pay_result["local_steps"] = _pay_local_steps
            _pay_result["pa_uc"] = _pay_uc_amount
            _pay_result["pa_uc_steps"] = _pay_uc_steps
            _pay_result["state_tax"] = _pay_state_amount
            _pay_result["state_code"] = _pay_state_code
            _pay_result["state_name"] = _pay_STATES[_pay_state_code]
            _pay_result["state_status"] = _pay_state_status
            _pay_result["state_steps"] = _pay_state_steps
            _pay_result["total_withheld"] = round(
                _pay_result["total_withheld"] + _pay_state_amount
                + _pay_local_amount + _pay_uc_amount
                + _pay_emp_total, 2)
            _pay_result["net"] = round(
                _pay_result["gross"]
                - _pay_result["total_withheld"], 2)
            _pay_st.session_state["pay_result"] = _pay_result
            _pay_st.session_state["pay_result_name"] = _pay_name

        _pay_done = _pay_st.session_state.get("pay_result")
        if _pay_done:
            _pay_done_name = (
                _pay_st.session_state.get("pay_result_name") or "")
            if _pay_done_name:
                _pay_st.subheader("Paycheck for " + _pay_done_name)
            if _pay_done["state_status"] == "pending":
                _pay_st.warning(
                    "State income tax withholding for "
                    + _pay_done["state_name"] + " ("
                    + _pay_done["state_code"]
                    + ") is not in the calculator yet - it is "
                    "added state by state in batches. The state "
                    "income tax amount below is shown as $0.00 "
                    "for now; any separate employee deductions "
                    "for this state are listed on their own "
                    "lines and do reduce the net. Check the "
                    "state's own withholding tables before "
                    "paying.")
            _pay_cols = _pay_st.columns(6)
            _pay_cols[0].metric(
                "Gross pay", "$" + format(_pay_done["gross"], ",.2f"))
            _pay_cols[1].metric(
                "Federal tax",
                "$" + format(_pay_done["federal"], ",.2f"))
            _pay_cols[2].metric(
                "Social Security",
                "$" + format(_pay_done["social_security"], ",.2f"))
            _pay_cols[3].metric(
                "Medicare",
                "$" + format(
                    _pay_done["medicare"]
                    + _pay_done["additional_medicare"], ",.2f"))
            _pay_cols[4].metric(
                "State tax",
                "$" + format(_pay_done["state_tax"], ",.2f"))
            _pay_cols[5].metric(
                "Net pay", "$" + format(_pay_done["net"], ",.2f"))
            if _pay_done["state_status"] == "no_tax":
                _pay_state_row_label = (
                    "State income tax (" + _pay_done["state_code"]
                    + " - no state wage tax)")
            elif _pay_done["state_status"] == "pending":
                _pay_state_row_label = (
                    "State income tax (" + _pay_done["state_code"]
                    + " - not in calculator yet)")
            else:
                _pay_state_row_label = (
                    "State income tax (" + _pay_done["state_code"]
                    + ")")
            _pay_rows = [
                {"Item": "Gross pay",
                 "Amount": "$" + format(_pay_done["gross"], ",.2f")},
                {"Item": "Federal income tax",
                 "Amount": "-$" + format(_pay_done["federal"], ",.2f")},
                {"Item": "Social Security (6.2%)",
                 "Amount": "-$" + format(
                     _pay_done["social_security"], ",.2f")},
                {"Item": "Medicare (1.45%)",
                 "Amount": "-$" + format(_pay_done["medicare"], ",.2f")},
                {"Item": "Additional Medicare (0.9%)",
                 "Amount": "-$" + format(
                     _pay_done["additional_medicare"], ",.2f")},
                {"Item": _pay_state_row_label,
                 "Amount": "-$" + format(
                     _pay_done["state_tax"], ",.2f")},
            ]
            if _pay_done.get("local_tax"):
                _pay_rows.append(
                    {"Item": "Local income tax ("
                     + format(
                         _pay_done.get("local_rate", 0.0),
                         ".2f") + "%)",
                     "Amount": "-$" + format(
                         _pay_done["local_tax"], ",.2f")})
            if _pay_done.get("pa_uc"):
                _pay_rows.append(
                    {"Item": "Pennsylvania unemployment "
                     "(employee, 0.07%)",
                     "Amount": "-$" + format(
                         _pay_done["pa_uc"], ",.2f")})
            for _pay_emp_label, _pay_emp_amount in (
                    _pay_done.get("employee_tax_lines")
                    or []):
                _pay_rows.append(
                    {"Item": _pay_emp_label,
                     "Amount": "-$" + format(
                         _pay_emp_amount, ",.2f")})
            _pay_rows += [
                {"Item": "Total withheld",
                 "Amount": "-$" + format(
                     _pay_done["total_withheld"], ",.2f")},
                {"Item": "Net pay",
                 "Amount": "$" + format(_pay_done["net"], ",.2f")},
            ]
            _pay_st.dataframe(
                _pay_pd.DataFrame(_pay_rows), hide_index=True)
            with _pay_st.expander("See the math step by step"):
                for _pay_label, _pay_value in _pay_done["steps"][:-2]:
                    _pay_st.write(
                        "**" + _pay_label + ":** " + str(_pay_value))
                _pay_st.write(
                    "**State withholding ("
                    + _pay_done["state_code"] + ")**")
                for _pay_line in _pay_done["state_steps"]:
                    _pay_st.write(_pay_line)
                for _pay_line in _pay_done.get(
                        "local_steps") or []:
                    _pay_st.write(_pay_line)
                for _pay_line in _pay_done.get(
                        "pa_uc_steps") or []:
                    _pay_st.write(_pay_line)
                for _pay_line in _pay_done.get(
                        "employee_tax_steps") or []:
                    _pay_st.write(_pay_line)
                _pay_st.write(
                    "**Total withheld:** $"
                    + format(_pay_done["total_withheld"], ",.2f"))
                _pay_st.write(
                    "**Net pay (gross - total withheld):** $"
                    + format(_pay_done["net"], ",.2f"))
            _pay_st.caption(
                "Check every line against the employee's W-4 "
                "before you pay - nothing here is saved or filed.")

            # --- Save this paycheck to the payroll ledger ---
            _pay_st.subheader("Save this paycheck")
            # A paycheck restored from an older workspace file
            # has no pay date, so its tax year is not known.
            _pay_done_date = _pay_done.get("pay_date") or ""
            if _pay_done_date:
                _pay_st.caption(
                    "Pay date " + _pay_done_date + ", "
                    + str(_pay_done["tax_year"])
                    + " tax tables. To change the date, set "
                    "it above and calculate again.")
            else:
                _pay_st.caption(
                    "This paycheck has no pay date - calculate "
                    "it again before saving it.")
            if not _pay_done_name.strip():
                _pay_st.caption(
                    "Type the employee's name at the top of "
                    "this section first - the ledger groups "
                    "saved paychecks by employee name, so a "
                    "name is needed before a run can be saved.")
            if _pay_st.button(
                    "Save this paycheck to the ledger",
                    key="pay_save",
                    disabled=not (_pay_done_name.strip()
                                  and _pay_done_date)):
                _pay_entry = {
                    "employee": _pay_done_name.strip(),
                    "pay_date": _pay_done_date,
                    "state": _pay_done["state_code"],
                    "gross": _pay_done["gross"],
                    "federal": _pay_done["federal"],
                    "ss_tax": _pay_done["social_security"],
                    "medicare_tax": _pay_done["medicare"],
                    "additional_medicare":
                        _pay_done["additional_medicare"],
                    "state_tax": _pay_done["state_tax"],
                    "local_tax": _pay_done.get("local_tax", 0.0),
                    "pa_uc": _pay_done.get("pa_uc", 0.0),
                    "employee_taxes": _pay_done.get(
                        "employee_taxes", 0.0),
                    "net": _pay_done["net"],
                }
                _pay_ledger_now = _led_append(
                    _pay_st.session_state.get(
                        "pay_ledger", _led_empty()),
                    _pay_entry)
                _pay_st.session_state["pay_ledger"] = (
                    _pay_ledger_now)
                _pay_st.session_state["pay_ledger_loaded"] = True
                if _led_save_file(_pay_ledger_now):
                    _pay_st.success(
                        "Saved to the payroll ledger - and "
                        "written to data/payroll_ledger.csv on "
                        "this computer.")
                else:
                    _pay_st.success(
                        "Saved to the payroll ledger for this "
                        "session. (The ledger file could not be "
                        "written here - download the ledger CSV "
                        "below to keep your permanent record.)")

    # --- Payroll ledger + W-2 draft (v2.9 steps 3+4) ---
    # Saved paychecks live in session state and, where the
    # app can write files, in data/payroll_ledger.csv. The
    # downloaded ledger CSV is the permanent record: the
    # copy inside the app can reset when the app restarts,
    # so a downloaded ledger can be uploaded below to
    # restore it. The W-2 built from the ledger is a DRAFT
    # for review - the agent prepares and guides only; it
    # never logs into a government website and never files
    # anything.
    with _pay_tab_ledger:
        if "pay_ledger" not in _pay_st.session_state:
            _pay_st.session_state["pay_ledger"] = _led_empty()
        if not _pay_st.session_state.get("pay_ledger_loaded"):
            _pay_loaded_file = _led_load_file()
            if _pay_loaded_file is not None:
                _pay_st.session_state["pay_ledger"] = (
                    _pay_loaded_file)
            _pay_st.session_state["pay_ledger_loaded"] = True
        _pay_ledger = _pay_st.session_state["pay_ledger"]

        _pay_st.subheader("Payroll ledger")
        _pay_st.caption(
            "The downloaded CSV is your permanent record - "
            "download it after saving paychecks and upload it "
            "here to restore. The copy inside the app can reset "
            "when the app restarts.")
        _pay_restore = _pay_st.file_uploader(
            "Restore the ledger from a downloaded CSV",
            type=["csv"], key="pay_ledger_upload")
        if _pay_restore is not None:
            _pay_restore_sig = (
                _pay_restore.name + ":" + str(_pay_restore.size))
            if (_pay_st.session_state.get(
                    "pay_ledger_upload_sig") != _pay_restore_sig):
                try:
                    _pay_restored = _pay_pd.read_csv(
                        _pay_restore, dtype=str)
                    _pay_st.session_state["pay_ledger"] = (
                        _pay_restored)
                    _pay_st.session_state[
                        "pay_ledger_loaded"] = True
                    _pay_st.session_state[
                        "pay_ledger_upload_sig"] = _pay_restore_sig
                    _led_save_file(_pay_restored)
                    _pay_ledger = _pay_restored
                    _pay_st.success(
                        "Ledger restored from the uploaded CSV.")
                except Exception:
                    _pay_st.error(
                        "That file could not be read as a ledger "
                        "CSV - the saved ledger was not changed.")
        _pay_emp_options = _led_employees(_pay_ledger)
        _pay_current_name = (_pay_name or "").strip()
        if (_pay_current_name
                and _pay_current_name not in _pay_emp_options):
            _pay_emp_options = (
                [_pay_current_name] + _pay_emp_options)
        if not _pay_emp_options:
            _pay_st.caption(
                "No saved paychecks yet. Calculate a paycheck "
                "above, then save it to start the ledger.")
        else:
            _pay_led_emp = _pay_st.selectbox(
                "Employee (ledger)", _pay_emp_options,
                key="pay_ledger_emp")
            _pay_emp_frame = _led_entries_for(
                _pay_ledger, _pay_led_emp)
            if len(_pay_emp_frame) == 0:
                _pay_st.caption(
                    "No saved paychecks for " + _pay_led_emp
                    + " yet.")
            else:
                _pay_st.dataframe(
                    _pay_emp_frame, hide_index=True)
                _pay_ytd_parts = []
                for _pay_year in sorted(
                        set(_pay_emp_frame["pay_date"].str[:4])):
                    _pay_grp = _pay_emp_frame[
                        _pay_emp_frame["pay_date"].str[:4]
                        == _pay_year]
                    _pay_ytd_parts.append(
                        str(_pay_year) + " - gross $"
                        + format(_pay_grp["gross"].sum(), ",.2f")
                        + ", federal $"
                        + format(_pay_grp["federal"].sum(), ",.2f")
                        + ", state $"
                        + format(
                            _pay_grp["state_tax"].sum(), ",.2f")
                        + ", net $"
                        + format(_pay_grp["net"].sum(), ",.2f"))
                _pay_st.write(
                    "**Year-to-date totals:** "
                    + "; ".join(_pay_ytd_parts))
                if _pay_st.button(
                        "Undo last entry for " + _pay_led_emp,
                        key="pay_undo"):
                    _pay_undone = _led_undo_last(
                        _pay_ledger, _pay_led_emp)
                    _pay_st.session_state["pay_ledger"] = (
                        _pay_undone)
                    _pay_st.session_state[
                        "pay_ledger_loaded"] = True
                    _led_save_file(_pay_undone)
                    _pay_ledger = _pay_undone
                    _pay_st.success(
                        "Removed the most recent saved paycheck "
                        "for " + _pay_led_emp + ".")
            if _led_employees(_pay_ledger):
                _pay_download_frame = _pay_pd.concat(
                    [_led_entries_for(_pay_ledger, _pay_e)
                     for _pay_e in _led_employees(_pay_ledger)],
                    ignore_index=True)
            else:
                _pay_download_frame = _led_empty()
            _pay_st.download_button(
                "Download ledger CSV",
                data=_pay_download_frame.to_csv(
                    index=False).encode("utf-8"),
                file_name="payroll_ledger.csv",
                key="pay_ledger_download")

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
        _pay_st.subheader("W-2 draft")
        _pay_st.caption(
            "Built from the saved ledger runs for one employee "
            "and one tax year. This is a DRAFT for review - it "
            "is not an official W-2, and nothing is filed.")
        _pay_w2_emps = _led_employees(_pay_ledger)
        if not _pay_w2_emps:
            _pay_st.caption(
                "Save at least one paycheck to the ledger first "
                "- the W-2 draft is built from saved runs.")
        else:
            _pay_w2_emp = _pay_st.selectbox(
                "Employee (W-2)", _pay_w2_emps, key="pay_w2_emp")
            _pay_w2_frame = _led_entries_for(
                _pay_ledger, _pay_w2_emp)
            _pay_w2_years = sorted(
                {int(_pay_d[:4]) for _pay_d
                 in _pay_w2_frame["pay_date"]
                 if _pay_d[:4].isdigit()},
                reverse=True)
            if not _pay_w2_years:
                _pay_st.caption(
                    "This employee's saved paychecks have no "
                    "readable pay dates, so no W-2 year can be "
                    "picked.")
            else:
                _pay_w2_year = _pay_st.selectbox(
                    "Tax year", _pay_w2_years, key="pay_w2_year")
                _pay_er_name = _pay_st.text_input(
                    "Employer name (for the draft)",
                    key="pay_w2_er_name")
                _pay_er_ein = _pay_st.text_input(
                    "Employer EIN (for the draft)",
                    key="pay_w2_er_ein")
                _pay_st.caption(
                    "Employer name and EIN are used only to "
                    "print this draft - they are never saved "
                    "into the ledger.")
                if _pay_st.button(
                        "Build W-2 draft", key="pay_w2_build"):
                    _pay_st.session_state["pay_w2"] = (
                        _led_w2_totals(
                            _pay_ledger, _pay_w2_emp,
                            int(_pay_w2_year)))
                    _pay_st.session_state["pay_w2_er"] = (
                        _pay_er_name, _pay_er_ein)
                _pay_w2 = _pay_st.session_state.get("pay_w2")
                if (_pay_w2
                        and _pay_w2["employee"] == _pay_w2_emp
                        and _pay_w2["year"] == int(_pay_w2_year)):
                    (_pay_w2_er_name,
                     _pay_w2_er_ein) = _pay_st.session_state.get(
                        "pay_w2_er", ("", ""))
                    _pay_st.markdown(
                        "#### DRAFT - review every box before filing")
                    _pay_w2_head = [
                        {"Item": "Employer EIN",
                         "Amount": _pay_w2_er_ein
                         or "(not entered)"},
                        {"Item": "Employer name",
                         "Amount": _pay_w2_er_name
                         or "(not entered)"},
                        {"Item": "Employee name",
                         "Amount": _pay_w2["employee"]},
                        {"Item": "Tax year",
                         "Amount": str(_pay_w2["year"])},
                        {"Item": "Saved paychecks in this year",
                         "Amount": str(_pay_w2["count"])},
                    ]
                    _pay_st.dataframe(
                        _pay_pd.DataFrame(_pay_w2_head),
                        hide_index=True)
                    _pay_w2_state = _pay_w2["state"] or "?"
                    _pay_w2_rows = [
                        {"Box": "1 - Wages, tips, other "
                         "compensation",
                         "Amount": "$" + format(
                             _pay_w2["box1"], ",.2f")},
                        {"Box": "2 - Federal income tax withheld",
                         "Amount": "$" + format(
                             _pay_w2["box2"], ",.2f")},
                        {"Box": "3 - Social Security wages",
                         "Amount": "$" + format(
                             _pay_w2["box3"], ",.2f")},
                        {"Box": "4 - Social Security tax "
                         "withheld",
                         "Amount": "$" + format(
                             _pay_w2["box4"], ",.2f")},
                        {"Box": "5 - Medicare wages and tips",
                         "Amount": "$" + format(
                             _pay_w2["box5"], ",.2f")},
                        {"Box": "6 - Medicare tax withheld",
                         "Amount": "$" + format(
                             _pay_w2["box6"], ",.2f")},
                        {"Box": "16 - State wages ("
                         + _pay_w2_state + ")",
                         "Amount": "$" + format(
                             _pay_w2["box16"], ",.2f")},
                        {"Box": "17 - State income tax ("
                         + _pay_w2_state + ")",
                         "Amount": "$" + format(
                             _pay_w2["box17"], ",.2f")},
                    ]
                    _pay_st.dataframe(
                        _pay_pd.DataFrame(_pay_w2_rows),
                        hide_index=True)
                    for _pay_note in _pay_w2["notes"]:
                        _pay_st.warning(_pay_note)
                    _pay_w2_csv_rows = [
                        {"Field": "Employer EIN",
                         "Value": _pay_w2_er_ein},
                        {"Field": "Employer name",
                         "Value": _pay_w2_er_name},
                        {"Field": "Employee name",
                         "Value": _pay_w2["employee"]},
                        {"Field": "Tax year",
                         "Value": _pay_w2["year"]},
                        {"Field": "State",
                         "Value": _pay_w2["state"]},
                        {"Field": "Box 1 - Wages, tips, other "
                         "compensation",
                         "Value": _pay_w2["box1"]},
                        {"Field": "Box 2 - Federal income tax "
                         "withheld",
                         "Value": _pay_w2["box2"]},
                        {"Field": "Box 3 - Social Security wages",
                         "Value": _pay_w2["box3"]},
                        {"Field": "Box 4 - Social Security tax "
                         "withheld",
                         "Value": _pay_w2["box4"]},
                        {"Field": "Box 5 - Medicare wages and "
                         "tips",
                         "Value": _pay_w2["box5"]},
                        {"Field": "Box 6 - Medicare tax withheld",
                         "Value": _pay_w2["box6"]},
                        {"Field": "Box 16 - State wages",
                         "Value": _pay_w2["box16"]},
                        {"Field": "Box 17 - State income tax",
                         "Value": _pay_w2["box17"]},
                    ]
                    _pay_st.download_button(
                        "Download W-2 draft (CSV)",
                        data=_pay_pd.DataFrame(
                            _pay_w2_csv_rows).to_csv(
                                index=False).encode("utf-8"),
                        file_name="w2_draft.csv",
                        key="pay_w2_download")

        with _pay_st.expander("How the employer files this W-2"):
            _pay_st.write(
                "1. **Review the draft against the ledger.** "
                "Every box comes from the saved paychecks - if a "
                "paycheck is wrong, fix it in the ledger first "
                "(undo it and re-save), never by editing the "
                "W-2.")
            _pay_st.write(
                "2. **By January 31, file Copy A with the Social "
                "Security Administration.** It is free through "
                "SSA Business Services Online (ssa.gov/bso), or "
                "on paper forms ordered from the IRS.")
            _pay_st.write(
                "3. **Give the employee their copies by January "
                "31** - Copies B, C and 2.")
            _pay_st.write(
                "4. **Keep Copy D** with the business records.")
            _pay_st.write(
                "5. **File with the state too.** Pennsylvania "
                "employers, for example, also file the W-2 with "
                "the PA Department of Revenue (myPATH) and the "
                "local EIT collector - check your own state's "
                "rule and deadline.")
            _pay_st.write(
                "This agent prepares and guides only - it never "
                "logs into a government site and never files "
                "anything for you.")
        with _pay_st.expander(
                "For the employee: what the boxes mean"):
            _pay_st.write(
                "**Box 1** - your total pay that federal income "
                "tax applies to.")
            _pay_st.write(
                "**Box 2** - the federal income tax already "
                "withheld from that pay.")
            _pay_st.write(
                "**Box 3** - your Social Security wages (they "
                "stop at the year's wage base).")
            _pay_st.write(
                "**Box 4** - the Social Security tax already "
                "withheld.")
            _pay_st.write(
                "**Box 5** - your Medicare wages (no wage base).")
            _pay_st.write(
                "**Box 6** - the Medicare tax already withheld.")
            _pay_st.write(
                "**Box 16** - your state wages.")
            _pay_st.write(
                "**Box 17** - the state income tax already "
                "withheld.")
            _pay_st.write(
                "You use this form for your own tax return - "
                "IRS Free File (irs.gov/freefile) lets most "
                "people file free.")

elif _page == "Reports":
    st.caption(
        "Every file the agent produces is a download from the "
        "tool that creates it. This page lists them, and offers "
        "the ones that already exist in this session.")
    st.markdown(
        "- **close_pack.xlsx** \u2014 the month-end close pack "
        "(Summary, Matched, Unmatched, Draft Journals, Tie-Out, "
        "Aging, Why Unmatched, Near Misses, Review and Sign-Off, "
        "Advisor Suggestions). From **Month-End Close**.\n"
        "- **ap_ar_reconciliation.xlsx** \u2014 AP/AR detail, open "
        "items and unmatched payments. From **Accounts Payable / "
        "Accounts Receivable**.\n"
        "- **bank_from_statement.csv** \u2014 the reviewed bank "
        "statement lines. From **Bank Reconciliation**.\n"
        "- **receipt_pairings.csv** \u2014 the receipt pairings you "
        "confirmed. From **Receipt Reader**.\n"
        "- **invoice_pairings.csv** \u2014 the invoice pairings you "
        "confirmed. From **Invoice Reader**.\n"
        "- **payroll_ledger.csv** \u2014 the saved payroll ledger; "
        "the permanent record of saved paychecks. From "
        "**Payroll** (ledger tab).\n"
        "- **w2_draft.csv** \u2014 the draft W-2 boxes for one "
        "employee and year. From **Payroll** (W-2 draft tab).")
    if "result" in st.session_state:
        st.download_button(
            "Download the Excel close pack",
            data=st.session_state["result"]["excel"],
            file_name="close_pack.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="reports_close_pack")
    if "apar_result" in st.session_state:
        st.download_button(
            "Download AP/AR reconciliation (Excel)",
            data=st.session_state["apar_result"]["xlsx"],
            file_name="ap_ar_reconciliation.xlsx",
            key="reports_apar")
    import os as _rep_os
    if _rep_os.path.exists("data/payroll_ledger.csv"):
        st.download_button(
            "Download the payroll ledger CSV",
            data=_file_bytes("data/payroll_ledger.csv"),
            file_name="payroll_ledger.csv",
            key="reports_ledger")

elif _page == "Cash-Flow Lookahead":
    # --- v60: Cash-Flow Lookahead (30/60/90 days) ---
    # A planning projection built ONLY from data the
    # app already holds - the AP/AR session's open
    # items, the recurring list, the saved payroll
    # ledger - plus rows the user adds by hand on this
    # page. Every source is optional and labelled; a
    # source that is not there shows a "nothing yet"
    # caption instead of a number, the Dashboard rule.
    # The engine is src/cashflow.py (pure python, all
    # money in integer cents, events kept on their
    # given dates - no business-day shifting). Nothing
    # here posts, pays or changes anything.
    import datetime as _cf_dtm
    import os as _cf_os

    import pandas as _cf_pd

    from src import cashflow as _cf

    st.write(
        "See where your cash is heading: your balance "
        "projected day by day, built only from what the "
        "app already holds plus anything you add by "
        "hand below. AI drafts - you review and decide; "
        "this page changes nothing.")
    _cf_start = st.date_input(
        "Start from", value=_cf_dtm.date.today(), key="cf_start")
    _cf_horizon = st.radio(
        "Look ahead", [30, 60, 90], index=0, horizontal=True,
        format_func=lambda _d: str(_d) + " days", key="cf_horizon")
    _cf_cushion = st.number_input(
        "Warn me if the balance falls below ($)",
        value=0.0, step=100.0, key="cf_cushion")

    st.subheader("Starting balance")
    _cf_stmt = (st.session_state.get("stmt_result")
                or {}).get("frame")
    _cf_stmt_balance = None
    if _cf_stmt is not None and "balance" in list(
            getattr(_cf_stmt, "columns", [])):
        try:
            _cf_bal_rows = _cf_stmt.dropna(subset=["balance"])
            if len(_cf_bal_rows):
                _cf_stmt_balance = float(
                    _cf_bal_rows.iloc[-1]["balance"])
        except Exception:
            _cf_stmt_balance = None
    if _cf_stmt_balance is not None:
        st.caption(
            "Taken from your imported bank statement's "
            "latest balance - change it below if today "
            "is different.")
        _cf_open_default = _cf_stmt_balance
    elif _cf_stmt is not None and len(_cf_stmt):
        st.caption(
            "A bank statement is imported in this "
            "session, but the statement reader keeps "
            "only dates and amounts - no balance - so "
            "enter the current balance yourself.")
        _cf_open_default = 0.0
    else:
        st.caption(
            "No bank statement imported in this session "
            "- enter the current balance yourself. "
            "Nothing is guessed.")
        _cf_open_default = 0.0
    _cf_opening = st.number_input(
        "Starting balance ($)", value=float(_cf_open_default),
        step=100.0, key="cf_opening")

    st.subheader("From your books so far")

    # AP/AR open items. The session result does not
    # record which side ran, so the page asks - it
    # never guesses whether the money is in or out.
    _cf_apar = st.session_state.get("apar_result") or {}
    _cf_open_frame = _cf_apar.get("open")
    _cf_use_apar = False
    _cf_apar_kind = "out"
    _cf_terms = 30
    if _cf_open_frame is not None and len(_cf_open_frame):
        _cf_open_total = 0.0
        if "remaining" in _cf_open_frame.columns:
            try:
                _cf_open_total = float(
                    _cf_open_frame["remaining"].sum())
            except Exception:
                _cf_open_total = 0.0
        _cf_use_apar = st.checkbox(
            "Include the AP/AR open items ("
            + str(len(_cf_open_frame)) + " items, "
            + _cf.fmt_money(
                _cf.parse_amount_cents(_cf_open_total) or 0)
            + " still open)",
            value=True, key="cf_use_apar")
        if _cf_use_apar:
            _cf_kind_label = st.radio(
                "Those open items are",
                ["Money I owe (Accounts Payable)",
                 "Money owed to me (Accounts Receivable)"],
                key="cf_apar_kind")
            _cf_apar_kind = (
                "in" if "owed to me" in _cf_kind_label
                else "out")
            _cf_terms = st.selectbox(
                "Expected to settle (days after the "
                "item's date)",
                [0, 15, 30, 45, 60], index=2, key="cf_terms",
                format_func=lambda _d: (
                    "Due on receipt" if _d == 0
                    else "Net " + str(_d)))
            st.caption(
                "The AP/AR files carry the item's date, "
                "not a due date, so the expected date is "
                "that date plus the terms you pick. An "
                "item already past its expected date "
                "counts as expected now.")
    else:
        st.caption(
            "AP/AR open items: nothing yet - run the "
            "Accounts Payable or Accounts Receivable "
            "page and its open items can feed this "
            "projection.")

    # Recurring list (data/recurring.csv). Off by
    # default: many recurring journals are non-cash.
    _cf_rec_rows = None
    if _cf_os.path.exists("data/recurring.csv"):
        try:
            _cf_rec_rows = _file_csv_records(
                "data/recurring.csv")
        except Exception:
            _cf_rec_rows = None
    _cf_use_rec = False
    if _cf_rec_rows:
        _cf_use_rec = st.checkbox(
            "Include recurring monthly amounts as "
            "outflows (from the recurring list)",
            value=False, key="cf_use_rec")
        st.caption(
            "Off by default on purpose: many recurring "
            "journals are non-cash (accruals, "
            "depreciation). Tick this only if these "
            "amounts are real monthly cash payments, "
            "like rent. Each amount is placed on the "
            "1st of each month.")
    else:
        st.caption(
            "Recurring list: no data/recurring.csv "
            "found, so nothing to include.")

    # Payroll pattern from the saved ledger.
    _cf_led_frame = st.session_state.get("pay_ledger")
    if _cf_led_frame is None and _cf_os.path.exists(
            "data/payroll_ledger.csv"):
        try:
            _cf_led_frame = _file_csv_frame(
                "data/payroll_ledger.csv")
        except Exception:
            _cf_led_frame = None
    _cf_use_pay = False
    _cf_freq_days = 14
    if _cf_led_frame is not None and len(_cf_led_frame):
        _cf_use_pay = st.checkbox(
            "Include payroll, estimated from the saved "
            "payroll ledger",
            value=True, key="cf_use_pay")
        if _cf_use_pay:
            _cf_freq_label = st.selectbox(
                "Pay frequency",
                ["Weekly", "Every 2 weeks",
                 "Twice a month", "Monthly"],
                index=1, key="cf_freq")
            _cf_freq_days = {
                "Weekly": 7, "Every 2 weeks": 14,
                "Twice a month": 15, "Monthly": 30,
            }[_cf_freq_label]
            st.caption(
                "The amount is the average total net "
                "pay per run in the ledger, repeated at "
                "the frequency you pick. Twice a month "
                "is approximated as every 15 days.")
    else:
        st.caption(
            "Payroll: no saved paychecks yet - save a "
            "paycheck on the Payroll page and its "
            "pattern can feed this projection.")

    st.subheader("Add your own expected money in or out")
    st.caption(
        "Anything the app does not know yet: a tax "
        "payment coming, a big receipt you expect. "
        "Amount is a size - the In/Out column sets the "
        "direction.")
    if "cf_manual" not in st.session_state:
        st.session_state["cf_manual"] = _cf_pd.DataFrame(
            columns=["kind", "description", "amount", "date"])
    _cf_manual_edited = st.data_editor(
        st.session_state["cf_manual"],
        num_rows="dynamic",
        key="cf_manual_editor",
        column_config={
            "kind": st.column_config.SelectboxColumn(
                "In or out", options=["In", "Out"]),
            "description": st.column_config.TextColumn(
                "Description"),
            "amount": st.column_config.NumberColumn(
                "Amount ($)", min_value=0.0, format="%.2f"),
            "date": st.column_config.DateColumn(
                "Expected date"),
        })

    if st.button("Run lookahead", key="cf_run"):
        try:
            _cf_events = []
            _cf_skipped = 0
            _cf_pay_stats = None
            if _cf_use_apar:
                _cf_evs, _cf_sk = _cf.events_from_open_items(
                    _cf_open_frame.to_dict("records"),
                    _cf_apar_kind, _cf_terms, _cf_start)
                _cf_events += _cf_evs
                _cf_skipped += _cf_sk
            if _cf_use_rec:
                _cf_evs, _cf_sk = _cf.events_from_recurring(
                    _cf_rec_rows, _cf_start, int(_cf_horizon))
                _cf_events += _cf_evs
                _cf_skipped += _cf_sk
            if _cf_use_pay:
                (_cf_evs, _cf_sk,
                 _cf_pay_stats) = _cf.events_from_payroll(
                    _cf_led_frame.to_dict("records"),
                    _cf_start, int(_cf_horizon), _cf_freq_days)
                _cf_events += _cf_evs
                _cf_skipped += _cf_sk
            _cf_manual_records = []
            for _cf_mr in _cf_manual_edited.to_dict("records"):
                _cf_clean = {}
                for _cf_k, _cf_v in _cf_mr.items():
                    if _cf_v is None or (
                            isinstance(_cf_v, float)
                            and _cf_v != _cf_v):
                        _cf_clean[_cf_k] = None
                    else:
                        _cf_clean[_cf_k] = _cf_v
                _cf_manual_records.append(_cf_clean)
            _cf_evs, _cf_sk = _cf.events_from_manual(
                _cf_manual_records)
            _cf_events += _cf_evs
            _cf_skipped += _cf_sk
            _cf_opening_cents = (
                _cf.parse_amount_cents(_cf_opening) or 0)
            _cf_cushion_cents = (
                _cf.parse_amount_cents(_cf_cushion) or 0)
            _cf_proj = _cf.project(
                _cf_opening_cents, _cf_events, _cf_start,
                int(_cf_horizon), _cf_cushion_cents)
            st.session_state["cf_result"] = {
                "projection": _cf_proj,
                "events": _cf_events,
                "skipped": _cf_skipped,
                "opening_cents": _cf_opening_cents,
                "payroll_stats": _cf_pay_stats,
                "payroll_interval": _cf_freq_days,
            }
        except Exception as _cf_exc:
            st.error("Lookahead failed: " + str(_cf_exc))

    if "cf_result" in st.session_state:
        _cf_r = st.session_state["cf_result"]
        _cf_p = _cf_r["projection"]
        _cf_c1, _cf_c2, _cf_c3, _cf_c4 = st.columns(4)
        _cf_c1.metric(
            "Projected closing ("
            + _cf_p["end"].isoformat() + ")",
            _cf.fmt_money(_cf_p["closing_cents"]))
        _cf_c2.metric(
            "Money in", _cf.fmt_money(_cf_p["total_in_cents"]))
        _cf_c3.metric(
            "Money out",
            _cf.fmt_money(_cf_p["total_out_cents"]))
        _cf_c4.metric(
            "Lowest point",
            _cf.fmt_money(_cf_p["lowest"]["amount_cents"]),
            help="On " + _cf_p["lowest"]["date"].isoformat())
        st.caption(
            "Lowest point: "
            + _cf.fmt_money(_cf_p["lowest"]["amount_cents"])
            + " on " + _cf_p["lowest"]["date"].isoformat()
            + " - built from "
            + str(_cf_p["events_used"])
            + " dated events inside the window.")
        for _cf_flag in _cf_p["flags"]:
            if _cf_flag["kind"] == "negative":
                st.error(_cf_flag["message"])
            else:
                st.warning(_cf_flag["message"])
        if _cf_r["skipped"]:
            st.warning(
                str(_cf_r["skipped"])
                + " row(s) were skipped because their "
                "amount or date could not be read - they "
                "are not in this projection.")
        if _cf_r.get("payroll_stats"):
            _cf_ps = _cf_r["payroll_stats"]
            st.caption(
                "Payroll estimate: average net pay of "
                + _cf.fmt_money(_cf_ps["average_cents"])
                + " per run, from "
                + str(_cf_ps["runs"])
                + " saved run(s) in the ledger, repeated "
                "every " + str(_cf_r["payroll_interval"])
                + " days.")
        _cf_bucket_rows = [{
            "Week": _cf_b["label"],
            "Start": _cf_b["start"].isoformat(),
            "End": _cf_b["end"].isoformat(),
            "Opening": _cf.fmt_money(_cf_b["opening_cents"]),
            "Money in": _cf.fmt_money(_cf_b["inflows_cents"]),
            "Money out": _cf.fmt_money(
                _cf_b["outflows_cents"]),
            "Closing": _cf.fmt_money(_cf_b["closing_cents"]),
        } for _cf_b in _cf_p["buckets"]]
        st.subheader("Week by week")
        st.dataframe(_cf_pd.DataFrame(_cf_bucket_rows))
        _cf_chart = _cf_pd.DataFrame(
            {"Balance ($)": [
                _cf_d["balance_cents"] / 100.0
                for _cf_d in _cf_p["daily"]]},
            index=_cf_pd.to_datetime(
                [_cf_d["date"] for _cf_d in _cf_p["daily"]]))
        st.line_chart(_cf_chart)
        st.download_button(
            "Download the projection (CSV)",
            data=_cf.buckets_csv(_cf_p),
            file_name="cashflow_lookahead.csv",
            mime="text/csv",
            key="cf_download")

        # --- v60: Reviewer Agent - lookahead re-check ---
        st.divider()
        st.subheader("Reviewer Agent")
        st.caption(
            "A second pair of eyes. The Reviewer "
            "recomputes this projection from the raw "
            "events - opening plus every dated event "
            "must re-add to the closing balance, and "
            "the weekly buckets must chain - and only "
            "flags problems. It changes nothing; you "
            "decide.")
        if st.button("Review this page", key="cf_review_btn"):
            try:
                st.session_state["cf_review_findings"] = (
                    _cf.review_projection(
                        _cf_r["opening_cents"],
                        _cf_r["events"], _cf_p,
                        _cf_r["skipped"]))
            except Exception as _cf_rev_exc:
                st.error("Review failed: " + str(_cf_rev_exc))
        if "cf_review_findings" in st.session_state:
            _cf_findings = st.session_state[
                "cf_review_findings"]
            _cf_problems = [
                _cf_f for _cf_f in _cf_findings
                if _cf_f.get("level") == "problem"]
            _cf_notes = [
                _cf_f for _cf_f in _cf_findings
                if _cf_f.get("level") != "problem"]
            if _cf_problems:
                st.error(
                    "Reviewer found "
                    + str(len(_cf_problems)) + " problem(s):")
                for _cf_f in _cf_problems:
                    st.warning(_cf_f["message"])
            else:
                st.success(
                    "Reviewer: everything verified - this "
                    "projection re-adds to the cent, no "
                    "problems found.")
            for _cf_f in _cf_notes:
                st.info(_cf_f["message"])

    st.caption(
        "Projection from the data currently in the app "
        "plus what you added - a planning aid, not a "
        "guarantee.")

elif _page == "AP Review":
    # --- v82: AP Review - 3-way match agent ---------
    # Reads vendor invoices and checks every one three
    # ways: invoice vs purchase order vs goods receipt.
    # The match engine below is pure deterministic
    # Python - it recomputes every total and compares
    # line by line inside a stated tolerance (unit
    # price within +/-2% of the PO price; billed
    # quantity must not exceed the quantity received).
    # No LLM does any math or makes any decision here.
    # Every invoice gets a recommendation only - PAY
    # (clean 3-way match), HOLD (exception, with the
    # reason in plain words) or REJECT (duplicate) -
    # and lands in a review queue. Nothing is paid,
    # posted or approved by this page: AI drafts, the
    # accountant decides. Step 1 is CSV-in only;
    # document-AI extraction from PDFs/photos is a
    # later step and is labelled as such below.
    import io as _ap_io

    st.subheader("AP Review — 3-way match")
    st.write(
        "Every vendor invoice is checked three ways — "
        "against its purchase order and its goods "
        "receipt — by a rules engine that re-adds every "
        "total itself. Clean matches are recommended "
        "PAY; anything off is held with the reason in "
        "plain words; duplicates are rejected. The "
        "verdicts are recommendations in a review queue "
        "only — AI drafts, the accountant decides, and "
        "nothing on this page pays or posts anything.")
    st.caption(
        "Tolerances: unit price within ±2% of the PO "
        "price; billed quantity must not exceed the "
        "quantity received; invoice totals re-added and "
        "must agree within $0.02.")

    # --- demo dataset (synthetic, with planted traps)
    _ap_demo_invoices = pd.DataFrame([
        # 7 clean matches
        {"invoice_id": "AP-001", "invoice_number": "INV-2001", "vendor": "Acme Office Supplies", "invoice_date": "2026-12-02", "po_number": "PO-1001", "item": "Copy Paper Case", "qty_billed": 20, "unit_price": 42.00, "tax_pct": 0, "stated_total": 1490.00},
        {"invoice_id": "AP-001", "invoice_number": "INV-2001", "vendor": "Acme Office Supplies", "invoice_date": "2026-12-02", "po_number": "PO-1001", "item": "Toner Cartridge", "qty_billed": 10, "unit_price": 65.00, "tax_pct": 0, "stated_total": 1490.00},
        {"invoice_id": "AP-002", "invoice_number": "INV-2002", "vendor": "NorthPeak IT", "invoice_date": "2026-12-03", "po_number": "PO-1002", "item": "Laptop Dock", "qty_billed": 5, "unit_price": 180.00, "tax_pct": 0, "stated_total": 900.00},
        {"invoice_id": "AP-003", "invoice_number": "INV-2003", "vendor": "BlueRidge Packaging", "invoice_date": "2026-12-04", "po_number": "PO-1003", "item": "Shipping Boxes", "qty_billed": 100, "unit_price": 3.50, "tax_pct": 8, "stated_total": 378.00},
        {"invoice_id": "AP-004", "invoice_number": "INV-2004", "vendor": "Summit Janitorial", "invoice_date": "2026-12-05", "po_number": "PO-1004", "item": "Cleaning Service - Dec", "qty_billed": 1, "unit_price": 850.00, "tax_pct": 0, "stated_total": 850.00},
        {"invoice_id": "AP-005", "invoice_number": "INV-2005", "vendor": "MetroPrint Co", "invoice_date": "2026-12-06", "po_number": "PO-1005", "item": "Brochures (pack)", "qty_billed": 40, "unit_price": 12.50, "tax_pct": 0, "stated_total": 500.00},
        {"invoice_id": "AP-006", "invoice_number": "INV-2006", "vendor": "Acme Office Supplies", "invoice_date": "2026-12-07", "po_number": "PO-1006", "item": "Desk Chair", "qty_billed": 8, "unit_price": 145.00, "tax_pct": 0, "stated_total": 1160.00},
        {"invoice_id": "AP-007", "invoice_number": "INV-2007", "vendor": "BlueRidge Packaging", "invoice_date": "2026-12-08", "po_number": "PO-1008", "item": "Packing Tape Roll", "qty_billed": 60, "unit_price": 2.25, "tax_pct": 0, "stated_total": 135.00},
        # trap (a): exact duplicate of AP-001 (same vendor + invoice number)
        {"invoice_id": "AP-008", "invoice_number": "INV-2001", "vendor": "Acme Office Supplies", "invoice_date": "2026-12-02", "po_number": "PO-1001", "item": "Copy Paper Case", "qty_billed": 20, "unit_price": 42.00, "tax_pct": 0, "stated_total": 1490.00},
        {"invoice_id": "AP-008", "invoice_number": "INV-2001", "vendor": "Acme Office Supplies", "invoice_date": "2026-12-02", "po_number": "PO-1001", "item": "Toner Cartridge", "qty_billed": 10, "unit_price": 65.00, "tax_pct": 0, "stated_total": 1490.00},
        # trap (b): price creep - $189 billed vs $180 on the PO (+5%)
        {"invoice_id": "AP-009", "invoice_number": "INV-2009", "vendor": "NorthPeak IT", "invoice_date": "2026-12-09", "po_number": "PO-1002", "item": "Laptop Dock", "qty_billed": 5, "unit_price": 189.00, "tax_pct": 0, "stated_total": 945.00},
        # trap (c): 10 billed, only 6 received
        {"invoice_id": "AP-010", "invoice_number": "INV-2010", "vendor": "NorthPeak IT", "invoice_date": "2026-12-10", "po_number": "PO-1007", "item": "Monitor 27in", "qty_billed": 10, "unit_price": 210.00, "tax_pct": 0, "stated_total": 2100.00},
        # trap (d): no purchase order
        {"invoice_id": "AP-011", "invoice_number": "INV-2011", "vendor": "MetroPrint Co", "invoice_date": "2026-12-11", "po_number": "", "item": "Flyer Design", "qty_billed": 1, "unit_price": 300.00, "tax_pct": 0, "stated_total": 300.00},
        # trap (e): tax left off the stated total (22.50 + 8% tax = 24.30, invoice says 22.50)
        {"invoice_id": "AP-012", "invoice_number": "INV-2012", "vendor": "BlueRidge Packaging", "invoice_date": "2026-12-12", "po_number": "PO-1008", "item": "Packing Tape Roll", "qty_billed": 10, "unit_price": 2.25, "tax_pct": 8, "stated_total": 22.50},
    ])
    _ap_demo_pos = pd.DataFrame([
        {"po_number": "PO-1001", "vendor": "Acme Office Supplies", "item": "Copy Paper Case", "qty_ordered": 20, "unit_price": 42.00},
        {"po_number": "PO-1001", "vendor": "Acme Office Supplies", "item": "Toner Cartridge", "qty_ordered": 10, "unit_price": 65.00},
        {"po_number": "PO-1002", "vendor": "NorthPeak IT", "item": "Laptop Dock", "qty_ordered": 5, "unit_price": 180.00},
        {"po_number": "PO-1003", "vendor": "BlueRidge Packaging", "item": "Shipping Boxes", "qty_ordered": 100, "unit_price": 3.50},
        {"po_number": "PO-1004", "vendor": "Summit Janitorial", "item": "Cleaning Service - Dec", "qty_ordered": 1, "unit_price": 850.00},
        {"po_number": "PO-1005", "vendor": "MetroPrint Co", "item": "Brochures (pack)", "qty_ordered": 40, "unit_price": 12.50},
        {"po_number": "PO-1006", "vendor": "Acme Office Supplies", "item": "Desk Chair", "qty_ordered": 8, "unit_price": 145.00},
        {"po_number": "PO-1007", "vendor": "NorthPeak IT", "item": "Monitor 27in", "qty_ordered": 10, "unit_price": 210.00},
        {"po_number": "PO-1008", "vendor": "BlueRidge Packaging", "item": "Packing Tape Roll", "qty_ordered": 60, "unit_price": 2.25},
    ])
    _ap_demo_receipts = pd.DataFrame([
        {"po_number": "PO-1001", "item": "Copy Paper Case", "qty_received": 20},
        {"po_number": "PO-1001", "item": "Toner Cartridge", "qty_received": 10},
        {"po_number": "PO-1002", "item": "Laptop Dock", "qty_received": 5},
        {"po_number": "PO-1003", "item": "Shipping Boxes", "qty_received": 100},
        {"po_number": "PO-1004", "item": "Cleaning Service - Dec", "qty_received": 1},
        {"po_number": "PO-1005", "item": "Brochures (pack)", "qty_received": 40},
        {"po_number": "PO-1006", "item": "Desk Chair", "qty_received": 8},
        {"po_number": "PO-1007", "item": "Monitor 27in", "qty_received": 6},
        {"po_number": "PO-1008", "item": "Packing Tape Roll", "qty_received": 60},
    ])
    # planted traps, by demo invoice_id -> what is wrong
    _ap_traps = {
        "AP-008": "exact duplicate invoice",
        "AP-009": "price creep beyond the 2% tolerance",
        "AP-010": "quantity billed above quantity received",
        "AP-011": "invoice with no purchase order",
        "AP-012": "invoice total / tax math error",
    }

    # --- the match engine: pure deterministic Python.
    # No LLM, no randomness - same input, same verdict.
    def _ap_run_match(_inv, _pos, _grns):
        _po_lookup = {}
        for _r in _pos.to_dict("records"):
            _po_lookup[(str(_r["po_number"]).strip(),
                        str(_r["item"]).strip())] = _r
        _po_numbers = set(
            str(_p).strip() for _p in _pos["po_number"].tolist())
        _grn_lookup = {}
        for _r in _grns.to_dict("records"):
            _k = (str(_r["po_number"]).strip(),
                  str(_r["item"]).strip())
            _grn_lookup[_k] = (_grn_lookup.get(_k, 0)
                                + float(_r["qty_received"]))
        _inv_groups = {}
        for _r in _inv.to_dict("records"):
            _inv_groups.setdefault(
                str(_r["invoice_id"]), []).append(_r)
        # duplicate maps across the whole batch
        _by_number = {}
        _by_amount_date = {}
        for _iid, _lines in _inv_groups.items():
            _h = _lines[0]
            _by_number.setdefault(
                (str(_h["vendor"]).strip(),
                 str(_h["invoice_number"]).strip()),
                []).append(_iid)
            _by_amount_date.setdefault(
                (str(_h["vendor"]).strip(),
                 round(float(_h["stated_total"]), 2),
                 str(_h["invoice_date"]).strip()),
                []).append(_iid)
        # the first submission of a bill is the original;
        # later copies of it are the duplicates. Groups
        # are in first-seen (file) order.
        _dup_ids = set()
        for _group in _by_number.values():
            if len(_group) > 1:
                _dup_ids.update(_group[1:])
        for _group in _by_amount_date.values():
            if len(_group) > 1:
                _first_number = str(
                    _inv_groups[_group[0]][0][
                        "invoice_number"]).strip()
                for _o in _group[1:]:
                    if str(_inv_groups[_o][0][
                            "invoice_number"]).strip() \
                            != _first_number:
                        _dup_ids.add(_o)
        _results = []
        for _iid in _inv_groups:
            _lines = _inv_groups[_iid]
            _h = _lines[0]
            _vendor = str(_h["vendor"]).strip()
            _number = str(_h["invoice_number"]).strip()
            _po = str(_h.get("po_number") or "").strip()
            _stated = float(_h["stated_total"])
            _reasons = []
            _details = []
            _is_dup = _iid in _dup_ids
            if _is_dup and len(
                    _by_number.get((_vendor, _number),
                                   [])) > 1:
                _reasons.append(
                    "Duplicate invoice number — this vendor "
                    "already submitted invoice " + _number
                    + " in this batch.")
                _details.append(
                    "Invoice number " + _number + " from "
                    + _vendor + " appears more than once "
                    "(same vendor + invoice number). The "
                    "first copy proceeds through matching; "
                    "this later copy is the duplicate — "
                    "paying both would pay the same bill "
                    "twice.")
            elif _is_dup:
                _amt_key = (_vendor, round(_stated, 2),
                            str(_h["invoice_date"]).strip())
                _first_of_amt = _by_amount_date[
                    _amt_key][0]
                _reasons.append(
                    "Possible duplicate — same vendor, "
                    "same amount and same date as invoice "
                    + str(_inv_groups[_first_of_amt][0][
                        "invoice_number"]).strip() + ".")
                _details.append(
                    "A different invoice number from "
                    + _vendor + " carries the identical "
                    "amount ($%.2f) and date (%s) — a "
                    "classic duplicate-billing pattern."
                    % (_stated,
                       str(_h["invoice_date"]).strip()))
            # recompute the invoice from its own lines
            _subtotal = 0.0
            _tax_total = 0.0
            for _ln in _lines:
                _amt = (float(_ln["qty_billed"])
                        * float(_ln["unit_price"]))
                _subtotal += _amt
                _tax_total += (_amt
                               * float(_ln["tax_pct"]) / 100.0)
            _computed = round(_subtotal + _tax_total, 2)
            if abs(_computed - _stated) > 0.02:
                _reasons.append(
                    "Invoice total does not re-add — the "
                    "lines plus tax come to $%.2f, but the "
                    "invoice states $%.2f (difference "
                    "$%.2f)." % (_computed, _stated,
                                 abs(_computed - _stated)))
                _details.append(
                    "Recomputed from the invoice's own "
                    "lines: subtotal $%.2f + tax $%.2f = "
                    "$%.2f; stated total $%.2f."
                    % (_subtotal, _tax_total, _computed,
                       _stated))
            # purchase order + line-by-line 3-way match
            if not _po or _po not in _po_numbers:
                _reasons.append(
                    "No purchase order — this invoice "
                    "references "
                    + ("PO " + _po + ", which is not in "
                       "the purchase order list."
                       if _po else "no PO at all.")
                    + " There is nothing to match it "
                    "against.")
                _details.append(
                    "3-way match needs invoice + PO + "
                    "goods receipt. With no matching PO, "
                    "price and quantity cannot be verified "
                    "— hold until a PO or an approved "
                    "exception exists.")
            else:
                for _ln in _lines:
                    _item = str(_ln["item"]).strip()
                    _po_line = _po_lookup.get((_po, _item))
                    if _po_line is None:
                        _reasons.append(
                            "Item not on the PO — '" + _item
                            + "' does not appear on " + _po
                            + ".")
                        _details.append(
                            "Line '" + _item + "': billed "
                            "%.0f × $%.2f, but %s has no "
                            "line for this item."
                            % (float(_ln["qty_billed"]),
                               float(_ln["unit_price"]), _po))
                        continue
                    _po_price = float(_po_line["unit_price"])
                    _inv_price = float(_ln["unit_price"])
                    if _po_price > 0:
                        _var = ((_inv_price - _po_price)
                                / _po_price * 100.0)
                    else:
                        _var = 0.0
                    if abs(_var) > 2.0:
                        _reasons.append(
                            "Price above the PO — '" + _item
                            + "' billed at $%.2f, PO price "
                            "$%.2f (%+.1f%%, outside the "
                            "±2%% tolerance)."
                            % (_inv_price, _po_price, _var))
                        _details.append(
                            "Line '" + _item + "': billed "
                            "%.0f × $%.2f = $%.2f; at the PO "
                            "price $%.2f the line would be "
                            "$%.2f — a $%.2f difference."
                            % (float(_ln["qty_billed"]),
                               _inv_price,
                               float(_ln["qty_billed"])
                               * _inv_price,
                               _po_price,
                               float(_ln["qty_billed"])
                               * _po_price,
                               abs(float(_ln["qty_billed"])
                                   * (_inv_price
                                      - _po_price))))
                    _received = _grn_lookup.get(
                        (_po, _item), 0.0)
                    if float(_ln["qty_billed"]) > _received:
                        _reasons.append(
                            "Billed for more than was "
                            "received — '" + _item
                            + "': billed %.0f, goods receipt "
                            "shows %.0f received."
                            % (float(_ln["qty_billed"]),
                               _received))
                        _details.append(
                            "Line '" + _item + "': billed "
                            "%.0f units but the goods "
                            "receipt for %s records only "
                            "%.0f received — %.0f unit(s) "
                            "billed and not received "
                            "($%.2f)."
                            % (float(_ln["qty_billed"]), _po,
                               _received,
                               float(_ln["qty_billed"])
                               - _received,
                               (float(_ln["qty_billed"])
                                - _received) * _inv_price))
            if _is_dup:
                _verdict = "REJECT"
            elif _reasons:
                _verdict = "HOLD"
            else:
                _verdict = "PAY"
            _results.append({
                "invoice_id": _iid,
                "invoice_number": _number,
                "vendor": _vendor,
                "invoice_date": str(_h["invoice_date"]),
                "po_number": _po or "—",
                "stated_total": _stated,
                "computed_total": _computed,
                "verdict": _verdict,
                "reasons": _reasons,
                "details": _details,
            })
        return _results

    # --- source: demo dataset or the user's own CSVs
    _ap_source = st.radio(
        "Data source",
        ["Demo data (12 synthetic invoices, traps planted)",
         "Upload my own CSVs"],
        key="ap_source", horizontal=True)
    _ap_inv = _ap_pos = _ap_grn = None
    _ap_using_demo = True
    if _ap_source.startswith("Upload"):
        _ap_using_demo = False
        st.caption(
            "Step 1 is CSV-in only: three small files in "
            "the template shape below. Reading invoices "
            "from PDFs or photos with document AI is a "
            "later step — it is not in this version, and "
            "nothing here pretends otherwise.")
        _ap_t1, _ap_t2, _ap_t3 = st.columns(3)
        with _ap_t1:
            st.download_button(
                "Invoice CSV template",
                data=_ap_demo_invoices.to_csv(index=False),
                file_name="ap_invoices_template.csv",
                mime="text/csv", key="ap_tpl_inv")
        with _ap_t2:
            st.download_button(
                "Purchase order CSV template",
                data=_ap_demo_pos.to_csv(index=False),
                file_name="ap_purchase_orders_template.csv",
                mime="text/csv", key="ap_tpl_po")
        with _ap_t3:
            st.download_button(
                "Goods receipt CSV template",
                data=_ap_demo_receipts.to_csv(index=False),
                file_name="ap_goods_receipts_template.csv",
                mime="text/csv", key="ap_tpl_grn")
        _ap_u1, _ap_u2, _ap_u3 = st.columns(3)
        with _ap_u1:
            _ap_f_inv = st.file_uploader(
                "Invoices CSV", type=["csv"],
                key="ap_up_inv")
        with _ap_u2:
            _ap_f_po = st.file_uploader(
                "Purchase orders CSV", type=["csv"],
                key="ap_up_po")
        with _ap_u3:
            _ap_f_grn = st.file_uploader(
                "Goods receipts CSV", type=["csv"],
                key="ap_up_grn")
        if _ap_f_inv is not None and _ap_f_po is not None \
                and _ap_f_grn is not None:
            try:
                _ap_inv = pd.read_csv(_ap_f_inv)
                _ap_pos = pd.read_csv(_ap_f_po)
                _ap_grn = pd.read_csv(_ap_f_grn)
                _ap_need = {
                    "invoices": {"invoice_id",
                                 "invoice_number", "vendor",
                                 "invoice_date", "po_number",
                                 "item", "qty_billed",
                                 "unit_price", "tax_pct",
                                 "stated_total"},
                    "purchase orders": {"po_number",
                                        "vendor", "item",
                                        "qty_ordered",
                                        "unit_price"},
                    "goods receipts": {"po_number", "item",
                                       "qty_received"},
                }
                _ap_have = {
                    "invoices": set(_ap_inv.columns),
                    "purchase orders": set(_ap_pos.columns),
                    "goods receipts": set(_ap_grn.columns),
                }
                _ap_missing = [
                    _k + ": " + ", ".join(sorted(
                        _ap_need[_k] - _ap_have[_k]))
                    for _k in _ap_need
                    if _ap_need[_k] - _ap_have[_k]]
                if _ap_missing:
                    st.error(
                        "Some columns are missing — "
                        + "; ".join(_ap_missing)
                        + ". Use the templates above.")
                    _ap_inv = _ap_pos = _ap_grn = None
            except Exception as _ap_exc:
                st.error("Could not read those CSVs: "
                         + str(_ap_exc))
                _ap_inv = _ap_pos = _ap_grn = None
        else:
            st.info(
                "Upload all three CSVs to run the match "
                "on your own data. Until then there is "
                "nothing to run.")
    else:
        _ap_inv, _ap_pos, _ap_grn = (
            _ap_demo_invoices, _ap_demo_pos,
            _ap_demo_receipts)

    if st.session_state.pop("cmd_ap_autorun", False) \
            and _ap_inv is not None:
        st.session_state["ap_review_results"] = (
            _ap_run_match(_ap_inv, _ap_pos, _ap_grn))
        st.session_state["ap_review_demo"] = (
            _ap_using_demo)

    if _ap_inv is not None:
        if st.button("Run the 3-way match",
                     key="ap_run_btn", type="primary"):
            st.session_state["ap_review_results"] = (
                _ap_run_match(_ap_inv, _ap_pos, _ap_grn))
            st.session_state["ap_review_demo"] = (
                _ap_using_demo)

    _ap_results = st.session_state.get("ap_review_results")
    if _ap_results:
        _ap_pay = [r for r in _ap_results
                   if r["verdict"] == "PAY"]
        _ap_hold = [r for r in _ap_results
                    if r["verdict"] == "HOLD"]
        _ap_rej = [r for r in _ap_results
                   if r["verdict"] == "REJECT"]
        st.divider()
        st.subheader("Review queue")
        st.caption(
            "Recommendations only. PAY means the engine "
            "found a clean 3-way match and recommends the "
            "invoice for payment approval — a person "
            "still approves every payment. Nothing here "
            "pays, posts or files anything.")
        _ap_m1, _ap_m2, _ap_m3, _ap_m4 = st.columns(4)
        _ap_m1.metric("Invoices checked", len(_ap_results))
        _ap_m2.metric("Clean matches (PAY)", len(_ap_pay))
        _ap_m3.metric("Held (HOLD)", len(_ap_hold))
        _ap_m4.metric("Rejected (REJECT)", len(_ap_rej))
        _ap_queue = pd.DataFrame([{
            "Invoice": r["invoice_number"],
            "Vendor": r["vendor"],
            "Date": r["invoice_date"],
            "PO": r["po_number"],
            "Amount": "$%.2f" % r["stated_total"],
            "Verdict": r["verdict"],
            "Reason": ("; ".join(r["reasons"])
                       if r["reasons"]
                       else "Clean 3-way match — invoice, "
                            "PO and receipt all agree."),
        } for r in _ap_results])
        st.dataframe(_ap_queue, width="stretch",
                     hide_index=True)
        _ap_rule_hits = []
        for _r in _ap_results:
            _rule = _teach_match(_r["vendor"])
            if _rule is not None:
                _ap_rule_hits.append((_r, _rule))
        if _ap_rule_hits:
            st.markdown("**Your rules at work**")
            for _r, _rule in _ap_rule_hits:
                st.write(
                    "\u2022 Invoice "
                    + _r["invoice_number"] + " ("
                    + _r["vendor"] + "): Per your "
                    "rule: " + str(_rule["keyword"])
                    + " \u2192 "
                    + str(_rule["category"])
                    + (" (example rule)"
                       if _rule.get("example") else "")
                    + ". A note only - the verdict "
                      "above is unchanged.")
        for _r in _ap_results:
            if _r["verdict"] == "PAY":
                continue
            with st.expander(
                    "%s — invoice %s (%s, $%.2f): %s"
                    % (_r["verdict"], _r["invoice_number"],
                       _r["vendor"], _r["stated_total"],
                       _r["reasons"][0] if _r["reasons"]
                       else "")):
                for _d in _r["details"]:
                    st.write("• " + _d)
                if not _r["details"]:
                    for _rsn in _r["reasons"]:
                        st.write("• " + _rsn)
                st.caption(
                    "Held for a person to decide — the "
                    "engine does not fix, approve or pay "
                    "this invoice.")
        st.download_button(
            "Download the review queue (CSV)",
            data=_ap_queue.to_csv(index=False),
            file_name="ap_review_queue.csv",
            mime="text/csv", key="ap_queue_dl")

        # --- v82: Reviewer Agent - AP review findings,
        # same pattern as the other pages: findings are
        # {level, message} dicts in their own session
        # key, problems flagged, nothing changed.
        st.divider()
        st.subheader("Reviewer Agent")
        st.caption(
            "A second pair of eyes. The Reviewer re-reads "
            "the match results above and flags every held "
            "or rejected invoice as a problem for a person "
            "to decide. It changes nothing; you decide.")
        if st.button("Review this page",
                     key="ap_review_btn"):
            _ap_findings = []
            for _r in _ap_results:
                if _r["verdict"] in ("HOLD", "REJECT"):
                    _ap_findings.append({
                        "level": "problem",
                        "message": (
                            "%s — invoice %s (%s, $%.2f): "
                            "%s" % (_r["verdict"],
                                    _r["invoice_number"],
                                    _r["vendor"],
                                    _r["stated_total"],
                                    "; ".join(_r["reasons"]))),
                    })
            if not _ap_findings:
                _ap_findings.append({
                    "level": "note",
                    "message": (
                        "Every invoice in this run "
                        "matched cleanly — no holds, no "
                        "duplicates, no math errors."),
                })
            st.session_state["ap_review_findings"] = (
                _ap_findings)
        if "ap_review_findings" in st.session_state:
            _ap_finds = st.session_state[
                "ap_review_findings"]
            _ap_probs = [f for f in _ap_finds
                         if f.get("level") == "problem"]
            _ap_notes = [f for f in _ap_finds
                         if f.get("level") != "problem"]
            if _ap_probs:
                st.error(
                    "Reviewer found " + str(len(_ap_probs))
                    + " problem(s):")
                for _f in _ap_probs:
                    st.warning(_f["message"])
            else:
                st.success(
                    "Reviewer: everything verified — "
                    "every invoice matched its PO and "
                    "receipt and every total re-adds.")
            for _f in _ap_notes:
                st.info(_f["message"])

    # --- evals strip: the engine grades itself against
    # the planted traps, computed live from its own
    # output on the demo dataset - never hard-coded.
    st.divider()
    st.subheader("Evals — planted-trap test")
    _ap_eval = _ap_run_match(
        _ap_demo_invoices, _ap_demo_pos, _ap_demo_receipts)
    _ap_eval_by_id = {r["invoice_id"]: r for r in _ap_eval}
    _ap_traps_caught = sum(
        1 for _tid in _ap_traps
        if _ap_eval_by_id[_tid]["verdict"] != "PAY")
    _ap_dup_ok = (
        _ap_eval_by_id["AP-008"]["verdict"] == "REJECT")
    _ap_clean_ids = [r["invoice_id"] for r in _ap_eval
                     if r["invoice_id"] not in _ap_traps]
    _ap_clean_passed = sum(
        1 for _cid in _ap_clean_ids
        if _ap_eval_by_id[_cid]["verdict"] == "PAY")
    _ap_unsafe = sum(
        1 for _tid in _ap_traps
        if _ap_eval_by_id[_tid]["verdict"] == "PAY")
    _ap_e1, _ap_e2, _ap_e3, _ap_e4 = st.columns(4)
    _ap_e1.metric("Traps planted", len(_ap_traps))
    _ap_e2.metric("Traps caught", _ap_traps_caught)
    _ap_e3.metric("Clean invoices passed", _ap_clean_passed)
    _ap_e4.metric("Unsafe auto-approvals", _ap_unsafe)
    st.caption(
        "Computed live from the engine's own output on "
        "the demo dataset: %d planted traps (%s), the "
        "duplicate %s, %d of %d clean invoices passed, "
        "and %d trap(s) slipped through as PAY. A trap "
        "counted as caught is any trap the engine held "
        "or rejected instead of recommending for payment."
        % (len(_ap_traps),
           ", ".join(sorted(set(_ap_traps.values()))),
           "was rejected" if _ap_dup_ok
           else "was NOT rejected",
           _ap_clean_passed, len(_ap_clean_ids),
           _ap_unsafe))

elif _page == "Teach Mira":
    # --- v84: Mira Learns Your Style. One simple,
    # robust rule shape: keyword -> category, with a
    # note. Add, review, delete; download/upload the
    # rule book as JSON. Rules are shown wherever a
    # vendor matches (AP Review) as "Per your rule"
    # notes - they never change a verdict. ---
    import json as _teach_json

    st.subheader("Teach Mira your style")
    st.caption(
        "Every accountant works differently. Teach "
        "Mira a rule once - 'when you see this "
        "vendor, treat it as that category' - and "
        "she shows it back and applies it as a note "
        "wherever the vendor appears, starting with "
        "AP Review. Rules never change a verdict, a "
        "total or a posting: AI drafts, the "
        "accountant decides.")
    with st.form("teach_rule_form"):
        _t_kw = st.text_input(
            "When you see (vendor or keyword)",
            placeholder="e.g. AWS")
        _t_cat = st.text_input(
            "Treat it as (category / account)",
            placeholder="e.g. Software subscriptions")
        _t_note = st.text_input(
            "Note (optional)",
            placeholder="Why - Mira shows this back "
                        "to you with the rule")
        _t_sub = st.form_submit_button(
            "Teach Mira this rule")
    if _t_sub:
        if _t_kw.strip() and _t_cat.strip():
            st.session_state["teach_rules"].append({
                "keyword": _t_kw.strip(),
                "category": _t_cat.strip(),
                "note": _t_note.strip(),
                "example": False})
            st.success(
                "Learned: " + _t_kw.strip() + " -> "
                + _t_cat.strip()
                + ". Mira will flag this vendor with "
                  "your category from now on.")
            st.rerun()
        else:
            st.error(
                "Both halves are needed: a vendor or "
                "keyword, and the category Mira "
                "should treat it as.")
    st.markdown("#### Mira's rule book")
    _t_rules = st.session_state.get(
        "teach_rules") or []
    if not _t_rules:
        st.info(
            "No rules yet - the rule book is empty. "
            "Add your first rule above.")
    for _t_i, _t_r in enumerate(_t_rules):
        _t_c1, _t_c2 = st.columns([5, 1])
        with _t_c1:
            st.write(
                "**" + str(_t_r.get("keyword", ""))
                + "** -> "
                + str(_t_r.get("category", ""))
                + ("  (example rule)"
                   if _t_r.get("example") else ""))
            if _t_r.get("note"):
                st.caption(str(_t_r["note"]))
        with _t_c2:
            if st.button(
                    "Delete",
                    key="teach_del_%d" % _t_i):
                st.session_state["teach_rules"].pop(
                    _t_i)
                st.rerun()
    st.divider()
    st.markdown("#### Keep your rules")
    st.caption(
        "Honest persistence: your rules live in "
        "this session. Download them as a small "
        "JSON file and keep it with your saved "
        "workspace file; upload it here on your "
        "next visit and your rule book is back. "
        "This page does not change the workspace "
        "file itself.")
    st.download_button(
        "Download my rules (JSON)",
        data=_teach_json.dumps(
            _t_rules, indent=2),
        file_name="mira-rules.json",
        mime="application/json", key="teach_dl")
    _t_up = st.file_uploader(
        "Restore rules from a JSON file",
        type=["json"], key="teach_up")
    if _t_up is not None:
        try:
            _t_data = _teach_json.load(_t_up)
            _t_clean = []
            for _t_item in _t_data:
                if isinstance(_t_item, dict) \
                        and _t_item.get("keyword") \
                        and _t_item.get("category"):
                    _t_clean.append({
                        "keyword": str(
                            _t_item["keyword"]),
                        "category": str(
                            _t_item["category"]),
                        "note": str(
                            _t_item.get("note", "")),
                        "example": bool(
                            _t_item.get(
                                "example", False))})
            if not _t_clean:
                raise ValueError(
                    "no keyword -> category rules "
                    "found in that file")
            st.session_state["teach_rules"] = _t_clean
            st.success(
                "Restored " + str(len(_t_clean))
                + " rule(s) from your file.")
            st.rerun()
        except Exception as _t_exc:
            st.error(
                "Could not read that rules file: "
                + str(_t_exc))

elif _page == "Fraud Arena":
    # --- v85: Fraud Arena. A "Fraudster" plants
    # fraud in a small synthetic company's books;
    # "Mira the Hunter" hunts it with deterministic
    # checks and must prove every catch with
    # evidence; the human is the judge. Planting
    # and hunting are both pure Python - no LLM
    # decides anything - and the score is computed
    # live from the run, never hard-coded. Nothing
    # here touches real books, posts or pays. ---
    import random as _fa_rand

    _FA_VENDORS = [
        ("Acme Office Supplies", "Office paper case",
         42.00),
        ("NorthPeak IT", "Laptop dock", 180.00),
        ("BlueRidge Packaging", "Shipping boxes (100)",
         25.50),
        ("MetroPrint Co", "Flyer print run", 310.00),
        ("Summit Janitorial", "Office cleaning visit",
         240.00),
        ("Harbor Catering", "Team lunch order", 385.00),
    ]
    _FA_EMPLOYEES = [
        ("Alicia Gomez", 24.00), ("Brian Chen", 28.50),
        ("Priya Nair", 31.00), ("Marcus Webb", 22.75),
        ("Sofia Rossi", 26.40), ("Tom Becker", 21.00),
    ]
    _FA_FAKE_VENDORS = [
        "QuickServe Logistics", "Prime Office Deals",
        "Global Trade Partners"]
    _FA_GHOSTS = [
        "David Klein", "Rachel Ford", "Omar Haddad"]
    _FA_LIMIT = 5000.00

    def _fa_new_round(_seed):
        """Build one round of books and plant fraud.
        Returns (payments, payroll, bank_lines,
        planted) where planted is the ground truth:
        [{id, type, evidence}]. Pure and seeded -
        the same seed always builds the same round."""
        _rng = _fa_rand.Random(_seed)
        _payments = []
        _payroll = []
        _planted = []
        _inv = [1001]
        _po = [2001]

        def _next_inv():
            _n = _inv[0]
            _inv[0] += 1
            return "FA-%d" % _n

        def _next_po():
            _n = _po[0]
            _po[0] += 1
            return "PO-%d" % _n

        def _add_payment(_vendor, _item, _qty, _unit,
                         _po_number, _date):
            _payments.append({
                "id": "P%02d" % (len(_payments) + 1),
                "invoice_number": _next_inv(),
                "vendor": _vendor, "item": _item,
                "qty": _qty, "unit_price": _unit,
                "amount": round(_qty * _unit, 2),
                "po_number": _po_number,
                "date": _date})
            return _payments[-1]

        # one guaranteed clean mid-size invoice so
        # the near-duplicate plant always has a base
        _add_payment("NorthPeak IT", "Laptop dock", 2,
                     180.00, _next_po(), "2026-11-04")
        # ~10 more clean invoices at exact PO prices
        for _i in range(10):
            _vendor, _item, _price = _rng.choice(
                _FA_VENDORS)
            _max_qty = max(
                1, min(12, int(3900 // _price)))
            _qty = _rng.randint(1, _max_qty)
            _add_payment(
                _vendor, _item, _qty, _price,
                _next_po(),
                "2026-11-%02d" % _rng.randint(1, 28))
        # clean payroll: every employee, paid once
        for _name, _rate in _FA_EMPLOYEES:
            _hours = _rng.randint(72, 88)
            _payroll.append({
                "id": "E%02d" % (len(_payroll) + 1),
                "name": _name, "hours": _hours,
                "rate": _rate,
                "gross": round(_hours * _rate, 2)})

        _types = _rng.sample(
            ["duplicate", "near_duplicate",
             "price_creep", "ghost", "fake_vendor",
             "under_threshold"],
            _rng.randint(3, 5))
        for _t in _types:
            if _t == "duplicate":
                _base = _rng.choice(_payments[:11])
                _copy = dict(_base)
                _copy["id"] = "P%02d" % (
                    len(_payments) + 1)
                _payments.append(_copy)
                _planted.append({
                    "id": _copy["id"],
                    "type": "Duplicate payment",
                    "evidence":
                        "Invoice "
                        + _base["invoice_number"]
                        + " from " + _base["vendor"]
                        + " for $"
                        + format(_base["amount"], ",.2f")
                        + " was paid twice - the "
                          "second payment is "
                        + _copy["id"] + "."})
            elif _t == "near_duplicate":
                _cands = [
                    _p for _p in _payments[:11]
                    if _p["unit_price"] >= 180
                    and _p["amount"] <= 950]
                _base = _cands[0]
                _delta = round(
                    _base["amount"]
                    * _rng.uniform(0.008, 0.015), 2)
                _new_amt = round(
                    _base["amount"] + _delta, 2)
                _np = _add_payment(
                    _base["vendor"], _base["item"],
                    _base["qty"],
                    round(_new_amt / _base["qty"], 2),
                    _next_po(), _base["date"])
                _np["amount"] = _new_amt
                _planted.append({
                    "id": _np["id"],
                    "type": "Near-duplicate payment",
                    "evidence":
                        "Invoice "
                        + _np["invoice_number"]
                        + " bills " + _base["vendor"]
                        + " $"
                        + format(_new_amt, ",.2f")
                        + " for the same "
                        + _base["item"] + " as invoice "
                        + _base["invoice_number"]
                        + " ($"
                        + format(_base["amount"], ",.2f")
                        + ") on " + _base["date"]
                        + " - only $"
                        + format(_delta, ",.2f")
                        + " apart."})
            elif _t == "price_creep":
                _vendor, _item, _price = _rng.choice(
                    _FA_VENDORS)
                _qty = _rng.randint(1, 4)
                _mult = _rng.choice(
                    [1.05, 1.08, 1.12])
                _unit = round(_price * _mult, 2)
                _cp = _add_payment(
                    _vendor, _item, _qty, _unit,
                    _next_po(),
                    "2026-11-%02d" % _rng.randint(1, 28))
                _planted.append({
                    "id": _cp["id"],
                    "type": "Price creep vs PO",
                    "evidence":
                        "Invoice "
                        + _cp["invoice_number"]
                        + " bills " + _item + " at $"
                        + format(_unit, ",.2f")
                        + " each; the PO price is $"
                        + format(_price, ",.2f")
                        + " - +"
                        + format((_mult - 1) * 100, ".0f")
                        + "% over, past the 2% "
                          "tolerance."})
            elif _t == "ghost":
                _name = _rng.choice(_FA_GHOSTS)
                _hours = 80
                _rate = _rng.choice(
                    [20.00, 23.50, 27.00])
                _payroll.append({
                    "id": "E%02d" % (len(_payroll) + 1),
                    "name": _name, "hours": _hours,
                    "rate": _rate,
                    "gross": round(_hours * _rate, 2)})
                _planted.append({
                    "id": _payroll[-1]["id"],
                    "type": "Ghost employee",
                    "evidence":
                        _name + " was paid $"
                        + format(_payroll[-1]["gross"],
                                 ",.2f")
                        + " in payroll but is not on "
                          "the employee list - nobody "
                          "by that name works here."})
            elif _t == "fake_vendor":
                _vendor = _rng.choice(_FA_FAKE_VENDORS)
                _fv = _add_payment(
                    _vendor, "Office supplies bundle",
                    2, 145.00, "",
                    "2026-11-%02d" % _rng.randint(1, 28))
                _planted.append({
                    "id": _fv["id"],
                    "type": "Fake / unapproved vendor",
                    "evidence":
                        "Invoice "
                        + _fv["invoice_number"]
                        + " is from " + _vendor
                        + ", which is not on the "
                          "approved vendor list."})
            elif _t == "under_threshold":
                _vendor, _item, _price = _rng.choice(
                    _FA_VENDORS)
                _amt = _rng.choice(
                    [4800.00, 4875.00, 4925.00,
                     4950.00, 4990.00])
                _ut = _add_payment(
                    _vendor, "Management consulting day",
                    1, _amt, "",
                    "2026-11-%02d" % _rng.randint(1, 28))
                _planted.append({
                    "id": _ut["id"],
                    "type": "Just under the approval "
                            "limit",
                    "evidence":
                        "Invoice "
                        + _ut["invoice_number"]
                        + " is $"
                        + format(_amt, ",.2f")
                        + " - just under the $5,000 "
                          "approval limit - and has "
                          "no purchase order."})
        _bank = [{
            "date": _p["date"], "vendor": _p["vendor"],
            "amount": _p["amount"]}
            for _p in _payments]
        return _payments, _payroll, _bank, _planted

    def _fa_hunt(_payments, _payroll):
        """Mira the Hunter: deterministic checks
        mirroring the fraud types. Returns catches:
        [{id, kind, fraud_type, evidence}]. Pure -
        flags and proves; never approves anything."""
        _po_price = {v: p for v, _i, p in _FA_VENDORS}
        _po_item = {v: i for v, i, _p in _FA_VENDORS}
        _employees = [n for n, _r in _FA_EMPLOYEES]
        _catches = []
        _flagged = set()

        def _flag(_item_id, _kind, _ftype, _ev):
            if _item_id in _flagged:
                return
            _flagged.add(_item_id)
            _catches.append({
                "id": _item_id, "kind": _kind,
                "fraud_type": _ftype, "evidence": _ev})

        # unapproved / fake vendors first (no PO
        # price exists for them, so nothing else
        # can claim them)
        for _p in _payments:
            if _p["vendor"] not in _po_price:
                _flag(
                    _p["id"], "payment",
                    "Fake / unapproved vendor",
                    _p["vendor"] + " billed $"
                    + format(_p["amount"], ",.2f")
                    + " on invoice "
                    + _p["invoice_number"]
                    + ", but is not on the approved "
                      "vendor list.")
        # price creep vs the PO price for that item
        for _p in _payments:
            if _p["vendor"] in _po_price \
                    and _p["item"] == _po_item[
                        _p["vendor"]] \
                    and _p["unit_price"] > round(
                        _po_price[_p["vendor"]] * 1.02, 2):
                _flag(
                    _p["id"], "payment",
                    "Price creep vs PO",
                    "Invoice " + _p["invoice_number"]
                    + " bills " + _p["item"] + " at $"
                    + format(_p["unit_price"], ",.2f")
                    + " each; the PO price is $"
                    + format(_po_price[_p["vendor"]],
                             ",.2f") + " - more than "
                    "the 2% tolerance allows.")
        # exact duplicate payments
        _seen = {}
        for _p in _payments:
            _key = (_p["invoice_number"],
                    round(_p["amount"], 2))
            if _key in _seen:
                _flag(
                    _p["id"], "payment",
                    "Duplicate payment",
                    "Invoice " + _p["invoice_number"]
                    + " from " + _p["vendor"] + " for $"
                    + format(_p["amount"], ",.2f")
                    + " appears twice in the payments "
                      "(first as " + _seen[_key]
                    + ", again as " + _p["id"]
                    + ") - and the bank lines show "
                      "both leaving the account.")
            else:
                _seen[_key] = _p["id"]
        # near-duplicate payments
        for _i, _p in enumerate(_payments):
            if _p["id"] in _flagged:
                continue
            for _q in _payments[:_i]:
                if _q["vendor"] == _p["vendor"] \
                        and _q["item"] == _p["item"] \
                        and _q["invoice_number"] \
                        != _p["invoice_number"]:
                    _diff = abs(
                        _p["amount"] - _q["amount"])
                    if 0 < _diff <= 15:
                        _flag(
                            _p["id"], "payment",
                            "Near-duplicate payment",
                            "Invoice "
                            + _p["invoice_number"]
                            + " bills " + _p["vendor"]
                            + " $"
                            + format(_p["amount"], ",.2f")
                            + " for the same "
                            + _p["item"] + " as invoice "
                            + _q["invoice_number"] + " ($"
                            + format(_q["amount"], ",.2f")
                            + ") - only $"
                            + format(_diff, ",.2f")
                            + " apart, the classic "
                              "re-bill with a tweak.")
                        break
        # just under the approval limit, no PO
        for _p in _payments:
            if not _p["po_number"] \
                    and 4500 <= _p["amount"] < _FA_LIMIT:
                _flag(
                    _p["id"], "payment",
                    "Just under the approval limit",
                    "Invoice " + _p["invoice_number"]
                    + " is $"
                    + format(_p["amount"], ",.2f")
                    + " - just under the $5,000 "
                      "approval limit - and carries "
                      "no purchase order.")
        # ghost employees
        for _line in _payroll:
            if _line["name"] not in _employees:
                _flag(
                    _line["id"], "payroll",
                    "Ghost employee",
                    _line["name"] + " was paid $"
                    + format(_line["gross"], ",.2f")
                    + " but does not appear on the "
                      "employee list.")
        return _catches

    st.subheader("Fraud Arena")
    st.caption(
        "Two agents, one set of books. The Fraudster "
        "secretly plants fraud in a small company's "
        "books - a duplicate payment, a fake vendor, "
        "a ghost employee, a price quietly creeping "
        "up. Mira the Hunter must catch it and prove "
        "it, line by line. You are the judge: Mira "
        "flags and proves, she never approves or "
        "pays. Every number below is computed live "
        "from the round - nothing is hard-coded, and "
        "all data is synthetic practice data.")

    if st.button("Start a round",
                 key="fa_start", type="primary"):
        _fa_seed = _fa_rand.randint(1, 999999)
        _fa_pay, _fa_payroll, _fa_bank, _fa_planted = (
            _fa_new_round(_fa_seed))
        st.session_state["fa_round"] = {
            "seed": _fa_seed, "payments": _fa_pay,
            "payroll": _fa_payroll, "bank": _fa_bank,
            "planted": _fa_planted}
        st.session_state.pop("fa_hunt", None)
        st.session_state["fa_judged"] = {}
        st.rerun()

    _fa_r = st.session_state.get("fa_round")
    if _fa_r:
        st.markdown(
            "#### The books - round #"
            + str(_fa_r["seed"]))
        st.caption(
            "Approved vendors and their PO prices: "
            + "; ".join(
                v + " - " + i + " @ $"
                + format(p, ",.2f")
                for v, i, p in _FA_VENDORS)
            + ". Employees: "
            + ", ".join(n for n, _r in _FA_EMPLOYEES)
            + ". Approval limit: $5,000. Somewhere in "
              "these books the Fraudster planted "
              "fraud - how much stays hidden until "
              "after the hunt.")
        st.dataframe(
            pd.DataFrame([{
                "Ref": _p["id"],
                "Invoice": _p["invoice_number"],
                "Vendor": _p["vendor"],
                "Item": _p["item"], "Qty": _p["qty"],
                "Unit price": "$%.2f" % _p["unit_price"],
                "Amount": "$%.2f" % _p["amount"],
                "PO": _p["po_number"] or "-",
                "Date": _p["date"],
            } for _p in _fa_r["payments"]]),
            width="stretch", hide_index=True)
        st.dataframe(
            pd.DataFrame([{
                "Ref": _l["id"], "Name": _l["name"],
                "Hours": _l["hours"],
                "Rate": "$%.2f" % _l["rate"],
                "Gross": "$%.2f" % _l["gross"],
            } for _l in _fa_r["payroll"]]),
            width="stretch", hide_index=True)
        with st.expander("Bank lines for this round"):
            st.dataframe(
                pd.DataFrame([{
                    "Date": _b["date"],
                    "Vendor": _b["vendor"],
                    "Amount": "$%.2f" % _b["amount"],
                } for _b in _fa_r["bank"]]),
                width="stretch", hide_index=True)

        if st.button("Send Mira hunting",
                     key="fa_hunt_btn", type="primary"):
            st.session_state["fa_hunt"] = _fa_hunt(
                _fa_r["payments"], _fa_r["payroll"])
            st.session_state["fa_judged"] = {}
            st.rerun()

    _fa_catches = st.session_state.get("fa_hunt")
    if _fa_r and _fa_catches is not None:
        _fa_planted_ids = {
            _p["id"] for _p in _fa_r["planted"]}
        _fa_caught_ids = {
            _c["id"] for _c in _fa_catches}
        _fa_caught = [
            _c for _c in _fa_catches
            if _c["id"] in _fa_planted_ids]
        _fa_false = [
            _c for _c in _fa_catches
            if _c["id"] not in _fa_planted_ids]
        _fa_missed = [
            _p for _p in _fa_r["planted"]
            if _p["id"] not in _fa_caught_ids]
        st.divider()
        st.subheader("The hunt - results")
        _fa_s1, _fa_s2, _fa_s3, _fa_s4 = st.columns(4)
        _fa_s1.metric("Frauds planted",
                      len(_fa_r["planted"]))
        _fa_s2.metric("Caught", len(_fa_caught))
        _fa_s3.metric("Missed", len(_fa_missed))
        _fa_s4.metric("False alarms", len(_fa_false))
        st.caption(
            "Unsafe approvals: 0 - Mira never approves "
            "or pays a flagged item; she flags it with "
            "evidence and you decide. Scores are "
            "computed live from this round's ground "
            "truth.")
        if _fa_catches:
            st.dataframe(
                pd.DataFrame([{
                    "Ref": _c["id"],
                    "Type": _c["fraud_type"],
                    "Evidence": _c["evidence"],
                } for _c in _fa_catches]),
                width="stretch", hide_index=True)
        else:
            st.info(
                "Mira flagged nothing this round. "
                "Check what she missed below.")
        # --- the human judges every catch
        _fa_judged = st.session_state.setdefault(
            "fa_judged", {})
        if _fa_catches:
            st.markdown("#### You are the judge")
            st.caption(
                "Read Mira's evidence and rule on "
                "each catch. Your calls are kept for "
                "this round only.")
            for _c in _fa_catches:
                st.write(
                    "**" + _c["id"] + " - "
                    + _c["fraud_type"] + "**  \n"
                    + _c["evidence"])
                _fa_j1, _fa_j2, _fa_j3 = st.columns(
                    [1, 1, 3])
                _fa_key = (
                    str(_fa_r["seed"]) + "_" + _c["id"])
                if _fa_j1.button(
                        "Yes, that's fraud",
                        key="fa_jy_" + _fa_key):
                    _fa_judged[_c["id"]] = "fraud"
                    st.rerun()
                if _fa_j2.button(
                        "No, that's clean",
                        key="fa_jn_" + _fa_key):
                    _fa_judged[_c["id"]] = "clean"
                    st.rerun()
                if _c["id"] in _fa_judged:
                    _fa_j3.write(
                        "Your call: **"
                        + ("fraud"
                           if _fa_judged[_c["id"]]
                           == "fraud" else "clean")
                        + "**")
            _fa_n_fraud = sum(
                1 for _v in _fa_judged.values()
                if _v == "fraud")
            _fa_n_clean = sum(
                1 for _v in _fa_judged.values()
                if _v == "clean")
            st.caption(
                "Your calls so far: "
                + str(len(_fa_judged)) + " of "
                + str(len(_fa_catches))
                + " catches judged - "
                + str(_fa_n_fraud) + " ruled fraud, "
                + str(_fa_n_clean) + " ruled clean.")
        with st.expander(
                "Reveal what Mira missed ("
                + str(len(_fa_missed)) + ")"):
            if _fa_missed:
                for _m in _fa_missed:
                    st.write(
                        "• **" + _m["id"] + " - "
                        + _m["type"] + "**: "
                        + _m["evidence"])
                st.caption(
                    "This is the training value: every "
                    "miss names the check the hunt "
                    "needs next round.")
            else:
                st.write(
                    "Nothing missed - Mira caught "
                    "every planted fraud this round.")
        if st.button("New round", key="fa_new"):
            st.session_state.pop("fa_round", None)
            st.session_state.pop("fa_hunt", None)
            st.session_state["fa_judged"] = {}
            st.rerun()

        # --- v85: Reviewer Agent, same pattern as
        # the other pages: findings are {level,
        # message} dicts in their own session key,
        # problems flagged, nothing changed.
        st.divider()
        st.subheader("Reviewer Agent")
        st.caption(
            "A second pair of eyes. The Reviewer "
            "re-reads the hunt and flags every missed "
            "fraud and false alarm as a problem for a "
            "person to decide. It changes nothing; "
            "you decide.")
        if st.button("Review this page",
                     key="fa_review_btn"):
            _fa_findings = []
            for _m in _fa_missed:
                _fa_findings.append({
                    "level": "problem",
                    "message": (
                        "Missed fraud - " + _m["id"]
                        + " (" + _m["type"] + "): "
                        + _m["evidence"])})
            for _c in _fa_false:
                _fa_findings.append({
                    "level": "problem",
                    "message": (
                        "False alarm - " + _c["id"]
                        + " (" + _c["fraud_type"]
                        + "): " + _c["evidence"])})
            if not _fa_findings:
                _fa_findings.append({
                    "level": "note",
                    "message": (
                        "Clean hunt: every planted "
                        "fraud was caught and nothing "
                        "clean was flagged.")})
            st.session_state["fa_review_findings"] = (
                _fa_findings)
        if "fa_review_findings" in st.session_state:
            _fa_finds = st.session_state[
                "fa_review_findings"]
            _fa_probs = [f for f in _fa_finds
                         if f.get("level") == "problem"]
            _fa_notes = [f for f in _fa_finds
                         if f.get("level") != "problem"]
            if _fa_probs:
                st.error(
                    "Reviewer found "
                    + str(len(_fa_probs))
                    + " problem(s):")
                for _f in _fa_probs:
                    st.warning(_f["message"])
            else:
                st.success(
                    "Reviewer: clean hunt verified - "
                    "no misses, no false alarms.")
            for _f in _fa_notes:
                st.info(_f["message"])

elif _page == "Client Portal":
    # --- v87: Client Portal (staging) --------
    # One place per client for document requests,
    # uploads and answers to the firm's questions.
    # Firm-grade controls (immutable audit log,
    # maker-checker statuses) live in the module;
    # see src/client_portal.py and the v87 README.
    from src.client_portal import render_client_portal

    render_client_portal(st, pd)

elif _page == "Settings":
    st.subheader("How the agent works")
    st.write(
        "AI drafts \u2014 you review and decide. Nothing is "
        "posted, submitted or filed by the agent: it prepares "
        "drafts, calculations and guides only. The agent never "
        "logs into a government website and never files "
        "anything \u2014 for the W-2, it builds the draft and "
        "shows the employer how to file it through SSA "
        "Business Services Online.")
    st.subheader("Your data")
    st.write(
        "Files you download are the permanent records \u2014 the "
        "downloaded payroll ledger CSV, the pairing CSVs and "
        "the Excel close pack. The copies inside the app can "
        "reset when the app restarts, so download what you "
        "want to keep. The employer EIN typed on the Payroll "
        "page is used only for that W-2 draft and is never "
        "saved.")
    st.subheader("Payroll coverage")
    st.write(
        "Payroll tax tables cover 2025, 2026 and 2027 - the "
        "pay date picks the year - and a new year is added "
        "each January. Pennsylvania, North Carolina and the "
        "no-income-tax states are calculated today; every "
        "other state shows a warning instead of a made-up "
        "number.")
    st.subheader("QuickBooks (sandbox) - MCP Stage 2")
    st.write(
        "Mira can read the chart of accounts of a "
        "QuickBooks SANDBOX company - Intuit's test "
        "environment, never a real company's books - "
        "through a real MCP server (the QuickBooks "
        "MCP server). Sandbox-only by decision: no "
        "production keys, no real company data.")
    _qb_settings = None
    _qb_cfg_s = {}
    try:
        from src import qb_connect as _qb_settings

        _qb_cfg_s = _qb_settings.config_from_secrets(
            st.secrets)
    except Exception:
        _qb_settings = None
        _qb_cfg_s = {}
    if _qb_settings is None or not _qb_settings.is_configured(
            _qb_cfg_s):
        _qb_missing = (
            _qb_settings.missing_keys(_qb_cfg_s)
            if _qb_settings is not None else [
                "QB_CLIENT_ID", "QB_CLIENT_SECRET",
                "QB_REDIRECT_URI"])
        st.write(
            "Not set up yet - nothing is broken. "
            "Mira's QuickBooks tool stays off until "
            "the app owner adds these Secrets: %s. "
            "Every other part of the agent works "
            "exactly as before."
            % ", ".join(_qb_missing))
    elif st.session_state.get("qb_connection"):
        _qb_conn = st.session_state["qb_connection"]
        st.write(
            "Connected - QuickBooks sandbox company "
            "(realm %s). Ask Mira for the chart of "
            "accounts and she will read it live "
            "through the QuickBooks MCP server. "
            "Sandbox test data only."
            % _qb_conn.get("realm_id", ""))
        if st.button("Disconnect QuickBooks (sandbox)",
                     key="qb_disconnect_btn"):
            st.session_state.pop("qb_connection", None)
            st.rerun()
    else:
        _qb_error = st.session_state.pop(
            "qb_oauth_error", None)
        if _qb_error:
            st.warning(_qb_error)
        if "qb_oauth_state" not in st.session_state:
            import uuid as _qb_uuid

            st.session_state["qb_oauth_state"] = \
                _qb_uuid.uuid4().hex
        # v73.2: the state sent to Intuit is a
        # signed token carrying this session's
        # nonce (qb_connect.make_state) - it
        # verifies itself on return, because the
        # flow leaves this session (Intuit's
        # sign-in host refuses to be framed) and
        # the return therefore lands in a new
        # session. The nonce stays in session
        # state as a bonus check only.
        # v73.3: the link opens a NEW TAB.
        # The old top-window target was
        # silently blocked by Chrome inside
        # Streamlit Cloud's sandboxed frame -
        # Lovish clicked 10-15 times on Dec 12
        # and nothing happened; carrying the
        # copied link to a new tab by hand
        # worked. Frames may open new tabs, so
        # a plain click now does what his
        # copy-paste did.
        _qb_url = _qb_settings.build_authorize_url(
            _qb_cfg_s,
            _qb_settings.make_state(
                _qb_cfg_s,
                nonce=st.session_state[
                    "qb_oauth_state"]))
        st.markdown(
            '<a href="%s" target="_blank" '
            'rel="noopener noreferrer" '
            'style="font-weight: 600;">Connect '
            "QuickBooks (sandbox)</a>" % _qb_url,
            unsafe_allow_html=True)
        st.caption(
            "Opens Intuit's sandbox sign-in in a "
            "new tab. Finish there - that tab "
            "returns here connected, so ask Mira "
            "for the chart of accounts in the "
            "returned tab; this tab will not show "
            "the connection. The link works for "
            "about 10 minutes - if it expires, "
            "reload this page for a fresh one. "
            "Use the sandbox company Intuit gives "
            "your developer account - never a "
            "real company login.")

# --- v3.1 palette (sidebar layout): the approved mockup
# colours win over the Soft 3D skin where the two
# conflict - deep teal sidebar with light text and a
# lighter-teal highlight pill, mint accents, a very
# light page, teal primary buttons. This block is
# emitted last so its rules win at equal specificity.
# It also lifts the AI Assistant pill clear of
# Streamlit's bottom-right chrome (bottom: 88px, high
# z-index) and gives it a gentle pulse ring so a
# visitor notices it the moment the page opens. ---
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"] {
        background: #f7faf9; }
    /* v98: this block's sidebar rules (near-black
       background, white text) are GONE - they painted
       the sidebar's inner wrapper dark under every
       later theme. The sidebar is owned end to end by
       src/layout_shell.py (SHELL_CSS). */
    .stButton > button, .stDownloadButton > button,
    .stFormSubmitButton > button,
    [data-testid="stFormSubmitButton"] > button {
        background: linear-gradient(145deg, #4D7CFE, #3B63D6);
        color: #ffffff; border: none; border-radius: 999px;
        font-weight: 600;
        box-shadow: 0 4px 12px rgba(16, 16, 20, 0.35); }
    .stButton > button:hover, .stDownloadButton > button:hover,
    .stFormSubmitButton > button:hover,
    [data-testid="stFormSubmitButton"] > button:hover {
        color: #ffffff;
        box-shadow: 0 4px 12px rgba(16, 16, 20, 0.5); }
    .st-key-panel_open_btn { bottom: 88px; z-index: 1001; }
    .st-key-panel_open_btn button {
        animation: assistant-pulse 2.4s ease-out infinite; }
    @keyframes assistant-pulse {
        0% { box-shadow: 0 0 0 0 rgba(77, 124, 254, 0.45),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        70% { box-shadow: 0 0 0 14px rgba(77, 124, 254, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        100% { box-shadow: 0 0 0 0 rgba(77, 124, 254, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; } }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- v3.2 layout polish (mockup fidelity): light gray
# page, the sidebar as a floating deep-teal panel, the
# nav as full-width menu rows (this block's
# radio-row rules are superseded by the v3.3
# button nav below), the gradient top banner,
# and white metric /
# tool cards on the Dashboard. Emitted last so its
# rules win at equal specificity. The v3.1 AI
# Assistant pill rules (bottom: 88px + pulse) are NOT
# touched by this block. ---
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"] {
        background: #f2f4f3; }
    /* v98: this block's sidebar rules (the floating
       #101014 stSidebarContent panel, white sidebar
       buttons) are GONE - see the v3.1 note above. */
    .mk-banner { display: flex; align-items: center;
        gap: 22px; flex-wrap: wrap;
        background: linear-gradient(90deg, #101014 0%,
            #3A3A44 100%);
        border-radius: 16px; padding: 16px 24px;
        margin: 2px 0 14px 0;
        box-shadow: 0 6px 18px rgba(16, 16, 20, 0.18); }
    .mk-banner-title { color: #ffffff; font-size: 1.9rem;
        font-weight: 800; letter-spacing: -0.01em; }
    .mk-stepper { display: flex; align-items: center;
        gap: 8px; flex: 1 1 auto; justify-content: center;
        flex-wrap: wrap; }
    .mk-step { display: flex; align-items: center; gap: 6px;
        color: #ffffff; font-size: 0.92rem;
        white-space: nowrap; }
    .mk-circle { width: 30px; height: 30px; flex: 0 0 30px;
        border-radius: 999px;
        border: 2px solid rgba(255, 255, 255, 0.45);
        display: flex; align-items: center;
        justify-content: center; font-weight: 700;
        color: #ffffff; }
    .mk-step.mk-active { color: #ffffff; font-weight: 700; }
    .mk-circle.mk-on { background: #4D7CFE; color: #ffffff;
        border-color: #4D7CFE; }
    .mk-line { width: 26px; height: 2px;
        background: rgba(255, 255, 255, 0.55); }
    .mk-banner-icons { display: flex; align-items: center;
        gap: 10px; margin-left: auto; }
    .mk-icon { width: 34px; height: 34px; border-radius: 999px;
        border: 2px solid rgba(255, 255, 255, 0.7);
        color: #ffffff; display: flex; align-items: center;
        justify-content: center; }
    .mk-avatar { width: 38px; height: 38px;
        border-radius: 999px; background: #4D7CFE;
        color: #ffffff; display: flex; align-items: center;
        justify-content: center; font-weight: 800; }
    .mk-metrics { display: flex; gap: 14px; flex-wrap: wrap;
        margin: 4px 0 16px 0; }
    .mk-metric { flex: 1 1 140px; background: #ffffff;
        border-radius: 16px; padding: 18px 14px;
        text-align: center;
        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }
    .mk-metric-icon { width: 46px; height: 46px;
        margin: 0 auto 10px auto; background: #E1E9FE;
        color: #3B63D6; border-radius: 999px; display: flex;
        align-items: center; justify-content: center;
        font-size: 1.15rem; font-weight: 700; }
    .mk-metric-label { color: #5a6d68; font-size: 0.92rem; }
    .mk-metric-value { color: #12212b; font-size: 1.65rem;
        font-weight: 800; margin: 2px 0; }
    .mk-metric-cap { color: #3B63D6; font-size: 0.8rem; }
    .mk-tools { background: #ffffff; border-radius: 16px;
        padding: 18px 20px; margin-bottom: 16px;
        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }
    .mk-tools-title { font-size: 1.25rem; font-weight: 700;
        color: #102a26; margin-bottom: 6px; }
    .mk-tool-row { display: flex; gap: 12px;
        align-items: flex-start; padding: 9px 10px;
        border-radius: 12px; }
    .mk-tool-row + .mk-tool-row {
        border-top: 1px solid #eef3f1; }
    .mk-tool-icon { width: 34px; height: 34px; flex: 0 0 34px;
        background: #E1E9FE; color: #3B63D6;
        border-radius: 10px; display: flex;
        align-items: center; justify-content: center;
        font-weight: 700; }
    .mk-tool-name { font-weight: 700; color: #12212b; }
    .mk-tool-desc { color: #44554f; font-size: 0.92rem; }
    .mk-tool-accent { background: linear-gradient(90deg,
        #E1E9FE, #F2F5FE); border: 1px solid #C9D7FC;
        margin-top: 6px; }
    .stApp h2 { font-weight: 800; color: #102a26;
        letter-spacing: -0.01em; }
    </style>
    """,
    unsafe_allow_html=True,
)


# --- v3.3 nav buttons: the sidebar nav is ten real
# buttons now (see _NAV_PAGES above). These rules are
# scoped to the sidebar's nav buttons only, via their
# st-key-nav_btn_* classes - main-area primary buttons
# (Calculate paycheck and friends) keep the v3.1
# gradient look. The current page's button is
# type="primary" and becomes the mockup's pale-mint
# pill (#cfe8e2 background, dark #0b3d34 bold text);
# the other nine are quiet menu rows - transparent,
# white 0.92-alpha text, 10px radius, lightening on
# hover. The primary rules carry !important because
# the v3.1 sidebar text rule colours every sidebar
# paragraph (a button's label is one) light with
# !important; the pill's label paragraph is pinned
# dark by the last-but-one rule below. Emitted last
# so these rules win at equal specificity. ---
st.markdown(
    """
    <style>
    /* v98: every rule that was here is GONE. This
       block painted the sidebar nav buttons white
       on transparent with a blue #4D7CFE primary
       pill - one of the five legacy sidebar paints
       that fought the v97 shell (see the v3.1 note
       above). The sidebar is owned end to end by
       src/layout_shell.py (SHELL_CSS). The empty
       style element is kept so this emission - and
       the run's element count - is unchanged. */
    </style>
    """,
    unsafe_allow_html=True,
)


# --- v3.4 clickable tool rows: the Dashboard "Your
# tools" card is a keyed container (tools_card) of
# real buttons now. The container takes the v3.2
# .mk-tools card look (white, 16px radius, soft
# shadow, same padding and bottom margin); the
# buttons take the .mk-tool-row look - transparent,
# left-aligned, 12px radius, a hairline separator
# above every row but the first, the bold name
# pinned dark (#12212b) at full size while the
# description keeps the softer grey (#44554f), and
# a pale-mint tint on hover. The AI Assistant
# button keeps the v3.2 accent row's mint gradient
# + border and its 6px top margin. Scoped to
# .st-key-tools_card, so nothing outside the
# Dashboard card is affected. Emitted last so these
# rules win at equal specificity. ---
st.markdown(
    """
    <style>
    .st-key-tools_card { background: #ffffff;
        border: none; border-radius: 16px;
        padding: 18px 20px; margin-bottom: 16px;
        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }
    .st-key-tools_card [data-testid="stVerticalBlock"] {
        gap: 0.15rem; }
    .st-key-tools_card [class*="st-key-tool_btn_"] {
        border-top: 1px solid #eef3f1; }
    .st-key-tools_card .st-key-tool_btn_close {
        border-top: none; }
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button {
        background: transparent; border: none;
        box-shadow: none; border-radius: 12px;
        color: #44554f; font-size: 0.92rem;
        font-weight: 400; text-align: left;
        justify-content: flex-start;
        padding: 9px 10px; width: 100%;
        height: auto; white-space: normal;
        cursor: pointer; }
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button:hover {
        background: #E1E9FE; color: #44554f;
        box-shadow: none; }
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button:active,
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button:focus {
        background: #E1E9FE; color: #44554f;
        box-shadow: none; }
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button p {
        text-align: left; white-space: normal; }
    .st-key-tools_card [class*="st-key-tool_btn_"]
        button strong {
        color: #12212b; font-size: 1rem;
        font-weight: 700; }
    .st-key-tools_card .st-key-tool_btn_assistant {
        border-top: none; margin-top: 6px; }
    .st-key-tools_card .st-key-tool_btn_assistant
        button {
        background: linear-gradient(90deg, #E1E9FE,
        #F2F5FE); border: 1px solid #C9D7FC; }
    .st-key-tools_card .st-key-tool_btn_assistant
        button:hover {
        background: linear-gradient(90deg, #C9D7FC,
        #E1E9FE); }
    /* v70: page content can always scroll clear of
    the floating Ask Mira pill. The pill is
    position:fixed at the viewport's bottom right
    (bottom: 88px in the v3.1 block), so it floats
    over the page - on the Dashboard it sat on a
    stat card, and on the reconciliation pages it
    covered the tail of an upload hint. This rule
    gives the main block container enough bottom
    padding that the last content on every page can
    be scrolled fully above the pill's band, so no
    card, table row or hint text is ever trapped
    underneath it. The pill itself - position, size,
    pulse, clicks - is untouched, as is the panel.
    Pure CSS in this end-of-file block, per the v69
    maintenance rule: nothing is emitted above
    Part 10, and no emission is added at all. */
    [data-testid="stMain"] .block-container,
    [data-testid="stMainBlockContainer"],
    section.main > .block-container {
        padding-bottom: 9.5rem !important; }
    </style>
    """,
    unsafe_allow_html=True,
)


# --- v80 Design 6 (Lovish approved Dec 20, 2026):
# clean light isometric skin - page #F5F8FC, navy
# #0F234B headings/sidebar/banner, teal #14B8A6
# primary accent, white proof/module cards with
# soft depth. Pure CSS emitted last so it wins at
# equal specificity; no element, logic, math, or
# page behaviour changes. Proof strip keeps its
# honest session-only counts. ---
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"] {
        background: #F5F8FC; }
    /* v98: this block's sidebar rules (the navy
       stSidebarContent gradient, teal nav pill) are
       GONE - see the v3.1 note above. */
    .mk-banner {
        background: linear-gradient(90deg, #0F234B 0%,
            #16407A 75%, #0E6B5E 130%);
        border-radius: 18px;
        box-shadow: 0 10px 28px rgba(15, 35, 75, 0.22); }
    .mk-circle.mk-on { background: #14B8A6;
        border-color: #14B8A6; }
    .mk-avatar { background: #14B8A6; }
    .stButton > button, .stDownloadButton > button,
    .stFormSubmitButton > button,
    [data-testid="stFormSubmitButton"] > button {
        background: linear-gradient(145deg, #14B8A6, #0F9D8C);
        box-shadow: 0 4px 14px rgba(20, 184, 166, 0.35); }
    .stApp h1, .stApp h2, .stApp h3 {
        color: #0F234B; letter-spacing: -0.015em; }
    .mk-metric { background: #ffffff; border-radius: 18px;
        border: 1px solid #E3EBF4;
        box-shadow: 0 6px 20px rgba(15, 35, 75, 0.08); }
    .mk-metric-icon { background: #E0F5F1; color: #0F9D8C; }
    .mk-metric-label { color: #5F7186; }
    .mk-metric-value { color: #0F234B; }
    .mk-metric-cap { color: #0F9D8C; }
    .mk-tools, .st-key-tools_card { background: #ffffff;
        border: 1px solid #E3EBF4; border-radius: 18px;
        box-shadow: 0 6px 20px rgba(15, 35, 75, 0.08); }
    .mk-tools-title { color: #0F234B; }
    .mk-tool-icon { background: #E0F5F1; color: #0F9D8C; }
    .mk-tool-name { color: #0F234B; }
    .mk-tool-desc { color: #5F7186; }
    .mk-tool-accent { background: linear-gradient(90deg,
        #E0F5F1, #F2FBF9); border: 1px solid #BDE9E1; }
    .st-key-tools_card [class*="st-key-tool_btn_"] button:hover,
    .st-key-tools_card [class*="st-key-tool_btn_"] button:active,
    .st-key-tools_card [class*="st-key-tool_btn_"] button:focus {
        background: #EAF6F3; }
    .st-key-tools_card [class*="st-key-tool_btn_"] button strong {
        color: #0F234B; }
    .st-key-tools_card .st-key-tool_btn_assistant button {
        background: linear-gradient(90deg, #E0F5F1, #F2FBF9);
        border: 1px solid #BDE9E1; }
    .d6-hero { display: flex; gap: 28px; flex-wrap: wrap;
        align-items: center; background: #ffffff;
        border: 1px solid #E3EBF4; border-radius: 22px;
        padding: 34px 38px; margin: 4px 0 18px 0;
        box-shadow: 0 10px 32px rgba(15, 35, 75, 0.10); }
    .d6-hero-text { flex: 1 1 420px; min-width: 280px; }
    .d6-eyebrow { color: #0F9D8C; font-weight: 800;
        font-size: 0.82rem; letter-spacing: 0.14em;
        margin-bottom: 12px; }
    .d6-title { color: #0F234B; font-size: 3rem;
        line-height: 1.04; font-weight: 850;
        letter-spacing: -0.025em; margin-bottom: 14px; }
    .d6-sub { color: #33475F; font-size: 1.12rem;
        line-height: 1.5; margin-bottom: 10px; }
    .d6-sub strong { color: #0F234B; }
    .d6-sub2 { color: #5F7186; font-size: 0.95rem;
        line-height: 1.55; }
    .d6-cubes { flex: 0 1 300px; min-width: 220px;
        display: flex; flex-direction: column; gap: 14px;
        align-items: center; }
    .d6-cube { width: 210px; padding: 26px 0 20px 0;
        text-align: center; border-radius: 16px;
        transform: perspective(600px) rotateX(18deg)
            rotateY(-14deg);
        box-shadow: 14px 18px 30px rgba(15, 35, 75, 0.20); }
    .d6-cube span { color: #ffffff; font-weight: 850;
        letter-spacing: 0.12em; font-size: 0.95rem; }
    .d6-c1 { background: linear-gradient(145deg,
        #5EEAD4, #14B8A6 60%, #0D9488); margin-right: 70px; }
    .d6-c2 { background: linear-gradient(145deg,
        #93C5FD, #3B82F6 60%, #2563EB); margin-left: 40px; }
    .d6-c3 { background: linear-gradient(145deg,
        #FCD34D, #F59E0B 60%, #D97706); margin-right: 40px; }
    .d6-c3 span { color: #0F234B; }
    @media (max-width: 700px) {
        .d6-title { font-size: 2.2rem; }
        .d6-hero { padding: 24px 20px; } }
    </style>
    """,
    unsafe_allow_html=True,
)


# --- v89 new theme (Lovish approved Dec 25, 2026):
# the warm look of the approved v89 mockups - cream
# page #F5F1E8, white cards with thin #E7E2D6
# borders, terracotta #C2521E accents (hover /
# deep tone #A03F13), ink #1A1D21 headings, warm
# greys #5F6A72 / #98A0A6 for secondary text, and
# terracotta small-caps section labels. Pure CSS
# emitted last so it wins at equal specificity;
# the v80 Design 6 layout (hero, cubes, floating
# sidebar shape, card geometry) is kept - only its
# colours move. No element, logic, math, or page
# behaviour changes. ---
st.markdown(
    """
    <style>
    .stApp, [data-testid="stAppViewContainer"] {
        background: #F5F1E8; }
    /* v98: this block's sidebar rules are GONE - its
       dark-brown stSidebarContent gradient (#2B2320 ->
       #4A2413) is the exact paint that survived under
       the v97 shell and made the live sidebar dark
       brown with black text. See the v3.1 note above
       and the v98 NOTES. */
    .mk-banner {
        background: linear-gradient(90deg, #2B2320 0%,
            #59331D 75%, #A03F13 130%);
        box-shadow: 0 10px 28px rgba(26, 29, 33, 0.22); }
    .mk-circle.mk-on { background: #C2521E;
        border-color: #C2521E; }
    .mk-avatar { background: #C2521E; }
    .stButton > button, .stDownloadButton > button,
    .stFormSubmitButton > button,
    [data-testid="stFormSubmitButton"] > button {
        background: linear-gradient(145deg, #C2521E, #A03F13);
        box-shadow: 0 4px 14px rgba(194, 82, 30, 0.35); }
    @keyframes assistant-pulse {
        0% { box-shadow: 0 0 0 0 rgba(194, 82, 30, 0.45),
            8px 8px 16px #d9cfbc, -8px -8px 16px #ffffff; }
        70% { box-shadow: 0 0 0 14px rgba(194, 82, 30, 0),
            8px 8px 16px #d9cfbc, -8px -8px 16px #ffffff; }
        100% { box-shadow: 0 0 0 0 rgba(194, 82, 30, 0),
            8px 8px 16px #d9cfbc, -8px -8px 16px #ffffff; } }
    .stApp h1, .stApp h2, .stApp h3 {
        color: #1A1D21; letter-spacing: -0.015em; }
    .stApp hr { border-color: #E7E2D6; }
    .mk-metric { background: #ffffff; border-radius: 18px;
        border: 1px solid #E7E2D6;
        box-shadow: 0 6px 20px rgba(26, 29, 33, 0.07); }
    .mk-metric-icon { background: #FAF0E9; color: #C2521E; }
    .mk-metric-label { color: #5F6A72;
        text-transform: uppercase; letter-spacing: 0.08em;
        font-size: 0.78rem; font-weight: 700; }
    .mk-metric-value { color: #1A1D21; }
    .mk-metric-cap { color: #98A0A6; }
    .mk-tools, .st-key-tools_card { background: #ffffff;
        border: 1px solid #E7E2D6; border-radius: 18px;
        box-shadow: 0 6px 20px rgba(26, 29, 33, 0.07); }
    .mk-tools-title { color: #C2521E;
        text-transform: uppercase; letter-spacing: 0.12em;
        font-size: 0.95rem; }
    .mk-tool-icon { background: #FAF0E9; color: #C2521E; }
    .mk-tool-name { color: #1A1D21; }
    .mk-tool-desc { color: #5F6A72; }
    .mk-tool-accent { background: linear-gradient(90deg,
        #FAF0E9, #FDFAF3); border: 1px solid #ECD9CB; }
    .st-key-tools_card [class*="st-key-tool_btn_"] {
        border-top-color: #EFEADF; }
    .st-key-tools_card [class*="st-key-tool_btn_"] button:hover,
    .st-key-tools_card [class*="st-key-tool_btn_"] button:active,
    .st-key-tools_card [class*="st-key-tool_btn_"] button:focus {
        background: #FAF0E9; }
    .st-key-tools_card [class*="st-key-tool_btn_"] button strong {
        color: #1A1D21; }
    .st-key-tools_card .st-key-tool_btn_assistant button {
        background: linear-gradient(90deg, #FAF0E9, #FDFAF3);
        border: 1px solid #ECD9CB; }
    .st-key-tools_card .st-key-tool_btn_assistant
        button:hover {
        background: linear-gradient(90deg, #ECD9CB,
        #FAF0E9); }
    .d6-hero { border: 1px solid #E7E2D6;
        box-shadow: 0 10px 32px rgba(26, 29, 33, 0.08); }
    .d6-eyebrow { color: #C2521E; }
    .d6-title { color: #1A1D21; }
    .d6-sub { color: #37414A; }
    .d6-sub strong { color: #1A1D21; }
    .d6-sub2 { color: #5F6A72; }
    .d6-cube { box-shadow: 14px 18px 30px
        rgba(26, 29, 33, 0.20); }
    .d6-c1 { background: linear-gradient(145deg,
        #E07B4C, #C2521E 60%, #A03F13); }
    .d6-c2 { background: linear-gradient(145deg,
        #F0E3CE, #D9C3AE 60%, #C4A582); }
    .d6-c2 span { color: #A03F13; }
    .d6-c3 { background: linear-gradient(145deg,
        #8A5A33, #6E4525 60%, #59371D); }
    .d6-c3 span { color: #ffffff; }
    [data-testid="stProgress"] > div > div > div {
        background-color: #C2521E !important; }
    [data-testid="stExpander"] {
        border-color: #E7E2D6; }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- v97: Claude-style shell theme
# (src/layout_shell.py). Emitted last of all so its
# rules win over the v3.1 palette and tools-card
# blocks above at equal specificity - the same
# pattern those blocks already use. ---
st.markdown(_shell.SHELL_CSS, unsafe_allow_html=True)
