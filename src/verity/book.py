"""Whole-book batch mode — `verity book`.

Runs the full audit (cite + similar + style + grammar) chapter by
chapter over a whole book, then rolls the chapters up into one report:
a book summary page (totals, per-chapter score table, chapters needing
attention), a deduplicated master reference table, a book-wide style
profile, and an internal-duplication check (each chapter against every
other chapter of the same book). An optional --corpus directory adds
the usual external-corpus similarity check per chapter.

Input is either a folder of chapter files (one chapter per file) or a
single book file in any format textio reads. Single files are split
into chapters by heading detection — markdown ATX headings or
"Chapter N" lines — and PDFs additionally map each detected chapter
to its starting page. When no chapter headings are detectable the
splitter falls back to fixed-size sections (word-count sections for
text, page-range sections for PDFs) and the report says which method
fired. PDF heading detection works on the extracted text layer and is
imperfect: running heads, tables of contents, and display type that
extracts out of order can all fool it.

Resumability, stated plainly: the citation checker's on-disk API cache
is shared across chapters and across runs, so a reference verified
once is never looked up twice. On top of that, each chapter's module
results are checkpointed on disk (keyed by the chapter's text plus the
run options); re-running the same command reuses finished chapters and
only redoes the rest. --fresh ignores the checkpoints. Internal
duplication is always recomputed from the chapter texts — it is local
and fast, and checkpointing it would save nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .cite import CitationChecker, parse_reference, run_cite
from .grammar import run_grammar
from .legal import LegalChecker
from .similar import (compare, fingerprints, load_corpus, tokenize,
                      _is_attributed, _spans_from_shared)
from .style import run_style
from .textio import (SUPPORTED_SUFFIXES, UnsupportedFileError, load_pdf_pages,
                     load_text, line_number_at, strip_markdown)

DEFAULT_MIN_CHAPTER_WORDS = 300
DEFAULT_SECTION_WORDS = 6000
DEFAULT_PAGES_PER_SECTION = 25

# Attention thresholds (also documented in the README).
INTERNAL_OVERLAP_FLAG = 2.0    # % of a chapter duplicated elsewhere in the book
EXTERNAL_OVERLAP_FLAG = 5.0    # % overlap vs the external corpus
EXTERNAL_UNATTRIBUTED_FLAG = 1.0  # % external overlap, if any of it is unattributed
AI_ISM_FLAG = 5                # AI-ism hits in one chapter


# ---------------------------------------------------------------------------
# Chapter splitting
# ---------------------------------------------------------------------------

@dataclass
class Chapter:
    title: str
    text: str
    start_page: int | None = None
    end_page: int | None = None
    origin: str = ""  # how this chapter was produced (file name / heading / section)


_WORD_RE = re.compile(r"[A-Za-z0-9']+")


def _word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _clean_title(text: str) -> str:
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip(" #\t")


_ATX_H1_RE = re.compile(r"^#\s+(.+?)\s*$")
_ATX_ANY_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_CHAPTER_LINE_RE = re.compile(
    r"^(?:#{1,6}\s*)?(chapter|part|appendix)\s+(\d+|[ivxlcdm]+)\b"
    r"[:.\s—–-]*(.*?)\s*$",
    re.IGNORECASE,
)


def _find_boundaries(lines: list[str]) -> list[tuple[int, str]] | None:
    """Chapter boundary lines as (line index, title), or None.

    Prefers markdown H1 lines; otherwise lines that name a chapter,
    part, or appendix. Needs at least two boundaries to count.
    """
    h1 = [(i, _clean_title(m.group(1)))
          for i, line in enumerate(lines)
          if (m := _ATX_H1_RE.match(line.strip()))]
    if len(h1) >= 2:
        return h1
    named: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if len(stripped) > 160:
            continue
        m = _CHAPTER_LINE_RE.match(stripped)
        if not m:
            continue
        # Prose that merely *mentions* a chapter is not a heading:
        # possessives ("Chapter 2's four states"), lowercase continuations
        # ("Chapter 2 gave you the machine"), closing punctuation
        # ("Chapter 5). Reform…"), and long lines with sentence breaks
        # ("Chapter 10. Tison v. Arizona, 481 U.S. 137…") are body text.
        if re.match(r"(?:#{1,6}\s*)?(?:chapter|part|appendix)\s+"
                    r"(?:\d+|[ivxlcdm]+)'", stripped, re.IGNORECASE):
            continue
        rest = m.group(3)
        if rest:
            if rest[0] in ")],;":
                continue
            first_alpha = re.search(r"[A-Za-z]", rest)
            if first_alpha and first_alpha.group(0).islower():
                continue
            if ". " in rest and len(stripped) > 80:
                continue
            # A case caption heading ("Chapter 10. Tison v. Arizona,
            # 481 U.S. 137 (1987)") carries a parenthesised year or a
            # reporter citation; a chapter title does not.
            if re.search(r"\(\d{4}\)", rest) \
                    or re.search(r"\b\d+\s+(?:U\.S\.|F\.|S\.\s*Ct\.)", rest):
                continue
        title = _clean_title(stripped.lstrip("#").strip())
        if not m.group(3):  # bare "Chapter 3" — borrow the next line as subtitle
            for nxt in lines[i + 1:i + 4]:
                nxt = nxt.strip()
                if not nxt:
                    continue
                nxt_title = _ATX_ANY_RE.match(nxt)
                candidate = _clean_title(nxt_title.group(1)) if nxt_title \
                    else _clean_title(nxt)
                if candidate and len(candidate) < 120 \
                        and not candidate.endswith("."):
                    title = f"{title}: {candidate}"
                break
        named.append((i, title))
    if len(named) >= 2:
        return named
    return None


_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _roman_to_int(tok: str) -> int | None:
    total = 0
    prev = 0
    for ch in reversed(tok.lower()):
        val = _ROMAN_VALUES.get(ch)
        if val is None:
            return None
        total = total - val if val < prev else total + val
        prev = max(prev, val)
    return total or None


def _boundary_number(title: str) -> int | None:
    m = re.search(r"(?:chapter|part|appendix)\s+(\d+|[ivxlcdm]+)\b",
                  title, re.IGNORECASE)
    if not m:
        return None
    tok = m.group(1).lower()
    return int(tok) if tok.isdigit() else _roman_to_int(tok)


def _drop_toc_artifacts(lines: list[str],
                        boundaries: list[tuple[int, str]],
                        max_words: int = 2000) -> list[tuple[int, str]]:
    """Drop small early boundaries that are really table-of-contents lines.

    A boundary is an artifact when the *next* boundary has the same
    title (the TOC repeats the chapter's own heading) or a smaller
    chapter number (TOC order reaches a late chapter before the body
    reaches Chapter 1) — and the segment it opens is small. A boundary
    whose number is smaller than the largest number already seen is
    likewise an artifact when small: real chapter numbers never go
    backwards, but back-matter apparatus (a case appendix grouped by
    chapter) re-uses early chapter titles as group headers. Genuine
    chapters are large, so they are never dropped by these rules.
    """
    bounds = list(boundaries)
    changed = True
    while changed and len(bounds) > 2:
        changed = False
        nums = [_boundary_number(t) for _, t in bounds]
        for i in range(len(bounds) - 1):
            idx, title = bounds[i]
            next_idx, next_title = bounds[i + 1]
            seg_words = _word_count("\n".join(lines[idx:next_idx]))
            if seg_words >= max_words:
                continue
            num, next_num = nums[i], nums[i + 1]
            seen_so_far = [n for n in nums[:i] if n is not None]
            backwards = num is not None and seen_so_far \
                and num < max(seen_so_far)
            if title == next_title or backwards or (
                    num is not None and next_num is not None
                    and num > next_num):
                bounds.pop(i)
                changed = True
                break
    return bounds


def _segments_from_boundaries(
    lines: list[str],
    boundaries: list[tuple[int, str]],
    min_chapter_words: int,
) -> list[tuple[str, str, int, int]]:
    """(title, text, start_line, end_line) segments, small ones merged.

    Text before the first boundary is front matter: its own segment if
    big enough, otherwise absorbed into the first chapter. An
    undersized segment merges into the previous one, and a segment
    whose title repeats the previous segment's title merges into it
    regardless of size — together these neutralise the two ways PDF
    extraction fragments books: tables of contents (many small
    chapter-named segments in a row, absorbed into the front matter)
    and running heads that repeat the chapter title on every page.
    """
    raw: list[tuple[str | None, str, int, int]] = []
    first = boundaries[0][0]
    if first > 0:
        front = "\n".join(lines[:first]).strip()
        if front:
            raw.append((None, front, 0, first - 1))
    for k, (idx, title) in enumerate(boundaries):
        end = boundaries[k + 1][0] if k + 1 < len(boundaries) else len(lines)
        raw.append((title, "\n".join(lines[idx:end]).strip(), idx, end - 1))

    merged: list[tuple[str | None, str, int, int]] = []
    for title, text, s, e in raw:
        if merged and (_word_count(text) < min_chapter_words
                       or (title is not None and title == merged[-1][0])):
            pt, ptext, ps, _ = merged[-1]
            merged[-1] = (pt, ptext + "\n\n" + text, ps, e)
        else:
            merged.append((title, text, s, e))
    # A leading undersized segment (front matter) belongs with chapter 1.
    if len(merged) > 1 and merged[0][0] is None \
            and _word_count(merged[0][1]) < min_chapter_words:
        _, ftext, _, fe = merged.pop(0)
        t, text, s, e = merged[0]
        merged[0] = (t, ftext + "\n\n" + text, s, e)
    out = []
    for n, (title, text, s, e) in enumerate(merged):
        out.append((title or ("Front matter" if n == 0 else f"Chapter {n + 1}"),
                    text, s, e))
    return out


def _fixed_sections(text: str, target_words: int) -> list[tuple[str, str]]:
    """Split at paragraph boundaries into ~target_words sections."""
    paragraphs = re.split(r"(\n\s*\n)", text)
    sections: list[str] = []
    buf = ""
    for para in paragraphs:
        if buf and _word_count(buf) >= target_words:
            sections.append(buf.strip())
            buf = ""
        buf += para
    if buf.strip():
        sections.append(buf.strip())
    if len(sections) > 1 and _word_count(sections[-1]) < target_words // 4:
        sections[-2] += "\n\n" + sections.pop()
    return [(f"Section {i + 1}", s) for i, s in enumerate(sections)]


def split_text(text: str, min_chapter_words: int = DEFAULT_MIN_CHAPTER_WORDS,
               section_words: int = DEFAULT_SECTION_WORDS
               ) -> tuple[list[Chapter], str]:
    """Split one document's text into chapters. Returns (chapters, method)."""
    lines = text.split("\n")
    boundaries = _find_boundaries(lines)
    if boundaries:
        boundaries = _drop_toc_artifacts(lines, boundaries)
        chapters = [Chapter(title=t, text=seg, origin="heading")
                    for t, seg, _, _ in
                    _segments_from_boundaries(lines, boundaries, min_chapter_words)]
        return chapters, "headings (markdown / 'Chapter N' lines)"
    sections = _fixed_sections(text, section_words)
    chapters = [Chapter(title=t, text=s, origin="section") for t, s in sections]
    return chapters, (f"fixed-size sections (~{section_words} words each) — "
                      "no chapter headings detected")


def split_pages(pages: list[str],
                min_chapter_words: int = DEFAULT_MIN_CHAPTER_WORDS,
                pages_per_section: int = DEFAULT_PAGES_PER_SECTION
                ) -> tuple[list[Chapter], str]:
    """Split PDF page texts into chapters. Returns (chapters, method)."""
    joined_parts: list[str] = []
    page_starts: list[int] = []  # char offset where each page begins
    pos = 0
    for page in pages:
        page_starts.append(pos)
        joined_parts.append(page)
        pos += len(page) + 1  # +1 for the joining newline
    joined = "\n".join(joined_parts)
    lines = joined.split("\n")
    line_offsets: list[int] = []
    pos = 0
    for line in lines:
        line_offsets.append(pos)
        pos += len(line) + 1

    def page_of(offset: int) -> int:
        page = 1
        for i, start in enumerate(page_starts):
            if start <= offset:
                page = i + 1
            else:
                break
        return page

    boundaries = _find_boundaries(lines)
    if boundaries:
        boundaries = _drop_toc_artifacts(lines, boundaries)
        chapters = []
        for title, seg, s, e in _segments_from_boundaries(
                lines, boundaries, min_chapter_words):
            chapters.append(Chapter(
                title=title, text=seg, origin="heading",
                start_page=page_of(line_offsets[s]),
                end_page=page_of(line_offsets[e]),
            ))
        return chapters, "chapter headings in the extracted PDF text"
    chapters = []
    for start in range(0, len(pages), pages_per_section):
        chunk = pages[start:start + pages_per_section]
        end_page = start + len(chunk)
        chapters.append(Chapter(
            title=f"Section {len(chapters) + 1} (pages {start + 1}–{end_page})",
            text="\n".join(chunk), origin="section",
            start_page=start + 1, end_page=end_page,
        ))
    return chapters, (f"fixed-size page sections ({pages_per_section} pages "
                      "each) — no chapter headings detected in the "
                      "extracted text")


def _folder_chapters(source: Path) -> list[Chapter]:
    chapters: list[Chapter] = []
    for p in sorted(source.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if p.name.startswith("."):
            continue
        try:
            text = load_text(p)
        except (UnsupportedFileError, OSError):
            continue
        title = ""
        for line in text.split("\n")[:5]:
            m = _ATX_H1_RE.match(line.strip())
            if m:
                title = _clean_title(m.group(1))
                break
        if not title:
            title = p.stem.replace("-", " ").replace("_", " ").strip() or p.name
        chapters.append(Chapter(title=title, text=text, origin=p.name))
    return chapters


def load_book(source: str | Path,
              min_chapter_words: int = DEFAULT_MIN_CHAPTER_WORDS,
              section_words: int = DEFAULT_SECTION_WORDS,
              pages_per_section: int = DEFAULT_PAGES_PER_SECTION
              ) -> tuple[list[Chapter], dict]:
    """Load a book source into chapters. Returns (chapters, split info)."""
    src = Path(source)
    if src.is_dir():
        chapters = _folder_chapters(src)
        return chapters, {
            "method": "folder — one chapter per file",
            "detail": f"{len(chapters)} readable files in {src}",
        }
    if src.suffix.lower() == ".pdf":
        chapters, method = split_pages(load_pdf_pages(src), min_chapter_words,
                                       pages_per_section)
        return chapters, {"method": method,
                          "detail": f"PDF, {src.name}"}
    chapters, method = split_text(load_text(src), min_chapter_words, section_words)
    return chapters, {"method": method, "detail": f"single file, {src.name}"}


# ---------------------------------------------------------------------------
# Internal duplication: each chapter vs every other chapter of the book
# ---------------------------------------------------------------------------

def internal_similarity(chapters: list[Chapter]) -> list[dict]:
    """Winnowing overlap of each chapter against the rest of the book.

    One fingerprint index is built for the whole book, so this is a
    single pass rather than a quadratic re-tokenisation.
    """
    cleans: list[str] = []
    words_list: list[list[str]] = []
    offsets_list: list[list[int]] = []
    fps: list[dict[int, list[int]]] = []
    for ch in chapters:
        clean = strip_markdown(ch.text)
        words = tokenize(clean)
        cleans.append(clean)
        words_list.append(words)
        offsets_list.append([m.start() for m in _WORD_RE.finditer(clean)])
        fps.append(fingerprints(words))
    hash_chapters: dict[int, set[int]] = {}
    for idx, fp in enumerate(fps):
        for h in fp:
            hash_chapters.setdefault(h, set()).add(idx)

    results: list[dict] = []
    for i, ch in enumerate(chapters):
        words = words_list[i]
        covered: set[int] = set()
        passages: list[dict] = []
        compared_with: list[str] = []
        for j, other in enumerate(chapters):
            if j == i:
                continue
            shared = {h for h in fps[i] if j in hash_chapters.get(h, set())}
            if not shared:
                continue
            positions = sorted({p for h in shared for p in fps[i][h]})
            spans = _spans_from_shared(positions)
            if not spans:
                continue
            compared_with.append(other.title)
            for s, e in spans:
                covered.update(range(s, e))
                char_start = offsets_list[i][s] if s < len(offsets_list[i]) else 0
                char_end = offsets_list[i][e - 1] if e - 1 < len(offsets_list[i]) \
                    else len(cleans[i])
                passages.append({
                    "source": other.title,
                    "manuscript_line": line_number_at(cleans[i], char_start),
                    "words": e - s,
                    "attributed": _is_attributed(cleans[i], char_start, char_end),
                    "text": " ".join(words[s:e][:40]) + ("…" if e - s > 40 else ""),
                })
        passages.sort(key=lambda p: -p["words"])
        total = len(words)
        results.append({
            "module": "similar",
            "scope": "internal (other chapters of this book)",
            "overlap_percent": round(100.0 * len(covered) / total, 2) if total else 0.0,
            "compared_with": compared_with,
            "passages": passages[:10],
            "unattributed_passages": sum(1 for p in passages if not p["attributed"]),
            "attributed_passages": sum(1 for p in passages if p["attributed"]),
        })
    return results


# ---------------------------------------------------------------------------
# Attention flags (pure; thresholds documented at the top of this module)
# ---------------------------------------------------------------------------

def attention_reasons(chapter: dict) -> list[str]:
    reasons: list[str] = []
    cite = chapter.get("cite") or {}
    counts = cite.get("counts") or {}
    if counts.get("NOT FOUND"):
        reasons.append(f"{counts['NOT FOUND']} reference(s) NOT FOUND in the "
                       "open scholarly record")
    if counts.get("MISMATCH"):
        reasons.append(f"{counts['MISMATCH']} reference(s) MISMATCH the "
                       "closest record")
    orphans = cite.get("orphan_intext_citations") or []
    if orphans:
        reasons.append(f"{len(orphans)} in-text citation(s) with no "
                       "reference-list entry")
    legal_counts = (cite.get("legal") or {}).get("counts") or {}
    if legal_counts.get("NOT FOUND"):
        reasons.append(f"{legal_counts['NOT FOUND']} legal citation(s) "
                       "NOT FOUND in CourtListener's corpus")
    if legal_counts.get("MISMATCH"):
        reasons.append(f"{legal_counts['MISMATCH']} legal citation(s) "
                       "MISMATCH the case at the cited address")
    internal = chapter.get("similar_internal") or {}
    if internal.get("overlap_percent", 0) >= INTERNAL_OVERLAP_FLAG:
        reasons.append(f"{internal['overlap_percent']}% of this chapter also "
                       "appears elsewhere in the book")
    external = chapter.get("similar_external") or {}
    ext_pct = external.get("overlap_percent", 0)
    if ext_pct >= EXTERNAL_OVERLAP_FLAG:
        reasons.append(f"{ext_pct}% overlap with the external corpus")
    elif ext_pct >= EXTERNAL_UNATTRIBUTED_FLAG \
            and external.get("unattributed_passages", 0) > 0:
        reasons.append(f"{ext_pct}% overlap with the external corpus, "
                       "including unattributed passages")
    style = chapter.get("style") or {}
    if style.get("ai_ism_total", 0) >= AI_ISM_FLAG:
        reasons.append(f"{style['ai_ism_total']} AI-ism hits "
                       f"({style.get('ai_ism_counts')})")
    grammar = chapter.get("grammar") or {}
    if grammar.get("status") == "UNAVAILABLE":
        reasons.append("grammar check was unavailable this run")
    return reasons


# ---------------------------------------------------------------------------
# Book-level rollup (pure)
# ---------------------------------------------------------------------------

_STATUS_RANK = {"VERIFIED": 0, "MISMATCH": 1, "NOT FOUND": 2, "SKIPPED": 3}


def _reference_key(raw: str) -> tuple[str, dict]:
    ref = parse_reference(raw)
    if ref.doi:
        key = f"doi:{ref.doi.lower()}"
    elif ref.arxiv_id:
        key = f"arxiv:{ref.arxiv_id.lower()}"
    else:
        norm_title = re.sub(r"[^a-z0-9]+", " ", ref.title.lower()).strip()
        key = f"{ref.first_author}|{ref.year}|{norm_title}"
    return key, {"label": ref.label, "title": ref.title, "year": ref.year,
                 "first_author": ref.first_author, "doi": ref.doi}


def rollup_book(chapter_results: list[dict]) -> dict:
    """Combine per-chapter module dicts into book totals + master table."""
    master: dict[str, dict] = {}
    instances = 0
    for ch in chapter_results:
        for v in (ch.get("cite") or {}).get("verdicts", []):
            instances += 1
            key, parsed = _reference_key(v["reference"])
            entry = master.get(key)
            if entry is None:
                entry = master[key] = {
                    "key": key,
                    "label": parsed["label"] or v["label"],
                    "reference": v["reference"],
                    "status": v["status"],
                    "source": v["source"],
                    "doi": v["doi"] or parsed["doi"],
                    "chapters": [],
                    "occurrences": 0,
                }
            entry["occurrences"] += 1
            if ch["title"] not in entry["chapters"]:
                entry["chapters"].append(ch["title"])
            if _STATUS_RANK.get(v["status"], 9) < _STATUS_RANK.get(entry["status"], 9):
                entry["status"] = v["status"]
                entry["source"] = v["source"]
                entry["doi"] = v["doi"] or entry["doi"]
    verdict_counts: dict[str, int] = {}
    for entry in master.values():
        verdict_counts[entry["status"]] = verdict_counts.get(entry["status"], 0) + 1

    # Legal citations roll up the same way, keyed by reporter address
    # (or statute / case name for the unverifiable kinds).
    legal_master: dict[str, dict] = {}
    for ch in chapter_results:
        legal = (ch.get("cite") or {}).get("legal") or {}
        for v in legal.get("verdicts", []):
            key = f"{v['kind']}:{v['cite_string']}"
            entry = legal_master.get(key)
            if entry is None:
                entry = legal_master[key] = {
                    "key": key,
                    "label": v["label"],
                    "cite_string": v["cite_string"],
                    "kind": v["kind"],
                    "status": v["status"],
                    "url": v["url"],
                    "chapters": [],
                    "occurrences": 0,
                }
            entry["occurrences"] += v.get("occurrences", 1)
            if ch["title"] not in entry["chapters"]:
                entry["chapters"].append(ch["title"])
            if _STATUS_RANK.get(v["status"], 9) \
                    < _STATUS_RANK.get(entry["status"], 9):
                entry["status"] = v["status"]
                entry["url"] = v["url"] or entry["url"]
    legal_counts: dict[str, int] = {}
    for entry in legal_master.values():
        legal_counts[entry["status"]] = \
            legal_counts.get(entry["status"], 0) + 1

    internal_pcts = [c["similar_internal"]["overlap_percent"]
                     for c in chapter_results if c.get("similar_internal")]
    external = [c["similar_external"] for c in chapter_results
                if c.get("similar_external", {}).get("overlap_percent") is not None]
    total_words = sum(c["words"] for c in chapter_results)
    ext_weighted = None
    if external:
        ext_weighted = round(
            sum(c["similar_external"]["overlap_percent"] * c["words"]
                for c in chapter_results
                if c.get("similar_external", {}).get("overlap_percent") is not None)
            / total_words, 2) if total_words else 0.0
    return {
        "words": total_words,
        "references_instances": instances,
        "references_unique": len(master),
        "verdict_counts_unique": verdict_counts,
        "master_references": sorted(master.values(),
                                    key=lambda e: (e["label"].lower())),
        "internal_overlap_mean_percent":
            round(sum(internal_pcts) / len(internal_pcts), 2) if internal_pcts else 0.0,
        "internal_overlap_max_percent": max(internal_pcts) if internal_pcts else 0.0,
        "external_overlap_weighted_percent": ext_weighted,
        "grammar_findings_total": sum(
            (c.get("grammar") or {}).get("findings_count", 0)
            for c in chapter_results),
        "ai_ism_total": sum((c.get("style") or {}).get("ai_ism_total", 0)
                            for c in chapter_results),
        "legal_unique": len(legal_master),
        "legal_counts_unique": legal_counts,
        "legal_master": sorted(legal_master.values(),
                               key=lambda e: e["label"].lower()),
    }


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def _checkpoint_dir() -> Path:
    return Path.home() / ".cache" / "verity" / "book-chapters"


def _corpus_signature(corpus_dir: str | Path | None) -> str:
    if not corpus_dir:
        return ""
    root = Path(corpus_dir)
    items = []
    if root.exists():
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES:
                try:
                    st = p.stat()
                    items.append(f"{p.relative_to(root)}:{st.st_size}:{st.st_mtime_ns}")
                except OSError:
                    continue
    return hashlib.sha256("\n".join(items).encode()).hexdigest()[:16]


def _chapter_key(text: str, options: dict) -> str:
    payload = json.dumps({"text": hashlib.sha256(text.encode()).hexdigest(),
                          "options": options}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def run_book(source: str | Path,
             corpus_dir: str | Path | None = None,
             offline: bool = False,
             use_cache: bool = True,
             lt_url: str | None = None,
             language: str = "en-US",
             grammar_enabled: bool = True,
             legal: bool = True,
             min_chapter_words: int = DEFAULT_MIN_CHAPTER_WORDS,
             section_words: int = DEFAULT_SECTION_WORDS,
             pages_per_section: int = DEFAULT_PAGES_PER_SECTION,
             use_checkpoints: bool = True,
             progress=None) -> dict:
    """Audit a whole book. `progress` is an optional callable(str)."""
    say = progress or (lambda msg: None)
    chapters, split = load_book(source, min_chapter_words, section_words,
                                pages_per_section)
    if not chapters:
        raise ValueError(f"No readable chapters found in {source}.")
    say(f"Split: {split['method']} — {len(chapters)} chapter(s)")

    corpus: dict[str, str] | None = None
    if corpus_dir:
        src = Path(source)
        corpus = load_corpus(corpus_dir, exclude=src if src.is_file() else None)
        if src.is_dir():  # never check the book against itself via --corpus
            root = Path(corpus_dir)
            corpus = {k: v for k, v in corpus.items()
                      if not (root / k).resolve().is_relative_to(src.resolve())}
        if not corpus:
            corpus = None
            say("Note: --corpus given but no readable corpus files found; "
                "external similarity skipped.")

    options = {
        "offline": offline, "language": language, "lt_url": lt_url or "",
        "grammar": grammar_enabled, "legal": legal,
        "corpus": _corpus_signature(corpus_dir) if corpus else "",
    }
    ckpt_dir = _checkpoint_dir()
    checker = CitationChecker(use_cache=use_cache)
    legal_checker = LegalChecker(use_cache=use_cache)

    chapter_results: list[dict] = []
    resumed = 0
    for i, ch in enumerate(chapters, start=1):
        say(f"Chapter {i} of {len(chapters)}: {ch.title}")
        key = _chapter_key(ch.text, options)
        ckpt_path = ckpt_dir / f"{key}.json"
        result: dict | None = None
        if use_checkpoints and ckpt_path.exists():
            try:
                result = json.loads(ckpt_path.read_text(encoding="utf-8"))
                resumed += 1
                say("  (resumed from checkpoint)")
            except (ValueError, OSError):
                result = None
        if result is None:
            result = {
                "index": i,
                "title": ch.title,
                "origin": ch.origin,
                "words": _word_count(ch.text),
                "start_page": ch.start_page,
                "end_page": ch.end_page,
                "cite": run_cite(ch.text, checker=checker, offline=offline,
                                 legal=legal, legal_checker=legal_checker),
                "style": run_style(ch.text),
                "grammar": _run_grammar(ch.text, offline, grammar_enabled,
                                        lt_url, language),
                "similar_external": (
                    compare(ch.text, corpus) if corpus else {
                        "module": "similar", "status": "SKIPPED",
                        "note": "No --corpus directory given."}),
            }
            if use_checkpoints:
                try:
                    ckpt_dir.mkdir(parents=True, exist_ok=True)
                    ckpt_path.write_text(json.dumps(result), encoding="utf-8")
                except OSError:
                    pass
        result["index"] = i
        result["title"] = ch.title
        chapter_results.append(result)

    say("Internal duplication check…")
    internal = internal_similarity(chapters)
    for result, sim in zip(chapter_results, internal):
        result["similar_internal"] = sim
        result["attention"] = attention_reasons(result)

    full_text = "\n\n".join(ch.text for ch in chapters)
    totals = rollup_book(chapter_results)
    return {
        "module": "book",
        "source": str(source),
        "split": split,
        "chapters_count": len(chapters),
        "resumed_chapters": resumed,
        "totals": totals,
        "book_style": run_style(full_text),
        "sources_unavailable": {**checker.unavailable,
                                **legal_checker.unavailable},
        "chapters": chapter_results,
    }


def _run_grammar(text: str, offline: bool, enabled: bool,
                 lt_url: str | None, language: str) -> dict:
    if offline:
        return {"module": "grammar", "status": "SKIPPED",
                "note": "Offline mode.", "findings": []}
    if not enabled:
        return {"module": "grammar", "status": "SKIPPED",
                "note": "Disabled with --no-grammar.", "findings": []}
    return run_grammar(text, lt_url=lt_url, language=language)


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def book_markdown(report: dict) -> str:
    totals = report["totals"]
    lines = ["# Esnak Verity — Book Report", ""]
    lines.append(f"**Book:** {report['source']}")
    lines.append(f"**Split:** {report['split']['method']} "
                 f"({report['split']['detail']})")
    lines.append(f"**Chapters:** {report['chapters_count']} · "
                 f"**Words:** {totals['words']:,}")
    if report.get("resumed_chapters"):
        lines.append(f"**Resumed from checkpoint:** "
                     f"{report['resumed_chapters']} chapter(s)")
    for src, why in (report.get("sources_unavailable") or {}).items():
        lines.append(f"**Source unavailable this run:** {src} ({why})")
    lines.append("")

    lines.append("## Book summary")
    lines.append("")
    vc = totals["verdict_counts_unique"]
    lines.append(f"- References: **{totals['references_unique']} unique** "
                 f"({totals['references_instances']} citations across chapters)")
    for status in ("VERIFIED", "MISMATCH", "NOT FOUND", "SKIPPED"):
        if vc.get(status):
            lines.append(f"  - {status}: **{vc[status]}**")
    if totals.get("legal_unique"):
        lc = totals["legal_counts_unique"]
        legal_summary = ", ".join(
            f"{status} {lc[status]}"
            for status in ("VERIFIED", "MISMATCH", "NOT FOUND", "SKIPPED")
            if lc.get(status))
        lines.append(f"- Legal citations: **{totals['legal_unique']} "
                     f"unique** ({legal_summary})")
    lines.append(f"- Internal duplication: mean "
                 f"{totals['internal_overlap_mean_percent']}% of a chapter "
                 f"appears elsewhere in the book (max "
                 f"{totals['internal_overlap_max_percent']}%)")
    if totals["external_overlap_weighted_percent"] is not None:
        lines.append(f"- External corpus overlap (word-weighted): "
                     f"**{totals['external_overlap_weighted_percent']}%**")
    lines.append(f"- Grammar findings (all chapters): "
                 f"{totals['grammar_findings_total']}")
    bs = report["book_style"]
    lines.append(f"- Book style profile: {bs['words']:,} words · "
                 f"AI-isms {bs['ai_ism_total']} "
                 f"({bs['ai_ism_density_per_10k']} per 10k) · "
                 f"em dashes {bs['em_dashes']} ({bs['em_dash_per_10k']} per 10k) · "
                 f"sentence length mean {bs['sentence_length_mean']}, "
                 f"burstiness (CV) {bs['burstiness_cv']}")
    lines.append("")

    lines.append("## Per-chapter scores")
    lines.append("")
    lines.append("| # | Chapter | Words | Pages | Refs | Verified | Mismatch | "
                 "Not found | AI-isms | Grammar | Internal overlap | Attention |")
    lines.append("|---|---------|-------|-------|------|----------|----------|"
                 "-----------|---------|---------|------------------|-----------|")
    for ch in report["chapters"]:
        counts = (ch.get("cite") or {}).get("counts", {})
        pages = ""
        if ch.get("start_page"):
            pages = f"{ch['start_page']}–{ch['end_page']}"
        lines.append(
            f"| {ch['index']} | {ch['title']} | {ch['words']:,} | {pages} | "
            f"{(ch.get('cite') or {}).get('references_found', 0)} | "
            f"{counts.get('VERIFIED', 0)} | {counts.get('MISMATCH', 0)} | "
            f"{counts.get('NOT FOUND', 0)} | "
            f"{(ch.get('style') or {}).get('ai_ism_total', 0)} | "
            f"{(ch.get('grammar') or {}).get('findings_count', 0)} | "
            f"{(ch.get('similar_internal') or {}).get('overlap_percent', 0)}% | "
            f"{'⚠' if ch.get('attention') else ''} |")
    lines.append("")

    flagged = [c for c in report["chapters"] if c.get("attention")]
    lines.append("## Chapters needing attention")
    lines.append("")
    if not flagged:
        lines.append("None. No chapter crossed an attention threshold.")
    for ch in flagged:
        lines.append(f"- **{ch['index']}. {ch['title']}**")
        for reason in ch["attention"]:
            lines.append(f"  - {reason}")
    lines.append("")

    lines.append("## Master reference table (deduplicated)")
    lines.append("")
    lines.append("| Reference | Status | Source | Chapters |")
    lines.append("|-----------|--------|--------|----------|")
    for e in totals["master_references"]:
        lines.append(f"| {e['label']} | {e['status']} | {e['source'] or ''} | "
                     f"{', '.join(e['chapters'])} |")
    lines.append("")

    if totals.get("legal_master"):
        lines.append("## Master legal-citation table (deduplicated)")
        lines.append("")
        lines.append("| Legal citation | Status | CourtListener | Chapters |")
        lines.append("|-----------|--------|--------|----------|")
        for e in totals["legal_master"]:
            link = f"[cluster]({e['url']})" if e.get("url") else ""
            lines.append(f"| {e['label']} | {e['status']} | {link} | "
                         f"{', '.join(e['chapters'])} |")
        lines.append("")

    lines.append("## Chapter detail")
    for ch in report["chapters"]:
        lines.append("")
        lines.append(f"### {ch['index']}. {ch['title']}")
        lines.append("")
        lines.extend(_chapter_markdown(ch))
    return "\n".join(lines)


def _chapter_markdown(ch: dict) -> list[str]:
    out: list[str] = []
    cite = ch.get("cite") or {}
    if cite.get("status") == "SKIPPED":
        out.append(f"_Citations: SKIPPED — {cite.get('note', '')}_")
    else:
        counts = cite.get("counts", {})
        summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        out.append(f"**Citations:** {cite.get('references_found', 0)} references "
                   f"({summary})")
        if cite.get("orphan_intext_citations"):
            out.append(f"- In-text citations with no reference-list entry: "
                       f"{', '.join(cite['orphan_intext_citations'])}")
        for v in cite.get("verdicts", []):
            if v["status"] == "VERIFIED":
                continue
            out.append(f"- [{v['status']}] {v['label']}: “{v['reference'][:160]}”")
            if v["status"] == "MISMATCH":
                out.append(f"  - Closest record via {v['source']}: "
                           f"“{v['matched_title']}” ({v['matched_year']})")
                for d in v["differences"]:
                    out.append(f"  - Difference: {d}")
            if v.get("note"):
                out.append(f"  - _{v['note']}_")
        verified = [v for v in cite.get("verdicts", [])
                    if v["status"] == "VERIFIED"]
        if verified:
            out.append(f"- Verified: {', '.join(v['label'] for v in verified)}")
        legal = cite.get("legal") or {}
        if legal:
            lcounts = legal.get("counts", {})
            lsummary = ", ".join(f"{k} {v}" for k, v in
                                  sorted(lcounts.items()))
            out.append(f"**Legal citations:** "
                       f"{legal.get('citations_found', 0)} found "
                       f"({lsummary})")
            for src, why in (legal.get("sources_unavailable") or {}).items():
                out.append(f"- Source unavailable this run: {src} ({why})")
            for v in legal.get("verdicts", []):
                if v["status"] == "VERIFIED":
                    continue
                out.append(f"- [{v['status']}] {v['label']}: "
                           f"“{v['citation'][:160]}”")
                if v["status"] == "MISMATCH":
                    out.append(f"  - Record at this address: "
                               f"“{v['matched_case_name']}” "
                               f"({v['date_filed']})")
                    for d in v["differences"]:
                        out.append(f"  - Difference: {d}")
                if v.get("note"):
                    out.append(f"  - _{v['note']}_")
            lverified = [v for v in legal.get("verdicts", [])
                         if v["status"] == "VERIFIED"]
            if lverified:
                out.append(f"- Verified legal: "
                           f"{', '.join(v['label'] for v in lverified)}")
    style = ch.get("style") or {}
    if style:
        out.append(f"**Style:** {style['words']:,} words · AI-isms "
                   f"{style['ai_ism_total']} {style['ai_ism_counts'] or ''} · "
                   f"em dashes {style['em_dashes']} · sentence length mean "
                   f"{style['sentence_length_mean']}, burstiness "
                   f"{style['burstiness_cv']} · doubled hedges "
                   f"{style['doubled_hedges']}")
    grammar = ch.get("grammar") or {}
    if grammar.get("status") in {"SKIPPED", "UNAVAILABLE"}:
        out.append(f"**Grammar:** {grammar['status']} — {grammar.get('note', '')}")
    elif grammar:
        out.append(f"**Grammar:** {grammar.get('findings_count', 0)} findings")
        for f in grammar.get("findings", [])[:25]:
            sugg = f" → {', '.join(f['suggestions'])}" if f["suggestions"] else ""
            out.append(f"- line {f['line']} [{f['rule']}]: {f['message']}{sugg}")
    internal = ch.get("similar_internal") or {}
    if internal:
        out.append(f"**Internal duplication:** "
                   f"{internal['overlap_percent']}% vs the rest of the book")
        for p in internal.get("passages", [])[:10]:
            tag = "attributed" if p["attributed"] else "UNATTRIBUTED"
            out.append(f"- [{tag}] line {p['manuscript_line']} vs "
                       f"{p['source']} ({p['words']} words): “{p['text']}”")
    external = ch.get("similar_external") or {}
    if external.get("status") == "SKIPPED":
        out.append(f"**External similarity:** SKIPPED — {external.get('note', '')}")
    elif external:
        out.append(f"**External similarity:** "
                   f"{external['overlap_percent']}% overlap "
                   f"({external['unattributed_passages']} unattributed, "
                   f"{external['attributed_passages']} attributed passages)")
        for p in external.get("passages", [])[:10]:
            tag = "attributed" if p["attributed"] else "UNATTRIBUTED"
            out.append(f"- [{tag}] line {p['manuscript_line']} vs "
                       f"{p['source']} ({p['words']} words): “{p['text']}”")
    return out
