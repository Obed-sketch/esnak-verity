"""Citation verifier — the flagship module (v0.2).

Extracts APA-style references from a manuscript and checks each one against
the open scholarly record, routing by reference type:

  DOI fast-path   a cited DOI is resolved directly (Crossref work record,
                  DataCite as fallback) — an instant authoritative verdict
  Crossref        primary source for journal / conference papers
  arXiv           preprints: by arXiv ID when cited, else by title search
  Google Books    books (title/author, or ISBN when cited)
  Open Library    books (title/author, or ISBN); its first-publish year and
                  edition-year list are first-class reissue evidence
  OpenAlex        second general source (free tier rate-limits shared IPs;
                  when it refuses, the report says so)

Verdicts:

  VERIFIED   the work exists and author / year / title agree — including
             agreement through a reissue or re-registration record of the
             same work, in which case the note prints the evidence
  MISMATCH   a close work exists but details differ (differences printed)
  NOT FOUND  no close match in any source consulted — the hallucinated-
             citation signature (for films/essays the note says the entry
             is not a scholarly record at all, which is a different thing)
  SKIPPED    not checked (offline mode, or not parseable as a reference)

Lookups run in parallel with per-source pacing, and every API result is
cached on disk so repeat runs are fast and polite.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import requests

CROSSREF_URL = "https://api.crossref.org/works"
OPENALEX_URL = "https://api.openalex.org/works"
ARXIV_URL = "https://export.arxiv.org/api/query"
GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
OPENLIBRARY_URL = "https://openlibrary.org/search.json"
DATACITE_URL = "https://api.datacite.org/dois"
USER_AGENT = "EsnakVerity/0.4 (personal manuscript-integrity tool)"
TITLE_VERIFIED = 0.82
TITLE_CLOSE = 0.55

YEAR_RE = re.compile(r"\((\d{4})[a-z]?\)")
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s)]+", re.IGNORECASE)
ARXIV_ID_RE = re.compile(
    r"arXiv[:\s]*(\d{4}\.\d{4,5}(?:v\d+)?|[a-z][a-z0-9.-]*/\d{7}(?:v\d+)?)",
    re.IGNORECASE)
ISBN_LABEL_RE = re.compile(r"ISBN(?:-1[03])?[:\s]*([0-9Xx][0-9Xx\-\s]{8,}[0-9Xx])",
                           re.IGNORECASE)
ISBN_BARE_RE = re.compile(r"\b(97[89][-\s]?\d[-\s]?\d{4,6}[-\s]?\d[-\s]?[\dXx])\b")

# Entries that are not scholarly records at all. A NOT FOUND for one of
# these means "not in the scholarly record", not "fabricated".
NONSCHOLARLY_MARKERS = [
    ("[film]", "film"),
    ("[motion picture]", "film"),
    ("(director)", "film"),
    ("(essay)", "essay"),
    ("incomplete ideas", "web essay"),
    ("blog post", "blog post"),
]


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
    arxiv_id: str | None = None
    isbn: str | None = None
    line: int = 0

    @property
    def label(self) -> str:
        who = self.first_author.title() if self.first_author else "Unknown"
        return f"{who} ({self.year})" if self.year else who

    @property
    def nonscholarly_kind(self) -> str | None:
        low = self.raw.lower()
        for marker, kind in NONSCHOLARLY_MARKERS:
            if marker in low:
                return kind
        return None


def _clean(text: str) -> str:
    text = text.replace("*", "").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def _norm_isbn(text: str) -> str | None:
    m = ISBN_LABEL_RE.search(text) or ISBN_BARE_RE.search(text)
    if not m:
        return None
    digits = re.sub(r"[^0-9Xx]", "", m.group(1)).upper()
    return digits if len(digits) in (10, 13) else None


def parse_reference(raw: str, line: int = 0) -> Reference:
    """Heuristic APA parse: Authors. (Year). Title. Rest."""
    text = _clean(raw)
    ref = Reference(raw=text, line=line)
    doi = DOI_RE.search(text)
    if doi:
        ref.doi = doi.group(0).rstrip(".")
    ax = ARXIV_ID_RE.search(text)
    if ax:
        ref.arxiv_id = ax.group(1)
    ref.isbn = _norm_isbn(text)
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


def _surname(full_name: str) -> str:
    parts = full_name.replace(",", " ").split()
    return parts[-1].lower().strip(".,") if parts else ""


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


# Candidate keys that only real source records carry. Reissue reasoning is
# applied only to candidates with provenance metadata; a bare title/year/
# author dict (e.g. a hand-built record) keeps the plain semantics.
_PROVENANCE_KEYS = ("type", "relation", "created_year", "edition_years",
                    "first_publish_year")


def _has_provenance(candidate: dict) -> bool:
    return any(k in candidate for k in _PROVENANCE_KEYS)


def judge(ref: Reference, candidate: dict | None) -> Verdict:
    """Compare a parsed reference with one API candidate record.

    candidate keys: title, year, authors (surnames), doi, source, and
    optionally the provenance keys: type, relation, created_year,
    edition_years, first_publish_year, subtitle_tolerant.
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
    if candidate.get("subtitle_tolerant"):
        # Book catalogues and citations disagree about subtitles in both
        # directions (one side drops it, the other keeps it): compare the
        # main titles as well and take the best agreement.
        ref_main = ref.title.split(":")[0]
        cand_main = v.matched_title.split(":")[0]
        v.score = max(
            v.score,
            title_similarity(ref_main, v.matched_title),
            title_similarity(ref.title, cand_main),
            title_similarity(ref_main, cand_main))
    diffs: list[str] = []
    notes: list[str] = []
    edition_years = candidate.get("edition_years") or []
    year_diff = bool(ref.year and v.matched_year and ref.year != v.matched_year)
    if year_diff and ref.year in edition_years:
        # The cited year is one of the work's listed edition years, and
        # the record's year is its first publication: agreement, noted.
        notes.append(
            f"cited year {ref.year} is a listed edition year of this work; "
            f"first published {v.matched_year} (editions: "
            f"{', '.join(str(y) for y in sorted(set(edition_years)))})")
        year_diff = False
    if year_diff:
        diffs.append(f"year: cited {ref.year}, record says {v.matched_year}")
    cand_authors = {a.lower() for a in v.matched_authors}
    author_diff = bool(ref.first_author and cand_authors
                       and ref.first_author not in cand_authors)
    if author_diff:
        diffs.append(
            f"first author: cited '{ref.first_author}', record lists "
            f"{sorted(cand_authors)[:3]}"
        )
    if v.score < TITLE_VERIFIED:
        diffs.append(
            f"title differs (similarity {v.score:.2f}): cited '{ref.title}' "
            f"vs record '{v.matched_title}'"
        )
    # -- reissue / re-registration intelligence ----------------------------
    # Same work, same authors, title in agreement; the ONLY difference is
    # that the record is LATER than the cited year. That is the signature
    # of a reissue or a re-registration of the same work (Perceptrons
    # cited 1969, record 2017; Attention cited 2017, records 2025). The
    # verdict upgrades to VERIFIED, but never silently: the note prints
    # the evidence the record itself offers, or says plainly that the
    # inference rests on title+authors+later-year alone.
    if (year_diff and not author_diff and v.score >= TITLE_VERIFIED
            and v.matched_year and ref.year and v.matched_year > ref.year
            and _has_provenance(candidate)):
        evidence: list[str] = []
        if candidate.get("relation"):
            evidence.append("the record carries has-version relations "
                            "(one work, several registered versions)")
        if candidate.get("type") == "posted-content":
            evidence.append("the record is a posted-content "
                            "re-registration, not the original publication")
        if edition_years and v.matched_year in edition_years \
                and len(set(edition_years)) > 1:
            evidence.append(
                f"the catalogue lists editions in "
                f"{', '.join(str(y) for y in sorted(set(edition_years)))}")
        if evidence:
            notes.append(
                "Verified against a later record of the same work — "
                "reissue/re-registration evidence: " + "; ".join(evidence)
                + f". Record year {v.matched_year}; cited {ref.year} "
                "(the original).")
        else:
            notes.append(
                f"Probable reissue — same title and authors, later record "
                f"year ({v.matched_year} vs cited {ref.year}); the record "
                "carries no edition metadata that proves it, so this note "
                "is the evidence.")
        diffs = [d for d in diffs if not d.startswith("year:")]
        year_diff = False
    if v.score >= TITLE_VERIFIED and not diffs:
        v.status = "VERIFIED"
    elif v.score >= TITLE_CLOSE or (v.score >= 0.4 and diffs):
        v.status = "MISMATCH"
        v.differences = diffs
    else:
        v.status = "NOT FOUND"
    if notes:
        v.note = " ".join(notes)
    return v


# --------------------------------------------------------------------------
# API access: per-source pacing, thread-local sessions, disk cache
# --------------------------------------------------------------------------

# Minimum seconds between calls to the same source. Crossref's polite
# pool is generous; arXiv asks for slow, deliberate access.
SOURCE_INTERVALS = {
    "crossref": 0.10,
    "datacite": 0.20,
    "arxiv": 1.00,
    "googlebooks": 0.50,
    "openlibrary": 0.25,
    "openalex": 0.20,
}


class CitationChecker:
    def __init__(
        self,
        cache_dir: str | Path | None = None,
        use_cache: bool = True,
        delay: float | None = None,  # legacy: uniform interval override
        timeout: float = 20.0,
        session: requests.Session | None = None,
        max_workers: int = 6,
    ):
        self._session_override = session
        self._local = threading.local()
        if session is not None:
            session.headers.update({"User-Agent": USER_AGENT})
        self.timeout = timeout
        self.use_cache = use_cache
        self.cache_dir = Path(cache_dir) if cache_dir else Path.home() / ".cache" / "verity"
        self.max_workers = max_workers
        self.intervals = dict(SOURCE_INTERVALS)
        if delay is not None:
            self.intervals = {k: delay for k in self.intervals}
        self._locks = {k: threading.Lock() for k in self.intervals}
        self._last_call = {k: 0.0 for k in self.intervals}
        # source display-name -> why it could not be consulted this run
        self.unavailable: dict[str, str] = {}
        self.openalex_available = True

    # -- plumbing ----------------------------------------------------------
    def _session(self) -> requests.Session:
        if self._session_override is not None:
            return self._session_override
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"User-Agent": USER_AGENT})
            self._local.session = s
        return s

    def _pace(self, source: str) -> None:
        lock = self._locks[source]
        with lock:
            wait = self.intervals[source] - (time.time() - self._last_call[source])
            if wait > 0:
                time.sleep(wait)
            self._last_call[source] = time.time()

    def _fetch(self, source: str, url: str, params: dict | None = None):
        """GET with per-source pacing. Returns (response|None, status)."""
        self._pace(source)
        try:
            resp = self._session().get(url, params=params, timeout=self.timeout)
        except requests.RequestException:
            return None, 0
        return resp, resp.status_code

    def _fetch_json(self, source: str, url: str, params: dict | None = None):
        resp, status = self._fetch(source, url, params)
        if resp is None or status != 200:
            return None, status
        try:
            return resp.json(), status
        except ValueError:
            return None, status

    def _mark_unavailable(self, source_name: str, why: str) -> None:
        self.unavailable.setdefault(source_name, why)
        if source_name == "OpenAlex":
            self.openalex_available = False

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

    def _cached(self, key: str, producer) -> list[dict]:
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        out = producer()
        self._cache_put(key, out)
        return out

    # -- Crossref ------------------------------------------------------------
    @staticmethod
    def _crossref_item(item: dict) -> dict:
        titles = item.get("title") or [""]
        year = None
        parts = (item.get("issued") or {}).get("date-parts") or [[None]]
        if parts and parts[0]:
            year = parts[0][0]
        created = (item.get("created") or {}).get("date-time") or ""
        isbns = item.get("ISBN") or []
        return {
            "title": titles[0],
            "year": year,
            "authors": [(a.get("family") or "").lower()
                        for a in item.get("author", [])],
            "doi": item.get("DOI"),
            "source": "Crossref",
            "type": item.get("type") or "",
            "relation": bool(item.get("relation")),
            "created_year": int(created[:4]) if created[:4].isdigit() else None,
            "isbn": re.sub(r"[^0-9Xx]", "", isbns[0]).upper() if isbns else None,
        }

    def _crossref_query(self, params: dict) -> list[dict]:
        data, _ = self._fetch_json("crossref", CROSSREF_URL, params)
        if not data:
            return []
        return [self._crossref_item(it)
                for it in data.get("message", {}).get("items", [])]

    def crossref_candidates(self, ref: Reference) -> list[dict]:
        query = f"{ref.first_author} {ref.year or ''} {ref.title}".strip()
        key = "v2:crossref:" + _norm(query)

        def produce() -> list[dict]:
            select = "title,author,issued,DOI,type,relation,created,ISBN"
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
            return out

        return self._cached(key, produce)

    # -- DOI fast-path -------------------------------------------------------
    def doi_candidate(self, doi: str) -> dict | None:
        """Resolve a DOI directly: Crossref work record, DataCite fallback."""
        key = "v2:doi:" + doi.lower()
        cached = self._cache_get(key)
        if cached is not None:
            return cached or None
        cand: dict | None = None
        data, status = self._fetch_json(
            "crossref", f"{CROSSREF_URL}/{quote(doi, safe='')}")
        if data and data.get("message"):
            cand = self._crossref_item(data["message"])
        elif status in (404, 0):
            dc, dc_status = self._fetch_json(
                "datacite", f"{DATACITE_URL}/{quote(doi, safe='')}")
            if dc and dc.get("data"):
                attrs = dc["data"].get("attributes", {})
                titles = attrs.get("titles") or [{}]
                creators = []
                for c in attrs.get("creators", []):
                    creators.append((c.get("familyName")
                                     or _surname(c.get("name", ""))).lower())
                year = attrs.get("published")
                cand = {
                    "title": titles[0].get("title", ""),
                    "year": int(year) if str(year)[:4].isdigit() else None,
                    "authors": creators,
                    "doi": doi,
                    "source": "DataCite (DOI record)",
                    "type": ((attrs.get("types") or {}).get("resourceTypeGeneral")
                             or "").lower(),
                    "relation": bool(attrs.get("relatedIdentifiers")),
                    "created_year": None,
                }
        self._cache_put(key, cand or {})
        return cand

    # -- arXiv -----------------------------------------------------------------
    @staticmethod
    def _parse_arxiv_feed(xml_text: str) -> list[dict]:
        atom = "{http://www.w3.org/2005/Atom}"
        arxiv_ns = "{http://arxiv.org/schemas/atom}"
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []
        out = []
        for entry in root.findall(f"{atom}entry"):
            title = " ".join(entry.findtext(f"{atom}title", "").split())
            if not title or title.lower().startswith("error"):
                continue
            published = entry.findtext(f"{atom}published", "")
            year = int(published[:4]) if published[:4].isdigit() else None
            authors = []
            for a in entry.findall(f"{atom}author"):
                name = a.findtext(f"{atom}name", "").strip()
                if name:
                    authors.append(_surname(name))
            doi_el = entry.find(f"{arxiv_ns}doi")
            entry_id = entry.findtext(f"{atom}id", "")
            m = re.search(r"abs/(\S+)$", entry_id)
            arxiv_ref = m.group(1) if m else ""
            version = None
            vm = re.search(r"v(\d+)$", arxiv_ref)
            if vm:
                version = int(vm.group(1))
            out.append({
                "title": title,
                "year": year,
                "authors": authors,
                "doi": (doi_el.text if doi_el is not None and doi_el.text
                        else (f"arXiv:{arxiv_ref}" if arxiv_ref else None)),
                "source": "arXiv",
                "type": "preprint",
                "arxiv_id": re.sub(r"v\d+$", "", arxiv_ref),
                "arxiv_version": version,
            })
        return out

    def _arxiv_query(self, params: dict) -> list[dict]:
        resp, status = self._fetch("arxiv", ARXIV_URL, params)
        if resp is None or status != 200:
            return []
        return self._parse_arxiv_feed(resp.text)

    def arxiv_id_candidate(self, arxiv_id: str) -> dict | None:
        base = re.sub(r"v\d+$", "", arxiv_id)
        key = "v2:arxiv-id:" + base.lower()

        def produce() -> list[dict]:
            return self._arxiv_query({"id_list": base})

        found = self._cached(key, produce)
        return found[0] if found else None

    def arxiv_title_candidates(self, ref: Reference) -> list[dict]:
        key = "v2:arxiv-ti:" + _norm(ref.title)
        # Manuscripts often annotate a paper's title with a parenthetical
        # nickname — "(GPT-3)", "(ResNet)" — that is not part of the real
        # title and defeats an exact-phrase search. Search both forms.
        plain = re.sub(r"\s*\([^)]*\)\s*$", "", ref.title).strip()
        titles = [ref.title] if plain == ref.title else [ref.title, plain]

        def produce() -> list[dict]:
            for title in titles:
                found = self._arxiv_query(
                    {"search_query": f'ti:"{title}"', "max_results": 5})
                if found:
                    return found
            for title in titles:
                found = self._arxiv_query(
                    {"search_query": f'all:"{title}"', "max_results": 5})
                if found:
                    return found
            return []

        return self._cached(key, produce)

    # -- Google Books ----------------------------------------------------------
    def google_books_candidates(self, ref: Reference) -> list[dict]:
        if "Google Books" in self.unavailable:
            return []
        key = "v2:gbooks:" + _norm(f"{ref.isbn or ''}|{ref.title}|{ref.first_author}")

        def produce() -> list[dict]:
            if ref.isbn:
                q = f"isbn:{ref.isbn}"
            else:
                q = f"intitle:{ref.title} inauthor:{ref.first_author}"
            params: dict = {"q": q, "maxResults": 5}
            api_key = os.environ.get("VERITY_GOOGLE_BOOKS_KEY")
            if api_key:
                params["key"] = api_key
            data, status = self._fetch_json("googlebooks", GOOGLE_BOOKS_URL, params)
            if status == 429:
                self._mark_unavailable(
                    "Google Books",
                    "anonymous quota rate-limited this run (HTTP 429); "
                    "set VERITY_GOOGLE_BOOKS_KEY for a keyed quota")
                return []
            if not data:
                if status not in (200, 404):
                    self._mark_unavailable(
                        "Google Books", f"unreachable this run (HTTP {status})")
                return []
            out = []
            for item in data.get("items", []):
                vi = item.get("volumeInfo", {})
                title = vi.get("title", "")
                if vi.get("subtitle"):
                    title = f"{title}: {vi['subtitle']}"
                published = str(vi.get("publishedDate", ""))
                isbn = None
                for ident in vi.get("industryIdentifiers", []):
                    if ident.get("type") in ("ISBN_13", "ISBN_10"):
                        isbn = re.sub(r"[^0-9Xx]", "",
                                      ident.get("identifier", "")).upper()
                        if ident.get("type") == "ISBN_13":
                            break
                out.append({
                    "title": title,
                    "year": int(published[:4]) if published[:4].isdigit() else None,
                    "authors": [_surname(a) for a in vi.get("authors", [])],
                    "doi": None,
                    "source": "Google Books",
                    "type": "book",
                    "isbn": isbn,
                    "subtitle_tolerant": True,
                })
            return out

        return self._cached(key, produce)

    # -- Open Library ------------------------------------------------------------
    def openlibrary_candidates(self, ref: Reference) -> list[dict]:
        fields = "title,author_name,first_publish_year,publish_year,isbn"
        key = "v2:ol:" + _norm(f"{ref.isbn or ''}|{ref.title}|{ref.first_author}")

        def docs_to_candidates(docs: list[dict]) -> list[dict]:
            out = []
            for d in docs:
                years = sorted({y for y in d.get("publish_year", [])
                                if isinstance(y, int)})
                isbns = d.get("isbn") or []
                out.append({
                    "title": d.get("title", ""),
                    # The work's year is its FIRST publication; the edition
                    # list rides along as reissue evidence for judge().
                    "year": d.get("first_publish_year"),
                    "authors": [_surname(a) for a in d.get("author_name", [])],
                    "doi": None,
                    "source": "Open Library",
                    "type": "book",
                    "isbn": isbns[0] if isbns else None,
                    "edition_years": years,
                    "first_publish_year": d.get("first_publish_year"),
                    "subtitle_tolerant": True,
                })
            return out

        def produce() -> list[dict]:
            if ref.isbn:
                data, _ = self._fetch_json(
                    "openlibrary", OPENLIBRARY_URL,
                    {"isbn": ref.isbn, "limit": 5, "fields": fields})
                docs = (data or {}).get("docs", [])
                if docs:
                    return docs_to_candidates(docs)
            data, _ = self._fetch_json(
                "openlibrary", OPENLIBRARY_URL,
                {"title": ref.title, "author": ref.first_author,
                 "limit": 5, "fields": fields})
            docs = (data or {}).get("docs", [])
            if not docs:
                main_title = ref.title.split(":")[0]
                if main_title != ref.title:
                    data, _ = self._fetch_json(
                        "openlibrary", OPENLIBRARY_URL,
                        {"title": main_title, "author": ref.first_author,
                         "limit": 5, "fields": fields})
                    docs = (data or {}).get("docs", [])
            if not docs:
                data, _ = self._fetch_json(
                    "openlibrary", OPENLIBRARY_URL,
                    {"q": f"{ref.title} {ref.first_author}",
                     "limit": 5, "fields": fields})
                docs = (data or {}).get("docs", [])
            return docs_to_candidates(docs)

        return self._cached(key, produce)

    def book_candidates(self, ref: Reference) -> list[dict]:
        return (self.google_books_candidates(ref)
                + self.openlibrary_candidates(ref))

    # -- OpenAlex ------------------------------------------------------------------
    def openalex_candidates(self, ref: Reference) -> list[dict]:
        if not self.openalex_available:
            return []
        query = f"{ref.title} {ref.first_author}".strip()
        key = "v2:openalex:" + _norm(query)

        def produce() -> list[dict]:
            data, status = self._fetch_json(
                "openalex", OPENALEX_URL,
                {"search": query, "per-page": 5,
                 "select": "title,publication_year,authorships,doi,type"})
            if not data:
                if status == 429:
                    self._mark_unavailable(
                        "OpenAlex", "free-tier rate limit (HTTP 429) on this "
                                    "network's shared IP")
                elif status != 200:
                    self._mark_unavailable(
                        "OpenAlex", f"unreachable this run (HTTP {status})")
                return []
            out = []
            for item in data.get("results", []):
                authors = []
                for a in item.get("authorships", []):
                    name = ((a.get("author") or {}).get("display_name") or "")
                    if name:
                        authors.append(_surname(name))
                out.append({
                    "title": item.get("title") or "",
                    "year": item.get("publication_year"),
                    "authors": authors,
                    "doi": (item.get("doi") or "").replace(
                        "https://doi.org/", "") or None,
                    "source": "OpenAlex",
                    "type": item.get("type") or "",
                })
            return out

        return self._cached(key, produce)

    # -- main ----------------------------------------------------------------------
    @staticmethod
    def _rank(v: Verdict) -> tuple:
        status_rank = {"VERIFIED": 3, "MISMATCH": 2, "NOT FOUND": 1}.get(v.status, 0)
        year_agrees = 1 if v.matched_year == v.reference.year else 0
        return (status_rank, year_agrees, v.score)

    def _best(self, verdicts: list[Verdict]) -> Verdict | None:
        return max(verdicts, key=self._rank) if verdicts else None

    def check(self, ref: Reference) -> Verdict:
        if not ref.title or not ref.year:
            return Verdict(reference=ref, status="SKIPPED",
                           note="Could not parse author/year/title — not checked.")
        notes: list[str] = []
        best: Verdict | None = None

        # 1. DOI fast-path: a resolving DOI is authoritative.
        if ref.doi:
            cand = self.doi_candidate(ref.doi)
            if cand is not None:
                v = judge(ref, cand)
                if v.score < TITLE_CLOSE:
                    # The DOI is real but points at a different work:
                    # that is a citation error, not a missing record.
                    v.status = "MISMATCH"
                    v.differences = [
                        f"DOI {ref.doi} resolves to a different work: "
                        f"“{v.matched_title}” ({v.matched_year}) via {v.source}"]
                    v.note = (v.note + " " if v.note else "") + \
                        "The DOI itself resolves; it does not name the cited work."
                    return v
                return v
            notes.append(f"DOI {ref.doi} did not resolve in Crossref or "
                         "DataCite; fell back to search.")

        # 2. arXiv ID: a resolving ID is authoritative for the preprint.
        if ref.arxiv_id:
            cand = self.arxiv_id_candidate(ref.arxiv_id)
            if cand is not None:
                v = judge(ref, cand)
                cited_v = re.search(r"v(\d+)$", ref.arxiv_id)
                if cited_v and cand.get("arxiv_version") \
                        and int(cited_v.group(1)) != cand["arxiv_version"]:
                    v.note = ((v.note + " ") if v.note else "") + \
                        f"arXiv version note: cited v{cited_v.group(1)}; the " \
                        f"record's current version is v{cand['arxiv_version']} " \
                        "of the same work."
                if v.score < TITLE_CLOSE:
                    v.status = "MISMATCH"
                    v.differences = [
                        f"arXiv:{ref.arxiv_id} resolves to a different work: "
                        f"“{v.matched_title}” ({v.matched_year})"]
                    return v
                if v.status == "VERIFIED":
                    return v
                best = v
            else:
                notes.append(f"arXiv ID {ref.arxiv_id} not found in the "
                             "arXiv record; fell back to search.")

        # 3. Crossref search (primary for papers).
        v = self._best([judge(ref, c) for c in self.crossref_candidates(ref)])
        if v is not None and v.status == "VERIFIED":
            return v
        best = v if best is None or (v is not None
                                     and self._rank(v) > self._rank(best)) else best

        # 4. arXiv title search (preprints Crossref indexes poorly).
        v = self._best([judge(ref, c)
                        for c in self.arxiv_title_candidates(ref)])
        if v is not None and v.status == "VERIFIED":
            return v
        if v is not None and (best is None or self._rank(v) > self._rank(best)):
            best = v

        # 5. Books: Google Books + Open Library.
        v = self._best([judge(ref, c) for c in self.book_candidates(ref)])
        if v is not None and v.status == "VERIFIED":
            return v
        if v is not None and (best is None or self._rank(v) > self._rank(best)):
            best = v

        # 6. OpenAlex, second general source.
        v = self._best([judge(ref, c) for c in self.openalex_candidates(ref)])
        if v is not None and v.status == "VERIFIED":
            return v
        if v is not None and (best is None or self._rank(v) > self._rank(best)):
            best = v

        if best is None:
            best = Verdict(reference=ref, status="NOT FOUND")
        kind = ref.nonscholarly_kind
        if kind and best.status == "MISMATCH" and best.score < TITLE_VERIFIED:
            # For a film/essay, a sub-verification "match" is a record
            # ABOUT the work (a review, a namesake) — not the work. The
            # honest verdict is NOT FOUND in the scholarly record.
            best = Verdict(reference=ref, status="NOT FOUND")
        # Assemble the honest footnotes on a non-verified verdict.
        tail: list[str] = []
        if best.status == "NOT FOUND" and kind:
            article = "an" if kind[0] in "aeiou" else "a"
            tail.append(
                f"This entry is {article} {kind}, not a scholarly record: "
                f"NOT FOUND here means it is absent from the scholarly "
                f"record, not that it is fabricated.")
        elif best.status in ("NOT FOUND", "MISMATCH") and kind:
            article = "an" if kind[0] in "aeiou" else "a"
            tail.append(f"Note: this entry is {article} {kind}, not a "
                        "scholarly record; judge the verdict accordingly.")
        for src, why in self.unavailable.items():
            if best.status == "NOT FOUND":
                tail.append(f"{src} could not be consulted ({why}), so "
                            "that source could not confirm.")
        if notes:
            tail = notes + tail
        if tail:
            best.note = ((best.note + " ") if best.note else "") + " ".join(tail)
        return best

    def check_all(self, refs: list[Reference]) -> list[Verdict]:
        """Check references in parallel; verdict order matches input order."""
        if len(refs) <= 1:
            return [self.check(r) for r in refs]
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(self.check, refs))


def run_cite(text: str, checker: CitationChecker | None = None,
             offline: bool = False, legal: bool = True,
             legal_checker=None) -> dict:
    refs = extract_references(text)
    intext = extract_intext_citations(text)
    verdicts: list[Verdict] = []
    sources_unavailable: dict[str, str] = {}
    if offline:
        for ref in refs:
            verdicts.append(Verdict(reference=ref, status="SKIPPED",
                                    note="Offline mode — network checks disabled."))
    else:
        checker = checker or CitationChecker()
        verdicts = checker.check_all(refs)
        sources_unavailable = dict(checker.unavailable)
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    # Legal citations are a separate apparatus (case law, statutes):
    # verified against CourtListener by the legal module, and reported
    # in their own section below. (Imported here, not at module top:
    # legal.py imports title_similarity from this module.)
    legal_report = None
    legal_parties: set[str] = set()
    if legal:
        from .legal import case_party_surnames_from_names, run_legal
        legal_report = run_legal(text, checker=legal_checker,
                                 offline=offline)
        legal_parties = case_party_surnames_from_names(
            [v["case_name"] for v in legal_report["verdicts"]])
    combined_counts = dict(counts)
    if legal_report:
        for status, n in legal_report["counts"].items():
            combined_counts[status] = combined_counts.get(status, 0) + n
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
            if surname and surname in legal_parties:
                # A narrative case cite ("…Arizona (1966)"), not an
                # orphan scholarly citation: the legal pass owns it.
                continue
            if surname and (surname, int(m.group(2))) not in ref_keys:
                orphan_intext.append(cit)
    return {
        "module": "cite",
        "references_found": len(refs),
        "intext_citations_found": len(intext),
        "counts": counts,
        "combined_counts": combined_counts,
        "legal": legal_report,
        "sources_consulted": ["DOI (Crossref/DataCite)", "Crossref", "arXiv",
                              "Google Books", "Open Library", "OpenAlex"],
        "sources_unavailable": sources_unavailable,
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
