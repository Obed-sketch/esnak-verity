"""v0.2 citation-verifier tests: DOI fast-path, arXiv route, book routes,
and reissue / re-registration intelligence.

Unit tests run against a fake session with canned API responses, so they
are deterministic and offline. The live routing test at the bottom is the
acceptance proof for the new routes.
"""

import json
from pathlib import Path

import pytest
import requests

from verity.cite import CitationChecker, extract_references, judge, parse_reference, run_cite
from verity.textio import load_text

ROUTING_FIXTURE = Path(__file__).parent / "fixtures" / "refs_routing_fixture.md"


# ---------------------------------------------------------------- fake API

class FakeResp:
    def __init__(self, status=200, json_data=None, text=""):
        self.status_code = status
        self._json = json_data
        self.text = text
        self.headers = {}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class FakeSession:
    """Routes by URL substring; records every URL it was asked for."""

    def __init__(self, routes):
        self.routes = routes  # list of (needle, FakeResp | callable)
        self.headers = {}
        self.asked: list[str] = []

    def get(self, url, params=None, timeout=None):
        self.asked.append(url)
        for needle, resp in self.routes:
            if needle in url:
                return resp(url, params) if callable(resp) else resp
        return FakeResp(404, {})


def empty_session():
    """Every source answers, and every source finds nothing."""
    return FakeSession([
        ("api.crossref.org/works/", FakeResp(404, {})),
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("api.datacite.org", FakeResp(404, {})),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(200, {"totalItems": 0})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])


def checker_with(session, tmp_path):
    return CitationChecker(cache_dir=tmp_path, session=session, delay=0)


# ---------------------------------------------------------------- parsing

def test_parse_doi_arxiv_isbn():
    ref = parse_reference(
        "He, K., et al. (2016). Deep residual learning for image recognition. "
        "https://doi.org/10.1109/CVPR.2016.90")
    assert ref.doi == "10.1109/CVPR.2016.90"
    ref = parse_reference(
        "Kaplan, J., et al. (2020). Scaling laws for neural language models. "
        "arXiv:2001.08361.")
    assert ref.arxiv_id == "2001.08361"
    assert ref.title == "Scaling laws for neural language models"
    ref = parse_reference(
        "Minsky, M. & Papert, S. (1969). Perceptrons. MIT Press. "
        "ISBN 978-0-262-63111-2.")
    assert ref.isbn == "9780262631112"


def test_parse_routing_fixture():
    refs = extract_references(load_text(ROUTING_FIXTURE))
    assert len(refs) == 3
    by_author = {r.first_author: r for r in refs}
    assert by_author["he"].doi == "10.1109/CVPR.2016.90"
    assert by_author["kaplan"].arxiv_id == "2001.08361"
    assert by_author["minsky"].year == 1969


def test_nonscholarly_detection():
    ref = parse_reference(
        "Tyldum, M. (Director). (2014). The imitation game [Film]. "
        "Black Bear Pictures.")
    assert ref.nonscholarly_kind == "film"
    ref = parse_reference(
        "Sutton, R. S. (2019). The Bitter Lesson. Incomplete Ideas (essay).")
    assert ref.nonscholarly_kind in {"essay", "web essay"}


# ---------------------------------------------------------------- DOI path

CROSSREF_WORK = {
    "message": {
        "title": ["Deep Residual Learning for Image Recognition"],
        "author": [{"family": "He"}, {"family": "Zhang"},
                   {"family": "Ren"}, {"family": "Sun"}],
        "issued": {"date-parts": [[2016]]},
        "DOI": "10.1109/CVPR.2016.90",
        "type": "proceedings-article",
        "created": {"date-time": "2016-12-27T16:45:00Z"},
        "relation": {},
    }
}


def test_doi_fast_path(tmp_path):
    session = FakeSession([
        ("api.crossref.org/works/10.1109", FakeResp(200, CROSSREF_WORK)),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual "
        "learning for image recognition. https://doi.org/10.1109/CVPR.2016.90")
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert v.source == "Crossref"
    assert v.doi == "10.1109/CVPR.2016.90"
    # The fast-path must be the ONLY call needed for a clean DOI verdict.
    assert len(session.asked) == 1


def test_doi_points_elsewhere_is_mismatch(tmp_path):
    wrong = {"message": dict(CROSSREF_WORK["message"],
                             title=["A Study of Butterfly Migration"])}
    session = FakeSession([
        ("api.crossref.org/works/10.1109", FakeResp(200, wrong)),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "He, K., et al. (2016). Deep residual learning for image "
        "recognition. https://doi.org/10.1109/CVPR.2016.90")
    v = checker.check(ref)
    assert v.status == "MISMATCH"
    assert any("resolves to a different work" in d for d in v.differences)


# ---------------------------------------------------------------- arXiv

ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2001.08361v2</id>
    <title>Scaling Laws for Neural Language Models</title>
    <published>2020-01-23T18:41:37Z</published>
    <updated>2020-01-23T18:41:37Z</updated>
    <author><name>Jared Kaplan</name></author>
    <author><name>Sam McCandlish</name></author>
  </entry>
</feed>"""


def test_arxiv_id_route(tmp_path):
    session = FakeSession([
        ("export.arxiv.org", FakeResp(200, text=ARXIV_FEED)),
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "Kaplan, J., et al. (2020). Scaling laws for neural language "
        "models. arXiv:2001.08361.")
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert v.source == "arXiv"
    assert v.matched_year == 2020


def test_arxiv_title_route(tmp_path):
    """No ID in the reference: the title search must still find it."""
    def arxiv_route(url, params):
        assert "search_query" in (params or {})
        return FakeResp(200, text=ARXIV_FEED)

    session = FakeSession([
        ("export.arxiv.org", arxiv_route),
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("googleapis.com/books", FakeResp(200, {"totalItems": 0})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "Kaplan, J., et al. (2020). Scaling laws for neural language models.")
    assert ref.arxiv_id is None
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert v.source == "arXiv"


GPT3_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2005.14165v4</id>
    <title>Language Models are Few-Shot Learners</title>
    <published>2020-05-28T17:59:35Z</published>
    <updated>2020-07-22T17:59:35Z</updated>
    <author><name>Tom B. Brown</name></author>
    <author><name>Benjamin Mann</name></author>
  </entry>
</feed>"""


def test_arxiv_search_strips_parenthetical_nickname(tmp_path):
    """The manuscript annotates the title '(GPT-3)'; the exact-phrase
    search fails, the stripped-title search must find arXiv:2005.14165."""
    def arxiv_route(url, params):
        q = (params or {}).get("search_query", "")
        if "(GPT-3)" in q:
            return FakeResp(200, text="<feed/>")
        return FakeResp(200, text=GPT3_FEED)

    session = FakeSession([
        ("export.arxiv.org", arxiv_route),
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("googleapis.com/books", FakeResp(200, {"totalItems": 0})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "Brown, T. B., et al. (2020). Language models are few-shot "
        "learners (GPT-3). NeurIPS, 33.")
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert v.source == "arXiv"


def test_film_review_match_becomes_not_found(tmp_path):
    """A review OF the film is not the film: sub-verification matches for
    non-scholarly entries downgrade to NOT FOUND with the honest note."""
    review = {"message": {"items": [{
        "title": ["Review of The Imitation Game"],
        "author": [{"family": "Christensen"}],
        "issued": {"date-parts": [[2016]]},
        "DOI": "10.1234/review", "type": "journal-article",
        "created": {"date-time": "2016-01-01T00:00:00Z"}, "relation": {},
    }]}}
    session = FakeSession([
        ("api.crossref.org", FakeResp(200, review)),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(200, {"totalItems": 0})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference(
        "Tyldum, M. (Director). (2014). The imitation game [Film]. "
        "Black Bear Pictures.")
    v = checker.check(ref)
    assert v.status == "NOT FOUND"
    assert "not a scholarly record" in v.note


# ---------------------------------------------------------------- books

OL_PERCEPTRONS = {
    "docs": [{
        "title": "Perceptrons",
        "author_name": ["Marvin Minsky", "Seymour Papert"],
        "first_publish_year": 1969,
        "publish_year": [2017, 1987, 1988, 1969, 1972],
        "isbn": ["0262631113"],
    }]
}

GB_PERCEPTRONS = {
    "totalItems": 1,
    "items": [{
        "volumeInfo": {
            "title": "Perceptrons",
            "subtitle": "An Introduction to Computational Geometry",
            "authors": ["Marvin Minsky", "Seymour A. Papert"],
            "publishedDate": "2017-07-07",
            "industryIdentifiers": [
                {"type": "ISBN_13", "identifier": "978-0-262-63111-2"}],
        }
    }],
}


def test_openlibrary_book_route(tmp_path):
    session = FakeSession([
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(200, {"totalItems": 0})),
        ("openlibrary.org", FakeResp(200, OL_PERCEPTRONS)),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference("Minsky, M. & Papert, S. (1969). Perceptrons. MIT Press.")
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert v.source == "Open Library"
    assert v.matched_year == 1969  # first publication, not the 2017 edition


def test_google_books_route_with_reissue_year(tmp_path):
    """Google Books only knows the 2017 expanded edition; Open Library is
    down. The edition must still verify — via first-publication evidence
    this lands as a reissue verdict, with the note printed."""
    session = FakeSession([
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(200, GB_PERCEPTRONS)),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference("Minsky, M. & Papert, S. (1969). Perceptrons. MIT Press.")
    v = checker.check(ref)
    assert v.status == "VERIFIED"
    assert "reissue" in v.note.lower() or "edition" in v.note.lower()


def test_google_books_rate_limit_is_reported(tmp_path):
    session = FakeSession([
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(429, {})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(200, {"results": []})),
    ])
    checker = checker_with(session, tmp_path)
    ref = parse_reference("Minsky, M. & Papert, S. (1969). Perceptrons. MIT Press.")
    checker.check(ref)
    assert "Google Books" in checker.unavailable


# ---------------------------------------------------------------- reissue judging

def test_judge_reissue_with_record_evidence():
    ref = parse_reference(
        "Vaswani, A., et al. (2017). Attention is all you need. NeurIPS, 30.")
    cand = {"title": "Attention Is All You Need", "year": 2025,
            "authors": ["vaswani", "shazeer"], "doi": "10.65215/r5bs2d54",
            "source": "Crossref", "type": "posted-content",
            "relation": True, "created_year": 2025}
    v = judge(ref, cand)
    assert v.status == "VERIFIED"
    assert "re-registration" in v.note or "reissue" in v.note
    assert "has-version" in v.note  # the evidence must print
    assert v.differences == []


def test_judge_probable_reissue_is_labeled():
    ref = parse_reference(
        "Krizhevsky, A., Sutskever, I. & Hinton, G. E. (2012). ImageNet "
        "classification with deep convolutional neural networks. NeurIPS, 25.")
    cand = {"title": "ImageNet classification with deep convolutional "
                     "neural networks",
            "year": 2017, "authors": ["krizhevsky", "sutskever", "hinton"],
            "doi": "10.1145/3065386", "source": "Crossref",
            "type": "journal-article", "relation": False,
            "created_year": 2017}
    v = judge(ref, cand)
    assert v.status == "VERIFIED"
    assert v.note.startswith("Probable reissue")


def test_judge_no_reissue_upgrade_without_provenance():
    """A bare candidate dict (no record metadata) keeps v0.1 semantics."""
    ref = parse_reference(
        "He, K., et al. (2016). Deep residual learning for image recognition.")
    cand = {"title": "Deep Residual Learning for Image Recognition",
            "year": 2019, "authors": ["he"], "doi": None, "source": "test"}
    assert judge(ref, cand).status == "MISMATCH"


def test_judge_no_reissue_upgrade_when_cited_year_is_later():
    """Cited 2020, record 2017: the citation claims a LATER year than the
    record — that is a citing error, not a reissue."""
    ref = parse_reference(
        "Vaswani, A., et al. (2020). Attention is all you need. NeurIPS, 30.")
    cand = {"title": "Attention Is All You Need", "year": 2017,
            "authors": ["vaswani"], "doi": None, "source": "Crossref",
            "type": "proceedings-article", "relation": False,
            "created_year": 2019}
    v = judge(ref, cand)
    assert v.status == "MISMATCH"
    assert any("year" in d for d in v.differences)


def test_judge_edition_year_agreement():
    """Cited year is a listed edition year; record year is first
    publication. Agreement — with the edition evidence in the note."""
    ref = parse_reference(
        "Minsky, M. & Papert, S. (2017). Perceptrons. MIT Press.")
    cand = {"title": "Perceptrons", "year": 1969,
            "authors": ["minsky", "papert"], "doi": None,
            "source": "Open Library", "type": "book",
            "edition_years": [1969, 1972, 1987, 1988, 2017],
            "first_publish_year": 1969, "subtitle_tolerant": True}
    v = judge(ref, cand)
    assert v.status == "VERIFIED"
    assert "edition year" in v.note


# ---------------------------------------------------------------- fabrication still caught

def test_fabricated_reference_still_not_found(tmp_path):
    checker = checker_with(empty_session(), tmp_path)
    ref = parse_reference(
        "Castellan, R. V., & Mireku, O. (2024). Quantum entanglement "
        "pathways in transformer self-attention regularization. Journal "
        "of Advanced Neural Computation, 17(3), 211–249.")
    v = checker.check(ref)
    assert v.status == "NOT FOUND"


def test_film_not_found_carries_nonscholarly_note(tmp_path):
    checker = checker_with(empty_session(), tmp_path)
    ref = parse_reference(
        "Tyldum, M. (Director). (2014). The imitation game [Film]. "
        "Black Bear Pictures.")
    v = checker.check(ref)
    assert v.status == "NOT FOUND"
    assert "not a scholarly record" in v.note
    assert "fabricated" in v.note  # the note distinguishes, not accuses


def test_run_cite_reports_unavailable_sources(tmp_path):
    session = FakeSession([
        ("api.crossref.org", FakeResp(200, {"message": {"items": []}})),
        ("export.arxiv.org", FakeResp(200, text="<feed/>")),
        ("googleapis.com/books", FakeResp(429, {})),
        ("openlibrary.org", FakeResp(200, {"docs": []})),
        ("api.openalex.org", FakeResp(429, {})),
    ])
    checker = checker_with(session, tmp_path)
    report = run_cite(load_text(ROUTING_FIXTURE), checker=checker)
    assert "Google Books" in report["sources_unavailable"]
    assert "OpenAlex" in report["sources_unavailable"]
    assert report["references_found"] == 3


# ---------------------------------------------------------------- live

@pytest.mark.network
def test_live_routing_fixture(tmp_path):
    """Acceptance: each new route verifies its reference against the
    live record — DOI (He), arXiv (Kaplan), book (Minsky)."""
    checker = CitationChecker(cache_dir=tmp_path, delay=0.1)
    try:
        report = run_cite(load_text(ROUTING_FIXTURE), checker=checker)
    except Exception as exc:
        pytest.skip(f"scholarly APIs unreachable: {exc}")
    by_author = {v["label"].split(" ")[0].lower(): v
                 for v in report["verdicts"]}
    if by_author.get("he", {}).get("status") == "NOT FOUND" \
            and not checker.openalex_available:
        pytest.skip("Crossref unreachable and OpenAlex unavailable")
    assert by_author["he"]["status"] == "VERIFIED", by_author["he"]
    assert by_author["kaplan"]["status"] == "VERIFIED", by_author["kaplan"]
    assert by_author["minsky"]["status"] == "VERIFIED", by_author["minsky"]
