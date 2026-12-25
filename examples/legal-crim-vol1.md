# Legal-citation acceptance run — Criminal Law Vol. 1 (v0.4.0)

Source: `04-criminal-law-vol1-forensic-interior-KDPv3.pdf`
(693 pp, 176,741 words, 17 chapters as split by `verity book`).
Run on Dec 24, 2026, with `--no-grammar --fresh`. This is the book
whose v0.3.0 run exposed the gap this build closes: its apparatus is
case citations in the text, and the scholarly pass reported them as
**79 orphan in-text citations** verified against nothing.

## What v0.4.0 found

- **Legal citations extracted (whole-text `verity cite` run): 211
  unique** — 139 case citations with reporter cites, 35 U.S.C.
  statutory citations, 37 name-only case mentions. The book-wide
  `verity book` rollup deduplicates to **218** legal entries (a few
  name variants across chapters list separately there).
- Most-cited cases include Robinson v. California, 370 U.S. 660
  (×11), Morissette v. United States, 342 U.S. 246 (×10), and
  Smith v. Doe, 538 U.S. 84 (×10) — the expected spine of a criminal
  law textbook.
- The book's PDF text layer encodes "§" as a control character
  (\x05); the U.S.C. extractor accepts that marker, so all 35
  statutory citations (18 U.S.C. § 922(g), 21 U.S.C. § 841,
  26 U.S.C. § 5861(d), …) extract in clean form.

## Verdicts

All 218 legal entries are **SKIPPED** in this run, and the report
says why: CourtListener's REST v4 API — citation-lookup included —
answers anonymous calls with HTTP 401 (verified live during the
build). No token was set (`VERITY_COURTLISTENER_TOKEN`), so no
verdicts were attempted and none were guessed. With a free
CourtListener account token set, the same run resolves each case
citation against the corpus and returns VERIFIED / MISMATCH /
NOT FOUND per citation.

## Orphans, before and after

In-text citations with no reference-list entry, summed across the
book's 17 chapters:

- v0.3.0: **79**
- v0.4.0: **49**

The 30 absorbed orphans are narrative case cites ("…Arizona
(1966)") now owned by the legal pass. The remaining 49 are genuine
scholarly-apparatus findings — chiefly the forensic-psychology
sources the text cites (Alicke, Knobe, Darley, …) that have no APA
list entry in this book, plus film and institution mentions. That
is a bibliography-structure fact about the book, unchanged and
still reported.
