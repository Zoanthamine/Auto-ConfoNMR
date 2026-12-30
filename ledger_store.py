"""One explicitly provisioned, private SQLite database per Linux user."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import threading
from uuid import uuid4


BASE_SCHEMA = (
    """CREATE TABLE pool (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        instance TEXT NOT NULL, owner TEXT NOT NULL, limits TEXT NOT NULL, epoch TEXT
    )""",
    """CREATE TABLE projects (
        project TEXT PRIMARY KEY NOT NULL, root TEXT NOT NULL, snapshot TEXT NOT NULL
    )""",
    """CREATE TABLE runs (
        run_id TEXT PRIMARY KEY NOT NULL,
        project TEXT NOT NULL REFERENCES projects,
        request_key TEXT NOT NULL, intent TEXT NOT NULL, members TEXT NOT NULL,
        UNIQUE(project, request_key), UNIQUE(run_id, project)
    )""",
    """CREATE TABLE attempts (
        attempt_id TEXT PRIMARY KEY NOT NULL, run_id TEXT NOT NULL, project TEXT NOT NULL,
        candidate TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('queued','reserved','registered','permitted','consumed','exited')),
        uncertain INTEGER NOT NULL DEFAULT 0 CHECK(uncertain IN (0,1)),
        volumes TEXT, worker TEXT, worker_id TEXT UNIQUE, permit TEXT UNIQUE,
        FOREIGN KEY(run_id, project) REFERENCES runs(run_id, project),
        UNIQUE(project, candidate)
    )""",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT NOT NULL,
        run_id TEXT NOT NULL REFERENCES runs, candidate TEXT NOT NULL,
        attempt_id TEXT NOT NULL REFERENCES attempts, state TEXT NOT NULL, uncertain INTEGER NOT NULL
    )""",
)

# Preserve v1 exactly. Old ledgers stay readable until explicit, in-place
# extension. Never create a second pool or reinterpret an old simulation.
EXTENSION = (
    """CREATE TABLE bindings (
        attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts, roles TEXT NOT NULL
    )""",
    """CREATE TABLE units (
        attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts,
        cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)),
        heartbeat TEXT, entry INTEGER NOT NULL DEFAULT 0 CHECK(entry IN (0,1)),
        outcome TEXT, receipt TEXT, last_message INTEGER NOT NULL DEFAULT 0, child TEXT
    )""",
    """CREATE TABLE details (
        seq INTEGER PRIMARY KEY REFERENCES events, kind TEXT NOT NULL, data TEXT NOT NULL
    )""",
)
# NULL is reserved for a retired claim. SQLite permits multiple NULLs in
# a unique key, but only one current row per candidate across all runs.
ATTEMPTS = """CREATE TABLE attempts (
        attempt_id TEXT PRIMARY KEY NOT NULL, run_id TEXT NOT NULL, project TEXT NOT NULL,
        candidate TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('queued','reserved','registered','permitted','consumed','exited')),
        uncertain INTEGER NOT NULL DEFAULT 0 CHECK(uncertain IN (0,1)),
        volumes TEXT, worker TEXT, worker_id TEXT UNIQUE, permit TEXT UNIQUE,
        current INTEGER DEFAULT 1 CHECK(current IS 1 OR
            (current IS NULL AND state='exited' AND uncertain=0)),
        FOREIGN KEY(run_id, project) REFERENCES runs(run_id, project),
        UNIQUE(project, candidate, current)
    )"""
RETRIES = """CREATE TABLE retries (
        project TEXT NOT NULL, request_key TEXT NOT NULL,
        run_id TEXT NOT NULL, candidate TEXT NOT NULL,
        previous TEXT NOT NULL UNIQUE REFERENCES attempts, version INTEGER NOT NULL,
        attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts,
        PRIMARY KEY(project, request_key),
        FOREIGN KEY(run_id, project) REFERENCES runs(run_id, project)
    )"""
VERSION = 3
SCHEMAS = {
    1: BASE_SCHEMA,
    2: BASE_SCHEMA + EXTENSION,
    3: (*BASE_SCHEMA[:3], ATTEMPTS, *BASE_SCHEMA[4:], *EXTENSION, RETRIES),
}


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def current_attempts(db):
    return "(SELECT * FROM attempts WHERE current=1)" if version(db) >= 3 else "attempts"


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _directory():
    # No path from a project, environment override, scratch volume or request.
    if sys.platform != "linux":
        raise ValueError("Local supervision requires a private Linux user directory")
    import pwd
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return home / ".local/state/Auto-ConfoNMR/ledger-v1"


def _filesystem(root):
    if sys.platform != "linux":  # Only the isolated test fixture replaces _directory.
        return "test"
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_bytes().splitlines()
        mount = next((row.split()[1] for row in info if row.startswith(b"mnt_id:")), None)
        for row in Path("/proc/self/mountinfo").read_bytes().splitlines():
            if row.split()[0] == mount:
                return row.split(b" - ", 1)[1].split()[0].decode("ascii")
    finally:
        os.close(fd)
    raise ValueError("Cannot verify the ledger filesystem")


def _local_volume(path):
    if _filesystem(path) not in {"ext4", "ext3", "xfs", "btrfs", "zfs", "overlay", "test"}:
        raise ValueError("Ledger requires local storage")


def _private(path, *, directory=False):
    meta = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(meta.st_mode) or (not directory and meta.st_nlink != 1)
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Unsafe ledger path")
    if os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & 0o077):
        raise ValueError("Expected private user-owned ledger storage")


def _checkpoint(point):
    """Fault-injection seam. Runtime calls cannot supply hooks."""


@contextmanager
def exclusive(path):
    if sys.platform != "linux":
        raise RuntimeError("Private project locking requires Linux")
    import fcntl
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        _private(path)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Only isolated in-process fixtures can open a ledger on Windows.
_fixture_lock = threading.Lock()


def event(db, attempt_id):
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    cursor = db.execute("""INSERT INTO events(utc,run_id,candidate,attempt_id,state,uncertain)
                           SELECT ?,run_id,candidate,attempt_id,state,uncertain
                           FROM attempts WHERE attempt_id=?""", (now, attempt_id))
    if cursor.rowcount != 1:
        raise ValueError("Cannot record missing attempt")
    return cursor.lastrowid


class Store:
    def claims(self, project):
        """Serialize admissions and retries before changing any candidate files."""
        if self.read_only:
            raise ValueError("Read-only ledger cannot claim work")
        if sys.platform != "linux":
            return _fixture_lock
        self._check_root()
        name = hashlib.sha256(project.encode("utf-8")).hexdigest()
        return exclusive(self.root / f"claims-{name}.lock")

    def __init__(self, *, initialize=None, read_only=False):
        if read_only and initialize is not None:
            raise ValueError("Read-only ledger cannot be provisioned")
        self.read_only = read_only
        self.root = _directory()
        self.owner = str(os.getuid()) if hasattr(os, "getuid") else "isolated-test"
        self.path = self.root / "ledger.sqlite3"
        self.marker = self.root / "instance"
        if initialize is not None:
            if self.root.resolve() != self.root:
                raise ValueError("Expected a canonical ledger location")
            _local_volume(next(parent for parent in self.root.parents if parent.is_dir()))
            # Never reuse a directory, even if a previous initialization failed.
            self.root.mkdir(mode=0o700, parents=True)
        self._check_root()
        if initialize is not None:
            self.instance = uuid4().hex
            self._create(initialize)
        _private(self.marker)
        self.instance = self.marker.read_text(encoding="ascii")
        if len(self.instance) != 32:
            raise ValueError("Invalid ledger instance")
        with self.transaction() as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("Unconfirmed ledger integrity")

    def _check_root(self):
        _private(self.root, directory=True)
        if self.root.resolve(strict=True) != self.root:
            raise ValueError("Expected a canonical ledger location")
        _local_volume(self.root)

    def _create(self, limits):
        for path, content in ((self.marker, self.instance), (self.path, "")):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(content.encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            for statement in SCHEMAS[VERSION]:
                db.execute(statement)
            db.execute("INSERT INTO pool VALUES(1,?,?,?,NULL)", (self.instance, self.owner, encode(limits)))
            db.execute(f"PRAGMA user_version={VERSION}")
            db.commit()

    def backup(self):
        """Take a consistent, non-activating private copy before an explicit migration.

        No source path, restore target or SQL is supplied by an application request.
        The copy is not an active ledger. Only a finished copy has a receipt.
        """
        if self.read_only:
            raise ValueError("Read-only ledger cannot request a backup")
        self._check_root()
        dest = self.root / ("backup-" + uuid4().hex)
        dest.mkdir(mode=0o700)
        _private(dest, directory=True)
        path = dest / "history.sqlite3"
        with self.transaction(read_only=True) as source:
            schema = version(source)
            with path.open("xb"):
                pass
            path.chmod(0o600)
            _private(path)
            with closing(sqlite3.connect(path)) as target:
                source.backup(target)
                if (version(target) != schema or target.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                        or target.execute("PRAGMA foreign_key_check").fetchone()
                        or target.execute("SELECT instance,owner FROM pool").fetchone() !=
                        (self.instance, self.owner)):
                    raise ValueError("Failed to validate ledger copy")
            seq = source.execute("SELECT COALESCE(max(seq),0) FROM events").fetchone()[0]
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        _checkpoint("backup.before_receipt")
        with (dest / "receipt.json").open("x", encoding="ascii") as out:
            out.write(encode(dict(instance=self.instance, owner=self.owner, schema=schema,
                                  last_event=seq, sha256=digest)))
            out.flush()
            os.fsync(out.fileno())
        return dest

    def upgrade(self):
        """Explicit opt-in. The transaction validates the original store first."""
        with self.transaction("upgrade") as db:
            original = version(db)
            if original == 3:
                return
            if original == 1:
                for statement in EXTENSION:
                    db.execute(statement)
                db.execute("PRAGMA user_version=2")
            if db.execute("SELECT 1 FROM attempts WHERE state!='exited' OR uncertain=1").fetchone():
                if original == 1:
                    return  # P06 can still opt into P07 without rebuilding its attempts.
                raise ValueError("Drain all attempts before upgrading to ledger v3")
            # Rebuild only the parent table. Its IDs must satisfy all existing
            # foreign keys again before commit, including event and unit history.
            db.execute("PRAGMA defer_foreign_keys=ON")
            db.execute("CREATE TEMP TABLE prior AS SELECT * FROM attempts ORDER BY rowid")
            db.execute("DROP TABLE attempts")
            db.execute(ATTEMPTS)
            db.execute("INSERT INTO attempts SELECT *,1 FROM prior ORDER BY rowid")
            db.execute(RETRIES)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Inconsistent attempt history")
            db.execute("PRAGMA user_version=3")

    def _connect(self, *, read_only=False):
        self._check_root()
        _private(self.path)
        _private(self.marker)
        if self.marker.read_text(encoding="ascii") != self.instance:
            raise ValueError("Ledger instance changed")
        if read_only:
            # Even mode=ro can create WAL shared memory. Only inspect clean,
            # rollback-journal ledgers. Never skip locking with immutable=1.
            with self.path.open("rb") as stream:
                if stream.read(20)[18:20] != b"\x01\x01":
                    raise ValueError("Unsupported ledger journal format")
            if any(os.path.lexists(str(self.path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
                raise ValueError("Unconfirmed ledger journal")
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True, timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            if read_only:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def transaction(self, operation=None, *, read_only=False):
        """Fresh connections for threads/processes. Never retry an uncertain commit."""
        read_only = self.read_only or read_only
        if operation and read_only:
            raise ValueError("Read-only transaction cannot perform an operation")
        with closing(self._connect(read_only=read_only)) as db:
            db.execute("BEGIN IMMEDIATE" if operation else "BEGIN")
            try:
                # A version tag alone does not prove that the claim constraints
                # and state tables are still the ones used by this release.
                schema = db.execute("SELECT sql FROM main.sqlite_master WHERE name NOT GLOB 'sqlite_*'")
                expected = SCHEMAS.get(version(db))
                if expected is None or {r[0] for r in schema} != set(expected):
                    raise ValueError("Uninitialized or incompatible ledger")
                row = db.execute("SELECT instance,owner FROM pool WHERE singleton=1").fetchone()
                if not row or tuple(row) != (self.instance, self.owner):
                    raise ValueError("Ledger belongs to another instance or user")
                yield db
                if operation:
                    _checkpoint(operation + ".before_commit")
                db.commit()
            except BaseException:
                if db.in_transaction:
                    db.rollback()
                raise
        if operation:
            _checkpoint(operation + ".after_commit")
