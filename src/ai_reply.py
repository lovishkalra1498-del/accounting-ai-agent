"""Shared helpers for the photo / PDF readers.

sniff_media_type: the file type from its first bytes. A phone or
WhatsApp photo is often JPEG data under a .png name, and the API
rejects a file whose declared type does not match its bytes.

reply_text: the text of a Claude reply. A reply that stopped at
the length limit is missing its last rows, so it is refused with
a clear message instead of being imported as if it were complete.
"""

# Room for a full page of transactions plus the model's own
# thinking, which counts against the same limit.
READER_MAX_TOKENS = 16000


def sniff_media_type(data):
    """Media type from the file's own bytes, or None."""
    if data[:4] == b"%PDF":
        return "application/pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def reply_text(resp):
    """First text block of a reply; ValueError when it was cut off."""
    if getattr(resp, "stop_reason", None) == "max_tokens":
        raise ValueError(
            "This file is too long to read in one go, so some lines "
            "would be missing. Please split it into smaller parts "
            "(for example one page at a time) and try again.")
    for block in resp.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return ""
