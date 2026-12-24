import requests

from verity.grammar import check_grammar, parse_matches

PAYLOAD = {
    "matches": [
        {
            "message": "Did you mean 'is'? 'are' does not agree.",
            "offset": 5,
            "rule": {"id": "IS_AGREEMENT", "category": {"id": "GRAMMAR"}},
            "context": {"text": "This are a test."},
            "replacements": [{"value": "is"}],
        },
        {
            "message": "Whitespace noise that should be filtered out.",
            "offset": 0,
            "rule": {"id": "WHITESPACE_RULE", "category": {"id": "WHITESPACE"}},
            "context": {"text": ""},
            "replacements": [],
        },
    ]
}


class FakeResponse:
    def raise_for_status(self):
        pass

    def json(self):
        return PAYLOAD


class FakeSession:
    def post(self, url, data=None, timeout=None):
        return FakeResponse()


class DeadSession:
    def post(self, url, data=None, timeout=None):
        raise requests.ConnectionError("no network")


def test_parse_matches_filters_noise():
    findings = parse_matches(PAYLOAD, 0, "This are a test.")
    assert len(findings) == 1
    assert findings[0]["suggestions"] == ["is"]
    assert findings[0]["line"] == 1


def test_check_grammar_with_mock():
    r = check_grammar("This are a test.", session=FakeSession())
    assert r["status"] == "OK"
    assert r["findings_count"] == 1


def test_check_grammar_offline_graceful():
    r = check_grammar("This are a test.", session=DeadSession())
    assert r["status"] == "UNAVAILABLE"
    assert r["findings"] == []
    assert "local" in r["note"].lower()
