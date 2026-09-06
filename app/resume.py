"""Résumé PDF → plain text (Wave 7).

The Jobs tab asks for the résumé ONCE, in the GUI: the user uploads a PDF, we extract
its text here, and the client drops that text into an editable textarea the user reviews
and saves (POST /api/profile). We never store the PDF — only the text the user confirms.

pypdf is imported lazily so the rest of the app (scrape / analyze / serve) runs without it
installed until someone actually uploads a PDF. Extraction is best-effort and defensive:
a scanned/image-only PDF yields little or no text, which the caller surfaces as "couldn't
read this PDF — paste your résumé text instead" rather than an error.
"""

from __future__ import annotations


class ResumeExtractError(RuntimeError):
    """pypdf missing, or the bytes aren't a parseable PDF. Carries a user-facing message."""


def extract_pdf_text(data: bytes) -> str:
    """Extract text from a PDF's raw bytes, best-effort, collapsed to tidy paragraphs.

    Raises ResumeExtractError when pypdf isn't installed or the bytes don't parse as a PDF.
    Returns "" (not an error) for a valid PDF that simply has no extractable text — e.g. a
    scanned/image résumé — so the caller can tell "give me a text résumé instead" apart from
    "that wasn't a PDF at all"."""
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:  # dependency not installed — actionable message for the UI
        raise ResumeExtractError(
            "PDF support isn't installed (pip install pypdf). "
            "Paste your résumé text into the box instead."
        ) from exc

    import io

    try:
        reader = PdfReader(io.BytesIO(data))
        parts = [(page.extract_text() or "") for page in reader.pages]
    except (PdfReadError, ValueError, OSError, KeyError) as exc:
        # pypdf raises a grab-bag of these on a truncated/encrypted/non-PDF payload.
        raise ResumeExtractError(
            "Couldn't read that PDF — it may be encrypted or corrupted. "
            "Paste your résumé text into the box instead."
        ) from exc

    return _tidy("\n".join(parts))


def _tidy(text: str) -> str:
    """Collapse pypdf's ragged output: strip trailing spaces per line, drop empty lines, and
    cap runs of blank lines — enough to make the textarea readable without reflowing content."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    out: list[str] = []
    blanks = 0
    for ln in lines:
        if ln.strip():
            out.append(ln)
            blanks = 0
        else:
            blanks += 1
            if blanks <= 1:
                out.append("")
    return "\n".join(out).strip()
