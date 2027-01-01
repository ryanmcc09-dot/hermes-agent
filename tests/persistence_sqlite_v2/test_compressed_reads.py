"""A zstd spill must read like the original text, including beyond the inline preview."""

import hashlib
import json

import pytest

from persistence import SessionId
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession, SKILL_SCAFFOLD_PREFIX
from persistence.sqlite_v2.projections import search_feeder
from persistence.sqlite_v2.workers import _core


@pytest.fixture
def spilled(store):
    zstd = pytest.importorskip("compression.zstd")
    sid = SessionId("compressed")
    store.sessions.create(NewSession(sid, "cli"))
    store.sessions.set_title(sid, "scaffolded")
    body = SKILL_SCAFFOLD_PREFIX + "café " * 15000 + "tailmarker"
    mid = store.messages.append(sid, NewMessage("user", body, 1.0))
    raw = body.encode()
    store.holder().write(lambda conn: conn.execute(
        "UPDATE payloads SET encoding='zstd', data=? WHERE sha256=?",
        (zstd.compress(raw), hashlib.sha256(raw).hexdigest())), file="payloads")
    return sid, mid, body


def test_full_message_and_session_listing(store, spilled):
    sid, _, body = spilled
    assert store.messages.read_transcript(sid)[0].content == body
    (scaffold,) = store.sessions.list_skill_scaffolded_sessions(limit=5)
    assert scaffold.content == body


def test_feed_and_search_beyond_preview(store, spilled):
    _, mid, _ = spilled
    search_feeder.feed_now(store.holder())
    assert [hit.message_id for hit in store.search.search_messages("tailmarker")] == [mid]


def test_compressed_worker_receipt(store):
    zstd = pytest.importorskip("compression.zstd")
    result = {"messages": ["large result" * 7000]}
    raw = json.dumps(result).encode()
    sha = hashlib.sha256(raw).hexdigest()
    holder = store.holder()
    holder.write(lambda conn: conn.execute(
        "INSERT INTO payloads(sha256,size,media_type,encoding,data,created_at) VALUES (?,?,?,'zstd',?,0)",
        (sha, len(raw), _core.READ_RESULT_MEDIA, zstd.compress(raw))), file="payloads")
    with holder.read() as conn:
        assert _core._stored_result(holder, conn, ("digest", None, sha)) == result
