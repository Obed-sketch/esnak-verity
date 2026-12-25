"""Load manuscript text from .md / .txt / .pdf / .docx / .doc / .pptx files.

Binary formats are read with the libraries in the ``files`` extra
(``pip install 'esnak-verity[files]'``): pypdf for PDF, python-docx for
.docx, python-pptx for .pptx (slide text plus speaker notes), and olefile
for the legacy .doc piece table. Legacy .doc is best effort — see
``_load_doc`` for the fallback chain and its honest limits.
"""

from __future__ import annotations

import io
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path


class UnsupportedFileError(Exception):
    pass


_INSTALL_HINT = "pip install 'esnak-verity[files]'"

SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".pdf", ".docx", ".doc", ".pptx"}


def load_text(path: str | Path) -> str:
    """Return the plain text of a manuscript file.

    Supports .md/.markdown/.txt directly; .pdf via pypdf (page by page,
    headers/footers left exactly as extracted); .docx via python-docx
    (body paragraphs and table cells, in document order); .pptx via
    python-pptx (every shape's text, including tables and grouped
    shapes, plus speaker notes); .doc (legacy Word) on a best-effort
    basis. Raises UnsupportedFileError for anything else, and for a
    missing optional library (with an install hint).
    """
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in {".md", ".markdown", ".txt"}:
        return p.read_text(encoding="utf-8", errors="replace")
    if suffix == ".pdf":
        return _load_pdf(p)
    if suffix == ".docx":
        return _load_docx(p)
    if suffix == ".doc":
        return _load_doc(p)
    if suffix == ".pptx":
        return _load_pptx(p)
    raise UnsupportedFileError(
        f"Unsupported file type '{suffix}'. Verity reads .md, .txt, .pdf, "
        ".docx, .pptx and .doc (best effort) files."
    )


def _missing(package: str, fmt: str) -> UnsupportedFileError:
    return UnsupportedFileError(
        f"Reading {fmt} files needs the '{package}' package: {_INSTALL_HINT}"
    )


def load_pdf_pages(path: str | Path) -> list[str]:
    """Extract a PDF's text page by page (list index 0 = page 1).

    Used by the book splitter, which needs page boundaries both for
    mapping detected chapter headings to page numbers and for its
    fixed-size page-section fallback.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise _missing("pypdf", "PDF") from exc
    reader = PdfReader(str(path))
    return [page.extract_text() or "" for page in reader.pages]


def _load_pdf(p: Path) -> str:
    return "\n".join(load_pdf_pages(p))


def _load_docx(p: Path) -> str:
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise _missing("python-docx", ".docx") from exc
    document = Document(str(p))
    parts: list[str] = []
    for child in document.element.body.iterchildren():
        if child.tag.endswith("}p"):
            parts.append(Paragraph(child, document).text)
        elif child.tag.endswith("}tbl"):
            for row in Table(child, document).rows:
                for cell in row.cells:
                    parts.append(cell.text)
    return "\n".join(parts)


def _load_pptx(p: Path) -> str:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise _missing("python-pptx", ".pptx") from exc
    prs = Presentation(str(p))
    parts: list[str] = []

    def collect(shapes) -> None:
        for shape in shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        parts.append(cell.text)
            if hasattr(shape, "shapes"):  # group shape: recurse
                collect(shape.shapes)

    for slide in prs.slides:
        collect(slide.shapes)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text
            if notes.strip():
                parts.append(notes)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Legacy .doc (Word 97-2003 binary) — best effort.
#
# A .doc file is an OLE compound container. The main text lives in the
# WordDocument stream, located through the piece table (CLX) stored in the
# 0Table/1Table stream: each piece is either cp1252 ("compressed") or
# UTF-16LE. Parsing that table is the antiword approach and recovers the
# main document story reliably for ordinary files. If the piece-table
# parse fails (exotic/fast-saved files), LibreOffice headless conversion
# is tried when a `soffice` binary is on PATH. If neither works, the
# caller gets an honest error — never silently garbled text.
# ---------------------------------------------------------------------------

def _clean_doc_text(text: str) -> str:
    """Normalise Word control characters; drop field *instruction* text
    (between \\x13 and \\x14) while keeping the field result."""
    out: list[str] = []
    in_instruction = False
    for ch in text:
        code = ord(ch)
        if code == 0x13:
            in_instruction = True
            continue
        if code == 0x14:
            in_instruction = False
            continue
        if code == 0x15:
            continue
        if in_instruction:
            continue
        if ch in "\r\x0b\x0c":
            out.append("\n")
        elif code == 0x07:  # table cell mark
            out.append("\t")
        elif code == 0x1E:  # non-breaking hyphen
            out.append("-")
        elif code == 0x1F:  # optional hyphen
            continue
        elif code < 0x20 and ch not in "\t\n":
            continue
        else:
            out.append(ch)
    return "".join(out)


def _doc_text_from_piece_table(data: bytes) -> str:
    import olefile

    if not olefile.isOleFile(io.BytesIO(data)):
        raise ValueError("not an OLE compound file")
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        if not ole.exists("WordDocument"):
            raise ValueError("no WordDocument stream")
        word = ole.openstream("WordDocument").read()
        if len(word) < 0x01AA:
            raise ValueError("truncated FIB")
        flags = struct.unpack_from("<H", word, 0x000A)[0]
        table_name = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(table_name):
            table_name = "0Table" if ole.exists("0Table") else "1Table"
        if not ole.exists(table_name):
            raise ValueError("no table stream")
        table = ole.openstream(table_name).read()
        ccp_text = struct.unpack_from("<l", word, 0x004C)[0]
        fc_clx = struct.unpack_from("<l", word, 0x01A2)[0]
        lcb_clx = struct.unpack_from("<l", word, 0x01A6)[0]
        if fc_clx < 0 or lcb_clx <= 0 or fc_clx + lcb_clx > len(table):
            raise ValueError("CLX lies outside the table stream")
        clx = table[fc_clx:fc_clx + lcb_clx]

        # Walk the CLX: skip Prc entries (0x01) until the Pcdt (0x02).
        pos = 0
        pcdt: bytes | None = None
        while pos < len(clx):
            kind = clx[pos]
            if kind == 0x01:
                cb = struct.unpack_from("<H", clx, pos + 1)[0]
                pos += 3 + cb
            elif kind == 0x02:
                lcb = struct.unpack_from("<L", clx, pos + 1)[0]
                pcdt = clx[pos + 5:pos + 5 + lcb]
                break
            else:
                raise ValueError(f"unexpected CLX entry type {kind:#x}")
        if pcdt is None or len(pcdt) < 4 or (len(pcdt) - 4) % 12:
            raise ValueError("missing or malformed piece table")

        n = (len(pcdt) - 4) // 12
        cps = struct.unpack_from(f"<{n + 1}l", pcdt, 0)
        pcd_base = 4 * (n + 1)
        parts: list[str] = []
        remaining = ccp_text
        for i in range(n):
            if remaining <= 0:
                break
            count = min(cps[i + 1] - cps[i], remaining)
            if count <= 0:
                continue
            fc_raw = struct.unpack_from("<L", pcdt, pcd_base + 8 * i + 2)[0]
            compressed = bool(fc_raw & 0x40000000)
            fc = fc_raw & 0xBFFFFFFF
            if compressed:
                raw = word[fc // 2: fc // 2 + count]
                parts.append(raw.decode("cp1252", errors="replace"))
            else:
                raw = word[fc: fc + 2 * count]
                parts.append(raw.decode("utf-16-le", errors="replace"))
            remaining -= cps[i + 1] - cps[i]
        text = _clean_doc_text("".join(parts))
        if not text.strip():
            raise ValueError("piece table yielded no text")
        return text
    finally:
        ole.close()


def _doc_text_via_libreoffice(p: Path) -> str | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", "txt:Text",
                 "--outdir", tmp, str(p)],
                capture_output=True, timeout=120,
            )
            if proc.returncode != 0:
                return None
            out = Path(tmp) / (p.stem + ".txt")
            if not out.exists():
                return None
            text = out.read_text(encoding="utf-8", errors="replace")
            return text if text.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


def _load_doc(p: Path) -> str:
    data = p.read_bytes()
    try:
        import olefile  # noqa: F401
        try:
            return _doc_text_from_piece_table(data)
        except Exception:
            pass  # fall through to the LibreOffice route
    except ImportError:
        pass  # olefile missing: the LibreOffice route may still work
    text = _doc_text_via_libreoffice(p)
    if text is not None:
        return text
    raise UnsupportedFileError(
        "Could not extract text from this legacy .doc file. Verity's .doc "
        "support is best effort (OLE piece-table parsing, then LibreOffice "
        "conversion when available). For reliable results, open the file "
        "in Word and Save As .docx, then run Verity on the .docx. "
        f"(Piece-table parsing needs the 'olefile' package: {_INSTALL_HINT})"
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
