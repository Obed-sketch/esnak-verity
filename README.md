# Esnak Verity — Manuscript Integrity Toolkit

**Built by the author for his own manuscript work; published for reference.
© 2026 Obed Mireku — All Rights Reserved. No license is granted to copy,
use, or redistribute this software.**

Verity is a personal manuscript-integrity toolkit: one command line that
answers, for the author's own books and papers, the questions Turnitin,
Grammarly, and the AI-detector sites claim to answer — with its evidence
shown, per item, instead of a bare score.

```bash
verity cite    manuscript.md                  # verify every reference + legal citation
verity similar manuscript.md --corpus books/  # overlap vs. your own corpus
verity style   manuscript.md                  # style & voice audit
verity grammar manuscript.md                  # grammar check (LanguageTool)
verity audit   manuscript.md --corpus books/  # all of it, one report
verity book    chapters/  --corpus books/     # a whole book, chapter by chapter
verity book    book.pdf                       # …or one book file, split automatically
```

Reports come out as Markdown (stdout or `--out report.md`) and JSON
(`--json report.json`). Input formats: `.md`, `.txt`, `.pdf`, `.docx`,
`.pptx` (slide text, tables, and speaker notes), and legacy `.doc` on a
best-effort basis (see Honest limits). Corpus directories for `similar`
accept the same formats.

## The modules

### `verity cite` — citation verifier (the flagship)

Extracts the APA reference list (and in-text citations) from a manuscript
and checks each reference against the **open scholarly record**, routing
by reference type:

- **DOI fast-path** — a cited DOI is resolved directly against its
  Crossref work record (DataCite as fallback): an instant, authoritative
  verdict. A DOI that resolves to a *different* work is reported as a
  MISMATCH — that is a citation error, not a missing record.
- **Crossref** — primary source for journal and conference papers.
- **arXiv** — preprints, by arXiv ID when the reference cites one
  (version differences are noted, not penalised), otherwise by title
  search. This is where the scaling-law and diffusion papers live;
  Crossref barely indexes them.
- **Google Books + Open Library** — books, by ISBN when cited, else
  title/author. Open Library contributes its first-publication year and
  full edition-year list, which are first-class evidence (below).
  Google Books' anonymous quota rate-limits shared IPs; set
  `$VERITY_GOOGLE_BOOKS_KEY` for a keyed quota.
- **OpenAlex** — second general source.

Every reference gets a verdict with its evidence:

- **VERIFIED** — the work exists; author, year, and title agree. This
  includes agreement *through a reissue or re-registration record of the
  same work*: when the only difference is that the record is later than
  the cited year (the *Perceptrons* record is the 2017 reissue of the
  1969 book; Crossref's *Attention Is All You Need* records are 2025
  re-registrations), the verdict is VERIFIED and the note prints the
  evidence — has-version relations, a posted-content record type, or a
  catalogue edition list. Where the record itself proves nothing, the
  note says so: "Probable reissue — same title and authors, later record
  year". Nothing is upgraded silently.
- **MISMATCH** — a close work exists but details differ; the differences
  are printed (e.g. "first author: cited 'brown', record lists …").
- **NOT FOUND** — no close match in any source consulted. For a scholarly
  work this is the signature of a fabricated citation: the failure mode
  behind an estimated 128,000 AI-hallucinated citations entering 2025
  research papers. For an entry that is not a scholarly record at all —
  a film, an essay — the note says exactly that instead: absent from the
  scholarly record is not the same as fabricated.
- **SKIPPED** — not checked (offline mode, or the entry could not be
  parsed as a scholarly reference).

It also flags in-text citations that have no reference-list entry.
Lookups run in parallel with per-source pacing, and every API result is
cached on disk (`~/.cache/verity`): a 30-reference chapter audit takes
~45 s cold and ~3 s warm (v0.1.0, serial, took ~4 minutes). `--offline`
skips the network entirely; `--no-cache` forces fresh lookups.

#### Legal citations — CourtListener (v0.4)

Law books cite a different apparatus: cases in the text, not APA
entries in a list. The cite pass therefore also extracts **legal
citations** — case citations with reporter cites (federal, regional,
and state reporters; parallel cites merged into one case, pincites
recognised), case names attached where the text gives them, name-only
case mentions, and **U.S.C. statutory citations** — and verifies the
case citations against **CourtListener** (Free Law Project), whose
citation-lookup API parses text with Eyecite and matches each
citation against its corpus of tens of millions of citations.
Reports separate the two apparatuses into *Scholarly references* and
*Legal citations* sections, with combined counts; narrative case
cites ("…Arizona (1966)") are owned by the legal pass and no longer
count as orphan scholarly citations. `--no-legal` skips the pass.

Legal verdicts:

- **VERIFIED** — the case is in CourtListener at the cited reporter
  address and the cited name/year agree; the canonical case name,
  court, decision date, and CourtListener cluster ID/URL are printed.
- **MISMATCH** — the address resolves, but to a different case than
  the one cited (name or year differs; differences printed). A real
  address wearing an invented case name is the hallucinated-citation
  signature in law.
- **NOT FOUND** — no match in the corpus, with the standing caveat:
  coverage is deep for federal appellate and state supreme courts,
  thinner for some state trial and older courts, so absence is not
  proof of fabrication.
- **SKIPPED** — name-only mentions (no reporter address to resolve),
  statutory citations (the citation-lookup API covers case law, not
  statutes), offline mode, or CourtListener unavailable.

**Auth reality:** every CourtListener REST v4 endpoint answers
anonymous calls with HTTP 401 (checked live) — there is no anonymous
tier. A free account token enables verification; set
`$VERITY_COURTLISTENER_TOKEN`. Without one, legal citations are
still extracted and listed, CourtListener is reported unavailable
with the reason, and verdicts are SKIPPED — never guessed.

### `verity similar` — similarity checker

MOSS-style **winnowing fingerprints** (5-word grams, windowed minimum-hash
selection) compare the manuscript against a local corpus directory — the
author's other books and works. It reports each overlapping passage with
its location in both documents, an overall overlap percentage, and marks
passages that sit inside quotation marks or carry a citation as
**attributed**, so legitimate quotation is not reported as copying.

### `verity style` — style & voice auditor

Measures the craft signals detectors look at, and reports each one **with
locations and reasons**: AI-ism density (a maintained list — *delve,
tapestry, pivotal, testament, intricate*, figurative *landscape*,
*foster*, *underscore*-as-emphasize), throat-clearing openers, doubled
hedges, formulaic paragraph openers, em-dash count, and sentence-length
statistics including a burstiness measure (coefficient of variation).

It **flags and explains. It never rewrites.** Detector scores are
probabilistic and unreliable; no honest tool can promise a detector
outcome. What an author can do is find weak phrasing and decide about it
himself. That decision stays the author's.

### `verity grammar` — grammar check

Wraps **LanguageTool**: the public API by default, or a local server via
`--lt-url` / `$VERITY_LT_URL` (the way to keep manuscripts entirely off
the wire). Findings are reported with line, rule, and suggestions,
filtered of pure-formatting noise. If the endpoint is unreachable, the
module reports itself UNAVAILABLE and the rest of the audit still runs.

### `verity audit`

Runs cite + similar + style + grammar and emits one combined report.

### `verity book` — whole-book batch mode

Audits a whole book chapter by chapter and rolls the chapters into
one report: a summary page (totals, a per-chapter score table, and the
chapters needing attention, each with its reasons), a **deduplicated
master reference table** (a reference cited in five chapters is
verified once and listed once, with its chapters named), a book-wide
style profile, and an **internal-duplication check** — every chapter
fingerprinted against every other chapter of the same book. With
`--corpus DIR`, each chapter also gets the external-corpus similarity
check. Progress prints per chapter (`Chapter 3 of 17: …`) while the
book runs.

Input is a **folder of chapter files** (one chapter per file, any
supported format) or a **single book file**. A single file is split by
heading detection: markdown ATX headings, or lines that name a chapter
("Chapter 3: Causation"). For PDFs each detected chapter is mapped to
its starting page. Small fragments merge into their neighbours, prose
that merely *mentions* a chapter ("Chapter 2's four states…") is
rejected as a boundary, and small backwards-numbered or repeated
headings (tables of contents, back-matter group headers) are dropped
as artifacts. When no chapter headings are detectable, the splitter
falls back to fixed-size sections — word-count sections for text,
page-range sections for PDFs — and the report states which method
fired.

All chapters share one citation checker, so the on-disk API cache is
shared across the whole book: a reference verified in Chapter 1 is
never looked up again in Chapter 9. Each chapter's results are also
**checkpointed** on disk (keyed by the chapter's text plus the run
options), so an interrupted book run resumes where it stopped —
re-running the same command reuses finished chapters and says how
many it resumed. `--fresh` ignores checkpoints; `--no-grammar` skips
the LanguageTool module (the rest of the audit still runs per
chapter).

Attention thresholds (a chapter is flagged when any is crossed):
a NOT FOUND or MISMATCH reference; a legal citation NOT FOUND in
CourtListener or MISMATCHing the case at its address; an in-text
citation with no reference-list entry; ≥2% of the chapter duplicated
elsewhere in the book; ≥5% external-corpus overlap (or ≥1% with
unattributed passages); ≥5 AI-ism hits; or the grammar service being
unavailable. The book report also carries a deduplicated master
legal-citation table alongside the master reference table.

## Copied strengths, improved weaknesses

Verity was designed by studying what the incumbents do well and where
they fail their users:

- **Turnitin →** *Copied:* document fingerprinting and passage-level
  similarity reporting. *Improved:* Turnitin's corpus is closed and its
  verdict unexplained; Verity verifies each citation against the **open**
  scholarly record (Crossref, arXiv, Google Books, Open Library,
  OpenAlex) and shows its evidence per reference — you can check the
  checker.
- **Grammarly →** *Copied:* rule-based grammar checking (via the open
  LanguageTool engine). *Improved:* findings tuned to manuscript work,
  the author's own style rules built into the same report, no
  subscription, and it runs on his own files, locally if he wants.
- **AI detectors & "humanizers" →** *Copied:* the statistical signals
  detectors use — burstiness, AI-ism density, transition patterns — as
  **measurements**. *Improved:* where detectors return an unexplained
  probability and spinners degrade the text to chase it, Verity reports
  locations and reasons and never rewrites a word. The author decides.

## Honest limits

- **No Turnitin corpus.** Verity cannot search Turnitin's proprietary
  database, paywalled journals, or the whole web. `similar` checks the
  corpora it is given; `cite` checks the open scholarly record. A clean
  Verity report means "no problem found in what was checked," not
  "proven original against everything ever written."
- **The open record has gaps.** Some real works are missing from every
  source Verity consults, or are indexed only under records about them.
  In the Chapter 1 acceptance audit (`examples/ch01-audit-v2.md`), three
  references remain MISMATCH for exactly this reason: the Lighthill
  report (a symposium chapter), the 1955 Dartmouth proposal (closest
  record is a 2023 article *about* it), and a 1974 PhD thesis (theses
  live in ProQuest, not the open record). A MISMATCH prints the
  differences so the author can judge; a NOT FOUND verdict on a work the
  author holds in his hand means the record failed, not the citation.
- **Films and web essays are not scholarly records.** Verity will not
  find them in Crossref or arXiv, and says so in the verdict note rather
  than crying fabrication. (An OpenAI web analysis, *AI and Compute*,
  likewise has no scholarly record and stays NOT FOUND — honestly.)
- **OpenAlex's free tier rate-limits shared IPs.** When it does, Verity
  says so in the report and stands on the other sources' verdicts.
- **Google Books rate-limits anonymous use (HTTP 429)** on shared IPs.
  Verity reports it as unavailable for the run and stands on Open
  Library for books; `$VERITY_GOOGLE_BOOKS_KEY` restores it.
- **Detectors are unreliable — including this one's signals.** The style
  module measures craft signals. Low burstiness in systematic academic
  prose (definitions, elements tests, worked examples) is a feature of
  the genre. Nothing in Verity promises, predicts, or optimizes for any
  detector's score.
- **Grammar via the public LanguageTool API sends text to a third
  party.** Use a local LanguageTool server (`--lt-url`) for manuscripts
  that must not leave the machine. The public API also has size and rate
  limits; Verity chunks long documents to fit.
- **APA parsing is heuristic.** Reference entries that depart far from
  APA shape may parse imperfectly and land as SKIPPED rather than be
  judged wrongly.
- **Legacy .doc is best effort.** The Word 97–2003 binary format is read
  by parsing its OLE piece table directly (the antiword approach), which
  recovers the main document text of ordinary files. If that fails —
  exotic or fast-saved files — Verity falls back to a LibreOffice
  headless conversion when `soffice` is on PATH. If neither works it
  says so and asks for a .docx (Word → Save As) rather than returning
  garbled text. Headers, footnotes, and text boxes in .doc files may
  not survive extraction.
- **PDF text is extracted as-is.** Page headers/footers are not
  stripped; scanned-image PDFs contain no text layer for any extractor
  to read (OCR is out of scope).
- **PDF chapter detection is heading-based and imperfect.** `verity
  book` finds chapters by the heading lines in the extracted text.
  Running heads, display type that extracts out of order, and
  back-matter apparatus that re-uses chapter titles as group headers
  can all mislead it; the report's per-chapter table (titles + page
  ranges) makes a bad split visible at a glance, and no text is ever
  lost by a bad split — only grouped differently. A folder of chapter
  files is always exact.
- **Reference extraction expects an APA-shaped list.** The scholarly
  module reads a section headed "References" (or APA-shaped
  paragraphs). A law book whose apparatus is case citations in the
  text, with bibliographies under other headings ("Psychology
  References", "Screen References"), yields few extractable
  scholarly references — the sources it cites in text without list
  entries are still reported as orphans, which means "no matching
  APA list entry was found", not "this source does not exist".
- **Legal verification needs a CourtListener token, and its corpus
  has edges.** CourtListener's API rejects anonymous calls outright
  (HTTP 401), so without `$VERITY_COURTLISTENER_TOKEN` the legal
  pass extracts and lists but does not verify. With a token, free
  accounts are throttled (the citation-lookup API also caps at 250
  citations per request and 60 valid citations per minute; Verity
  batches under both and caches every result). The corpus is deep
  for federal appellate and state supreme courts, thinner for some
  state trial courts, older nominates, and very recent decisions;
  a NOT FOUND legal verdict carries that caveat in the report.
  Statutory citations are extracted and listed but **not** verified —
  CourtListener's citation-lookup covers case law, not statutes —
  and neither are Id. or supra citations. Legal extraction is a
  curated-reporter regex, not Eyecite: an obscure reporter
  abbreviation outside the list will be missed, and name-only case
  mentions harvested from prose can occasionally sweep in a
  neighbouring word (they are listed as unverifiable mentions, so
  the cost of a miss is cosmetic). Some PDF text layers encode "§"
  as a control character; the U.S.C. extractor accepts that marker.

## Install

```bash
git clone https://github.com/Obed-sketch/esnak-verity.git
cd esnak-verity
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[files,dev]"
verity --help
```

## Tests

```bash
python -m pytest
```

The suite includes the product's proof test: a fixture citing one real
paper (He et al., 2016, *Deep Residual Learning for Image Recognition*)
and one deliberately fabricated paper. The real one must come back
VERIFIED; the fabricated one must come back NOT FOUND or MISMATCH —
never VERIFIED. A second fixture exercises the v0.2 routes — a
DOI-bearing paper, an arXiv preprint cited by ID, and a book — and each
must verify through its own route. The reissue logic is covered by
deterministic unit tests against canned records. (Live tests skip
themselves if the scholarly APIs are unreachable from the test machine.)

The acceptance audits for the AI Bible's Chapter 1 are committed as
`examples/ch01-audit.md` (v0.1.0: 15 VERIFIED / 14 MISMATCH / 1 NOT
FOUND) and `examples/ch01-audit-v2.md` (v0.2.0: 24 VERIFIED / 3
MISMATCH / 3 NOT FOUND — the three NOT FOUNDs are a film, an essay, and
a web analysis, each noted as not-a-scholarly-record).

The v0.3.0 book-mode acceptance run — the AI Bible's first three
chapters treated as one book (31,090 words) — is committed as
`examples/book-aibible-vol1.md` / `.json`: 82 reference instances
deduplicated to 80 unique (54 VERIFIED / 18 MISMATCH / 8 NOT FOUND),
internal duplication 0.63% mean (shared series boilerplate), 0 AI-isms
book-wide, 599 grammar findings. A full re-run with all chapters
checkpointed completed in ~1 s against 261 s cold, with identical
content. Google Books and OpenAlex were rate-limited (HTTP 429) for
that run and are named as unavailable in the report, as designed.

The legal pass has its own fixture (`tests/fixtures/legal_fixture.md`):
three real cases (Miranda, Brown, Chevron) and one invented case
(Mireku v. Board of Regents, 999 U.S. 123 (2024)). Against a mocked
CourtListener session built from the documented response shape, the
real three come back VERIFIED and the invented one NOT FOUND; the
live version of that test runs only when
`$VERITY_COURTLISTENER_TOKEN` is set, because the API rejects
anonymous calls. The v0.4.0 acceptance run on Criminal Law Vol. 1 —
the book whose 79 "orphan" in-text citations were mostly unverified
case law — is written up in `examples/legal-crim-vol1.md`: 211
unique legal citations extracted (139 cases, 35 U.S.C. cites, 37
name-only mentions), all honestly SKIPPED without a token, and the
orphan count down from 79 to 49, the remainder being genuine
scholarly-apparatus findings.

## House note

This is the Code repo. Following the author's house pattern, an API twin
will be built when he calls for it; it does not exist yet, and this
README does not pretend otherwise.

## License

© 2026 Obed Mireku. **All Rights Reserved.** Published for reference;
no license is granted to copy, use, or redistribute. See `LICENSE`.

## The app

The Esnak Verity web app (single self-contained page) lives in [`app/index.html`](app/index.html) in this repo and is kept in sync with the hosted app: every app improvement is exported and committed here alongside the toolkit code. © 2026 Obed Mireku — All Rights Reserved.
