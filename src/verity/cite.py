"""Citation verifier — the flagship module.

Extracts APA-style references from a manuscript and checks each one against
the open scholarly record (Crossref first, OpenAlex as a second source):

  VERIFIED   the work exists and author / year / title agree
  MISMATCH   a close work exists but details differ (differences printed)
  NOT FOUND  no close match in the record — the hallucinated-citation signature
  SKIPPED    not checked (offline mode, or not a scholarly reference)

API results are cached on disk so repeat runs are fast and polite.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import requests

CROSSREF_URL = "https://api.crossref.org/works"
OPENALEX_URL = "https://api.openalex.org/works"
USER_AGENT = "EsnakVerity/0.1 (personal manuscript-integrity tool)"
TITLE_VERIFIED = 0.82
TITLE_CLOSE = 0.55

YEAR_RE = re.compile(r"\((\d{4})[a-z]?\)")
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s)]+", re.IGNORECASE)


# --------------------------------------------------------------------------
# Reference extraction / parsing
# --------------------------------------------------------------------------

@dataclass
class Reference:
    raw: str
    authors: list[str] = field(default_factory=list)  # surnames, lowercase
    first_author: str = ""
    year: int | None = None
    title: str = ""
    doi: str | None = None
    line: int = 0

    @property
    def label(self) -> str:
        who = self.first_author.title() if self.first_author else "Unknown"
        return f"{who} ({self.year})" if self.year else who


def _clean(text: str) -> str:
    text = text.replace("*", "").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_reference(raw: str, line: int = 0) -> Reference:
    """Heuristic APA parse: Authors. (Year). Title. Rest."""
    text = _clean(raw)
    ref = Reference(raw=text, line=line)
    doi = DOI_RE.search(text)
    if doi:
        ref.doi = doi.group(0).rstrip(".")
    m = YEAR_RE.search(text)
    if not m:
        return ref
    ref.year = int(m.group(1))
    author_part = text[: m.start()].rstrip(" .")
    # APA author lists: "Vaswani, A., Shazeer, N., & Parmar, N."
    surnames = []
    for token in re.split(r",\s*", author_part):
        token = token.replace("&", "").strip(" .")
        if (token and len(token) > 1 and "(" not in token
                and token.lower() not in {"et al", "et al."}
                and not re.fullmatch(r"([A-Z]\.\s*)+", token)):
            surnames.append(token.lower())
    ref.authors = surnames
    ref.first_author = surnames[0] if surnames else ""
    rest = text[m.end():].lstrip(" .")
    # Title runs to the first sentence end; journal/book info follows.
    tm = re.match(r"(.+?)(?:\.\s|\.$)", rest)
    ref.title = (tm.group(1) if tm else rest).strip()
    return ref


def extract_references(text: str) -> list[Reference]:
    """Pull entries out of the References section of a manuscript.

    Falls back to scanning the whole document for APA-shaped entries
    (a line containing "(YYYY)") when no References heading exists.
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s{0,3}#{0,6}\s*references\s*$", ln, re.IGNORECASE):
            start = i + 1
            break
    refs: list[Reference] = []
    if start is not None:
        buf: list[str] = []
        buf_line = 0

        def flush():
            if buf:
                entry = " ".join(buf)
                if YEAR_RE.search(entry) and len(entry) > 25:
                    refs.append(parse_reference(entry, line=buf_line))

        for i in range(start, len(lines)):
            ln = lines[i]
            if re.match(r"^\s{0,3}#{1,6}\s+\S", ln) and buf:
                break  # next section heading
            if ln.strip() == "":
                flush()
                buf = []
                continue
            marker = re.match(r"^\s*(?:[-*+]|\d+\.)\s+", ln)
            if marker:
                # A list item in the References section is its own entry
                # (the common markdown style: one bullet per reference).
                flush()
                buf = []
                buf_line = i + 1
                buf.append(ln[marker.end():].strip())
                continue
            if not buf:
                buf_line = i + 1
            buf.append(ln.strip())
        flush()
        if refs:
            return refs
    # Fallback: whole-document scan for paragraph-shaped entries.
    for para in re.split(r"\n\s*\n", text):
        entry = " ".join(para.split())
        if YEAR_RE.search(entry) and re.match(r"^[A-Z][\w'’-]+,", entry):
            first_line = text[: text.find(para)].count("\n") + 1 if para in text else 0
            refs.append(parse_reference(entry, line=first_line))
    return refs


def extract_intext_citations(text: str) -> list[str]:
    """Distinct in-text citations of the form (Author, 2020) / Author (2020)."""
    found = set()
    for m in re.finditer(r"\(([A-Z][\w'’-]*(?:\s*(?:&|and|et al\.)\s*[\w'’.-]*)*),\s*(\d{4})[a-z]?\)", text):
        found.add(f"{m.group(1).strip()} ({m.group(2)})")
    for m in re.finditer(r"\b([A-Z][\w'’-]+?)(?:'s|’s)?(?:\s+et al\.)?\s*\((\d{4})[a-z]?\)", text):
        found.add(f"{m.group(1)} ({m.group(2)})")
    return sorted(found)


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def title_similarity(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / max(1, len(ta | tb))
    return round(0.6 * seq + 0.4 * jaccard, 4)


@dataclass
class Verdict:
    reference: Reference
    status: str  # VERIFIED | MISMATCH | NOT FOUND | SKIPPED
    source: str = ""
    matched_title: str = ""
    matched_year: int | None = None
    matched_authors: list[str] = field(default_factory=list)
    doi: str | None = None
    score: float = 0.0
    differences: list[str] = field(default_factory=list)
    note: str = ""


def judge(ref: Reference, candidate: dict | None) -> Verdict:
    """Compare a parsed reference with one API candidate record.

    candidate keys: title, year, authors (surnames), doi, source.
    """
    v = Verdict(reference=ref, status="NOT FOUND")
    if candidate is None:
        return v
    v.source = candidate.get("source", "")
    v.matched_title = candidate.get("title", "")
    v.matched_year = candidate.get("year")
    v.matched_authors = candidate.get("authors", [])
    v.doi = candidate.get("doi")
    v.score = title_similarity(ref.title, v.matched_title)
    diffs: list[str] = []
    if ref.year and v.matched_year and ref.year != v.matched_year:
        diffs.append(f"year: cited {ref.year}, record says {v.matched_year}")
    cand_authors = {a.lower() for a in v.matched_authors}
    if ref.first_author and cand_authors and ref.first_author not in cand_authors:
        diffs.append(
            f"first author: cited '{ref.first_author}', record lists "
            f"{sorted(cand_authors)[:3]}"
        )
    if v.score < TITLE_VERIFIED:
        diffs.append(
            f"title differs (similarity {v.score:.2f}): cited '{ref.title}' "
            f"vs record '{v.matched_title}'"
        )
    if v.score >= TITLE_VERIFIED and not diffs:
        v.status = "VERIFIED"
    elif v.score >= TITLE_CLOSE or (v.score >= 0.4 and diffs):
        v.status = "MISMATCH"
        v.differences = diffs
    else:
        v.status = "NOT FOUND"
    return v


# --------------------------------------------------------------------------
# API access with disk cache
# --------------------------------------------------------------------------

class CitationChecker:
    def __init__(
        self,
        cache_dir: str | Path | None = None,
        use_cache: bool = True,
        delay: float = 0.25,
        timeout: float = 20.0,
        session: requests.Session | None = None,
    ):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.delay = delay
        self.timeout = timeout
        self.use_cache = use_cache
        self.cache_dir = Path(cache_dir) if cache_dir else Path.home() / ".cache" / "verity"
        self.openalex_available = True
        self._last_call = 0.0

    # -- cache -------------------------------------------------------------
    def _cache_path(self, key: str) -> Path:
        h = hashlib.sha256(key.encode()).hexdigest()[:24]
        return self.cache_dir / f"{h}.json"

    def _cache_get(self, key: str):
        if not self.use_cache:
            return None
        p = self._cache_path(key)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                return None
        return None

    def _cache_put(self, key: str, value) -> None:
        if not self.use_cache:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path(key).write_text(json.dumps(value), encoding="utf-8")
        except OSError:
            pass

    def _get_json(self, url: str, params: dict):
        wait = self.delay - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        resp = self.session.get(url, params=params, timeout=self.timeout)
        self._last_call = time.time()
        resp.raise_for_status()
        return resp.json()

    # -- sources -----------------------------------------------------------
    def _crossref_query(self, params: dict) -> list[dict]:
        try:
            data = self._get_json(CROSSREF_URL, params)
        except requests.RequestException:
            return []
        out = []
        for item in data.get("message", {}).get("items", []):
            titles = item.get("title") or [""]
            year = None
            parts = (item.get("issued") or {}).get("date-parts") or [[None]]
            if parts and parts[0]:
                year = parts[0][0]
            out.append({
                "title": titles[0],
                "year": year,
                "authors": [(a.get("family") or "").lower()
                            for a in item.get("author", [])],
                "doi": item.get("DOI"),
                "source": "Crossref",
            })
        return out

    def crossref_candidates(self, ref: Reference) -> list[dict]:
        query = f"{ref.first_author} {ref.year or ''} {ref.title}".strip()
        key = "crossref:" + _norm(query)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        select = "title,author,issued,DOI"
        found = self._crossref_query(
            {"query.bibliographic": query, "rows": 10, "select": select})
        # A title-focused second pass surfaces the canonical record when
        # re-registered copies crowd the bibliographic ranking.
        found += self._crossref_query(
            {"query.title": ref.title, "query.author": ref.first_author,
             "rows": 10, "select": select})
        seen: set[tuple] = set()
        out = []
        for cand in found:
            sig = (cand["doi"] or _norm(cand["title"]), cand["year"])
            if sig not in seen:
                seen.add(sig)
                out.append(cand)
        self._cache_put(key, out)
        return out

    def openalex_candidates(self, ref: Reference) -> list[dict]:
        if not self.openalex_available:
            return []
        query = f"{ref.title} {ref.first_author}".strip()
        key = "openalex:" + _norm(query)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        try:
            data = self._get_json(
                OPENALEX_URL,
                {"search": query, "per-page": 5,
                 "select": "title,publication_year,authorships,doi"},
            )
        except requests.RequestException:
            self.openalex_available = False
            return []
        out = []
        for item in data.get("results", []):
            authors = []
            for a in item.get("authorships", []):
                name = ((a.get("author") or {}).get("display_name") or "").split()
                if name:
                    authors.append(name[-1].lower())
            out.append({
                "title": item.get("title") or "",
                "year": item.get("publication_year"),
                "authors": authors,
                "doi": (item.get("doi") or "").replace("https://doi.org/", "") or None,
                "source": "OpenAlex",
            })
        self._cache_put(key, out)
        return out

    # -- main --------------------------------------------------------------
    @staticmethod
    def _rank(v: Verdict) -> tuple:
        status_rank = {"VERIFIED": 3, "MISMATCH": 2, "NOT FOUND": 1}.get(v.status, 0)
        year_agrees = 1 if v.matched_year == v.reference.year else 0
        return (status_rank, year_agrees, v.score)

    def check(self, ref: Reference) -> Verdict:
        if not ref.title or not ref.year:
            return Verdict(reference=ref, status="SKIPPED",
                           note="Could not parse author/year/title — not checked.")
        verdicts = [judge(ref, c) for c in self.crossref_candidates(ref)]
        best = max(verdicts, key=self._rank) if verdicts else None
        if best is not None and best.status == "VERIFIED":
            return best
        # Second source: OpenAlex, consulted whenever Crossref did not
        # produce a clean verification.
        oa = [judge(ref, c) for c in self.openalex_candidates(ref)]
        if oa:
            oa_best = max(oa, key=self._rank)
            if oa_best.status == "VERIFIED":
                return oa_best
            if best is None or self._rank(oa_best) > self._rank(best):
                best = oa_best
        if best is None:
            best = Verdict(reference=ref, status="NOT FOUND")
        if best.status == "NOT FOUND" and not self.openalex_available:
            best.note = ("No close Crossref match. OpenAlex was unreachable "
                         "this run, so the second source could not confirm.")
        return best


def run_cite(text: str, checker: CitationChecker | None = None,
             offline: bool = False) -> dict:
    refs = extract_references(text)
    intext = extract_intext_citations(text)
    verdicts: list[Verdict] = []
    if offline:
        for ref in refs:
            verdicts.append(Verdict(reference=ref, status="SKIPPED",
                                    note="Offline mode — network checks disabled."))
    else:
        checker = checker or CitationChecker()
        verdicts = [checker.check(ref) for ref in refs]
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    # In-text citations with no matching reference-list entry (and vice versa).
    ref_keys = {(r.first_author, r.year) for r in refs}
    orphan_intext = []
    for cit in intext:
        m = re.match(r"(.+?) \((\d{4})\)", cit)
        if m:
            who = re.sub(r"\bet al\.?\b", "", m.group(1))
            who = re.split(r"\s+(?:and|&)\s+", who)[0]
            surname = who.split(",")[0].split()[-1].lower().strip(" .") \
                if who.split() else ""
            if surname and (surname, int(m.group(2))) not in ref_keys:
                orphan_intext.append(cit)
    return {
        "module": "cite",
        "references_found": len(refs),
        "intext_citations_found": len(intext),
        "counts": counts,
        "orphan_intext_citations": orphan_intext,
        "verdicts": [
            {
                "reference": v.reference.raw,
                "label": v.reference.label,
                "line": v.reference.line,
                "status": v.status,
                "source": v.source,
                "matched_title": v.matched_title,
                "matched_year": v.matched_year,
                "doi": v.doi,
                "score": v.score,
                "differences": v.differences,
                "note": v.note,
            }
            for v in verdicts
        ],
    }
