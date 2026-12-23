"""Local persistence; write transactions serialize call state changes."""
import sqlite3
from contextlib import contextmanager


class Store:
    def __init__(self, path):
        self.path = path
        with self.write() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS device(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    token TEXT NOT NULL, environment TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS calls(
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE,
                    scheduled_at INTEGER NOT NULL,
                    caller_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    reason TEXT,
                    ring_expires INTEGER,
                    voice_expires INTEGER,
                    voice_nonce TEXT
                );
                CREATE INDEX IF NOT EXISTS calls_due ON calls(state, scheduled_at);
            """)

    @contextmanager
    def write(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
