import pytest

from vpp.parsing import ParseError, extract_json


def test_plain_json():
    assert extract_json('{"a": 1}') == {"a": 1}


def test_fenced_block_with_nested_objects():
    text = 'intro\n```json\n{"k": [{"id": "F0001", "m": {"x": 1}}]}\n```\ntail'
    assert extract_json(text) == {"k": [{"id": "F0001", "m": {"x": 1}}]}


def test_last_fenced_block_wins():
    text = '```json\n{"example": true}\n```\ntext\n```json\n{"real": 1}\n```'
    assert extract_json(text) == {"real": 1}


def test_bare_object_inside_prose():
    assert extract_json('here you go: {"a": {"b": "}"}} thanks') == {"a": {"b": "}"}}


@pytest.mark.parametrize("text", ["", "no json here", "```json\n{broken\n```", "[1, 2]", None])
def test_failures_raise(text):
    with pytest.raises(ParseError):
        extract_json(text)
