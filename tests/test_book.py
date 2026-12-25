"""Whole-book batch mode: chapter splitting and rollup math.

Splitting tests are pure (no network). The rollup tests feed fabricated
per-chapter result dicts through the pure rollup. One CLI test runs a
tiny folder book fully offline.
"""

from verity.book import (attention_reasons, load_book, rollup_book,
                         split_pages, split_text)
from verity.cli import main as cli_main

WORDS = "The court considered the argument carefully and rejected it. "


def _body(n_words: int) -> str:
    reps = n_words // 9 + 1
    return (WORDS * reps).strip()


# ---------------------------------------------------------------------------
# Splitting: markdown headings
# ---------------------------------------------------------------------------

def test_split_markdown_h1_chapters():
    text = (
        "A short preface line.\n\n"
        "# Chapter 1 — Beginnings\n\n" + _body(400) + "\n\n"
        "# Chapter 2 — Middles\n\n" + _body(400) + "\n\n"
        "# Chapter 3 — Endings\n\n" + _body(400)
    )
    chapters, method = split_text(text, min_chapter_words=100)
    assert "headings" in method
    # The one-line preface is undersized front matter: absorbed, not a chapter.
    assert [c.title for c in chapters] == [
        "Chapter 1 — Beginnings", "Chapter 2 — Middles", "Chapter 3 — Endings"]
    assert all(len(c.text.split()) >= 400 for c in chapters)


def test_split_plain_chapter_lines_and_front_matter():
    text = (
        "Title page and a reasonably long preface. " + _body(200) + "\n\n"
        "Chapter 1: Actus Reus\n" + _body(400) + "\n\n"
        "Chapter 2: Mens Rea\n" + _body(400)
    )
    chapters, method = split_text(text, min_chapter_words=100)
    assert "headings" in method
    assert chapters[0].title == "Front matter"
    assert chapters[1].title.startswith("Chapter 1")
    assert chapters[2].title.startswith("Chapter 2")


def test_split_prose_chapter_mentions_are_not_boundaries():
    text = (
        "# Chapter 1 — Doctrine\n\n" + _body(300) + "\n"
        "Chapter 2 gave you the machine described earlier in this book. "
        "Chapter 2's four states are purposely, knowingly, recklessly, "
        "and negligently, and they matter.\n" + _body(300) + "\n\n"
        "# Chapter 2 — The Machine\n\n" + _body(400)
    )
    chapters, _ = split_text(text, min_chapter_words=100)
    assert len(chapters) == 2
    assert "gave you the machine" in chapters[0].text


# ---------------------------------------------------------------------------
# Splitting: fallback sections
# ---------------------------------------------------------------------------

def test_split_fallback_word_sections():
    text = "\n\n".join(_body(900) for _ in range(6))  # ~5,400 words, no headings
    chapters, method = split_text(text, min_chapter_words=100,
                                  section_words=2000)
    assert "fixed-size" in method
    assert len(chapters) >= 2
    assert [c.title for c in chapters] == \
        [f"Section {i + 1}" for i in range(len(chapters))]
    assert sum(len(c.text.split()) for c in chapters) >= 5000


def test_split_pages_heading_method_maps_pages():
    pages = [
        "Front matter page with some words on it.",
        "Chapter 1: Actus Reus\n" + _body(400),
        "More of chapter one. " + _body(400),
        "Chapter 2: Mens Rea\n" + _body(400),
    ]
    chapters, method = split_pages(pages, min_chapter_words=100)
    assert method == "chapter headings in the extracted PDF text"
    by_title = {c.title: c for c in chapters}
    assert by_title["Chapter 1: Actus Reus"].start_page == 2
    assert by_title["Chapter 2: Mens Rea"].start_page == 4


def test_split_pages_fallback_page_sections():
    pages = ["Just body text page %d. %s" % (i, _body(120)) for i in range(5)]
    chapters, method = split_pages(pages, min_chapter_words=100,
                                   pages_per_section=2)
    assert "fixed-size page sections" in method
    assert len(chapters) == 3
    assert chapters[0].title == "Section 1 (pages 1–2)"
    assert chapters[0].start_page == 1 and chapters[0].end_page == 2
    assert chapters[-1].title == "Section 3 (pages 5–5)"
    assert chapters[-1].start_page == 5 and chapters[-1].end_page == 5


# ---------------------------------------------------------------------------
# Folder loading
# ---------------------------------------------------------------------------

def test_load_book_folder(tmp_path):
    (tmp_path / "ch01-alpha.md").write_text("# Alpha Chapter\n\n" + _body(50))
    (tmp_path / "ch02-beta.md").write_text("# Beta Chapter\n\n" + _body(50))
    (tmp_path / "notes.txt").write_text("Loose notes file.")
    (tmp_path / "cover.jpg").write_bytes(b"\xff\xd8")  # unsupported: skipped
    chapters, split = load_book(tmp_path)
    assert "folder" in split["method"]
    assert [c.title for c in chapters] == \
        ["Alpha Chapter", "Beta Chapter", "notes"]


# ---------------------------------------------------------------------------
# Rollup math
# ---------------------------------------------------------------------------

def _verdict(raw: str, label: str, status: str, source: str = "Crossref"):
    return {"reference": raw, "label": label, "line": 1, "status": status,
            "source": source, "matched_title": "", "matched_year": None,
            "doi": None, "score": 0.0, "differences": [], "note": ""}


def _chapter(title: str, words: int, verdicts: list, internal_pct: float = 0.0,
             grammar_n: int = 0, ai_isms: int = 0) -> dict:
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    return {
        "title": title, "words": words,
        "cite": {"module": "cite", "references_found": len(verdicts),
                 "intext_citations_found": 0, "counts": counts,
                 "orphan_intext_citations": [], "verdicts": verdicts},
        "style": {"module": "style", "ai_ism_total": ai_isms},
        "grammar": {"module": "grammar", "findings_count": grammar_n},
        "similar_internal": {"overlap_percent": internal_pct},
        "similar_external": {"module": "similar", "status": "SKIPPED"},
    }


SHARED = ("He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual "
          "learning for image recognition. Proceedings of the IEEE "
          "Conference on Computer Vision and Pattern Recognition, "
          "238–245. https://doi.org/10.1109/CVPR.2016.90")
ONLY_A = ("Turing, A. M. (1950). Computing machinery and intelligence. "
          "Mind, 59(236), 433–460.")
ONLY_B = ("Nobody, N. (2099). A paper that does not exist. Journal of "
          "Imaginary Results, 1(1), 1–9.")


def test_rollup_dedupes_shared_references():
    ch_a = _chapter("A", 1000, [
        _verdict(SHARED, "He (2016)", "MISMATCH"),
        _verdict(ONLY_A, "Turing (1950)", "VERIFIED"),
    ], internal_pct=1.0, grammar_n=3, ai_isms=1)
    ch_b = _chapter("B", 3000, [
        _verdict(SHARED, "He (2016)", "VERIFIED"),
        _verdict(ONLY_B, "Nobody (2099)", "NOT FOUND"),
    ], internal_pct=3.0, grammar_n=5, ai_isms=2)
    totals = rollup_book([ch_a, ch_b])
    assert totals["words"] == 4000
    assert totals["references_instances"] == 4
    assert totals["references_unique"] == 3
    # The shared reference's best status wins: VERIFIED beats MISMATCH.
    assert totals["verdict_counts_unique"] == \
        {"VERIFIED": 2, "NOT FOUND": 1}
    shared = next(e for e in totals["master_references"]
                  if e["label"] == "He (2016)")
    assert shared["occurrences"] == 2
    assert shared["chapters"] == ["A", "B"]
    assert shared["status"] == "VERIFIED"
    assert totals["internal_overlap_mean_percent"] == 2.0
    assert totals["internal_overlap_max_percent"] == 3.0
    assert totals["grammar_findings_total"] == 8
    assert totals["ai_ism_total"] == 3
    assert totals["external_overlap_weighted_percent"] is None


def test_attention_reasons():
    bad = _chapter("Bad", 1000, [_verdict(ONLY_B, "Nobody (2099)", "NOT FOUND")],
                   internal_pct=4.5)
    bad["similar_external"] = {"module": "similar", "overlap_percent": 6.0,
                               "unattributed_passages": 2}
    reasons = attention_reasons(bad)
    assert any("NOT FOUND" in r for r in reasons)
    assert any("elsewhere in the book" in r for r in reasons)
    assert any("external corpus" in r for r in reasons)
    clean = _chapter("Clean", 1000, [_verdict(ONLY_A, "Turing (1950)", "VERIFIED")])
    clean["similar_external"] = {"module": "similar", "status": "SKIPPED"}
    assert attention_reasons(clean) == []


# ---------------------------------------------------------------------------
# CLI: a tiny folder book, fully offline
# ---------------------------------------------------------------------------

def test_book_cli_offline_folder(tmp_path, capsys):
    book = tmp_path / "book"
    book.mkdir()
    (book / "ch01.md").write_text(
        "# One\n\n" + _body(150) +
        "\n\n## References\n\n" + ONLY_A + "\n")
    (book / "ch02.md").write_text(
        "# Two\n\n" + _body(150) +
        "\n\n## References\n\n" + ONLY_A + "\n")
    rc = cli_main(["book", str(book), "--offline", "--fresh"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Book Report" in out
    assert "1 unique" in out  # the shared reference deduplicates
    assert "Chapters needing attention" in out
