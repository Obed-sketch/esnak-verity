"""Grammar check — LanguageTool wrapper.

Uses the LanguageTool public API by default; point VERITY_LT_URL (or
--lt-url) at a local LanguageTool server to keep manuscripts off the wire.

Findings are filtered to manuscript-relevant categories. If the API is
unreachable, the module reports itself unavailable instead of failing —
an audit never dies because a grammar service is down.
"""

from __future__ import annotations

import os
import re

import requests

DEFAULT_LT_URL = "https://api.languagetool.org/v2/check"
CHUNK_CHARS = 12000

# Pure-formatting rules are noise for manuscript work; everything else
# LanguageTool reports (grammar, typos, punctuation, casing, confused
# words, semantics) is manuscript-relevant and kept.
DROP_RULE_PREFIXES = ("WHITESPACE", "EMPTY_LINE", "DOUBLE_PUNCTUATION")
DROP_CATEGORIES = {"WHITESPACE"}


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[tuple[int, str]]:
    """Split on paragraph boundaries; returns (char offset, chunk)."""
    chunks: list[tuple[int, str]] = []
    pos = 0
    buf = ""
    buf_start = 0
    for para in re.split(r"(\n\s*\n)", text):
        if buf and len(buf) + len(para) > size:
            chunks.append((buf_start, buf))
            buf = ""
        if not buf:
            buf_start = pos
        buf += para
        pos += len(para)
    if buf.strip():
        chunks.append((buf_start, buf))
    return chunks


def parse_matches(payload: dict, base_offset: int, full_text: str) -> list[dict]:
    findings = []
    for m in payload.get("matches", []):
        rule = m.get("rule", {})
        category = (rule.get("category") or {}).get("id", "")
        rule_id = rule.get("id", "")
        if category in DROP_CATEGORIES:
            continue
        if any(rule_id.startswith(p) for p in DROP_RULE_PREFIXES):
            continue
        offset = base_offset + int(m.get("offset", 0))
        findings.append({
            "line": full_text.count("\n", 0, offset) + 1,
            "message": m.get("message", ""),
            "rule": rule_id,
            "category": category,
            "context": (m.get("context") or {}).get("text", "")[:120],
            "suggestions": [r.get("value", "") for r in m.get("replacements", [])][:3],
        })
    return findings


def check_grammar(text: str, lt_url: str | None = None,
                  session: requests.Session | None = None,
                  timeout: float = 60.0, language: str = "en-US") -> dict:
    url = lt_url or os.environ.get("VERITY_LT_URL") or DEFAULT_LT_URL
    session = session or requests.Session()
    findings: list[dict] = []
    try:
        for base_offset, chunk in chunk_text(text):
            resp = session.post(
                url,
                data={"text": chunk, "language": language},
                timeout=timeout,
            )
            resp.raise_for_status()
            findings.extend(parse_matches(resp.json(), base_offset, text))
    except requests.RequestException as exc:
        return {
            "module": "grammar",
            "status": "UNAVAILABLE",
            "endpoint": url,
            "note": (f"LanguageTool could not be reached ({type(exc).__name__}). "
                     "Grammar check skipped — point VERITY_LT_URL at a local "
                     "LanguageTool server to run it fully offline."),
            "findings": [],
        }
    return {
        "module": "grammar",
        "status": "OK",
        "endpoint": url,
        "findings_count": len(findings),
        "findings": findings,
    }


def run_grammar(text: str, lt_url: str | None = None,
                language: str = "en-US") -> dict:
    return check_grammar(text, lt_url=lt_url, language=language)
