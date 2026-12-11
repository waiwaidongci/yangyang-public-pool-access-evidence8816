"""Connection lifecycle and atomic schema updates for concurrent callers."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading


class Storage:
    def __init__(self, path, configure):
        self.path = Path(path)
        self.configure = configure
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        # Keyed by thread object so a recycled thread id cannot inherit a dead connection.
        self._thread_connections = {}
        self._pool_lock = threading.Lock()
        with self.connection() as db:
            mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode != "wal":
                raise RuntimeError(f"SQLite refused WAL for {self.path.name}")
            with self.transaction(db):
                db.execute("""
                    CREATE TABLE IF NOT EXISTS service_receipt(
                        request_id TEXT PRIMARY KEY,
                        action TEXT NOT NULL,
                        digest TEXT NOT NULL,
                        response TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS service_audit(
                        sequence INTEGER PRIMARY KEY,
                        action TEXT NOT NULL,
                        digest TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                self.configure(db)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def connection(self, pooled=False):
        if not pooled:
            db = self._connect()
            try:
                yield db
            finally:
                db.close()
            return
        existing = getattr(self._local, "connection", None)
        if existing is not None:
            yield existing
            return
        # Each thread keeps its own dedicated connection; SQLite connections
        # never migrate between threads.
        thread = threading.current_thread()
        db = self._connect()
        self._local.connection = db
        with self._pool_lock:
            self._thread_connections[thread] = db
        try:
            yield db
        finally:
            self._local.connection = None

    @staticmethod
    @contextmanager
    def transaction(db):
        # A single reservation avoids a deferred-reader upgrade race in WAL.
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def close(self):
        with self._pool_lock:
            connections = list(self._thread_connections.values())
            self._thread_connections.clear()
        for db in connections:
            db.close()

    def ready(self):
        with self.connection() as db:
            return (db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                    and db.execute("SELECT 1").fetchone()[0] == 1)
