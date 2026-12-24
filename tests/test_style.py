from verity.style import run_style

DIRTY = """# Draft

It is important to note that we must delve into the intricate tapestry of
this pivotal landscape. Furthermore, the results may potentially change.
Furthermore, the testament to our work — a robust one — stands.

Short. A much longer sentence follows here with many words inside it to
vary the rhythm of the paragraph in a meaningful and deliberate fashion.
"""

CLEAN = """# Chapter

The committee rejected the proposal on Tuesday. Costs rose 4 percent.
Workers in the northern district struck for two days, then returned.
"""


def test_flags_ai_isms_and_filler():
    r = run_style(DIRTY)
    assert r["ai_ism_counts"].get("delve") == 1
    assert r["ai_ism_counts"].get("tapestry") == 1
    assert r["ai_ism_counts"].get("pivotal") == 1
    assert r["em_dashes"] >= 2
    assert r["doubled_hedges"] == 1
    assert r["formulaic_openers"].get("furthermore") == 2
    kinds = {f["kind"] for f in r["findings"]}
    assert "throat-clearing" in kinds
    assert "doubled-hedge" in kinds


def test_clean_text_scores_low():
    r = run_style(CLEAN)
    assert r["ai_ism_total"] == 0
    assert r["doubled_hedges"] == 0
    assert r["burstiness_cv"] > 0  # varied sentence lengths measured, not judged


def test_density_math():
    r = run_style(DIRTY)
    assert r["words"] > 0
    assert r["ai_ism_density_per_10k"] > 0
