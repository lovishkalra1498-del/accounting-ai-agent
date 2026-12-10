"""mira_speed_patch.py - v52: the speed patch.

Why: uploads and photo reading feel slow next to
ChatGPT/Claude. Two of the causes are fixable inside
this app (the third - Streamlit re-running the whole
app on every tap, on a free tier - is not):

1. Phone photos are huge. A camera photo is commonly
   4000+ px and several MB. It is uploaded to the app,
   then the SAME full-size bytes are base64-encoded and
   sent again to the Claude API by every reader. Claude
   reads a receipt just as well at 1568 px on the
   longest side - that is the maximum its vision
   pipeline uses - so anything bigger is pure transfer
   time. This patch downscales oversized JPEG/PNG/WebP
   images to 1568 px (JPEG, quality 82) before any API
   call, at every image path:
   - chat.py attachment_from_bytes (Mira panel uploads)
   - app.py's top-of-page flexible photo import
     (bank / GL / recurring / bills / payments photos)
   - app.py's bank-statement photo import
   - app.py's Receipt Reader and Invoice Reader
   The reader modules (receipt_import, invoice_import,
   photo_import, flex_import) all accept raw bytes and
   detect the type from the magic bytes, so passing
   them downscaled bytes instead of the uploaded file
   object changes nothing about what they return.
   PDFs and CSVs are never touched.

2. Repeat readings re-bill. Pressing "Read these
   receipts" again, or re-uploading the same file,
   called the API again for bytes it had already read.
   This patch caches extraction results by the MD5 of
   the file's bytes:
   - Receipt/Invoice Reader extractions now go through
     _cached_extract (session-state store keyed by
     content hash). A result carrying an error is NOT
     cached, so a failed read can always be retried.
   - The top-import and bank-statement session caches
     already existed but were keyed by file NAME + SIZE;
     they are now keyed by name + content MD5, so a
     different file with the same name and size can
     never be served the wrong cached reading.
   Mira's panel already prepares an attachment only
   when its content signature changes (v50), and the
   v50.2 call note is already cached by signature, so
   no per-question re-preparation happens there; the
   one preparation that does happen now downscales.

The downscale helper never raises: a non-image, an
already-small image, or an undecodable file comes
back byte-for-byte unchanged, so a strange file can
never break a reader - it just goes up at full size,
exactly as before. EXIF orientation is applied to
the pixels before resizing, so a rotated phone photo
arrives the way the user sees it.

Behaviour preserved: same prompts, same parsing, same
outputs for the same inputs - identical readings,
just faster. No layout or wording changes.

Run from the project root:
    .venv/bin/python mira_speed_patch.py
Aborts, changing nothing, if any anchor is not found
exactly once or the patch is already applied.
"""
import sys

CHAT_PATH = "src/chat.py"
APP_PATH = "src/app.py"

# --- chat.py: the downscale helper --------------------
OLD_C1 = r'''def attachment_from_bytes(name, data):'''

NEW_C1 = r'''def downscale_image_bytes(data):
    """Shrink an oversized photo before it is sent to
    Claude (v52 speed patch).

    Phone photos are often 4000+ px and several MB.
    Claude reads a receipt just as well at 1568 px on
    the longest side - the maximum its vision pipeline
    uses - and the smaller bytes upload and transfer
    much faster. Anything that is not a JPEG/PNG/WebP
    image, is already small enough, or fails to decode
    comes back byte-for-byte unchanged: this helper
    never raises.
    """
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


def attachment_from_bytes(name, data):'''

# --- chat.py: attachments carry the downsized photo ---
OLD_C2 = r'''    return {"kind": "image", "media_type": _media,
            "data_b64": _b64.b64encode(data).decode("ascii"),
            "text": None, "name": _name}'''

NEW_C2 = r'''    _data = downscale_image_bytes(data)
    if _data[:3] == b"\xff\xd8\xff":
        _media = "image/jpeg"
    elif _data[:8] == b"\x89PNG\r\n\x1a\n":
        _media = "image/png"
    return {"kind": "image", "media_type": _media,
            "data_b64": _b64.b64encode(_data).decode("ascii"),
            "text": None, "name": _name}'''

# --- app.py: downscale twin + extraction cache --------
OLD_A1 = r'''def _top_frame(uploaded, kind):'''

NEW_A1 = r'''def _img_downscale(data):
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


def _top_frame(uploaded, kind):'''

# --- app.py: top import cache keyed by content --------
OLD_A2 = r'''    fid = uploaded.name + ":" + str(uploaded.size)'''

NEW_A2 = r'''    import hashlib as _top_hl

    fid = (uploaded.name + ":"
           + _top_hl.md5(uploaded.getvalue()).hexdigest())'''

# --- app.py: top import photos go up downsized --------
OLD_A3 = r'''        if _top_kind(uploaded) == "photo":
            frame = extractor(uploaded)'''

NEW_A3 = r'''        if _top_kind(uploaded) == "photo":
            frame = extractor(
                _img_downscale(uploaded.getvalue()))'''

# --- app.py: statement cache keyed by content ---------
OLD_A4 = r'''        _stmt_id = _stmt_file.name + ":" + str(_stmt_file.size)'''

NEW_A4 = r'''        import hashlib as _stmt_hl

        _stmt_id = (_stmt_file.name + ":"
                    + _stmt_hl.md5(
                        _stmt_file.getvalue()).hexdigest())'''

# --- app.py: statement photos go up downsized ---------
OLD_A5 = r'''                    _stmt_frame = _stmt_photo_extract(_stmt_file)'''

NEW_A5 = r'''                    _stmt_frame = _stmt_photo_extract(
                        _img_downscale(_stmt_file.getvalue()))'''

# --- app.py: receipt reads cached by content ----------
OLD_A6 = r'''                _one_frame, _one_error = _rcpt_extract(_f)'''

NEW_A6 = r'''                _one_frame, _one_error = _cached_extract(
                    "rcpt", _f.getvalue(), _rcpt_extract)'''

# --- app.py: invoice reads cached by content ----------
OLD_A7 = r'''                _one_frame, _one_error = _inv_extract(_f)'''

NEW_A7 = r'''                _one_frame, _one_error = _cached_extract(
                    "inv", _f.getvalue(), _inv_extract)'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(CHAT_PATH, "r", encoding="utf-8") as f:
        chat = f.read()
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    sizes = (("chat.py", _size(chat)),
             ("app.py", _size(app)))

    if ("downscale_image_bytes" in chat
            or "_img_downscale" in app
            or "_cached_extract" in app):
        print("ABORT - the v52 speed patch is already "
              "applied")
        return 1
    for name, text, old in (
            ("chat.py helper", chat, OLD_C1),
            ("chat.py attachment", chat, OLD_C2),
            ("app.py helpers", app, OLD_A1),
            ("app.py top cache id", app, OLD_A2),
            ("app.py top photo", app, OLD_A3),
            ("app.py stmt cache id", app, OLD_A4),
            ("app.py stmt photo", app, OLD_A5),
            ("app.py receipt loop", app, OLD_A6),
            ("app.py invoice loop", app, OLD_A7)):
        if text.count(old) != 1:
            print("ABORT - " + name + " anchor found "
                  + str(text.count(old))
                  + " times (need 1)")
            return 1

    chat = chat.replace(OLD_C1, NEW_C1, 1)
    chat = chat.replace(OLD_C2, NEW_C2, 1)
    app = app.replace(OLD_A1, NEW_A1, 1)
    app = app.replace(OLD_A2, NEW_A2, 1)
    app = app.replace(OLD_A3, NEW_A3, 1)
    app = app.replace(OLD_A4, NEW_A4, 1)
    app = app.replace(OLD_A5, NEW_A5, 1)
    app = app.replace(OLD_A6, NEW_A6, 1)
    app = app.replace(OLD_A7, NEW_A7, 1)

    with open(CHAT_PATH, "w", encoding="utf-8") as f:
        f.write(chat)
    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - chat.py %d -> %d bytes; "
          "app.py %d -> %d bytes"
          % (sizes[0][1], _size(chat),
             sizes[1][1], _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
