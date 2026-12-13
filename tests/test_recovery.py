import sqlite3

import pytest
from cryptography.fernet import Fernet, InvalidToken

from alliance.cli import backup, restore, seed


def test_seed_and_recovery(cfg, tmp_path):
    seed(cfg)
    archive, key, dest = [tmp_path / name for name in ("archive", "key", "restored")]
    key.write_bytes(Fernet.generate_key())
    backup(cfg, archive, key)
    assert b"SQLite format" not in archive.read_bytes()
    restore(archive, dest, key)
    with sqlite3.connect(dest) as db:
        assert db.execute("SELECT count(*),sum(active) FROM players").fetchone() == (
            80,
            50,
        )
        for eid in range(1, 13):
            totals = db.execute(
                """SELECT sum(answer IN ('yes','limited')),sum(answer='limited'),sum(answer='no'),sum(answer IS NULL)
            FROM players p LEFT JOIN rsvps r ON p.id=r.player AND r.event=? WHERE p.active""",
                (eid,),
            ).fetchone()
            assert totals == (30, 5, 10, 10)
    key.write_bytes(Fernet.generate_key())
    with pytest.raises(InvalidToken):
        restore(archive, tmp_path / "invalid", key)
