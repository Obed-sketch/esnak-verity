# Esnak Verity — Manuscript Integrity Toolkit

**Built by the author for his own manuscript work; published for reference.
© 2026 Obed Mireku — All Rights Reserved. No license is granted to copy,
use, or redistribute this software.**

Verity is a personal manuscript-integrity toolkit: one command line that
answers, for the author's own books and papers, the questions Turnitin,
Grammarly, and the AI-detector sites claim to answer — with its evidence
shown, per item, instead of a bare score.

```bash
verity cite    manuscript.md                  # verify every reference
verity similar manuscript.md --corpus books/  # overlap vs. your own corpus
verity style   manuscript.md                  # style & voice audit
verity grammar manuscript.md                  # grammar check (LanguageTool)
verity audit   manuscript.md --corpus books/  # all of it, one report
```

Reports come out as Markdown (stdout or `--out report.md`) and JSON
(`--json report.json`). Input formats: `.md`, `.txt`, `.pdf`, `.docx`,
`.pptx` (slide text, tables, and speaker notes), and legacy `.doc` on a
best-effort basis (see Honest limits). Corpus directories for `similar`
accept the same formats.

## The modules

### `verity cite` — citation verifier (the flagship)

Extracts the APA reference list (and in-text citations) from a manuscript
and checks each scholarly reference against the **open scholarly record** —
Crossref first, OpenAlex as a second source. Every reference gets a verdict
with its evidence:

- **VERIFIED** — the work exists; author, year, and title agree.
- **MISMATCH** — a close work exists but details differ; the differences
  are printed (e.g. "year: cited 2017, record says 2025").
- **NOT FOUND** — no close match in the record. This is the signature of a
  fabricated citation: the failure mode behind an estimated 128,000
  AI-hallucinated citations entering 2025 research papers.
- **SKIPPED** — not checked (offline mode, or the entry could not be
  parsed as a scholarly reference).

It also flags in-text citations that have no reference-list entry. API
results are cached on disk (`~/.cache/verity`) and requests are paced, so
repeat runs are fast and the public APIs are treated politely.
`--offline` skips the network entirely; `--no-cache` forces fresh lookups.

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

## Copied strengths, improved weaknesses

Verity was designed by studying what the incumbents do well and where
they fail their users:

- **Turnitin →** *Copied:* document fingerprinting and passage-level
  similarity reporting. *Improved:* Turnitin's corpus is closed and its
  verdict unexplained; Verity verifies each citation against the **open**
  scholarly record (Crossref/OpenAlex) and shows its evidence per
  reference — you can check the checker.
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
- **The open record has gaps.** Some real works — older conference
  papers, books, re-registered copies — are missing from Crossref or
  carry messy metadata. A MISMATCH verdict prints the differences so the
  author can judge; a NOT FOUND verdict on a work the author holds in his
  hand means the record failed, not the citation. (Example found in
  testing: Crossref's top records for *Attention Is All You Need* are
  2025 re-registrations, so a correct 2017 citation draws a year
  MISMATCH there until OpenAlex confirms it.)
- **OpenAlex's free tier rate-limits shared IPs.** When it does, Verity
  says so in the report and stands on the Crossref verdict.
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
never VERIFIED. (Live test; it skips itself if the scholarly APIs are
unreachable from the test machine.)

## House note

This is the Code repo. Following the author's house pattern, an API twin
will be built when he calls for it; it does not exist yet, and this
README does not pretend otherwise.

## License

© 2026 Obed Mireku. **All Rights Reserved.** Published for reference;
no license is granted to copy, use, or redistribute. See `LICENSE`.
