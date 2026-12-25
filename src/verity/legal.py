"""Legal-citation extraction and verification — CourtListener.

The scholarly verifier (cite.py) reads APA reference lists. Law books
cite differently: their apparatus is case citations in the text —
"Miranda v. Arizona, 384 U.S. 436 (1966)" — which the scholarly pass
used to report as orphan in-text citations, verified against nothing.
This module closes that gap:

  extraction   U.S. case citations with reporter cites (federal,
               regional, and state reporters), parallel cites merged
               into one case, case names attached where the text gives
               them, name-only case mentions ("the rule of Miranda v.
               Arizona"), and U.S.C. statutory citations.

  verification CourtListener (Free Law Project) — the citation-lookup
               API, which parses a block of text with Eyecite and
               matches each citation against its corpus of tens of
               millions of citations. Verdicts in the house style:

  VERIFIED   the case is in CourtListener at the cited reporter
             address, and the cited name/year agree with the record;
             the canonical case name, court, decision date, and
             CourtListener cluster ID/URL are printed.
  MISMATCH   the reporter address resolves, but to a different case
             than the one cited (name or year differs) — the
             differences are printed. This is the signature of a
             miscited or hallucinated case name on a real address.
  NOT FOUND  the citation does not resolve in CourtListener's corpus.
             Absence from the corpus is not proof of fabrication:
             coverage is deep for federal appellate and state supreme
             courts, thinner for some state trial and older courts.
  SKIPPED    not checked: offline mode, no reporter citation to look
             up (name-only mentions), statutory citations (the
             citation-lookup API covers case law, not statutes), or
             CourtListener unavailable.

AUTH REALITY (checked live, Dec 24, 2026): every CourtListener REST
v4 endpoint, citation-lookup included, answers anonymous calls with
HTTP 401 — there is no anonymous tier. A free account token enables
it; set VERITY_COURTLISTENER_TOKEN. Without a token this module still
extracts and reports every legal citation, marks CourtListener
unavailable with the reason, and SKIPs the verdicts — it never
guesses.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .cite import title_similarity

COURTLISTENER_LOOKUP_URL = "https://www.courtlistener.com/api/rest/v4/citation-lookup/"
COURTLISTENER_BASE = "https://www.courtlistener.com"
USER_AGENT = "EsnakVerity/0.4 (personal manuscript-integrity tool)"
TOKEN_ENV = "VERITY_COURTLISTENER_TOKEN"
MAX_CITES_PER_REQUEST = 200      # API hard limit is 250; stay under it
MAX_TEXT_CHARS = 60_000          # API hard limit is 64,000 characters

NO_TOKEN_WHY = (
    "CourtListener's API requires a free account token — anonymous "
    "calls are answered HTTP 401 (verified live). Set "
    "VERITY_COURTLISTENER_TOKEN to enable legal-citation verification; "
    "citations are still extracted and listed."
)
COVERAGE_NOTE = (
    "CourtListener's corpus is deep for federal appellate and state "
    "supreme courts and thinner for some state trial and older courts; "
    "absence from it is not proof a case does not exist."
)

# ---------------------------------------------------------------------------
# Reporter abbreviations (curated; longest first in the alternation).
# Federal + national regional reporters + the official state reporters
# a generalist law book is likely to cite. Eyecite knows every reporter
# ever printed; this list only has to *find* citations in prose —
# CourtListener does the authoritative parsing.
# ---------------------------------------------------------------------------

_REPORTERS = [
    # federal
    "U.S.", "S. Ct.", "S.Ct.", "L. Ed. 2d", "L.Ed.2d", "L. Ed.", "L.Ed.",
    "F.4th", "F.3d", "F.2d", "F.", "F. Supp. 3d", "F. Supp. 2d",
    "F.Supp.2d", "F. Supp.", "F.Supp.", "F.R.D.", "Fed. Cl.", "B.R.",
    "Vet. App.", "T.C. Memo.", "T.C.", "M.J.", "Cranch", "Wheat.",
    "Pet.", "Black", "Wall.", "How.",
    # regional
    "A.3d", "A.2d", "A.", "N.E.3d", "N.E.2d", "N.E.", "N.W.2d", "N.W.",
    "P.3d", "P.2d", "P.", "S.E.2d", "S.E.", "So. 3d", "So. 2d", "So.",
    "S.W.3d", "S.W.2d", "S.W.",
    # state official / regional series
    "N.Y.3d", "N.Y.2d", "N.Y.", "N.Y.S.3d", "N.Y.S.2d", "N.Y.S.",
    "Misc. 3d", "Misc. 2d", "Misc.",
    "Cal. Rptr. 3d", "Cal. Rptr. 2d", "Cal. Rptr.",
    "Cal.App.4th", "Cal.App.3d", "Cal.App.2d",
    "Cal.4th", "Cal.3d", "Cal.2d", "Cal.",
    "Ill. App. 3d", "Ill. App.", "Ill. 2d", "Ill.",
    "Ohio St.3d", "Ohio St.2d", "Ohio St.", "Ohio App.3d", "Ohio App.2d",
    "Ohio App.",
    "Pa. Super.", "Pa. Cmwlth.", "Pa.",
    "Wash. App.", "Wash.2d", "Wash.",
    "Mass. App. Ct.", "Mass.",
    "N.J. Super.", "N.J.",
    "Ga. App.", "Ga.", "Mich. App.", "Mich.",
    "Wis.2d", "Wis.", "Colo. App.", "Colo.",
    "Kan. App.", "Kan.", "Okla. Crim.", "Okla.",
    "Ark. App.", "Ark.", "Ala. Civ. App.", "Ala.",
    "Tenn. App.", "Tenn.", "Ind. App.", "Ind.",
    "Utah App.", "Utah", "Ariz. App.", "Ariz.",
    "Or. App.", "Or.", "Haw. App.", "Haw.",
    "N.M. App.", "N.M.", "Neb. App.", "Neb.",
    "Md. App.", "Md.", "N.C. App.", "N.C.",
    "Va. App.", "Va.", "Me.", "N.H.", "Vt.", "R.I.",
    "Conn. App.", "Conn.", "Del.", "S.C.", "W. Va.",
    "Fla.", "Iowa", "Minn.", "Miss.", "La.", "Ky.",
    "Mont.", "Wyo.", "S.D.", "N.D.", "Idaho", "Nev.",
]

_REPORTER_ALT = "|".join(
    re.escape(r) for r in sorted(set(_REPORTERS), key=len, reverse=True))

_REPORTER_CITE_RE = re.compile(
    r"\b(?P<volume>\d+)\s+(?P<reporter>" + _REPORTER_ALT + r")\s+"
    r"(?P<page>\d+)\b"
    # Pincite (", 444" / ", 444-45") — but never when the comma-number
    # that follows is itself the volume of a parallel cite
    # ("384 U.S. 436, 86 S. Ct. 1602" is two cites, not a pincite).
    r"(?:(?!\s*,\s*\d+\s+(?:" + _REPORTER_ALT + r")\s+\d+)"
    r"\s*,\s*\d+(?:\s*[-–]\s*\d+)?)?"
)

_USC_RE = re.compile(
    r"\b(?P<title>\d+)\s+U\.S\.C(?:A)?\.(?:\s|[§\x05])*"
    r"(?P<section>[0-9A-Za-z]+(?:\s*[-–]\s*[0-9A-Za-z]+)?"
    r"(?:\([0-9A-Za-z]+\))*)"
)

# A party: capitalised name tokens joined by a small set of connectors.
# Separators may carry commas — "Chevron U.S.A., Inc. v. Natural
# Resources Defense Council, Inc." is one name, commas and all.
_PARTY_TOKEN = r"(?:[A-Z][\w.&'’-]*|U\.S\.A\.|Inc\.|Corp\.|Co\.|Ltd\.)"
_PARTY = (_PARTY_TOKEN + r"(?:[,\s]+(?:" + _PARTY_TOKEN +
          r"|(?:of|the|and|for|de|ex|et)\b|&|rel\.|al\.))*")
_CASE_NAME_RE = re.compile(
    r"(?P<left>" + _PARTY + r")\s+v\.\s+(?P<right>" + _PARTY + r")")
_IN_RE_RE = re.compile(r"\bIn re\s+(?P<name>" + _PARTY + r")")
_EX_PARTE_RE = re.compile(r"\bEx parte\s+(?P<name>" + _PARTY + r")")
_PAREN_RE = re.compile(r"\((?P<inner>[^)]*\d{4}[^)]*)\)")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _norm_reporter(rep: str) -> str:
    return re.sub(r"\s+", "", rep).lower()


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

@dataclass
class LegalCitation:
    raw: str
    kind: str  # "case" | "statute" | "name-only"
    case_name: str = ""
    volume: int | None = None
    reporter: str = ""
    page: str = ""
    parallel_cites: list[str] = field(default_factory=list)
    court: str = ""          # court named in the trailing parenthetical
    year: int | None = None
    line: int = 0
    occurrences: int = 1
    usc_title: int | None = None
    usc_section: str = ""

    @property
    def cite_string(self) -> str:
        if self.kind == "statute":
            return f"{self.usc_title} U.S.C. § {self.usc_section}"
        if self.kind == "name-only":
            return self.case_name
        return f"{self.volume} {self.reporter} {self.page}"

    @property
    def label(self) -> str:
        if self.case_name:
            return f"{self.case_name}, {self.cite_string}" \
                if self.kind == "case" else self.case_name
        return self.cite_string

    @property
    def dedup_key(self) -> str:
        if self.kind == "case":
            return f"case:{self.volume}|{_norm_reporter(self.reporter)}|{self.page}"
        if self.kind == "statute":
            return f"usc:{self.usc_title}|{self.usc_section}"
        return f"name:{_norm(self.case_name)}"


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


_ABBREV_TOKENS = {"inc.", "corp.", "co.", "ltd.", "u.s.a.", "u.s.",
                  "jr.", "sr.", "st.", "mt.", "ft.", "ste.", "no.",
                  "assn.", "dist."}
_CONNECTORS = {"of", "the", "and", "for", "de", "ex", "et", "al.", "&"}


def _trim_party(name: str) -> str:
    """Trim a regex-greedy party capture back to the plausible name.

    Guards, each learned from a real book's text layer: signal and
    heading words in front ("Leading Cases Martin v. State"); prose
    after a comma-article ("Parsley, the English case…"); a sentence
    that ended mid-capture ("Harper. Behind the…"); running heads in
    all caps ("…v. CRIMINAL LAW VOLUME 1"); trailing connectors the
    pattern swallowed ("Doe for ex…").
    """
    name = re.sub(r"\s+", " ", name).strip(" ,;")
    name = re.split(r",\s+(?:the|a|an)\s+", name)[0]
    words = name.split(" ")
    kept: list[str] = []
    for i, w in enumerate(words):
        bare = w.strip(",;")
        nxt = words[i + 1].strip(",;") if i + 1 < len(words) else ""
        if len(bare) >= 3 and bare.isalpha() and bare.isupper() \
                and len(nxt) >= 3 and nxt.isalpha() and nxt.isupper():
            break  # a run of all-caps words: a running head, not a name
        kept.append(w)
        if bare.endswith(".") and bare.lower() not in _ABBREV_TOKENS \
                and i < len(words) - 1:
            break  # a sentence ended; the rest is prose
    words = kept
    drop = {"The", "In", "Under", "See", "As", "But", "And", "For",
            "When", "While", "After", "Before", "Citing", "Quoting",
            "Compare", "Leading", "Cases", "Did"}
    while len(words) > 1 and words[0].strip(",") in drop:
        words.pop(0)
    while len(words) > 1 \
            and words[-1].strip(",").lower() in _CONNECTORS:
        words.pop()
    out = " ".join(words).strip(" ,;")
    if out.endswith(".") and out.split(" ")[-1].lower() \
            not in _ABBREV_TOKENS:
        out = out[:-1]
    return out


def _case_name(left_raw: str, right_raw: str) -> str | None:
    """Build "X v. Y" from raw captures, or None if either side is junk."""
    left = _trim_party(left_raw)
    right = _trim_party(right_raw)
    if not left or not right:
        return None
    return f"{left} v. {right}"


def _find_case_name(text: str, start: int) -> str:
    """The case name immediately before a reporter cite, if present."""
    window_start = max(0, start - 240)
    window = text[window_start:start]
    best: tuple[int, str] | None = None
    for m in _CASE_NAME_RE.finditer(window):
        gap = window[m.end():]
        if re.fullmatch(r"[\s,;(—-]*", gap):
            name = _case_name(m.group("left"), m.group("right"))
            if name and (best is None or m.end() > best[0]):
                best = (m.end(), name)
    for rx in (_IN_RE_RE, _EX_PARTE_RE):
        for m in rx.finditer(window):
            gap = window[m.end():]
            if re.fullmatch(r"[\s,;(—-]*", gap):
                party = _trim_party(m.group("name"))
                if not party:
                    continue
                prefix = "In re " if rx is _IN_RE_RE else "Ex parte "
                name = prefix + party
                if best is None or m.end() > best[0]:
                    best = (m.end(), name)
    return best[1] if best else ""


def extract_legal_citations(text: str) -> list[LegalCitation]:
    """All legal citations in a manuscript, deduplicated.

    Reporter cites that sit side by side (parallel citations to the
    same decision, separated only by commas) merge into one case.
    Name-only mentions of cases that also carry a reporter cite
    somewhere in the document are folded into that case's occurrence
    count rather than listed twice.
    """
    found: list[LegalCitation] = []

    # --- reporter cites, with parallel-cite grouping -------------------
    matches = list(_REPORTER_CITE_RE.finditer(text))
    groups: list[list[re.Match]] = []
    for m in matches:
        if groups:
            prev = groups[-1][-1]
            between = text[prev.end():m.start()]
            if re.fullmatch(r"[\s,;]+", between):
                groups[-1].append(m)
                continue
        groups.append([m])
    for group in groups:
        first, last = group[0], group[-1]
        court, year = "", None
        pm = re.match(r"\s*", text[last.end():])
        paren = _PAREN_RE.match(text, last.end() + (pm.end() if pm else 0))
        if paren:
            inner = paren.group("inner")
            ym = re.search(r"(\d{4})", inner)
            if ym:
                year = int(ym.group(1))
                court = inner[:ym.start()].strip(" ,")
        raw_end = paren.end() if paren else last.end()
        found.append(LegalCitation(
            raw=re.sub(r"\s+", " ", text[first.start():raw_end]).strip(),
            kind="case",
            case_name=_find_case_name(text, first.start()),
            volume=int(first.group("volume")),
            reporter=first.group("reporter"),
            page=first.group("page"),
            parallel_cites=[f"{m.group('volume')} {m.group('reporter')} "
                            f"{m.group('page')}" for m in group[1:]],
            court=court,
            year=year,
            line=_line_of(text, first.start()),
        ))

    # --- U.S.C. statutory citations ------------------------------------
    for m in _USC_RE.finditer(text):
        raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", "§",
                     m.group(0))
        found.append(LegalCitation(
            raw=re.sub(r"\s+", " ", raw).strip(),
            kind="statute",
            line=_line_of(text, m.start()),
            usc_title=int(m.group("title")),
            usc_section=m.group("section").strip(),
        ))

    # --- deduplicate reporter/statute cites ----------------------------
    by_key: dict[str, LegalCitation] = {}
    ordered: list[LegalCitation] = []
    for cit in found:
        existing = by_key.get(cit.dedup_key)
        if existing is not None:
            existing.occurrences += 1
            if not existing.case_name and cit.case_name:
                existing.case_name = cit.case_name
            if existing.year is None and cit.year is not None:
                existing.year = cit.year
            continue
        by_key[cit.dedup_key] = cit
        ordered.append(cit)

    # --- name-only case mentions ---------------------------------------
    cited_by_name = {_norm(c.case_name): c for c in ordered if c.case_name}
    name_only: dict[str, LegalCitation] = {}
    for rx in (_CASE_NAME_RE, _IN_RE_RE, _EX_PARTE_RE):
        for m in rx.finditer(text):
            if rx is _CASE_NAME_RE:
                left_raw = m.group("left")
                if " and " in left_raw:
                    # "Global-Tech and United States v. Jewell" is two
                    # cases in one sentence; the name that owns this
                    # "v." is the segment after the last "and".
                    tail = left_raw.rsplit(" and ", 1)[1]
                    if _trim_party(tail):
                        left_raw = tail
                name = _case_name(left_raw, m.group("right"))
                if name is None:
                    continue
            else:
                party = _trim_party(m.group("name"))
                if not party:
                    continue
                prefix = "In re " if rx is _IN_RE_RE else "Ex parte "
                name = prefix + party
            key = _norm(name)
            if not key:
                continue
            # A name sitting directly in front of a reporter cite is
            # that cite's own name — already counted with the cite.
            following = text[m.end():m.end() + 90]
            if re.match(r"[\s,;(]*\d+\s+(?:" + _REPORTER_ALT + r")\s+\d+",
                        following):
                continue
            if key in cited_by_name:
                # A later narrative mention of a case the document also
                # cites properly: fold it into that case's count.
                cited_by_name[key].occurrences += 1
                continue
            if key in name_only:
                name_only[key].occurrences += 1
                continue
            cit = LegalCitation(
                raw=name, kind="name-only", case_name=name,
                line=_line_of(text, m.start()))
            name_only[key] = cit
            ordered.append(cit)
    ordered.sort(key=lambda c: c.line)
    return ordered


def case_party_surnames(citations: list[LegalCitation]) -> set[str]:
    """First tokens of each side of every cited case name.

    Used by the scholarly pass to stop treating narrative case cites
    ("…Arizona (1966)") as orphan APA citations.
    """
    return case_party_surnames_from_names(
        [c.case_name for c in citations])


def case_party_surnames_from_names(names: list[str]) -> set[str]:
    out: set[str] = set()
    for name in names:
        if not name:
            continue
        parts = re.split(r"\s+v\.\s+", name)
        for part in parts:
            tokens = part.replace(",", " ").split()
            if tokens:
                out.add(tokens[0].lower().strip("."))
        if name.startswith(("In re ", "Ex parte ")):
            tokens = name.split()
            if len(tokens) > 2:
                out.add(tokens[2].lower().strip(".,"))
    return out


# ---------------------------------------------------------------------------
# Judging a CourtListener citation-lookup entry
# ---------------------------------------------------------------------------

@dataclass
class LegalVerdict:
    citation: LegalCitation
    status: str  # VERIFIED | MISMATCH | NOT FOUND | SKIPPED
    matched_case_name: str = ""
    court: str = ""
    date_filed: str = ""
    cluster_id: int | None = None
    url: str = ""
    differences: list[str] = field(default_factory=list)
    note: str = ""


def _cluster_cite_match(cluster: dict, cit: LegalCitation) -> bool:
    for c in cluster.get("citations") or []:
        if c.get("volume") == cit.volume \
                and _norm_reporter(str(c.get("reporter", ""))) == \
                    _norm_reporter(cit.reporter) \
                and str(c.get("page", "")).lstrip("0") == \
                    str(cit.page).lstrip("0"):
            return True
    return False


def _cluster_court(cluster: dict) -> str:
    court = cluster.get("court_id") or cluster.get("court") or ""
    if isinstance(court, dict):
        return court.get("short_name") or court.get("full_name") or ""
    return str(court)


def judge_legal(cit: LegalCitation, entry: dict | None) -> LegalVerdict:
    """Turn one citation-lookup result entry into a house verdict."""
    v = LegalVerdict(citation=cit, status="NOT FOUND")
    if entry is None:
        v.note = ("CourtListener's parser returned no result for this "
                  "citation — the reporter form may be one its parser "
                  "does not recognise, or the cite is malformed.")
        return v
    status = entry.get("status")
    clusters = entry.get("clusters") or []
    error = entry.get("error_message") or ""
    if status == 429:
        v.status = "SKIPPED"
        v.note = ("Past CourtListener's per-request citation limit for "
                  "this run; not looked up.")
        return v
    if status == 400 or not clusters:
        v.status = "NOT FOUND"
        if status == 400:
            v.note = (f"CourtListener does not recognise this reporter "
                      f"({error or 'bad request'}). " + COVERAGE_NOTE)
        else:
            v.note = ("No match in CourtListener's corpus. " +
                      COVERAGE_NOTE)
        return v
    # Pick the cluster that actually sits at the cited address; fall
    # back to the first candidate.
    chosen = next((c for c in clusters if _cluster_cite_match(c, cit)),
                  clusters[0])
    v.matched_case_name = chosen.get("case_name") \
        or chosen.get("case_name_full") or ""
    v.court = _cluster_court(chosen)
    v.date_filed = chosen.get("date_filed") or ""
    v.cluster_id = chosen.get("id")
    absolute = chosen.get("absolute_url") or ""
    v.url = (COURTLISTENER_BASE + absolute) if absolute.startswith("/") \
        else absolute
    diffs: list[str] = []
    if cit.case_name and v.matched_case_name:
        sim = title_similarity(cit.case_name, v.matched_case_name)
        if sim < 0.60:
            diffs.append(
                f"case name: cited '{cit.case_name}', the case at this "
                f"reporter address is '{v.matched_case_name}'")
    record_year = int(v.date_filed[:4]) if v.date_filed[:4].isdigit() \
        else None
    if cit.year and record_year and cit.year != record_year:
        diffs.append(
            f"year: cited {cit.year}, the case at this address was "
            f"filed {v.date_filed}")
    if diffs:
        v.status = "MISMATCH"
        v.differences = diffs
        if len(clusters) > 1:
            v.note = (f"The citation matched {len(clusters)} decisions "
                      "in CourtListener; none agrees with the cited "
                      "name/year.")
        return v
    v.status = "VERIFIED"
    if status == 300 or len(clusters) > 1:
        v.note = (f"The citation matched {len(clusters)} decisions in "
                  "CourtListener; the one shown agrees with the cited "
                  "name/year.")
    normalized = entry.get("normalized_citations") or []
    if normalized and cit.cite_string not in normalized:
        v.note = ((v.note + " ") if v.note else "") + \
            f"CourtListener normalises this citation to " \
            f"{', '.join(normalized)}."
    return v


# ---------------------------------------------------------------------------
# CourtListener access: token auth, batching, pacing, disk cache
# ---------------------------------------------------------------------------

class LegalChecker:
    def __init__(
        self,
        cache_dir: str | Path | None = None,
        use_cache: bool = True,
        token: str | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        delay: float = 5.0,
    ):
        self.token = token if token is not None \
            else os.environ.get(TOKEN_ENV)
        self.timeout = timeout
        self.use_cache = use_cache
        self.cache_dir = Path(cache_dir) if cache_dir else \
            Path.home() / ".cache" / "verity"
        self.delay = delay
        self._session_override = session
        self._local = threading.local()
        if session is not None:
            session.headers.update({"User-Agent": USER_AGENT})
        self.unavailable: dict[str, str] = {}
        self._last_call = 0.0
        if not self.token:
            self.unavailable["CourtListener"] = NO_TOKEN_WHY

    # -- plumbing --------------------------------------------------------
    def _session(self) -> requests.Session:
        if self._session_override is not None:
            return self._session_override
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"User-Agent": USER_AGENT})
            self._local.session = s
        return s

    def _headers(self) -> dict:
        return {"Authorization": f"Token {self.token}"} if self.token \
            else {}

    # -- cache -----------------------------------------------------------
    def _cache_path(self, key: str) -> Path:
        h = hashlib.sha256(key.encode()).hexdigest()[:24]
        return self.cache_dir / f"legal-{h}.json"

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
            self._cache_path(key).write_text(json.dumps(value),
                                             encoding="utf-8")
        except OSError:
            pass

    # -- lookup ------------------------------------------------------------
    def _lookup_batch(self, cites: list[LegalCitation]) -> dict[str, dict | None]:
        """One citation-lookup POST for a batch of reporter cites.

        Returns {dedup_key: entry-or-None}. On any transport/auth/rate
        failure, records CourtListener unavailable and returns {}.
        """
        lines: list[str] = []
        spans: list[tuple[int, int, LegalCitation]] = []
        pos = 0
        for cit in cites:
            line = cit.cite_string
            lines.append(line)
            spans.append((pos, pos + len(line), cit))
            pos += len(line) + 1
        text = "\n".join(lines)
        wait = self.delay - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()
        try:
            resp = self._session().post(
                COURTLISTENER_LOOKUP_URL, data={"text": text},
                headers=self._headers(), timeout=self.timeout)
        except requests.RequestException:
            self.unavailable.setdefault(
                "CourtListener",
                "unreachable this run (network error)")
            return {}
        if resp.status_code == 401:
            self.unavailable["CourtListener"] = (
                f"the {TOKEN_ENV} token was rejected by CourtListener "
                "(HTTP 401)")
            return {}
        if resp.status_code == 429:
            why = "rate-limited this run (HTTP 429)"
            try:
                detail = resp.json()
                if isinstance(detail, dict) and detail.get("wait_until"):
                    why += f"; the API asks for a wait until " \
                           f"{detail['wait_until']}"
            except ValueError:
                pass
            self.unavailable.setdefault("CourtListener", why)
            return {}
        if resp.status_code != 200:
            self.unavailable.setdefault(
                "CourtListener",
                f"citation-lookup answered HTTP {resp.status_code}")
            return {}
        try:
            entries = resp.json()
        except ValueError:
            self.unavailable.setdefault(
                "CourtListener", "citation-lookup returned non-JSON")
            return {}
        if not isinstance(entries, list):
            self.unavailable.setdefault(
                "CourtListener", "citation-lookup returned an "
                                 "unexpected payload")
            return {}
        out: dict[str, dict | None] = {}
        by_string: dict[str, dict] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            start = entry.get("start_index")
            if isinstance(start, int):
                for s0, s1, cit in spans:
                    if s0 <= start < s1 + 1:
                        out[cit.dedup_key] = entry
                        break
            cite_str = entry.get("citation") or ""
            if cite_str:
                by_string[_norm(cite_str)] = entry
        for cit in cites:
            if cit.dedup_key not in out:
                out[cit.dedup_key] = by_string.get(_norm(cit.cite_string))
        return out

    # -- main --------------------------------------------------------------
    def check_all(self, citations: list[LegalCitation]) -> list[LegalVerdict]:
        verdicts: dict[str, LegalVerdict] = {}

        def skip(cit: LegalCitation, note: str) -> LegalVerdict:
            return LegalVerdict(citation=cit, status="SKIPPED", note=note)

        pending: list[LegalCitation] = []
        for cit in citations:
            if cit.kind == "statute":
                verdicts[cit.dedup_key] = skip(
                    cit,
                    "Statutory citation. CourtListener's citation-lookup "
                    "covers case law only — statutes, like Id. and supra "
                    "citations, are outside its corpus, so this cite is "
                    "extracted and listed but not verified.")
            elif cit.kind == "name-only":
                verdicts[cit.dedup_key] = skip(
                    cit,
                    "Case mentioned by name with no reporter citation; "
                    "citation lookup needs a volume/reporter/page "
                    "address to resolve a case.")
            elif not self.token:
                verdicts[cit.dedup_key] = skip(cit, NO_TOKEN_WHY)
            else:
                cached = self._cache_get("legal:" + cit.dedup_key)
                if cached is not None:
                    verdicts[cit.dedup_key] = judge_legal(
                        cit, cached.get("entry"))
                else:
                    pending.append(cit)
        # Batch the uncached reporter cites (API limits: 250 cites and
        # 64k characters per request).
        batches: list[list[LegalCitation]] = []
        batch: list[LegalCitation] = []
        batch_chars = 0
        for cit in pending:
            need = len(cit.cite_string) + 1
            if batch and (len(batch) >= MAX_CITES_PER_REQUEST
                          or batch_chars + need > MAX_TEXT_CHARS):
                batches.append(batch)
                batch, batch_chars = [], 0
            batch.append(cit)
            batch_chars += need
        if batch:
            batches.append(batch)
        for batch in batches:
            if "CourtListener" in self.unavailable and self.token:
                # A failure earlier in this run: stop calling, skip rest.
                for cit in batch:
                    verdicts[cit.dedup_key] = skip(
                        cit, "CourtListener unavailable this run: "
                             + self.unavailable["CourtListener"])
                continue
            results = self._lookup_batch(batch)
            if not results and "CourtListener" in self.unavailable:
                for cit in batch:
                    verdicts[cit.dedup_key] = skip(
                        cit, "CourtListener unavailable this run: "
                             + self.unavailable["CourtListener"])
                continue
            for cit in batch:
                entry = results.get(cit.dedup_key)
                self._cache_put("legal:" + cit.dedup_key,
                                {"entry": entry})
                verdicts[cit.dedup_key] = judge_legal(cit, entry)
        return [verdicts[cit.dedup_key] for cit in citations]


def run_legal(text: str, checker: LegalChecker | None = None,
              offline: bool = False) -> dict:
    citations = extract_legal_citations(text)
    counts: dict[str, int] = {}
    sources_unavailable: dict[str, str] = {}
    if offline:
        verdicts = [LegalVerdict(citation=c, status="SKIPPED",
                                 note="Offline mode — network checks "
                                      "disabled.")
                    for c in citations]
    else:
        checker = checker or LegalChecker()
        verdicts = checker.check_all(citations)
        sources_unavailable = dict(checker.unavailable)
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    return {
        "module": "legal",
        "citations_found": len(citations),
        "case_citations_found":
            sum(1 for c in citations if c.kind == "case"),
        "statute_citations_found":
            sum(1 for c in citations if c.kind == "statute"),
        "name_only_mentions":
            sum(1 for c in citations if c.kind == "name-only"),
        "counts": counts,
        "sources_consulted": [
            "CourtListener citation-lookup (Free Law Project)"],
        "sources_unavailable": sources_unavailable,
        "verdicts": [
            {
                "citation": v.citation.raw,
                "label": v.citation.label,
                "line": v.citation.line,
                "kind": v.citation.kind,
                "cite_string": v.citation.cite_string,
                "case_name": v.citation.case_name,
                "court_cited": v.citation.court,
                "year_cited": v.citation.year,
                "occurrences": v.citation.occurrences,
                "status": v.status,
                "matched_case_name": v.matched_case_name,
                "court": v.court,
                "date_filed": v.date_filed,
                "cluster_id": v.cluster_id,
                "url": v.url,
                "differences": v.differences,
                "note": v.note,
            }
            for v in verdicts
        ],
    }
