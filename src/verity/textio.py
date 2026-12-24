"""Load manuscript text from .md / .txt / .pdf files."""

from __future__ import annotations

import re
from pathlib import Path


class UnsupportedFileError(Exception):
    pass


def load_text(path: str | Path) -> str:
    """Return the plain text of a manuscript file.

    Supports .md, .markdown, .txt directly and .pdf via pypdf
    (text extracted page by page). Raises UnsupportedFileError otherwise.
    """
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in {".md", ".markdown", ".txt"}:
        return p.read_text(encoding="utf-8", errors="replace")
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover
            raise UnsupportedFileError(
                "PDF support needs the 'pypdf' package: pip install pypdf"
            ) from exc
        reader = PdfReader(str(p))
        pages = []
        for page in reader.pages:
            pages.append(page.extract_text() or "")
        return "\n".join(pages)
    raise UnsupportedFileError(
        f"Unsupported file type '{suffix}'. Verity reads .md, .txt and .pdf files."
    )


def strip_markdown(text: str) -> str:
    """Light markdown removal for analysis: links keep their label,
    emphasis markers and heading hashes are dropped."""
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)  # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # links
    text = re.sub(r"[*_]{1,3}", "", text)  # emphasis
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)  # headings
    text = re.sub(r"`{1,3}", "", text)  # code ticks
    return text


def line_number_at(text: str, offset: int) -> int:
    """1-based line number for a character offset."""
    return text.count("\n", 0, offset) + 1
