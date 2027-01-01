"""Lossless, bounded storage for opt-in v2 message spills."""
import hashlib
import random
import sqlite3

import pytest

from persistence.core.errors import CorruptStoreError, PermanentStoreError
from persistence.sqlite_v2 import _payload_codec as codec


BODY = ("one line of tool output 🙂\x00\n" * 4000).encode()
SHA = hashlib.sha256(BODY).hexdigest()


def test_identity_and_outer_join(monkeypatch):
    assert codec.decode_payload(None, None, None, None) is None
    assert codec.decode_payload(BODY, "identity", len(BODY), SHA) == BODY
    with pytest.raises(CorruptStoreError):
        codec.decode_payload(BODY, "unknown", len(BODY), SHA)
    monkeypatch.setattr(codec, "zstd", None)
    assert codec.encode_payload(BODY) == ("identity", BODY)
    with pytest.raises(PermanentStoreError):
        codec.decode_payload(b"opaque", "zstd", len(BODY), SHA)


def test_codec_roundtrip_and_framing():
    pytest.importorskip("compression.zstd")
    encoding, frame = codec.encode_payload(BODY)
    assert encoding == "zstd" and len(frame) < len(BODY) // 2
    conn = sqlite3.connect(":memory:")
    try:
        codec.register_payload_codec(conn)
        assert conn.execute("SELECT hermes_payload(?,?,?,?)", (frame, encoding, len(BODY), SHA)).fetchone() == (BODY,)
    finally:
        conn.close()
    for data, size, sha in [(frame[:-1], len(BODY), SHA), (frame + frame, len(BODY), SHA),
                            (frame, len(BODY) - 1, SHA), (frame, len(BODY), "0" * 64),
                            (frame, 2**40, SHA), (b"not a frame", len(BODY), SHA)]:
        with pytest.raises(CorruptStoreError):
            codec.decode_payload(data, encoding, size, sha)


def test_incompressible_or_oversize_stays_plain(monkeypatch):
    noise = random.Random(47).randbytes(len(BODY))
    assert codec.encode_payload(noise) == ("identity", noise)
    monkeypatch.setattr(codec, "MAX_BYTES", len(BODY) - 1)
    assert codec.encode_payload(BODY) == ("identity", BODY)
