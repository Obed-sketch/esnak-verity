from verity.similar import compare, fingerprints, tokenize

COPIED = ("the quick brown fox jumps over the lazy dog while the rain falls "
          "softly on the rooftops of the small village below the hills and "
          "the people inside their homes light candles against the dark")

CORPUS_DOC = f"Some opening words of my own. {COPIED} And then my own closing."


def test_fingerprints_deterministic():
    words = tokenize("one two three four five six seven eight nine ten")
    assert fingerprints(words) == fingerprints(words)
    assert fingerprints(words)


def test_copied_passage_detected():
    manuscript = f"My own introduction sentence here. {COPIED} My own ending."
    report = compare(manuscript, {"other-book.md": CORPUS_DOC})
    assert report["overlap_percent"] > 20
    assert report["passages"]
    assert report["unattributed_passages"] >= 1


def test_quoted_passage_marked_attributed():
    manuscript = f'As the source puts it: "{COPIED}" (Smith, 2020). My analysis follows.'
    report = compare(manuscript, {"other-book.md": CORPUS_DOC})
    assert report["passages"]
    assert report["attributed_passages"] >= 1


def test_original_text_no_overlap():
    manuscript = ("completely different material about cooking rice with "
                  "saffron and serving it beside grilled fish at noon")
    report = compare(manuscript, {"other-book.md": CORPUS_DOC})
    assert report["overlap_percent"] == 0.0
    assert report["passages"] == []
