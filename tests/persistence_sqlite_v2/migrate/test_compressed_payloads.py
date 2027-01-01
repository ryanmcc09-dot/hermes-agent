"""Migration reads logical bodies, even after the staged store is compressed."""

import sqlite3
from contextlib import closing

import pytest

from persistence.sqlite_v2._payload_codec import encode_payload
from persistence.sqlite_v2.migrate import _checks, _reverse
from persistence.sqlite_v2.migrate._ledgers import RESULT_PREFIX
from persistence.sqlite_v2.migrate.errors import MigrationRefused

from .conftest import NOW, legacy_home, stage


@pytest.fixture
def compressed(tmp_path):
    pytest.importorskip("compression.zstd")
    home = legacy_home(tmp_path)
    with closing(sqlite3.connect(home / "state.db")) as conn:
        # Force both live and retired results past the spill threshold without changing their JSON.
        conn.execute("UPDATE state_meta SET value = value || ? WHERE key LIKE ?", (" " * 70000, RESULT_PREFIX + "%"))
        conn.commit()
    backup, layout = stage(home)
    with closing(sqlite3.connect(layout.staged("state.db"))) as conn:
        assert conn.execute("SELECT count(*) FROM turns WHERE result_sha256 IS NOT NULL").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM receipts WHERE kind = 'turn_tombstone'"
                            " AND json_extract(result_json, '$.result_sha256') IS NOT NULL").fetchone()[0]
    with closing(sqlite3.connect(layout.staged("payloads.db"))) as conn:
        for sha, encoding, data in conn.execute("SELECT sha256, encoding, data FROM payloads").fetchall():
            assert encoding == "identity"
            codec, frame = encode_payload(data)
            assert codec == "zstd"
            conn.execute("UPDATE payloads SET encoding = ?, data = ? WHERE sha256 = ?", (codec, frame, sha))
        conn.commit()
    return backup, layout.staged_dir


def test_compressed_bodies_round_trip(compressed, tmp_path):
    backup, staged = compressed
    report = _checks.run_checks(backup, staged)
    assert report["all_pass"], [c for c in report["checks"] if not c["pass"]]
    target = tmp_path / "state.db"
    _reverse.reverse_build(staged, target, now=NOW, chunk=3)
    assert _checks.run_reverse_checks(staged, target)["all_pass"]
    with closing(sqlite3.connect(backup)) as old, closing(sqlite3.connect(target)) as new:
        sql = "SELECT key, value FROM state_meta WHERE key LIKE ? ORDER BY key"
        assert new.execute(sql, (RESULT_PREFIX + "%",)).fetchall() == old.execute(sql, (RESULT_PREFIX + "%",)).fetchall()


def test_corrupt_payload_fails_checks_and_refuses_rebuild(compressed, tmp_path):
    backup, staged = compressed
    with closing(sqlite3.connect(staged / "payloads.db")) as conn:
        conn.execute("UPDATE payloads SET size = size + 1")
        conn.commit()
    assert not _checks.run_checks(backup, staged)["all_pass"]
    target = tmp_path / "state.db"
    with pytest.raises(MigrationRefused, match="payload"):
        _reverse.reverse_build(staged, target, now=NOW)
    assert not target.exists()
