"""File-format support: .pdf / .docx / .pptx extraction and the
best-effort legacy .doc path. Fixtures are generated in-test with the
same libraries the reader uses (plus LibreOffice for a real .doc)."""

import shutil
import subprocess
import sys

import pytest

from verity import textio
from verity.cli import main as cli_main
from verity.textio import load_text, UnsupportedFileError

KNOWN = "The committee rejected the proposal on Tuesday"
KNOWN2 = "Costs rose 4 percent across the northern district"


# --------------------------------------------------------------------------
# fixture builders
# --------------------------------------------------------------------------

def _make_pdf_bytes(lines: list[str]) -> bytes:
    ops = ["BT", "/F1 14 Tf"]
    y = 750
    for line in lines:
        esc = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        ops.append(f"1 0 0 1 50 {y} Tm ({esc}) Tj")
        y -= 24
    ops.append("ET")
    stream = "\n".join(ops).encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def _make_docx(path, extra: str = "") -> None:
    from docx import Document
    doc = Document()
    doc.add_heading("Quarterly Report", level=1)
    doc.add_paragraph(KNOWN + ".")
    doc.add_paragraph(KNOWN2 + ".")
    if extra:
        doc.add_paragraph(extra)
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Cell alpha"
    table.rows[0].cells[1].text = "Cell beta"
    doc.save(str(path))


def _make_pptx(path, extra: str = "") -> None:
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    box.text_frame.text = KNOWN
    if extra:
        box2 = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
        box2.text_frame.text = extra
    tbl_shape = slide.shapes.add_table(1, 2, Inches(1), Inches(3), Inches(4), Inches(1))
    tbl_shape.table.cell(0, 0).text = "Slide cell one"
    tbl_shape.table.cell(0, 1).text = "Slide cell two"
    notes = slide.notes_slide
    notes.notes_text_frame.text = "Speaker note: mention the Tuesday vote."
    prs.save(str(path))


# --------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------

def test_pdf_extraction(tmp_path):
    p = tmp_path / "sample.pdf"
    p.write_bytes(_make_pdf_bytes([KNOWN, KNOWN2]))
    text = load_text(p)
    assert KNOWN in text
    assert KNOWN2 in text


def test_docx_extraction(tmp_path):
    p = tmp_path / "sample.docx"
    _make_docx(p)
    text = load_text(p)
    assert "Quarterly Report" in text
    assert KNOWN in text
    assert KNOWN2 in text
    assert "Cell alpha" in text  # table cells are read too


def test_pptx_extraction_includes_notes_and_tables(tmp_path):
    p = tmp_path / "sample.pptx"
    _make_pptx(p)
    text = load_text(p)
    assert KNOWN in text
    assert "Slide cell one" in text
    assert "Speaker note: mention the Tuesday vote." in text


# --------------------------------------------------------------------------
# legacy .doc
# --------------------------------------------------------------------------

soffice = shutil.which("soffice") or shutil.which("libreoffice")


@pytest.mark.skipif(soffice is None, reason="LibreOffice needed to build a .doc fixture")
def test_doc_extraction(tmp_path):
    src = tmp_path / "fixture.docx"
    _make_docx(src)
    subprocess.run(
        [soffice, "--headless", "--convert-to", "doc", "--outdir", str(tmp_path),
         str(src)],
        check=True, capture_output=True, timeout=120,
    )
    doc_path = tmp_path / "fixture.doc"
    assert doc_path.exists()
    # The pure-Python piece-table route must work on a real .doc.
    piece_text = textio._doc_text_from_piece_table(doc_path.read_bytes())
    assert KNOWN in piece_text
    # And through the public loader.
    assert KNOWN in load_text(doc_path)


def test_doc_garbage_raises_honest_error(tmp_path, monkeypatch):
    p = tmp_path / "fake.doc"
    p.write_bytes(b"this is not an OLE file at all" * 10)
    # Hide LibreOffice so the fallback cannot mask the error path.
    monkeypatch.setattr(textio.shutil, "which", lambda name: None)
    with pytest.raises(UnsupportedFileError) as excinfo:
        load_text(p)
    msg = str(excinfo.value)
    assert ".docx" in msg  # names the way out
    assert "best effort" in msg


def test_missing_library_gives_install_hint(tmp_path, monkeypatch):
    p = tmp_path / "sample.docx"
    _make_docx(p)
    monkeypatch.setitem(sys.modules, "docx", None)  # import docx -> ImportError
    with pytest.raises(UnsupportedFileError) as excinfo:
        load_text(p)
    assert "esnak-verity[files]" in str(excinfo.value)


def test_unsupported_extension_lists_formats(tmp_path):
    p = tmp_path / "book.epub"
    p.write_bytes(b"nope")
    with pytest.raises(UnsupportedFileError) as excinfo:
        load_text(p)
    assert ".pptx" in str(excinfo.value)


# --------------------------------------------------------------------------
# end to end: verity style on binary inputs
# --------------------------------------------------------------------------

def test_style_end_to_end_on_docx(tmp_path, capsys):
    p = tmp_path / "dirty.docx"
    _make_docx(p, extra="We must delve into the results.")
    assert cli_main(["style", str(p)]) == 0
    out = capsys.readouterr().out
    assert "delve" in out


def test_style_end_to_end_on_pptx(tmp_path, capsys):
    p = tmp_path / "dirty.pptx"
    _make_pptx(p, extra="We must delve into the results.")
    assert cli_main(["style", str(p)]) == 0
    out = capsys.readouterr().out
    assert "delve" in out
