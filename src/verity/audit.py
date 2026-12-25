"""Audit runner — cite + similar + style + grammar in one report."""

from __future__ import annotations

import json
from pathlib import Path

from .cite import CitationChecker, run_cite
from .grammar import run_grammar
from .similar import run_similar
from .style import run_style


def run_audit(text: str, manuscript_path: str | Path,
              corpus_dir: str | Path | None = None,
              offline: bool = False, lt_url: str | None = None,
              use_cache: bool = True, language: str = "en-US",
              legal: bool = True) -> dict:
    report: dict = {"manuscript": str(manuscript_path), "modules": {}}
    checker = CitationChecker(use_cache=use_cache)
    report["modules"]["cite"] = run_cite(text, checker=checker,
                                         offline=offline, legal=legal)
    if corpus_dir:
        report["modules"]["similar"] = run_similar(text, corpus_dir, manuscript_path)
    else:
        report["modules"]["similar"] = {
            "module": "similar", "status": "SKIPPED",
            "note": "No --corpus directory given.",
        }
    report["modules"]["style"] = run_style(text)
    if offline:
        report["modules"]["grammar"] = {
            "module": "grammar", "status": "SKIPPED",
            "note": "Offline mode.", "findings": [],
        }
    else:
        report["modules"]["grammar"] = run_grammar(text, lt_url=lt_url,
                                                   language=language)
    return report


def to_markdown(report: dict) -> str:
    lines = ["# Esnak Verity — Audit Report", ""]
    if "manuscript" in report:
        lines.append(f"**Manuscript:** {report['manuscript']}")
        lines.append("")
    mods = report.get("modules", report if "module" in report else {})
    if "module" in report:  # single-module report
        mods = {report["module"]: report}
    for name, m in mods.items():
        lines.append(f"## {name}")
        lines.append("")
        lines.extend(_module_markdown(m))
        lines.append("")
    return "\n".join(lines)


def _legal_markdown(legal: dict) -> list[str]:
    out: list[str] = ["### Legal citations", ""]
    out.append(f"- Legal citations found: **{legal['citations_found']}** "
               f"({legal['case_citations_found']} case citations, "
               f"{legal['statute_citations_found']} statutory, "
               f"{legal['name_only_mentions']} name-only mentions)")
    for status, n in sorted(legal.get("counts", {}).items()):
        out.append(f"- {status}: **{n}**")
    for src, why in (legal.get("sources_unavailable") or {}).items():
        out.append(f"- Source unavailable this run: {src} ({why})")
    out.append("")
    for v in legal.get("verdicts", []):
        out.append(f"#### [{v['status']}] {v['label']} — line {v['line']}")
        out.append(f"> {v['citation']}")
        if v["status"] == "VERIFIED":
            bits = [f"Matched via CourtListener: "
                    f"“{v['matched_case_name']}”"]
            if v["court"]:
                bits.append(f"court {v['court']}")
            if v["date_filed"]:
                bits.append(f"filed {v['date_filed']}")
            if v["cluster_id"]:
                bits.append(f"cluster {v['cluster_id']}")
            out.append(", ".join(bits) + ".")
            if v["url"]:
                out.append(f"CourtListener: {v['url']}")
        elif v["status"] == "MISMATCH":
            out.append(f"Closest record via CourtListener: "
                       f"“{v['matched_case_name']}” "
                       f"({v['date_filed'] or 'date unknown'}).")
            for d in v["differences"]:
                out.append(f"- Difference: {d}")
            if v["url"]:
                out.append(f"CourtListener: {v['url']}")
        elif v["status"] == "NOT FOUND":
            out.append("No match in CourtListener's corpus. Absence "
                       "from the corpus is not proof of fabrication — "
                       "coverage is deep for federal appellate and "
                       "state supreme courts, thinner elsewhere — but "
                       "a citation that resolves nowhere must be "
                       "checked by hand before the work ships.")
        if v.get("note"):
            out.append(f"_{v['note']}_")
        out.append("")
    return out


def _module_markdown(m: dict) -> list[str]:
    out: list[str] = []
    if m.get("status") in {"SKIPPED", "UNAVAILABLE"}:
        out.append(f"_Status: {m['status']} — {m.get('note', '')}_")
        return out
    mod = m.get("module")
    if mod == "cite":
        out.append(f"### Scholarly references")
        out.append("")
        out.append(f"- References found: **{m['references_found']}** "
                   f"(in-text citations: {m['intext_citations_found']})")
        for status, n in sorted(m.get("counts", {}).items()):
            out.append(f"- {status}: **{n}**")
        for src, why in (m.get("sources_unavailable") or {}).items():
            out.append(f"- Source unavailable this run: {src} ({why})")
        if m.get("orphan_intext_citations"):
            out.append(f"- In-text citations with no reference-list entry: "
                       f"{', '.join(m['orphan_intext_citations'])}")
        out.append("")
        for v in m.get("verdicts", []):
            out.append(f"### [{v['status']}] {v['label']} — line {v['line']}")
            out.append(f"> {v['reference']}")
            if v["status"] == "VERIFIED":
                out.append(f"Matched via {v['source']}"
                           + (f", DOI {v['doi']}" if v["doi"] else "")
                           + f" (title similarity {v['score']:.2f}).")
            elif v["status"] == "MISMATCH":
                out.append(f"Closest record via {v['source']}: "
                           f"“{v['matched_title']}” ({v['matched_year']}).")
                for d in v["differences"]:
                    out.append(f"- Difference: {d}")
            elif v["status"] == "NOT FOUND":
                out.append("No close match in the sources consulted "
                           "(DOI records, Crossref, arXiv, Google Books, "
                           "Open Library, OpenAlex). For a scholarly work "
                           "this is the signature of a fabricated citation — "
                           "verify the source by hand before the work ships.")
            if v.get("note"):
                out.append(f"_{v['note']}_")
            out.append("")
        legal = m.get("legal")
        if legal:
            out.extend(_legal_markdown(legal))
            combined = m.get("combined_counts") or {}
            if combined:
                summary = ", ".join(f"{k} {v}" for k, v in
                                    sorted(combined.items()))
                out.append(f"**Combined (scholarly + legal):** {summary}")
                out.append("")
    elif mod == "similar":
        out.append(f"- Manuscript words: {m['manuscript_words']}")
        out.append(f"- Corpus: {', '.join(m['corpus_sources'])}")
        out.append(f"- Overall overlap: **{m['overlap_percent']}%** "
                   f"({m['unattributed_passages']} unattributed, "
                   f"{m['attributed_passages']} attributed passages)")
        for p in m.get("passages", []):
            tag = "attributed" if p["attributed"] else "UNATTRIBUTED"
            out.append(f"- [{tag}] line {p['manuscript_line']} vs "
                       f"{p['source']} ({p['words']} words): “{p['text']}”")
    elif mod == "style":
        out.append(f"- Words: {m['words']} · Sentences: {m['sentences']}")
        out.append(f"- AI-isms: {m['ai_ism_total']} "
                   f"({m['ai_ism_density_per_10k']} per 10k words) "
                   f"{m['ai_ism_counts'] or ''}")
        out.append(f"- Em dashes: {m['em_dashes']} ({m['em_dash_per_10k']} per 10k)")
        out.append(f"- Sentence length: mean {m['sentence_length_mean']}, "
                   f"stdev {m['sentence_length_stdev']}, "
                   f"burstiness (CV) {m['burstiness_cv']}")
        out.append(f"- Formulaic openers: {m['formulaic_openers'] or 'none repeated'}")
        out.append(f"- Doubled hedges: {m['doubled_hedges']}")
        out.append(f"_{m['note']}_")
        for f in m.get("findings", [])[:60]:
            loc = f"line {f['line']}" if f["line"] else "document-wide"
            out.append(f"- [{f['kind']}] {loc}: {f['detail']}")
    elif mod == "grammar":
        out.append(f"- Endpoint: {m.get('endpoint')}")
        out.append(f"- Findings: **{m.get('findings_count', 0)}**")
        for f in m.get("findings", [])[:100]:
            sugg = f" → {', '.join(f['suggestions'])}" if f["suggestions"] else ""
            out.append(f"- line {f['line']} [{f['rule']}]: {f['message']}{sugg}")
    else:
        out.append("```json")
        out.append(json.dumps(m, indent=2)[:4000])
        out.append("```")
    return out
