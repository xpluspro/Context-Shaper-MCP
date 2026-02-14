"""Tests for cursor.py — HMAC encode/decode, tamper rejection."""

import json

import pytest

from context_shaper.cursor import CursorError, decode, encode


HMAC_KEY = "test-secret-key-12345"


class TestCursorRoundtrip:
    def test_encode_decode_roundtrip(self):
        payload = {"dataset_id": "ds_abc", "query_hash": "h1", "offset": 0}
        token = encode(payload, secret=HMAC_KEY)
        decoded = decode(token, secret=HMAC_KEY)
        assert decoded == payload

    def test_roundtrip_complex_payload(self):
        payload = {
            "dataset_id": "ds_x",
            "query_hash": "qh",
            "offset": 42,
            "format": {"type": "tsv", "header": True},
            "budget": {"max_chars": 12000, "reserve_chars": 800},
            "view_id": "vw_y",
        }
        token = encode(payload, secret=HMAC_KEY)
        decoded = decode(token, secret=HMAC_KEY)
        assert decoded == payload

    def test_empty_payload(self):
        payload = {}
        token = encode(payload, secret=HMAC_KEY)
        decoded = decode(token, secret=HMAC_KEY)
        assert decoded == {}


class TestCursorTamper:
    def test_tampered_payload_rejected(self):
        payload = {"dataset_id": "ds_abc", "offset": 0}
        token = encode(payload, secret=HMAC_KEY)
        parts = token.split(".")
        # Tamper with payload by changing a character
        tampered_payload = parts[0][:-1] + ("A" if parts[0][-1] != "A" else "B")
        tampered = tampered_payload + "." + parts[1]
        with pytest.raises(CursorError):
            decode(tampered, secret=HMAC_KEY)

    def test_tampered_signature_rejected(self):
        payload = {"dataset_id": "ds_abc", "offset": 0}
        token = encode(payload, secret=HMAC_KEY)
        parts = token.split(".")
        # Tamper with signature
        tampered_sig = parts[1][:-1] + ("A" if parts[1][-1] != "A" else "B")
        tampered = parts[0] + "." + tampered_sig
        with pytest.raises(CursorError):
            decode(tampered, secret=HMAC_KEY)

    def test_wrong_key_rejected(self):
        payload = {"dataset_id": "ds_abc"}
        token = encode(payload, secret="key-A")
        with pytest.raises(CursorError):
            decode(token, secret="key-B")

    def test_missing_dot_rejected(self):
        with pytest.raises(CursorError):
            decode("nodothere", secret=HMAC_KEY)

    def test_garbage_input_rejected(self):
        with pytest.raises(CursorError):
            decode("!!!.!!!", secret=HMAC_KEY)


class TestCursorCarriesQuery:
    def test_cursor_carries_canonical_query(self):
        payload = {
            "dataset_id": "ds_123",
            "query_hash": "abc",
            "offset": 10,
            "select": ["id", "title"],
            "where": {"and": [{"field": "id", "op": "==", "value": "1"}]},
        }
        token = encode(payload, secret=HMAC_KEY)
        decoded = decode(token, secret=HMAC_KEY)
        assert decoded["dataset_id"] == "ds_123"
        assert decoded["query_hash"] == "abc"
        assert decoded["offset"] == 10
        assert decoded["select"] == ["id", "title"]
