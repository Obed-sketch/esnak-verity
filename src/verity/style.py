"""Style & voice auditor — the honest answer to "humanizer" tools.

Measures the same craft signals AI detectors look at — AI-ism density,
sentence-length variation (burstiness), formulaic openers, doubled hedges,
em-dash load — and reports each finding WITH its location and reason.

Verity flags and explains. It never rewrites text: detectors are
probabilistic and unreliable, so no tool can honestly promise a detector
outcome. What an author can do is remove weak phrasing. That is a craft
decision, and it stays the author's.
"""

from __future__ import annotations

import re
import statistics

from .textio import strip_markdown, line_number_at

# The maintained list from the author's Dec 24, 2026 manuscript sweep.
AI_ISMS = [
    "delve", "tapestry", "pivotal", "testament", "intricate",
    "landscape",  # flagged for review: figurative use is the filler signal
    "underscore",  # flagged for review: filler when it just means "emphasize"
    "foster",  # flagged for review: filler when figurative; fine as a name / legal term
]
THROAT_CLEARING = [
    "it is important to note", "it is worth noting", "it should be noted",
    "in today's fast-paced world", "in the realm of", "when it comes to",
    "it goes without saying",
]
FORMULAIC_OPENERS = [
    "furthermore", "moreover", "additionally", "in conclusion",
    "in summary", "consequently", "nevertheless", "nonetheless",
]
DOUBLED_HEDGES = [
    r"\bmay potentially\b", r"\bcould possibly\b", r"\bmight perhaps\b",
    r"\bmay possibly\b", r"\bcould potentially\b", r"\bperhaps maybe\b",
]

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“])")


def split_sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text)
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(flat) if len(s.strip()) > 1]


def _find_all(text: str, phrase: str) -> list[int]:
    return [m.start() for m in re.finditer(re.escape(phrase), text, re.IGNORECASE)]


def run_style(text: str) -> dict:
    clean = strip_markdown(text)
    lowered = clean.lower()
    word_count = len(re.findall(r"[A-Za-z0-9']+", clean))
    findings: list[dict] = []

    # AI-isms
    ai_ism_counts: dict[str, int] = {}
    for word in AI_ISMS:
        hits = [m.start() for m in re.finditer(rf"\b{word}\b", lowered)]
        if hits:
            ai_ism_counts[word] = len(hits)
            for h in hits[:5]:
                findings.append({
                    "kind": "ai-ism",
                    "line": line_number_at(clean, h),
                    "detail": f"'{word}' — on the maintained filler list; keep only "
                              f"if it is the precise word (term of art, name, literal sense).",
                })

    # Throat-clearing
    for phrase in THROAT_CLEARING:
        for h in _find_all(lowered, phrase):
            findings.append({
                "kind": "throat-clearing",
                "line": line_number_at(clean, h),
                "detail": f"'{phrase}' delays the point; the sentence usually "
                          f"stands stronger without it.",
            })

    # Doubled hedges
    hedge_hits = 0
    for pat in DOUBLED_HEDGES:
        for m in re.finditer(pat, lowered):
            hedge_hits += 1
            findings.append({
                "kind": "doubled-hedge",
                "line": line_number_at(clean, m.start()),
                "detail": f"'{m.group(0)}' stacks two hedges; one precise hedge "
                          f"keeps the same certainty level.",
            })

    # Em dashes
    em_dashes = clean.count("—") + len(re.findall(r"(?<=\w)--(?=\w)", clean))

    # Sentences: length stats + burstiness (coefficient of variation)
    sentences = split_sentences(clean)
    lengths = [len(re.findall(r"[A-Za-z0-9']+", s)) for s in sentences]
    if len(lengths) >= 2:
        mean_len = statistics.mean(lengths)
        stdev_len = statistics.pstdev(lengths)
        burstiness = round(stdev_len / mean_len, 3) if mean_len else 0.0
    else:
        mean_len = float(lengths[0]) if lengths else 0.0
        stdev_len = 0.0
        burstiness = 0.0

    # Formulaic paragraph/sentence openers
    opener_counts: dict[str, int] = {}
    for sent in sentences:
        first = sent.strip().lower()
        for opener in FORMULAIC_OPENERS:
            if first.startswith(opener):
                opener_counts[opener] = opener_counts.get(opener, 0) + 1
    for opener, n in opener_counts.items():
        if n >= 2:
            findings.append({
                "kind": "formulaic-opener",
                "line": 0,
                "detail": f"'{opener}' opens {n} sentences — repetition of a "
                          f"rigid transition is a uniformity signal.",
            })

    ai_ism_total = sum(ai_ism_counts.values())
    return {
        "module": "style",
        "words": word_count,
        "sentences": len(sentences),
        "ai_ism_counts": ai_ism_counts,
        "ai_ism_total": ai_ism_total,
        "ai_ism_density_per_10k": round(10000 * ai_ism_total / word_count, 2) if word_count else 0.0,
        "em_dashes": em_dashes,
        "em_dash_per_10k": round(10000 * em_dashes / word_count, 2) if word_count else 0.0,
        "sentence_length_mean": round(mean_len, 1),
        "sentence_length_stdev": round(stdev_len, 1),
        "burstiness_cv": burstiness,
        "formulaic_openers": opener_counts,
        "doubled_hedges": hedge_hits,
        "findings": findings,
        "note": ("Signals only. Detectors are probabilistic and unreliable; "
                 "low burstiness in systematic academic prose (definitions, "
                 "elements tests) is a feature of the genre, not a defect."),
    }
