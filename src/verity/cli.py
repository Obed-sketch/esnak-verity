"""Esnak Verity command line.

  verity cite    MANUSCRIPT                 verify references (DOI, Crossref, arXiv, books, OpenAlex) and legal citations (CourtListener)
  verity similar MANUSCRIPT --corpus DIR    winnowing similarity vs a local corpus
  verity style   MANUSCRIPT                 style & voice audit (flags, never rewrites)
  verity grammar MANUSCRIPT                 LanguageTool grammar check
  verity audit   MANUSCRIPT [--corpus DIR]  all modules, one report
  verity book    SOURCE [--corpus DIR]      whole-book batch audit: a folder
                                            of chapter files, or one book file
                                            in any supported format

Reports print to stdout as Markdown; --json PATH also writes JSON,
--out PATH writes the Markdown report to a file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .audit import run_audit, to_markdown
from .book import book_markdown, run_book
from .cite import CitationChecker, run_cite
from .grammar import run_grammar
from .similar import run_similar
from .style import run_style
from .textio import load_text, UnsupportedFileError


def _emit(report: dict, args, renderer=to_markdown) -> int:
    md = renderer(report)
    if getattr(args, "out", None):
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"Report written to {args.out}")
    else:
        print(md)
    if getattr(args, "json", None):
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"JSON written to {args.json}")
    return 0


def _wrap(module_report: dict, path: str) -> dict:
    return {"manuscript": path, "modules": {module_report["module"]: module_report}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verity", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("manuscript")
        p.add_argument("--out")
        p.add_argument("--json")

    p_cite = sub.add_parser("cite", help="Verify references: DOI fast-path, Crossref, arXiv, Google Books, Open Library, OpenAlex")
    common(p_cite)
    p_cite.add_argument("--offline", action="store_true",
                        help="Do not call the APIs; mark every reference SKIPPED")
    p_cite.add_argument("--no-cache", action="store_true",
                        help="Ignore the on-disk API result cache")
    p_cite.add_argument("--no-legal", action="store_true",
                        help="Skip the legal-citation pass (CourtListener)")

    p_sim = sub.add_parser("similar", help="Similarity check against a local corpus")
    common(p_sim)
    p_sim.add_argument("--corpus", required=True, help="Directory of corpus documents")

    p_style = sub.add_parser("style", help="Style & voice audit")
    common(p_style)

    p_gram = sub.add_parser("grammar", help="Grammar check via LanguageTool")
    common(p_gram)
    p_gram.add_argument("--lt-url", default=None,
                        help="LanguageTool endpoint (default: public API, "
                             "or $VERITY_LT_URL)")
    p_gram.add_argument("--language", default="en-US",
                        help="Language variant (e.g. en-GB for British-spelled "
                             "manuscripts)")

    p_audit = sub.add_parser("audit", help="Run all modules and emit one report")
    common(p_audit)
    p_audit.add_argument("--corpus", default=None)
    p_audit.add_argument("--offline", action="store_true")
    p_audit.add_argument("--no-cache", action="store_true")
    p_audit.add_argument("--no-legal", action="store_true",
                         help="Skip the legal-citation pass (CourtListener)")
    p_audit.add_argument("--lt-url", default=None)
    p_audit.add_argument("--language", default="en-US")

    p_book = sub.add_parser(
        "book", help="Batch-audit a whole book (folder of chapters, or one "
                     "book file in any supported format)")
    p_book.add_argument("source", help="Chapter folder, or a book file "
                                       "(.pdf/.docx/.pptx/.md/.txt/.doc)")
    p_book.add_argument("--out")
    p_book.add_argument("--json")
    p_book.add_argument("--corpus", default=None,
                        help="External corpus directory for per-chapter "
                             "similarity checks")
    p_book.add_argument("--offline", action="store_true")
    p_book.add_argument("--no-cache", action="store_true")
    p_book.add_argument("--no-legal", action="store_true",
                        help="Skip the legal-citation pass (CourtListener)")
    p_book.add_argument("--lt-url", default=None)
    p_book.add_argument("--language", default="en-US")
    p_book.add_argument("--no-grammar", action="store_true",
                        help="Skip the LanguageTool grammar module")
    p_book.add_argument("--fresh", action="store_true",
                        help="Ignore per-chapter checkpoints and re-audit "
                             "every chapter")

    args = parser.parse_args(argv)

    if args.command == "book":
        def _progress(msg: str) -> None:
            print(msg, file=sys.stderr, flush=True)

        try:
            report = run_book(
                args.source, corpus_dir=args.corpus, offline=args.offline,
                use_cache=not args.no_cache, lt_url=args.lt_url,
                language=args.language, grammar_enabled=not args.no_grammar,
                legal=not args.no_legal,
                use_checkpoints=not args.fresh, progress=_progress)
        except (UnsupportedFileError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        return _emit(report, args, renderer=book_markdown)

    try:
        text = load_text(args.manuscript)
    except (UnsupportedFileError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "cite":
        checker = CitationChecker(use_cache=not args.no_cache)
        report = run_cite(text, checker=checker, offline=args.offline,
                          legal=not args.no_legal)
        return _emit(_wrap(report, args.manuscript), args)
    if args.command == "similar":
        report = run_similar(text, args.corpus, args.manuscript)
        return _emit(_wrap(report, args.manuscript), args)
    if args.command == "style":
        return _emit(_wrap(run_style(text), args.manuscript), args)
    if args.command == "grammar":
        return _emit(_wrap(run_grammar(text, lt_url=args.lt_url,
                                       language=args.language),
                           args.manuscript), args)
    if args.command == "audit":
        report = run_audit(text, args.manuscript, corpus_dir=args.corpus,
                           offline=args.offline, lt_url=args.lt_url,
                           use_cache=not args.no_cache, language=args.language,
                           legal=not args.no_legal)
        return _emit(report, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
