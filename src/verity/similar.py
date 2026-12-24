"""Similarity checker — MOSS-style winnowing fingerprints.

Compares a manuscript against a local corpus directory (the author's own
other works). Reports overlapping passages with locations and an overall
overlap percentage. Passages that sit inside quotation marks, or carry a
citation nearby, are marked as attributed so legitimate quotation is not
reported as if it were copying.

Honest limit: Verity has no access to Turnitin's proprietary corpus or the
paywalled web. It checks the corpora it is given, plus — through the cite
module — the open scholarly record.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .textio import load_text, strip_markdown, line_number_at, UnsupportedFileError

K_GRAM = 5        # words per fingerprint gram
WINDOW = 4        # winnowing window size
MIN_SPAN_WORDS = 8  # shortest reported overlap


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _hash_gram(words: tuple[str, ...]) -> int:
    h = hashlib.sha1(" ".join(words).encode()).hexdigest()
    return int(h[:12], 16)


def fingerprints(words: list[str], k: int = K_GRAM, w: int = WINDOW) -> dict[int, list[int]]:
    """Winnowing: hash k-grams, keep the minimum hash of each window.

    Returns {hash: [word positions where the gram starts]}.
    """
    if len(words) < k:
        return {}
    hashes = [_hash_gram(tuple(words[i:i + k])) for i in range(len(words) - k + 1)]
    chosen: dict[int, list[int]] = {}
    if len(hashes) <= w:
        windows = [range(len(hashes))]
    else:
        windows = [range(i, i + w) for i in range(len(hashes) - w + 1)]
    for win in windows:
        idx = min(win, key=lambda j: hashes[j])
        chosen.setdefault(hashes[idx], []).append(idx)
    return chosen


def _spans_from_shared(shared_positions: list[int], k: int = K_GRAM) -> list[tuple[int, int]]:
    """Merge sorted gram-start positions into (start, end) word spans."""
    if not shared_positions:
        return []
    spans = []
    start = prev = shared_positions[0]
    for pos in shared_positions[1:]:
        if pos <= prev + k:  # overlapping / adjacent grams extend the span
            prev = pos
        else:
            spans.append((start, prev + k))
            start = prev = pos
    spans.append((start, prev + k))
    return [(s, e) for s, e in spans if e - s >= MIN_SPAN_WORDS]


CITATION_NEAR_RE = re.compile(r"\([A-Z][\w'’-]*(?:[^)]*?),\s*\d{4}[a-z]?\)")


def _is_attributed(text: str, char_start: int, char_end: int) -> bool:
    """True if the passage sits inside quotation marks in its paragraph,
    or a citation appears inside it or just after it."""
    para_start = text.rfind("\n\n", 0, char_start)
    para_start = 0 if para_start == -1 else para_start
    before = text[para_start:char_start]
    if before.count('"') % 2 == 1 or before.count("“") > before.count("”"):
        return True
    window = text[char_start:char_end + 250]
    return bool(CITATION_NEAR_RE.search(window))


def compare(manuscript_text: str, corpus: dict[str, str]) -> dict:
    """corpus: {source name: text}. Returns overlap report data."""
    clean = strip_markdown(manuscript_text)
    words = tokenize(clean)
    # Map word index -> char offset in the cleaned text for locations.
    offsets = [m.start() for m in re.finditer(r"[A-Za-z0-9']+", clean)]
    ms_fp = fingerprints(words)
    passages = []
    covered: set[int] = set()
    for name, ctext in corpus.items():
        cwords = tokenize(strip_markdown(ctext))
        c_fp = fingerprints(cwords)
        shared_hashes = set(ms_fp) & set(c_fp)
        positions = sorted({p for h in shared_hashes for p in ms_fp[h]})
        for s, e in _spans_from_shared(positions):
            covered.update(range(s, e))
            snippet_words = words[s:e]
            char_start = offsets[s] if s < len(offsets) else 0
            char_end = offsets[e - 1] if e - 1 < len(offsets) else len(clean)
            passages.append({
                "source": name,
                "manuscript_line": line_number_at(clean, char_start),
                "words": e - s,
                "attributed": _is_attributed(clean, char_start, char_end),
                "text": " ".join(snippet_words[:40]) + ("…" if e - s > 40 else ""),
            })
    total = len(words)
    overlap_pct = round(100.0 * len(covered) / total, 2) if total else 0.0
    unattributed = [p for p in passages if not p["attributed"]]
    return {
        "module": "similar",
        "manuscript_words": total,
        "corpus_sources": sorted(corpus),
        "overlap_percent": overlap_pct,
        "passages": passages,
        "unattributed_passages": len(unattributed),
        "attributed_passages": len(passages) - len(unattributed),
    }


def load_corpus(corpus_dir: str | Path, exclude: Path | None = None) -> dict[str, str]:
    corpus: dict[str, str] = {}
    root = Path(corpus_dir)
    if not root.exists():
        return corpus
    for p in sorted(root.rglob("*")):
        if p.suffix.lower() not in {".md", ".markdown", ".txt", ".pdf",
                                    ".docx", ".doc", ".pptx"}:
            continue
        if exclude is not None and p.resolve() == Path(exclude).resolve():
            continue
        try:
            corpus[str(p.relative_to(root))] = load_text(p)
        except (UnsupportedFileError, OSError):
            continue
    return corpus


def run_similar(text: str, corpus_dir: str | Path,
                manuscript_path: str | Path | None = None) -> dict:
    corpus = load_corpus(corpus_dir, exclude=Path(manuscript_path) if manuscript_path else None)
    if not corpus:
        return {"module": "similar", "status": "SKIPPED",
                "note": f"No readable corpus files found in {corpus_dir}."}
    return compare(text, corpus)
