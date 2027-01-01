"""SQLite-v2 payloads: identity is always readable; one bounded Zstandard frame per compressed body."""
from __future__ import annotations

import hashlib
import sqlite3

from persistence.core.errors import CorruptStoreError, PermanentStoreError

try:
    from compression import zstd
except ImportError:  # Python before 3.14, or a build without libzstd
    zstd = None

MAX_BYTES = 16 * 1024 * 1024


def encode_payload(data: bytes) -> tuple[str, bytes]:
    """Keep incompressible bodies and those outside our bounded reader's contract unchanged."""
    if zstd is not None and 0 < len(data) <= MAX_BYTES:
        frame = zstd.compress(data, level=3)
        if len(frame) * 8 <= len(data) * 7:
            return "zstd", frame
    return "identity", data


def decode_payload(data: bytes | None, encoding: str | None, size: int | None, sha256: str | None) -> bytes | None:
    """Preserve SQL outer joins. Never mistake a damaged frame for a missing body or an inline preview."""
    if data is None and encoding is None and size is None and sha256 is None:
        return None
    if encoding == "identity" and isinstance(data, bytes):
        return data
    if (encoding != "zstd" or not isinstance(data, bytes) or not isinstance(size, int)
            or not 0 < size <= MAX_BYTES or len(data) > MAX_BYTES):
        raise CorruptStoreError("Invalid SQLite payload encoding or size")
    if zstd is None:
        raise PermanentStoreError("Reading zstd payloads requires Python 3.14 with compression.zstd")
    try:
        decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 24})
        body = decoder.decompress(data, max_length=size + 1)
    except zstd.ZstdError as exc:
        raise CorruptStoreError("Invalid zstd payload") from exc
    if (not decoder.eof or decoder.unused_data or len(body) != size
            or hashlib.sha256(body).hexdigest() != sha256):
        raise CorruptStoreError("SQLite payload framing, size or digest mismatch")
    return body


def register_payload_codec(conn: sqlite3.Connection) -> None:
    conn.create_function("hermes_payload", 4, decode_payload, deterministic=True)
