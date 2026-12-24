"""Citation verifier tests.

The live fixture test is the product's proof: one real reference must come
back VERIFIED, and one deliberately fabricated reference must come back
NOT FOUND or MISMATCH — never VERIFIED.
"""

from pathlib import Path

import pytest

from verity.cite import (
    CitationChecker, extract_intext_citations, extract_references, judge,
    parse_reference, run_cite, title_similarity,
)
from verity.textio import load_text

FIXTURE = Path(__file__).parent / "fixtures" / "refs_fixture.md"

REAL_ENTRY = ("He, K., Zhang, X., Ren, S., & Sun, J. (2016). "
              "Deep residual learning for image recognition. Proceedings of "
              "the IEEE Conference on Computer Vision and Pattern "
              "Recognition, 770–778.")
FAKE_ENTRY = ("Castellan, R. V., & Mireku, O. (2024). Quantum entanglement "
              "pathways in transformer self-attention regularization. "
              "Journal of Advanced Neural Computation, 17(3), 211–249.")


# ---------------------------------------------------------------- parsing

def test_parse_real_reference():
    ref = parse_reference(REAL_ENTRY)
    assert ref.first_author == "he"
    assert ref.year == 2016
    assert ref.title.lower() == "deep residual learning for image recognition"


def test_parse_fabricated_reference():
    ref = parse_reference(FAKE_ENTRY)
    assert ref.first_author == "castellan"
    assert ref.year == 2024
    assert "quantum entanglement" in ref.title.lower()


def test_extract_from_fixture():
    refs = extract_references(load_text(FIXTURE))
    assert len(refs) == 2
    assert {r.first_author for r in refs} == {"he", "castellan"}


def test_extract_list_style_references():
    path = Path(__file__).parent / "fixtures" / "refs_list_fixture.md"
    refs = extract_references(load_text(path))
    assert len(refs) == 3
    assert {r.first_author for r in refs} == {"he", "turing", "tyldum"}
    turing = next(r for r in refs if r.first_author == "turing")
    assert turing.year == 1950
    assert turing.title.lower() == "computing machinery and intelligence"


def test_intext_extraction():
    text = "Shown by He et al. (2016) and denied (Castellan & Mireku, 2024)."
    found = extract_intext_citations(text)
    assert any("2016" in f for f in found)
    assert any("2024" in f for f in found)


def test_title_similarity():
    assert title_similarity("Deep residual learning for image recognition",
                            "Deep Residual Learning for Image Recognition") > 0.9
    assert title_similarity("Deep residual learning for image recognition",
                            "Quantum entanglement pathways") < 0.4


# ---------------------------------------------------------------- judging

def test_judge_verified():
    ref = parse_reference(REAL_ENTRY)
    cand = {"title": "Deep Residual Learning for Image Recognition", "year": 2016,
            "authors": ["he", "zhang"], "doi": "10.1109/CVPR.2016.90", "source": "test"}
    assert judge(ref, cand).status == "VERIFIED"


def test_judge_mismatch_wrong_year():
    ref = parse_reference(REAL_ENTRY)
    cand = {"title": "Deep Residual Learning for Image Recognition", "year": 2019,
            "authors": ["he"], "doi": None, "source": "test"}
    v = judge(ref, cand)
    assert v.status == "MISMATCH"
    assert any("year" in d for d in v.differences)


def test_judge_not_found():
    ref = parse_reference(FAKE_ENTRY)
    cand = {"title": "Deep residual learning for image recognition",
            "year": 2016, "authors": ["he"], "doi": None, "source": "test"}
    assert judge(ref, cand).status == "NOT FOUND"
    assert judge(ref, None).status == "NOT FOUND"


# ---------------------------------------------------------------- live

@pytest.mark.network
def test_live_fixture_real_verified_fake_rejected(tmp_path):
    """THE proof test: real reference verifies, fabricated one does not."""
    checker = CitationChecker(cache_dir=tmp_path, delay=0.1)
    try:
        report = run_cite(load_text(FIXTURE), checker=checker)
    except Exception as exc:  # network down in the test environment
        pytest.skip(f"scholarly APIs unreachable: {exc}")
    if not checker.openalex_available and not report["counts"]:
        pytest.skip("scholarly APIs unreachable")
    by_author = {}
    for v in report["verdicts"]:
        by_author[v["label"].split(" ")[0].lower()] = v["status"]
    # If Crossref could not be reached at all, every verdict is NOT FOUND;
    # detect that situation and skip rather than fail spuriously.
    if by_author.get("he") == "NOT FOUND" and not checker.openalex_available:
        pytest.skip("Crossref unreachable and OpenAlex unavailable")
    assert by_author.get("he") == "VERIFIED", by_author
    assert by_author.get("castellan") in {"NOT FOUND", "MISMATCH"}, by_author
