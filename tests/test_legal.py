"""Legal-citation tests (v0.4): extraction, CourtListener judging,
integration with the scholarly pass.

CourtListener's REST v4 API answers anonymous calls with HTTP 401
(verified live), so the unit tests run against a fake session whose
responses follow the documented citation-lookup shape. The live
fixture test at the bottom is the acceptance proof and runs only
when VERITY_COURTLISTENER_TOKEN is set in the environment.
"""

import os
from pathlib import Path

import pytest
import requests

from verity.cite import run_cite
from verity.legal import (
    LegalChecker, extract_legal_citations, judge_legal, run_legal,
)
from verity.textio import load_text

FIXTURE = Path(__file__).parent / "fixtures" / "legal_fixture.md"


# ---------------------------------------------------------------- extraction

def _by_cite(cites, cite_string):
    return next(c for c in cites if c.cite_string == cite_string)


def test_extract_parallel_cites_merge():
    cites = extract_legal_citations(
        "Miranda v. Arizona, 384 U.S. 436, 86 S. Ct. 1602, "
        "16 L. Ed. 2d 694 (1966).")
    assert len(cites) == 1
    cit = cites[0]
    assert cit.case_name == "Miranda v. Arizona"
    assert cit.cite_string == "384 U.S. 436"
    assert cit.parallel_cites == ["86 S. Ct. 1602", "16 L. Ed. 2d 694"]
    assert cit.year == 1966


def test_extract_pincite_is_not_a_parallel():
    cites = extract_legal_citations(
        "Heckler v. Chaney, 470 U.S. 821, 830 (1985).")
    assert len(cites) == 1
    assert cites[0].cite_string == "470 U.S. 821"
    assert cites[0].parallel_cites == []


def test_extract_reporter_families():
    text = ("A federal appeal: Smith v. Jones, 123 F.3d 456, 460 "
            "(7th Cir. 1997). A trial order: Doe v. Roe, 456 F. Supp. 2d "
            "789 (S.D.N.Y. 2006). A state case: State v. Carter, "
            "200 A.3d 123 (Me. 2019). A regional cite: Big Co. v. Small "
            "Co., 300 N.E.2d 12 (Ill. 1973). A California cite: People "
            "v. Anderson, 6 Cal.3d 628 (1972).")
    cites = extract_legal_citations(text)
    strings = {c.cite_string for c in cites if c.kind == "case"}
    assert strings == {"123 F.3d 456", "456 F. Supp. 2d 789",
                       "200 A.3d 123", "300 N.E.2d 12", "6 Cal.3d 628"}
    f3d = _by_cite(cites, "123 F.3d 456")
    assert f3d.court == "7th Cir."
    assert f3d.year == 1997


def test_extract_usc_statutes():
    cites = extract_legal_citations(
        "The claim arises under 42 U.S.C. § 1983 and the felon-in-"
        "possession bar of 18 U.S.C. §§ 922(g) and 924.")
    statutes = [c for c in cites if c.kind == "statute"]
    assert {c.cite_string for c in statutes} == \
        {"42 U.S.C. § 1983", "18 U.S.C. § 922(g)"}


def test_extract_name_only_and_in_re():
    cites = extract_legal_citations(
        "The rule of Miranda v. Arizona has limits. "
        "In re Gault, 387 U.S. 1 (1967), extended counsel to juveniles; "
        "Gault is still discussed by name.")
    kinds = {(c.case_name, c.kind) for c in cites}
    assert ("Miranda v. Arizona", "name-only") in kinds
    assert ("In re Gault", "case") in kinds


def test_narrative_mentions_fold_into_cited_case():
    cites = extract_legal_citations(
        "Miranda v. Arizona, 384 U.S. 436 (1966), set the rule. "
        "Courts still cite Miranda v. Arizona often.")
    assert len(cites) == 1
    assert cites[0].occurrences == 2


def test_extract_usc_control_char_section_marker():
    # Some PDF text layers encode § as the control character \x05
    # (observed in the Criminal Law Vol. 1 KDP interior).
    cites = extract_legal_citations(
        "He was convicted under 18 U.S.C. \x05 922(g)(1).")
    statutes = [c for c in cites if c.kind == "statute"]
    assert [c.cite_string for c in statutes] == ["18 U.S.C. § 922(g)(1)"]
    assert "§" in statutes[0].raw and "\x05" not in statutes[0].raw


def test_trim_guards_from_real_book_noise():
    cites = extract_legal_citations(
        "Leading Cases Martin v. State, 123 A.2d 456 (1950), and "
        "Washington v. Harper. Behind the doctrine stood the older "
        "rule, while Sweet v. Parsley, the English case, agreed.")
    by_name = {c.case_name for c in cites}
    assert "Martin v. State" in by_name
    assert "Washington v. Harper" in by_name
    assert "Sweet v. Parsley" in by_name


def test_fixture_extraction():
    cites = extract_legal_citations(load_text(FIXTURE))
    cases = {c.cite_string: c for c in cites if c.kind == "case"}
    assert set(cases) == {"384 U.S. 436", "347 U.S. 483",
                          "467 U.S. 837", "999 U.S. 123"}
    assert cases["467 U.S. 837"].case_name.startswith("Chevron U.S.A.")
    assert cases["999 U.S. 123"].case_name == "Mireku v. Board of Regents"
    assert cases["999 U.S. 123"].year == 2024
    statutes = [c for c in cites if c.kind == "statute"]
    assert [c.cite_string for c in statutes] == ["42 U.S.C. § 1983"]


# ---------------------------------------------------------------- fake API

class FakeResp:
    def __init__(self, status=200, json_data=None):
        self.status_code = status
        self._json = json_data

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def _cluster(cid, name, filed, volume, reporter, page, court="scotus"):
    return {
        "id": cid,
        "absolute_url": f"/opinion/{cid}/case/",
        "case_name": name,
        "case_name_full": name,
        "date_filed": filed,
        "court_id": court,
        "citations": [{"volume": volume, "reporter": reporter,
                       "page": str(page), "type": 1}],
    }


CANNED = {
    "384 U.S. 436": (200, [_cluster(
        96301, "Miranda v. Arizona", "1966-06-13", 384, "U.S.", "436")]),
    "347 U.S. 483": (200, [_cluster(
        93652, "Brown v. Board of Education of Topeka", "1954-05-17",
        347, "U.S.", "483")]),
    "467 U.S. 837": (200, [_cluster(
        111913, "Chevron U.S.A., Inc. v. Natural Resources Defense "
                "Council, Inc.", "1984-06-25", 467, "U.S.", "837")]),
    "999 U.S. 123": (404, []),
    "500 U.S. 100": (200, [_cluster(
        555, "Doe v. Roe", "2000-01-01", 500, "U.S.", "100")]),
}


class FakeCourtListenerSession:
    """Answers citation-lookup POSTs from the canned table."""

    def __init__(self, status=200):
        self.headers = {}
        self.asked: list[str] = []
        self.status = status

    def post(self, url, data=None, headers=None, timeout=None):
        text = (data or {}).get("text", "")
        self.asked.append(text)
        if self.status != 200:
            return FakeResp(self.status, {"detail": "nope"})
        entries = []
        for cite_string, (status, clusters) in CANNED.items():
            idx = text.find(cite_string)
            if idx >= 0:
                entries.append({
                    "citation": cite_string,
                    "normalized_citations": [cite_string],
                    "start_index": idx,
                    "end_index": idx + len(cite_string),
                    "status": status,
                    "error_message": "",
                    "clusters": clusters,
                })
        entries.sort(key=lambda e: e["start_index"])
        return FakeResp(200, entries)


def checker_with(session, tmp_path, token="test-token"):
    return LegalChecker(cache_dir=tmp_path, session=session,
                        token=token, delay=0)


# ---------------------------------------------------------------- judging

def test_judge_verified_mismatch_notfound(tmp_path):
    cites = {c.cite_string: c
             for c in extract_legal_citations(load_text(FIXTURE))}
    session = FakeCourtListenerSession()
    checker = checker_with(session, tmp_path)
    verdicts = {v.citation.cite_string: v
                for v in checker.check_all(list(cites.values()))}
    assert verdicts["384 U.S. 436"].status == "VERIFIED"
    assert verdicts["384 U.S. 436"].matched_case_name == \
        "Miranda v. Arizona"
    assert verdicts["384 U.S. 436"].date_filed == "1966-06-13"
    assert verdicts["384 U.S. 436"].cluster_id == 96301
    assert verdicts["384 U.S. 436"].url.startswith(
        "https://www.courtlistener.com/opinion/")
    # Fuller canonical name on the record still verifies.
    assert verdicts["347 U.S. 483"].status == "VERIFIED"
    assert verdicts["467 U.S. 837"].status == "VERIFIED"
    # The invented case is never VERIFIED.
    assert verdicts["999 U.S. 123"].status == "NOT FOUND"
    # Statutes are extracted, listed, and honestly not verified.
    assert verdicts["42 U.S.C. § 1983"].status == "SKIPPED"
    assert "case law only" in verdicts["42 U.S.C. § 1983"].note
    # …and statutes are never sent to the API.
    assert all("U.S.C" not in asked for asked in session.asked)


def test_judge_name_mismatch():
    cit = extract_legal_citations(
        "Smith v. Jones, 500 U.S. 100 (2000).")[0]
    checker = checker_with(FakeCourtListenerSession(), Path("/tmp"),
                           token="t")
    # Fresh cache dir per test is tmp_path in real tests; here judge
    # directly against a hand-built entry instead.
    entry = {"status": 200, "citation": "500 U.S. 100",
             "normalized_citations": ["500 U.S. 100"],
             "error_message": "",
             "clusters": CANNED["500 U.S. 100"][1]}
    v = judge_legal(cit, entry)
    assert v.status == "MISMATCH"
    assert any("case name" in d for d in v.differences)


def test_judge_edge_statuses():
    cit = extract_legal_citations(
        "Miranda v. Arizona, 384 U.S. 436 (1966).")[0]
    v = judge_legal(cit, None)
    assert v.status == "NOT FOUND"
    v = judge_legal(cit, {"status": 400, "clusters": [],
                          "error_message": "unknown reporter"})
    assert v.status == "NOT FOUND"
    assert "does not recognise" in v.note
    v = judge_legal(cit, {"status": 429, "clusters": [],
                          "error_message": "Too many citations"})
    assert v.status == "SKIPPED"


def test_no_token_skips_with_reason(tmp_path):
    checker = LegalChecker(cache_dir=tmp_path, session=None, token=None,
                           delay=0)
    assert "CourtListener" in checker.unavailable
    assert "VERITY_COURTLISTENER_TOKEN" in \
        checker.unavailable["CourtListener"]
    report = run_legal(load_text(FIXTURE), checker=checker)
    assert report["case_citations_found"] == 4
    assert report["counts"] == {"SKIPPED": 5}
    assert "CourtListener" in report["sources_unavailable"]


def test_token_rejected_401(tmp_path):
    session = FakeCourtListenerSession(status=401)
    checker = checker_with(session, tmp_path)
    verdicts = checker.check_all(extract_legal_citations(
        "Miranda v. Arizona, 384 U.S. 436 (1966)."))
    assert verdicts[0].status == "SKIPPED"
    assert "401" in checker.unavailable["CourtListener"]


def test_cache_avoids_repeat_calls(tmp_path):
    session = FakeCourtListenerSession()
    checker = checker_with(session, tmp_path)
    cites = extract_legal_citations(
        "Miranda v. Arizona, 384 U.S. 436 (1966).")
    checker.check_all(cites)
    calls = len(session.asked)
    assert calls == 1
    checker.check_all(cites)
    assert len(session.asked) == calls


# ---------------------------------------------------------------- integration

def test_run_cite_absorbs_case_orphans():
    text = ("The rule is from Miranda v. Arizona, 384 U.S. 436 (1966). "
            "As Arizona (1966) put it, warnings matter.\n\n"
            "## References\n\n"
            "Smith, J. (2020). A paper. Journal of Tests, 1(1), 1–9.\n")
    checker = LegalChecker(token=None, delay=0)
    report = run_cite(text, offline=True, legal_checker=checker)
    assert report["orphan_intext_citations"] == []
    assert report["legal"]["case_citations_found"] == 1
    assert report["combined_counts"].get("SKIPPED", 0) >= 1


def test_run_cite_no_legal_flag():
    report = run_cite("Miranda v. Arizona, 384 U.S. 436 (1966).",
                      offline=True, legal=False)
    assert report["legal"] is None
    assert report["combined_counts"] == report["counts"]


# ---------------------------------------------------------------- live proof

@pytest.mark.network
@pytest.mark.skipif(
    not os.environ.get("VERITY_COURTLISTENER_TOKEN"),
    reason="CourtListener requires an account token (anonymous calls "
           "return HTTP 401); set VERITY_COURTLISTENER_TOKEN to run "
           "the live legal proof test")
def test_live_fixture_all_real_cases_verify(tmp_path):
    checker = LegalChecker(cache_dir=tmp_path, delay=0)
    report = run_legal(load_text(FIXTURE), checker=checker)
    by_cite = {v["cite_string"]: v for v in report["verdicts"]}
    for cite in ("384 U.S. 436", "347 U.S. 483", "467 U.S. 837"):
        assert by_cite[cite]["status"] == "VERIFIED", by_cite[cite]
    assert by_cite["999 U.S. 123"]["status"] in ("NOT FOUND", "MISMATCH")
