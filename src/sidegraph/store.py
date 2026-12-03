"""Owned, append-only decision store — git-native canonical files + a derived local index.

The store is a **repo-committed sidecar** — never the engine's ``graph.json`` (which is
read-only input and regenerated on every commit). It enforces the write-path invariants
(see CLAUDE.md and ``docs/concepts/data-model.md``):

- append-only: no hard deletes; reversal = ``valid_to`` + a new ``supersedes`` record;
- ``valid_to >= valid_from`` (also checked in the Pydantic model);
- a ``superseded`` decision must have a successor;
- every :class:`AnchorBinding` references an existing :class:`Entity`;
- provenance is always present;
- the committed store is **sync-clean**: a graph rebuild must never produce a git diff.

See ``docs/reference/store-format.md`` for the full layout reference.
A single repo-committed SQLite file cannot be merged by git (two branches ratifying
different decisions collide on one binary blob with no meaningful resolution), so the
canonical, git-committed record is now **file-per-record JSON** under ``self.path``::

    decisions/<ulid>.json   full Decision row (status/valid_to included — human facts)
    facts/<ulid>.json       full Fact row (status/valid_to included — non-derivable facts)
    domains/<ulid>.json     Domain row MINUS the volatile `communities` field
    entities/<ulid>.json    identity ONLY: entity_id, canonical_name, kind, descriptor
    bindings/<decision_ulid>.json   that decision's anchors: [{entity_id, tier, relation,
                             weight}] — NO status
    index.db                DERIVED, gitignored: every table below plus the volatile
                             fields (entity last_seen_*, binding status, domain
                             communities, capture ledger, toc_cache, schema/digest meta)

``index.db`` keeps the exact same tables/queries this store has always used — reads are
unchanged. Writes to a canonical record update the matching file (atomic: tmp + ``os.replace``)
**and** the index, under the same lock. A write that touches ONLY a sanctioned volatile
field (an entity's engine mapping, a binding's status, a domain's ``communities`` — see
``sync.py``) touches ONLY the index; the committed files are untouched, so a
``sidegraph-sync`` pass never dirties git (Invariant #1, extended).

Thread-safety: fastmcp 3 dispatches sync ``@mcp.tool`` calls onto worker threads, so a
single process-wide :class:`Store` (see ``server.py``) is used from multiple threads. The
index connection is opened with ``check_same_thread=False`` and every use of it (reads and
writes alike) is serialized through an instance-level :class:`threading.RLock`. Iterator
methods fetch eagerly under the lock and yield afterwards, so the lock is never held across
a paused generator.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, Field

from . import (
    checkout_window,
    lexical_generation,
    maintenance,
    maintenance_clock,
    store_format,
    store_layout,
)
from . import delivery as delivery_ledger
from .domain_splits import split_added_by
from .gitenv import run_git
from .hot_index import CLAIM_META_SQL, GET_META_SQL, INSERT_EVENT_SQL, SHOW_UPSERT_SQL
from .schema import (
    SCHEMA_VERSION,
    AnchorBinding,
    Decision,
    DecisionStatus,
    Descriptor,
    Domain,
    DomainStatus,
    DriftCheck,
    Entity,
    EntityKind,
    Fact,
    Retirement,
    Scope,
    canonicalize,
    file_anchor_name,
    is_safe_record_id,
    validate_record_body,
    validated_model,
)
from .store_format import (
    DEFAULT_SHARD_COUNT,
    FORMAT2_INDEX_STAMP,
    Inventory,
    Occurrence,
    has_shard_files,
    inventory_from_disk,
    list_shard_files,
    marker_text,
    new_store_requirement,
)
from .store_layout import (
    DESCRIPTOR_CHANGED_PREFIX,
    GRAPH_FILES_STAMP_KEY,
    INDEX_JOURNAL_PRAGMA,
    INDEX_STAMPS,
    KEPT_STATUS_COLUMN,
    LEAF_STATUSES,
    LEGACY_DEFAULTS,
    NOT_A_FILE_REASON,
    SHARDS_SUBDIR,
    VOLATILE_STALE_GEN_KEY,
    VOLATILE_STALE_KEY,
    InterruptedMigrationError,
    LegacyStoreError,
    StoreRequirementError,
    check_store_requirement,
    hot_archive_difference,
    index_stamp,
    is_expired,
    is_regular_file,
    stat_entry,
    symlinked_internals,
)
from .store_rules import archive_candidate, effective, effective_all, is_derived_entity_body
from .store_view import inventory_of

# One definition, two consumers: __init__ bootstraps with executescript (not inside a
# transaction, so its implicit COMMIT is harmless), while _reload_index_from_canonical must
# issue these individually -- executescript would commit the rebuild's transaction out from
# under it and re-publish the DROPs (design D2, measured).
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)""",
    "CREATE TABLE IF NOT EXISTS graph_files (path TEXT PRIMARY KEY) WITHOUT ROWID",
    """CREATE TABLE IF NOT EXISTS entities (
    entity_id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    data TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    supersedes TEXT,
    data TEXT NOT NULL
)""",
    # The successor walk (`_live_head_after`) looks records up by `supersedes`, once per
    # visited node: without these it was a full-table scan each (1.9 s on a 2000-link chain).
    # Derived, like the tables: `CREATE ... IF NOT EXISTS` adds them to an existing index.db.
    "CREATE INDEX IF NOT EXISTS idx_decisions_supersedes ON decisions (supersedes)",
    """CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    supersedes TEXT,
    data TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_facts_supersedes ON facts (supersedes)",
    """CREATE TABLE IF NOT EXISTS anchor_bindings (
    record_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    data TEXT NOT NULL,
    kept_status TEXT,
    PRIMARY KEY (record_id, entity_id)
)""",
    # The key above leads with record_id, so a lookup by entity_id alone (every
    # `bindings_for_entity`, and `build_toc` makes one per entity in a domain's communities)
    # scanned the whole table: 0.115 s of a 0.149 s TOC build on a real 15-domain store.
    # Derived, like the table: it comes back with it on a rebuild and on any open.
    # see design/superpowers/specs/2026-10-01-session-start-text-design.md (D2b)
    "CREATE INDEX IF NOT EXISTS idx_anchor_bindings_entity ON anchor_bindings (entity_id)",
    """CREATE TABLE IF NOT EXISTS capture_sessions (
    session_id TEXT PRIMARY KEY,
    captured_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS domains (
    domain_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    status TEXT NOT NULL,
    supersedes TEXT,
    data TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_domains_supersedes ON domains (supersedes)",
    """CREATE TABLE IF NOT EXISTS retrieval_shows (
    record_id     TEXT PRIMARY KEY,
    shows         INTEGER NOT NULL,
    last_shown_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS retrieval_seeds (
    seed         TEXT PRIMARY KEY,
    queries      INTEGER NOT NULL,
    last_seen_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS retrieval_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    key        TEXT NOT NULL,
    detail     TEXT,
    agent      TEXT
)""",
    """CREATE INDEX IF NOT EXISTS idx_retrieval_events_session
    ON retrieval_events (session_id)""",
    """CREATE TABLE IF NOT EXISTS canonical_stat (
    subdir   TEXT NOT NULL,
    stem     TEXT NOT NULL,
    size     INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    PRIMARY KEY (subdir, stem)
)""",
    # A journal like retrieval_events, and deliberately NOT in the DROP list of
    # _reload_index_from_canonical: it survives a `git pull` by absence from that list
    # (usage-stats spec D4), so history is not lost every time canonical files change.
    """CREATE TABLE IF NOT EXISTS render_events (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id         TEXT NOT NULL,
    at                 TEXT NOT NULL,
    intent             TEXT,
    selected           INTEGER NOT NULL,
    emitted            INTEGER NOT NULL,
    degraded           INTEGER NOT NULL,
    dropped_for_budget INTEGER NOT NULL,
    chars_used         INTEGER NOT NULL,
    had_rejected       INTEGER NOT NULL,
    had_superseded     INTEGER NOT NULL
)""",
    """CREATE INDEX IF NOT EXISTS idx_render_events_session
    ON render_events (session_id)""",
    # Where a session's host transcript lives, written at SessionStart for `sidegraph-stats`
    # to read the cited-back figure locally. A journal like render_events: not dropped by the
    # reload, pruned with the others. One row per (session, path), refreshed on a resume.
    # see design/superpowers/specs/2026-11-07-stats-cited-back-and-asked-design.md (D4)
    """CREATE TABLE IF NOT EXISTS session_transcripts (
    session_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    host       TEXT NOT NULL,
    path       TEXT NOT NULL,
    PRIMARY KEY (session_id, path)
)""",
    """CREATE TABLE IF NOT EXISTS ratify_advice (
    record_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL,
    record_hash TEXT NOT NULL,
    session_id TEXT,
    at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS portal_operations (
    op_key TEXT PRIMARY KEY,
    request_digest TEXT NOT NULL,
    draft_id TEXT,
    record_id TEXT,
    planned TEXT NOT NULL,
    state TEXT NOT NULL,
    at TEXT NOT NULL
)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_operations_draft
    ON portal_operations (draft_id) WHERE state IN ('planned', 'started')""",
    # Each accepted domain's effective membership over the graph sync last read: derived like
    # Domain.communities, dropped by every reload and recomputed (sync, or
    # sync.ensure_domain_membership). Keyed by domain; capture and retrieval look up by node.
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.3)
    """CREATE TABLE IF NOT EXISTS domain_members (
    domain_id TEXT NOT NULL,
    node_id   TEXT NOT NULL,
    file_path TEXT,
    community TEXT,
    PRIMARY KEY (domain_id, node_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_domain_members_node ON domain_members (node_id)",
)

_SCHEMA_SQL = ";\n".join(_SCHEMA_STATEMENTS) + ";\n"

# Schema stamps of the retired single-SQLite-file stores. Opening such a store is refused (see
# ``Store._refuse_legacy_store``); ``sidegraph-verify`` still accepts the stamps on a marker.
_LEGACY_SINGLE_FILE_SCHEMA_VERSIONS = frozenset({"0.2.0", "0.3.0"})

# Stores stamped with these versions have fully forward-compatible canonical files;
# on open we rebuild the derived index (which re-stamps SCHEMA_VERSION) instead of
# raising. see design/superpowers/specs/2026-07-10-facts-layer-design.md
# "0.5.0" added for derived community bindings (see design/superpowers/specs/
# 2026-07-10-derived-community-bindings-design.md): a 0.5.0 store's canonical files are
# forward-compatible as-is (a reload just tolerates any pre-existing community entity/
# binding entries — see _is_derived_entity and _write_bindings_canonical_for_record).
_RELOADABLE_SCHEMA_VERSIONS = frozenset({"0.4.0", "0.5.0"})

# The record directories, the archive directory and the marker file names are defined in
# store_layout.py (the hook hot path needs them without pydantic); bound here under the names
# this module has always used. See there for what each one is.
_CANONICAL_SUBDIRS = store_layout.CANONICAL_SUBDIRS
# the record type a skip-list entry of a format-2 reload names, by the store subdirectory
_SUBDIR_BY_TYPE = {
    "decision": "decisions",
    "fact": "facts",
    "entity": "entities",
    "domain": "domains",
    "bindings": "bindings",
}
_SUBDIR_RECORD_TYPES = {
    "decisions": "decision",
    "facts": "fact",
    "entities": "entity",
    "domains": "domain",
    "bindings": "bindings",
}
_ARCHIVE_SUBDIR = store_layout.ARCHIVE_SUBDIR
_FORMAT_MARKER_NAME = store_layout.FORMAT_MARKER_NAME
_GITIGNORE_NAME = store_layout.GITIGNORE_NAME
_STAMPING_MARKER_NAME = store_layout.STAMPING_MARKER_NAME
_DOMAIN_SNAPSHOT_NAME = store_layout.DOMAIN_SNAPSHOT_NAME

# Terminal = a status after which append-only rules guarantee the record can never change
# again (see CLAUDE.md invariant #2 and design §7). PROPOSED/ACCEPTED decisions can still be
# ratified/dropped/superseded; PROPOSED/ACCEPTED domains can still be ratified/superseded —
# neither is ever a compaction candidate. DEPRECATED is what :meth:`Store.retire` sets.
_TERMINAL_DECISION_STATUSES = frozenset(
    {DecisionStatus.SUPERSEDED, DecisionStatus.REJECTED, DecisionStatus.DEPRECATED}
)
_TERMINAL_DOMAIN_STATUSES = frozenset({DomainStatus.SUPERSEDED, DomainStatus.DROPPED})

# Committed format marker: a layout version, plus the minimum Sidegraph release when raised.
# Grammar and refusal live in store_layout; Store owns exclusive creation and explicit raises.
_FORMAT_MARKER_PREFIX = store_layout.FORMAT_MARKER_PREFIX

# Committed layout convenience (design §1/§5): ``<path>/.gitignore`` ignoring the derived
# index (its always-present 0-byte rollback ``-journal`` and any WAL/SHM sidecars, all via the
# ``index.db*`` glob) and any crash-debris ``*.tmp`` — see ``Store._ensure_gitignore``.
_GITIGNORE_CONTENT = "index.db*\n*.tmp\n"

# ``Store.record_types`` binds each id twice (one ``IN`` list per table), so a chunk of 400 is
# 800 variables: under the 999 of an old SQLite build. A real entity has far fewer bindings.
_RECORD_TYPES_CHUNK = 400

# Glob patterns matching the store's OWN root-level tmp artifacts (the format marker, the
# stamping marker, and .gitignore -- everything else lives under the canonical subdirs,
# _CANONICAL_SUBDIRS). Matches ``_atomic_write_text_race_tolerant``'s per-attempt UNIQUE tmp
# naming (``<name>.<random>.tmp``, never a fixed ``<name>.tmp`` -- see that function's
# docstring). Scoped by a real prefix/suffix pattern, not a blanket ``*.tmp`` glob
# (review Minor-3): the store root is also a directory a user may keep other files in (a
# build artifact, a scratch file, ...) -- sweeping every ``*.tmp`` there on open would
# delete something that was never ours.
_ROOT_TMP_GLOB_PATTERNS = (
    f"{_FORMAT_MARKER_NAME}.*.tmp",
    f"{_GITIGNORE_NAME}.*.tmp",
    f"{_STAMPING_MARKER_NAME}.*.tmp",
    f"{_DOMAIN_SNAPSHOT_NAME}.*.tmp",
    f"{store_layout.GITATTRIBUTES_NAME}.*.tmp",  # maintenance's publish_bytes (spec §6.2)
)

# Attempts _atomic_write_text_race_tolerant makes before giving up and re-raising. Each
# concurrent opener sweeps stale tmp debris exactly once, at its own open start (see
# Store._sweep_stale_tmp_files) -- so a bounded handful of retries is enough for the set
# of "still mid-sweep" openers to converge to empty and a write to finally stick.
_RACE_TOLERANT_ATTEMPTS = 3

# How old a *.tmp file must be before the open-time sweep will remove it. The sweep cannot
# tell crash debris from another process's in-flight buffer, and it used to delete live ones
# (design D4): a buffer exists for microseconds, debris is old by definition, so age is the
# one signal that separates them without a lock or a liveness check. The trade: debris from a
# crash less than a minute ago survives until the next open after that. Harmless -- the sweep
# exists to stop unbounded accumulation, not to be prompt.
_TMP_DEBRIS_MIN_AGE_SECONDS = 60.0

# Attempts Store._write_archive_segment makes to publish a new segment under an unused
# name before giving up (review Important-1). Higher than _RACE_TOLERANT_ATTEMPTS above:
# that helper's racers are all writing IDENTICAL content and converge once the single
# winner lands, but two concurrent compacts can pick genuinely DIFFERENT terminal-record
# sets (different content, different hash suffix -- see _ARCHIVE_SUBDIR's docstring
# amendment) that only collide on the human-readable <date>-<seq> prefix; each retry here
# can therefore collide with a DIFFERENT racer, not just re-attempt against one winner.
_ARCHIVE_SEGMENT_PUBLISH_ATTEMPTS = 10

# Meta key: the identity the membership index (``domain_members``) is certified for:
# ``"<sync stamp>|<snapshot signature>"`` (``sync.membership_stamp``). A membership pass with no
# failed domain writes it; ``_uncertify_membership`` deletes it; a reader that does not sync
# rebuilds the index when it differs (``sync.ensure_domain_membership``).
MEMBERSHIP_STAMP_KEY = "domain_membership_stamp"

# The last observed snapshot content, tracked independently of the canonical digest.
SNAPSHOT_SIGNATURE_KEY = "domain_snapshot_signature"
# Meta key: ``{"identity", "failures", "failed_ids"}`` of the last membership pass in which a
# domain failed: it is reported again without recomputing until the identity changes, and
# capture binds from every other domain's rows for that identity.
MEMBERSHIP_FAILED_KEY = "domain_membership_failed"
# Meta key: set by the first membership pass that fills ``domain_members``; only the reload
# (which drops the rows) deletes it. Until it is set a pass is populating the index, and a
# domain whose rows it writes for the first time is not reported as refreshed.
MEMBERSHIP_POPULATED_KEY = "domain_membership_populated"

_LARGE_PAGE_CACHE_KIB = 65536

_CANONICAL_DIGEST_KEY = "canonical_digest"
_BUMP_STALE_GEN_SQL = (
    "INSERT INTO meta (key, value) VALUES (?, '1') "
    "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
)

# Meta key: JSON list of the canonical files the last reload left out: a record-identity
# problem (design/superpowers/specs/2026-09-29-record-identity-design.md D3, D4), a parse error
# (a file that does not parse, validate or serialise) or an archive segment with lines it could
# not read (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D1, D4).
# Each entry is {"path", "reason", "size", "mtime_ns"}; deleted when empty. ``__init__`` repeats
# the warning from it on every open and reloads once if a listed file changed or vanished.
SKIPPED_CANONICAL_KEY = "skipped_canonical_files"

# Skip-list reasons for a file that cannot be read as a record (design/superpowers/specs/
# 2026-10-03-store-survives-a-bad-file-design.md D2): the words ``sidegraph-verify`` uses
# (``verify.PARSE_ERROR``, ``verify.BAD_ARCHIVE_SEGMENT``) for the same files.
SKIP_PARSE_ERROR = "parse-error"
SKIP_BAD_ARCHIVE_SEGMENT = "bad-archive-segment"
SKIP_UNSAFE_FILENAME = "unsafe filename"

# What makes ONE file unreadable as a record, as opposed to the store unreadable: invalid JSON,
# invalid UTF-8, a model that rejects the payload and a payload that cannot be serialised are
# all ``ValueError``s on this interpreter; JSON nested deeper than the stack is a
# ``RecursionError``. An ``OSError`` is deliberately not here: it can be transient.
_UNPARSEABLE = (ValueError, RecursionError)

# Folded into the canonical digest (D5): an index certified by code that predates the
# identity rule mismatches once, reloads through the rule and is re-certified — otherwise a
# poisoned index with a matching digest would keep serving a crafted id on the fast path.
_IDENTITY_RULE = "record-identity-v1"


def _atomic_write_text(path: Path, text: str) -> os.stat_result:
    """Write ``text`` to ``path`` atomically (tmp + ``os.replace``, same directory so the
    replace is same-filesystem). A crash strictly between the tmp write and the replace
    leaves the ORIGINAL file (or its absence) intact — see design §2/§Testing. Writes the
    canonical records (via ``_atomic_write_json`` below) and explicit requirement rewrites.
    A missing format marker uses exclusive creation instead; ``.gitignore`` uses
    ``_atomic_write_text_race_tolerant`` for its identical-content first-open writers.

    The tmp name is per-call UNIQUE (``<name>.<pid>.<random>.tmp``), matching
    ``_atomic_write_text_race_tolerant`` (design D5): a FIXED ``<name>.tmp`` means two
    writers of the SAME target share one inode, so one's ``open(..., "w")`` truncation can
    land inside the other's ``os.replace`` window and atomically install an EMPTY file as
    the "committed" canonical record — silent content corruption, not a crash. That
    corruption class is already known-real on this project (it is why the race-tolerant
    variant has unique names); this closes the same hole for every canonical record write.
    The name still ends in ``.tmp``, so the sweep's globs (``_sweep_stale_tmp_files``) and
    the store's own ``.gitignore`` (``*.tmp``) still cover it.

    Crash-consistent: the tmp is ``os.fsync``ed before the replace publishes it and the
    directory entry after (``maintenance.fsync_dir(full=False)``, a no-op on Windows), so a
    record reported as written cannot come back empty or missing. Plain fsync, not the
    maintenance publisher's full drive-cache flush: a canonical write adds or atomically
    replaces one file and never deletes a separate record on its strength, git carries
    long-term durability, and a full flush per record made bulk imports ~16x slower on
    macOS. A failure while writing or flushing removes the tmp before it propagates.

    Returns the TMP file's stat, taken BEFORE the replace (digest-integrity design §3, the
    rule the whole ``canonical_stat`` mechanism rests on): the stat a caller records must
    describe the content it is about to publish, captured at or before the write becomes
    visible, never after — a stat taken after the replace could describe some OTHER
    writer's file that replaced this one in the interim (two sessions rewriting the same
    record, replace order inverted against commit order). ``os.replace`` preserves the
    inode's ``(size, mtime_ns)`` (POSIX; measured), so the tmp's pre-replace stat is exactly
    the published file's stat too — no second ``stat()`` call needed, and no window in
    which to observe someone else's replace instead of this one."""
    _mkdir_durable(path.parent)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        _write_synced_tmp(tmp, text)
        st = tmp.stat()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    maintenance.fsync_dir(path.parent, full=False)
    return st


def _mkdir_durable(path: Path) -> None:
    """``mkdir -p`` that also makes each NEW directory's entry durable: syncing a directory
    persists its contents, not its own name in its parent, so a record written into a
    directory this call created could vanish with the directory after a crash. Missing
    ancestors are created outermost first, each followed by a plain fsync of its parent
    (``maintenance.fsync_dir(full=False)``, a no-op on Windows). An existing directory costs
    one ``exists`` check."""
    missing: list[Path] = []
    probe = path
    while not probe.exists() and probe != probe.parent:
        missing.append(probe)
        probe = probe.parent
    for created in reversed(missing):
        created.mkdir(exist_ok=True)
        maintenance.fsync_dir(created.parent, full=False)
    if not missing:
        path.mkdir(parents=True, exist_ok=True)  # same errors as before for a non-directory


def _write_synced_tmp(tmp: Path, text: str) -> None:
    """Write ``text`` to ``tmp`` and ``os.fsync`` it, so a later publish (``os.replace`` or
    ``os.link``) cannot expose an empty file after a crash."""
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


def write_domain_snapshot_file(store_dir: str | Path, text: str) -> int:
    """Publish ``<store_dir>/domain-snapshot.json`` atomically (tmp + replace): the one writer
    of that committed file, kept here beside every other canonical writer. Its size in bytes.
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.4)"""
    _atomic_write_text(Path(store_dir) / store_layout.DOMAIN_SNAPSHOT_NAME, text)
    return len(text.encode("utf-8"))


def _record_file(root: Path, subdir: str, record_id: str) -> Path:
    """``root/<subdir>/<record_id>.json``, refusing an id that is not a single path segment.

    Every canonical file's name IS its record's id, so an id like ``../../x`` would be a
    path outside the store (see design/superpowers/specs/2026-09-29-record-identity-design.md
    D1, D2). The one place an id becomes a path: writes, reads and deletes all come here."""
    if not is_safe_record_id(record_id):
        raise ValueError(f"unsafe record id {record_id!r}: must be a single path segment")
    return root / subdir / f"{record_id}.json"


def _record_identity_problem(data: object, id_field: str, stem: str) -> str | None:
    """Why the canonical file named ``<stem>.json`` cannot be indexed as a record, or None.

    A file is a record only when its JSON is an object whose ``id_field`` is a safe id equal
    to the filename stem (design/superpowers/specs/2026-09-29-record-identity-design.md D3,
    D12): the id then IS the filename, and a crafted or missing id can neither become a
    path nor mint a fresh ULID on every rebuild. A stem that is not a safe id is named first:
    the file is skipped for its name whatever it holds."""
    if not is_safe_record_id(stem):
        return SKIP_UNSAFE_FILENAME
    if not isinstance(data, dict):
        return "not a JSON object"
    if id_field not in data:
        return f"missing {id_field}"
    value = data[id_field]
    if not is_safe_record_id(value):
        return f"unsafe {id_field} {value!r}"
    if value != stem:
        return f"{id_field} {value!r} does not match the filename"
    return None


def _non_file_reason(path: Path, st: os.stat_result) -> str | None:
    """Why the entry ``path`` (already ``stat``ed as ``st``) is not read at all, or None for a
    regular file. A directory, FIFO or socket matched by ``*.json`` is not a file, and a read
    of it raises ``IsADirectoryError`` or blocks for ever: it is skipped before any read, with
    the filename reason when the name is unsafe (``sidegraph-verify`` reports the same entry
    once, as ``unsafe-record-id``). Symlinks are followed, as ``stat`` does. An ``OSError`` on
    the read of a real file still propagates.
    see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md (D1, D2)"""
    if is_regular_file(st):
        return None
    return NOT_A_FILE_REASON if is_safe_record_id(path.stem) else SKIP_UNSAFE_FILENAME


def _parse_record_file[M: BaseModel](
    path: Path, id_field: str, model: type[M]
) -> tuple[M | None, str | None]:
    """Step 1 of the reload for one record file: read, parse, check the identity, validate and
    serialise it. Returns ``(record, None)``, or ``(None, reason)`` when the file must be left
    out: ``reason`` is the identity problem, or ``parse-error`` for a file that does not parse,
    validate or serialise (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md
    D1, D2). The serialisation check makes a payload the index write could not store fail
    here, where it skips one file, and not inside the unguarded index write. An ``OSError`` on
    the read propagates."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        problem = _record_identity_problem(data, id_field, path.stem)
        if problem is not None:
            return None, problem
        record = validated_model(model, data)
    except _UNPARSEABLE:
        return None, SKIP_PARSE_ERROR
    return record, None


def _parse_bindings_file(path: Path) -> list[AnchorBinding] | None:
    """Step 1 of the reload for one ``bindings/<record id>.json``: a JSON list of objects, every
    item a valid ``AnchorBinding``, all of them serialisable. ``None`` means the whole file is
    left out (``parse-error``): all items are checked before any is returned, so a half-valid
    file never leaves half of its bindings in the index
    (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D3)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
            return None
        bindings = [AnchorBinding.model_validate({**item, "record_id": path.stem}) for item in raw]
        for binding in bindings:
            binding.model_dump_json()
    except _UNPARSEABLE:
        return None
    return bindings


def _atomic_write_json(path: Path, obj: object) -> os.stat_result:
    """Write ``obj`` as pretty, stably-sorted JSON to ``path`` atomically (see
    ``_atomic_write_text``, including the returned pre-replace stat).

    ``ensure_ascii=False``: non-ASCII decision prose (Cyrillic, em-dashes, ...) must appear
    verbatim in the committed file, not as ``\\uXXXX`` escapes — these files are meant to be
    read and diffed by humans in a normal git workflow."""
    text = json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    return _atomic_write_text(path, text)


def _atomic_write_text_race_tolerant(path: Path, text: str) -> None:
    """Like ``_atomic_write_text``, but safe for the specific way ``Store``'s FIRST-OPEN
    writes (``.gitignore``) can race across THREADS (fastmcp's
    worker-thread dispatch) or genuinely separate PROCESSES (a hook racing a long-lived
    MCP server, or two CLI invocations opening the same fresh directory at once) — review
    Important-2a plus a residual finding a cross-process stress probe surfaced on top of
    it. Both writers always produce IDENTICAL content (the same fixed
    ``.gitignore`` body), so there is never a real
    disagreement to resolve — only races over WHO gets to write it.

    Unlike ``_atomic_write_text``, each attempt here writes to a per-attempt UNIQUE tmp
    filename (``<name>.<random>.tmp``, via ``uuid4``), never a fixed ``<name>.tmp``. This
    matters beyond just avoiding a name clash: a FIXED shared tmp name lets one writer's
    ``open(..., "w")`` (which truncates in place) land on the SAME inode ANOTHER writer's
    ``os.replace`` is about to consume — the second writer's truncate can zero out the
    first writer's already-written bytes a moment before that first writer's replace call
    fires, atomically installing an EMPTY file as the "committed" marker (silent content
    corruption, not a crash — this is what a cross-process stress probe caught: an
    ``unrecognized store format marker ''`` on a subsequent open). A unique tmp name per
    attempt makes that impossible: no two attempts, in this process or any other, ever
    write through the same path, so nothing can be truncated out from under a writer that
    still owns its own tmp file.

    What a unique name does NOT prevent: another process's open-time debris SWEEP
    (``Store._sweep_stale_tmp_files``) deleting THIS attempt's tmp file before its
    ``os.replace`` runs — the sweep has no way to tell a truly stale leftover from a live
    in-flight buffer, unique name or not. That still surfaces as ``FileNotFoundError`` on
    ``os.replace``. If the target already exists by then, some attempt (ours or a
    concurrent one) already landed the identical content, so it's a success, not a
    failure. If not, the WHOLE cycle (a fresh unique tmp, a fresh write, a fresh replace)
    is retried, up to ``_RACE_TOLERANT_ATTEMPTS`` times: every opener sweeps only once, at
    its own open start, so the set of "still mid-sweep" openers shrinks to empty within a
    bounded number of rounds and a later attempt sticks. Exhausting every attempt
    re-raises the last ``FileNotFoundError`` — a genuine, non-race failure (e.g. the
    store's parent directory itself disappeared) must not be swallowed forever.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    last_error: FileNotFoundError | None = None
    for _ in range(_RACE_TOLERANT_ATTEMPTS):
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            os.replace(tmp, path)
            return
        except FileNotFoundError as e:
            if path.is_file():
                return
            last_error = e
    assert last_error is not None  # the loop always sets it before falling through
    raise last_error


def refuse_symlinked_internals(store_path: Path) -> None:
    """Raise ``ValueError`` naming the first symlinked store-owned entry, if any: a symlinked
    ``decisions/`` would send every record write to the link's target, and a symlinked
    ``index.db`` would make SQLite write there.
    # see design/superpowers/specs/2026-09-29-store-symlinks-and-bootstrap-guards-design.md D1"""
    found = symlinked_internals(store_path)
    if found:
        raise ValueError(
            f"{store_path / found[0]} inside the store is a symlink; the store refuses to use "
            "a symlinked directory or store file inside itself. Replace it with a real one."
        )


def _has_existing_store(path: Path) -> bool:
    """Recognize a store on disk without opening it. See the Portal design (D1–D2)."""
    if not path.is_dir():
        return False
    has_marker = os.path.lexists(path / _FORMAT_MARKER_NAME)
    legacy = path / "decisions.db"
    if legacy.is_file():
        with legacy.open("rb") as file:
            if file.read(16) == b"SQLite format 3\x00":
                return True
        if not has_marker:
            return False
        raise StoreRequirementError(f"{legacy} is not a SQLite database", kind="malformed")
    if has_marker:
        return True
    # A markerless store must contain a recognizable record before Store can backfill it.
    check_store_requirement(path)
    refuse_symlinked_internals(path)
    return any(
        entry.readable and entry.record_type not in (None, "bindings")
        for entry in inventory_of(path).occurrences
    )


def _store_root_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info.st_dev, info.st_ino


_STORE_MOVED_OR_MISSING = "store moved or missing"
_MarkerSignature = tuple[tuple[int, int, int, int] | None, bool]


def _format_marker_signature(store_path: Path) -> _MarkerSignature:
    """Identity, size and mtime of the marker (``None`` when it is missing), without following a
    symlink, and whether any ``shards/*.shard`` exists. The shard half is always taken, marker
    or not: a pull that adds shards under an unchanged or missing marker changes the signature,
    so the requirement check re-runs and refuses before the refresh rebuilds.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.5)"""
    marker: tuple[int, int, int, int] | None
    try:
        st = os.lstat(store_path / _FORMAT_MARKER_NAME)
        marker = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    except FileNotFoundError:
        marker = None
    return (marker, has_shard_files(store_path))


class RequirementChange(NamedTuple):
    """What :meth:`Store.raise_requirement` did: ``previous`` is the requirement before
    (``None`` when the store had none), ``required`` the one now; equal when nothing was
    written."""

    marker: Path
    previous: str | None
    required: str


def _create_format_marker(path: Path, text: str) -> None:
    """Publish a missing marker without replacing another opener's marker or explicit raise.

    A unique temporary file makes the winning publication whole. A concurrent first-open
    sweep can remove that temporary file; retry the same bounded way as layout convenience
    writes. Every winner is validated by the caller, including one that already requires a
    newer version. This correctness gate propagates publication errors.
    """
    last_error: FileNotFoundError | None = None
    for _ in range(_RACE_TOLERANT_ATTEMPTS):
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
        try:
            try:
                _write_synced_tmp(tmp, text)
                os.link(tmp, path)
            except FileExistsError:
                return
            except FileNotFoundError as exc:
                last_error = exc
                if os.path.lexists(path):
                    return
            else:
                maintenance.fsync_dir(path.parent, full=False)
                return
        finally:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
    assert last_error is not None
    raise last_error


def _store_has_any_records(path: Path) -> bool:
    """True iff the store rooted at ``path`` holds a record of ANY kind — the complete
    inventory of places one can live, per this module's own docstring layout: a hot file
    under one of the five ``_CANONICAL_SUBDIRS`` or the retired ``initiatives/``
    (``*.json``), or an archive segment under
    ``_ARCHIVE_SUBDIR`` (``*.jsonl``, ``Store.compact``'s output). Both are checked because
    ``Store.compact`` can move EVERY decision/domain out of its hot directory into an
    archive segment — a store in that state has zero hot files but is emphatically not
    new; only ``archive/`` still proves it. Used solely to decide whether
    ``Store._ensure_stamping_marker`` may write its creation marker: that marker must
    never appear on a store that already had a record, by any route, before this open."""
    return store_layout.store_has_any_records(path)


def _entity_identity_payload(entity: Entity) -> dict:
    """The canonical (git-committed) subset of an Entity: identity only, never the
    engine-mapping fields (``last_seen_*``) sync refreshes — see design §1."""
    return {
        "entity_id": entity.entity_id,
        "canonical_name": entity.canonical_name,
        "kind": entity.kind.value,
        "descriptor": entity.descriptor.model_dump() if entity.descriptor else None,
    }


def _domain_canonical_payload(domain: Domain) -> dict:
    """The canonical (git-committed) subset of a Domain: everything except the volatile
    ``communities`` mapping, which ``sync.py``'s ``refresh_domain_communities`` refreshes
    index-only — see design §1."""
    data = domain.model_dump(mode="json")
    data.pop("communities", None)
    return data


def _is_derived_entity(entity: Entity) -> bool:
    """True iff ``entity`` is engine-volatile DERIVED state that must never reach a
    canonical (git-committed) file — currently: Tier-1 community abstract entities
    (``canonical_name`` starting with ``"community:"``). Communities are snapshot labels
    Leiden renumbers on every rebuild, not stable identities — see design/superpowers/specs/
    2026-07-10-derived-community-bindings-design.md. The scope condition is the ENTITY, not
    the tier number: ``domain:*``/``tag:*``/initiative abstract entities stay canonical."""
    return is_derived_entity_body(entity.model_dump(mode="json"))


def _binding_identity_payload(binding: AnchorBinding) -> dict:
    """The canonical (git-committed) subset of an AnchorBinding: the anchor itself, never
    ``status`` (live/degraded/orphaned), which sync flips index-only — see design §1.
    ``record_id`` is implied by the enclosing ``bindings/<record_id>.json`` file, so it
    is not part of this payload either."""
    return {
        "entity_id": binding.entity_id,
        "tier": binding.tier,
        "relation": binding.relation,
        "weight": binding.weight,
    }


def settled_ratify_result(kind: str, status: str, action: str) -> str:
    """The answer for a ratify ``action`` ("accept" | "drop") aimed at a record that is no
    longer pending — one rule for the MCP ``ratify`` tool and ``sidegraph-ratify``.

    Already in the state the action would produce -> ``"already accepted"`` / ``"already
    rejected"`` (``"already dropped"`` for a ``kind`` of ``"domain"``): an idempotent no-op,
    not an error. In the opposite terminal state -> a specific ``error: ...`` refusal.
    Anything else (superseded, deprecated) names the status; a domain drop's precondition
    is "proposed or accepted", every other one "proposed".
    """
    wanted = "accepted" if action == "accept" else ("dropped" if kind == "domain" else "rejected")
    if status == wanted:
        return f"already {status}"
    if status in ("accepted", "rejected", "dropped"):
        verb = "accepted" if action == "accept" else "dropped"
        refusal = f"error: already {status}; it cannot be {verb}"
        if kind == "decision" and status == "accepted" and action == "drop":
            refusal += (
                "; supersede it if it changed, or retire it with retire_decision if it is a "
                "duplicate or its subject is gone"
            )
        return refusal
    needs = "proposed or accepted" if kind == "domain" and action == "drop" else "proposed"
    return f"error: {kind} is not {needs} (status: {status}); ratify cannot change it"


def settled_after_failure(
    store: Store, kind: str, id_: str, action: str, seen_status: str
) -> str | None:
    """After a ratify mutation of ``id_`` failed, re-read it: when its status is no longer
    the ``seen_status`` the caller routed on (another writer settled it in between),
    return :func:`settled_ratify_result` for the new status; ``None`` when the status did
    not change, so the failure is not explained by a lost race. Shared by the MCP tool and
    ``sidegraph-ratify``."""
    getter = {"decision": store.get_decision, "fact": store.get_fact, "domain": store.get_domain}
    now = getter[kind](id_)
    if now is None or now.status.value == seen_status:
        return None
    return settled_ratify_result(kind, now.status.value, action)


def _archive_record_line(record_type: Literal["decision", "domain"], payload: dict) -> str:
    """One ``archive/<date>-<seq>.jsonl`` line: the record's canonical payload (exactly
    what its hot file contained — see ``_write_decision_canonical`` /
    ``_domain_canonical_payload``) plus a ``record_type`` discriminator so the loader knows
    which model to reconstruct (design §7). Same ``json.dumps`` settings as
    ``_atomic_write_json`` (``sort_keys=True``, ``ensure_ascii=False``) minus ``indent`` —
    flattened onto one line, since a segment is one record per line, not one record per
    file."""
    return json.dumps({"record_type": record_type, **payload}, sort_keys=True, ensure_ascii=False)


def _warn_hot_archive_mismatch(
    kind: str,
    record_id: str,
    *,
    reason: Literal["extra-fields", "different-values"],
    prospective_archive: bool = False,
) -> None:
    """Describe a hot/archive mismatch by structural cause, without exposing its payload."""
    detail = (
        "extra fields are not represented in the archive; a newer Sidegraph may have written them"
        if reason == "extra-fields"
        else "shared values or structures differ; compare both copies"
    )
    if prospective_archive:
        message = (
            f"sidegraph: WARNING {kind} {record_id!r} hot canonical file has DIFFERENT content "
            f"from the prospective archive payload — {detail}. Dry-run would keep the hot file; no "
            "archive segment has been published."
        )
    else:
        message = (
            f"sidegraph: WARNING {kind} {record_id!r} exists in BOTH a hot canonical file and "
            f"an archive segment with DIFFERENT content — {detail}. Keeping both copies."
        )
    print(message, file=sys.stderr)


def parse_skip_list(value: str) -> list[dict]:
    """The entries of a stored ``skipped_canonical_files`` meta value. Bad JSON, a value that is
    not a list and entries without a string ``path`` count as empty, never as an error: this is
    read by the store, the integrity check and ``sidegraph-doctor``, none of which may fail on
    it."""
    try:
        entries = json.loads(value)
    except ValueError:
        return []
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)]


def skipped_segment_text(path: str) -> str:
    """What to tell a person about a skip-list entry for an archive segment: the sentence the
    stderr warning and the integrity notice share, so the two cannot drift apart
    (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D7)."""
    return (
        f"archive segment {Path(path).name} has lines that could not be read; they are left "
        "out and the rest of it loaded. Restore it with git; never delete a segment."
    )


def skipped_refusal_text(subdir: str, stem: str, entry: dict | None = None) -> str:
    """The refusal for a write over ``<subdir>/<stem>.json`` while the reload has left it out:
    one text for the canonical writers' guard and for a caller that checks ``Store.is_skipped``
    first, so both give the person the same message. ``entry`` is the skip-list entry of a
    format-2 reload: an identity whose broken occurrence is a shard line has no per-record file
    to name, so the text names the identity and the occurrence's path instead.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.4)"""
    if entry is not None and entry.get("path") != f"{subdir}/{stem}.json":
        what = f"{entry.get('type')} {entry.get('id')}"
        return (
            f"refusing to overwrite {what}: the last reload left it out of the index because "
            f"{entry['path']} holds it unreadable or in conflict ({entry.get('reason')}). "
            "Restore it with git, or fix it by hand, then reopen the store."
        )
    return (
        f"refusing to overwrite {subdir}/{stem}.json: the last reload left it out of the index "
        "because it could not be read. Restore it with git, or fix it by hand, then reopen "
        "the store."
    )


def _warn_skipped_canonical(entries: list[dict]) -> None:
    """A reload skipped canonical files whose identity does not hold (see
    ``_record_identity_problem``) or that could not be read. Repeated on every open while the
    list is non-empty.

    Never says "remove": removing a record file breaks the append-only store, and removing an
    archive segment destroys every archived record in it, whose hot files are gone. A record
    file and an archive segment get one warning each, since the heal differs
    (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D7)."""
    segments = [e for e in entries if e.get("reason") == SKIP_BAD_ARCHIVE_SEGMENT]
    rest = [e for e in entries if e.get("reason") != SKIP_BAD_ARCHIVE_SEGMENT]
    # a format-2 entry whose occurrence is a shard line names the identity, one line each: the
    # shard path alone would repeat for every record packed in it
    packed = [
        e
        for e in rest
        if "type" in e and e["path"] != f"{_SUBDIR_BY_TYPE.get(e['type'], '')}/{e.get('id')}.json"
    ]
    files = [e for e in rest if e not in packed]
    for e in packed:
        print(
            f"sidegraph: WARNING {e['type']} {e.get('id')} was left out of the index: "
            f"{e['path']} ({e['reason']}). Run `sidegraph-verify` to list it. Restore it with "
            "git, or fix it by hand.",
            file=sys.stderr,
        )
    if files:
        shown = "; ".join(f"{e['path']} ({e['reason']})" for e in files[:3])
        more = f" and {len(files) - 3} more" if len(files) > 3 else ""
        print(
            f"sidegraph: WARNING {len(files)} store file(s) were left out of the index: "
            f"{shown}{more}. Run `sidegraph-verify` to list them. Restore them with git, or "
            "fix them by hand; a newer Sidegraph version may have written them.",
            file=sys.stderr,
        )
    for e in segments:
        print(f"sidegraph: WARNING {skipped_segment_text(e['path'])}", file=sys.stderr)


_ARCHIVE_ID_FIELDS = {"decision": "id", "domain": "domain_id"}
_ARCHIVE_MODELS: dict[str, type[BaseModel]] = {"decision": Decision, "domain": Domain}


def _archive_line_problem(record_type: object, payload: dict) -> str | None:
    """Why an archive line cannot be indexed, or None. A line of an unrecognized (or
    non-string) ``record_type`` is fine here: it is skipped silently by the callers
    (forward-compat). Otherwise its id field must be present, a string and a safe filename
    stem. Shared with ``bootstrap.catalog`` so both readers skip the same lines."""
    id_field = _ARCHIVE_ID_FIELDS.get(record_type) if isinstance(record_type, str) else None
    if id_field is None:
        return None
    if id_field not in payload:
        return f"missing {id_field}"
    if not is_safe_record_id(payload[id_field]):
        return f"unsafe {id_field} {payload[id_field]!r}"
    return None


def _archive_payload_problem(record_type: object, payload: dict) -> str | None:
    """Why a well-formed archive line's payload cannot become a record, or None: the model
    rejects it, or it cannot be serialised for the index. A line of an unrecognized
    ``record_type`` has nothing to check (it is skipped silently by the callers). Only the
    tolerant read uses it, so that a line the reload would choke on at ``model_validate``
    is skipped with its segment's name known
    (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D4)."""
    model = _ARCHIVE_MODELS.get(record_type) if isinstance(record_type, str) else None
    if model is None:
        return None
    try:
        model.model_validate(payload).model_dump_json()
    except _UNPARSEABLE as e:
        return f"its {record_type} does not validate ({type(e).__name__})"
    return None


def _warn_skipped_archive_line(segment: Path, reason: str) -> None:
    """An archive segment line whose record cannot be indexed: it is skipped and the rest
    of the segment loads (segments are immutable, so it is never rewritten)."""
    print(
        f"sidegraph: WARNING skipping a line of archive segment {segment.name}: {reason}.",
        file=sys.stderr,
    )


def _warn_domain_slug_conflict(slug: str, domain_ids: list[str]) -> None:
    """A slug held by more than one LIVE (proposed|accepted) domain at once — design §6's
    cross-branch race: two branches independently proposed/accepted a domain with the same
    slug; both files merge in cleanly (different ``domain_id``s, no file conflict), so
    nothing at write time ever catches this after the merge. ``find_domain_by_slug``
    still resolves deterministically in the meantime (accepted > proposed, newest first),
    so retrieval never breaks — but the duplicate itself is never auto-resolved (never
    guess which one a human meant to keep); this only surfaces it, same convention as
    ``_warn_hot_archive_mismatch``."""
    print(
        f"sidegraph: WARNING domain slug {slug!r} is held by {len(domain_ids)} live "
        f"domains ({', '.join(domain_ids)}) — likely a cross-branch merge race (design "
        "§6); drop one (sidegraph-ratify --drop <loser-id>), or supersede it under a "
        "different slug.",
        file=sys.stderr,
    )


def _parse_segment_seq(stem: str, date_str: str) -> int | None:
    """The ``<seq>`` component of an archive segment's filename stem, given its date.

    Tolerates both the current ``<date>-<seq>-<hash12>.jsonl`` shape and the original
    bare ``<date>-<seq>.jsonl`` shape (review Minor-4: the hash suffix was added after
    N5 shipped, to fix same-day cross-branch compacts colliding on filename — see
    ``_ARCHIVE_SUBDIR``'s docstring and design §7's amendment note. No released store
    ever wrote the bare shape, but nothing stops a hand-authored/older fixture from
    having one, and the loader must never choke on it). Returns ``None`` for a stem that
    doesn't start with ``<date_str>-`` or whose seq component isn't a plain integer."""
    prefix = f"{date_str}-"
    if not stem.startswith(prefix):
        return None
    rest = stem[len(prefix) :]
    seq_part = rest.split("-", 1)[0]
    return int(seq_part) if seq_part.isdigit() else None


def _hot_file_comparison(
    path: Path, expected_payload: dict, kind: str
) -> Literal["match", "extra-fields", "different-values"] | None:
    """Read and classify the current hot file once; ``None`` means it is absent. ``kind``
    (``decision`` or ``domain``) selects the legacy defaults a hot file may lack."""
    if not path.is_file():
        return None
    difference = hot_archive_difference(
        json.loads(path.read_text(encoding="utf-8")), expected_payload, LEGACY_DEFAULTS.get(kind)
    )
    return "match" if difference is None else difference


def _canonical_stat_key(rel: str) -> tuple[str, str] | None:
    """The ``canonical_stat`` key of a store-relative path the inventory stat-ed: ``(subdir,
    stem)``, and ``("shards", <lower-cased file name>)`` for a shard file (its case variants
    must not look like separate files to a case-insensitive filesystem). ``None`` for the format
    marker, which the requirement check tracks instead.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§7.3)"""
    subdir, _, name = rel.partition("/")
    if not name:
        return None
    if subdir == SHARDS_SUBDIR:
        return (subdir, name.lower())
    return (subdir, Path(name).stem)


_SKIP_ID_FIELDS = {"decision": "id", "fact": "id", "entity": "entity_id", "domain": "domain_id"}


def _file_skip_reason(occ: Occurrence) -> str:
    """The skip-list reason of an unreadable per-record file, in the words a format-1 reload
    gives it: the filename or not-a-file reason, the identity problem of a parsed body, else
    ``parse-error``.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.3)"""
    if occ.error is not None and occ.error in (
        SKIP_UNSAFE_FILENAME,
        NOT_A_FILE_REASON,
        store_format.SYMLINK_REASON,
    ):
        return occ.error
    id_field = _SKIP_ID_FIELDS.get(occ.record_type or "")
    if occ.parseable and id_field is not None and occ.record_id is not None:
        problem = _record_identity_problem(occ.raw, id_field, occ.record_id)
        if problem is not None:
            return problem
    return SKIP_PARSE_ERROR


def _offending_occurrence(occs: list[Occurrence], reason: str) -> Occurrence:
    """The occurrence a quarantined identity's skip entry points at: the first file or shard
    line in a conflict region, unreadable, or (for two differing shard bodies) the first shard
    line, whichever ``reason`` names; the first file or shard line when none matches.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.3 rule 1)"""
    packed = [o for o in occs if o.kind in ("file", "shard")]
    if reason == "conflict":
        pick = [o for o in packed if o.in_conflict]
    elif reason == "unreadable":
        pick = [o for o in packed if not o.readable]
    else:
        pick = [o for o in packed if o.kind == "shard"]
    return (pick or packed)[0]


def _hot_file_skipped_by_reload(path: Path, id_field: str, listed: frozenset[str]) -> bool:
    """True when ``path`` exists and the reload left it out of the index: its path is in the
    skip list (``listed``, as ``<subdir>/<name>``), or it parses and fails the record identity
    rule. Such a file is not a second copy of the archived record, so the compact leftover
    comparison ignores it (design D3). A file that is neither listed nor parseable is not
    decided here: the comparison reports it as it always did.
    see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D6"""
    if not path.is_file():
        return False
    if f"{path.parent.name}/{path.name}" in listed:
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return False
    return _record_identity_problem(data, id_field, path.stem) is not None


class CompactedRecord(BaseModel):
    """One line of ``sidegraph-compact``'s report / ``--dry-run`` listing — see
    :meth:`Store.compact`."""

    ulid: str
    kind: Literal["decision", "domain"]
    status: str
    title: str


class CompactReport(BaseModel):
    """Result of :meth:`Store.compact` (design §7) — mirrors the report-object convention
    other feature modules use (e.g. ``sync.py``'s ``RebindOutcome``)."""

    #: The new segment's path relative to the store root (e.g.
    #: ``"archive/2026-07-08-1-a1b2c3d4e5f6.jsonl"`` — ``<date>-<seq>-<hash12>``), or
    #: ``None`` when no NEW segment was written (nothing selected, or ``dry_run=True``).
    segment_path: str | None = None
    decisions_compacted: int = 0
    domains_compacted: int = 0
    #: TERMINAL decisions excluded because ``--older-than`` was given and either the
    #: decision hasn't been terminal long enough, or (defensive) its ``valid_to`` is
    #: unexpectedly unset. Decisions only — see ``domains_excluded_age_unknown`` below for
    #: the separate domain count (review Minor-7: the two have different root causes and
    #: read confusingly merged into one number — "too recent" vs. "no timestamp exists at
    #: all to check").
    skipped_age_filtered: int = 0
    #: TERMINAL domains excluded because ``--older-than`` was given. Always every eligible
    #: domain, unconditionally: unlike a decision's ``valid_to``, nothing on ``Domain``
    #: records when it entered a terminal status, so there is no age to even evaluate.
    domains_excluded_age_unknown: int = 0
    #: Hot files removed because they duplicated a record ALREADY in an existing archive
    #: segment (crash-window debris from a prior compact that wrote its segment but was
    #: interrupted before removing the hot file) — no new segment was written for these.
    cleaned_up_hot_files: int = 0
    #: Distinct compared hot decision/domain files retained because the archived payload does
    #: not fully represent them. Includes fresh candidates and archived leftovers.
    kept_hot_files: int = 0
    items: list[CompactedRecord] = Field(default_factory=list)
    dry_run: bool = False

    @property
    def total_compacted(self) -> int:
        return self.decisions_compacted + self.domains_compacted


def _ratifier_identity(actor: str | None = None) -> str | None:
    """Best-effort `git config user.name` for the ratifier stamp (design D4), extended
    for auto-ratification (design D2/T17) with an explicit override.

    An explicit, non-blank ``actor`` — the auto-ratify stamp, ``"auto:<policy>"``
    (design D2) — wins outright: no git lookup, returned as-is. ``actor`` that is blank
    or whitespace-only is treated exactly like an absent one and falls through to the
    git lookup below, never stored verbatim: the caller can never chain an empty or
    whitespace string into a trust field, extending this function's existing principle
    (a wrong identity is worse than an absent one) to a caller-supplied value as well as
    a failed git lookup.

    None on ANY failure — no git, no configured name, sandboxed env, or a blank actor
    with no git identity behind it either. The stamp never guesses (the anchors'
    never-guess stance, applied to identity): a wrong or blank name in a trust field is
    worse than an absent one. Module-level so tests monkeypatch it.
    """
    if actor is not None and actor.strip():
        return actor
    return git_user_name()


def git_user_name() -> str | None:
    """Read the configured Git user name for attribution, returning None if unavailable.

    See design/superpowers/specs/2026-11-17-portal-design.md (D7).
    """
    import subprocess

    try:
        out = run_git(
            ["config", "user.name"],
            None,
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",  # never attribute a record to a misdecoded name
            timeout=5,
        )
        name = out.stdout.strip()
        return name or None
    except Exception:
        return None


# What a ratifier stamp starts with when an agent passed the verdict on through the MCP
# ``ratify`` tool; a person at the CLI stamps the bare name, a policy ``auto:<policy>``.
_RELAYED_STAMP = "agent-relayed"


def _relayed_stamp(name: str | None) -> str:
    """The stamp for a verdict an agent relayed: ``agent-relayed:<name>``, or
    ``agent-relayed`` alone when no name resolved. That an agent relayed it is known
    either way, so it is recorded; the name is never guessed.
    see design/superpowers/specs/2026-11-12-ratification-needs-a-human-verdict-design.md (D7)
    """
    return f"{_RELAYED_STAMP}:{name}" if name and name.strip() else _RELAYED_STAMP


def _refuse_relayed_actor(actor: str | None, relayed: bool) -> None:
    """A relayed verdict and an explicit actor are two different paths: refuse both
    together, before anything is written."""
    if relayed and actor is not None and actor.strip():
        raise ValueError("relayed and an explicit actor are exclusive")


def _descriptor_name_and_path(e: Entity) -> tuple[str, str | None]:
    if e.descriptor is not None:
        return e.descriptor.name, e.descriptor.file_path
    return e.canonical_name, None


def _identity_name(e: Entity) -> str:
    """The canonical name an entity is matched under: its descriptor name, a path suffix of its
    own file folded to the basename (``schema.file_anchor_name``)."""
    name, file_path = _descriptor_name_and_path(e)
    return canonicalize(file_anchor_name(name, file_path))


def _lookup_preference(e: Entity) -> tuple[bool, str]:
    """Which of several entities sharing one identity a lookup returns: a name already in the
    basename form first (``store.py`` over an older ``src/sidegraph/store.py`` twin), then the
    lowest ``entity_id`` (design D4 of the entity-identity spec).
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D2)"""
    name, file_path = _descriptor_name_and_path(e)
    return (file_anchor_name(name, file_path) != name, e.entity_id)


_BINDING_STATUS_RANK = {"live": 0, "degraded": 1, "orphaned": 2}


def _twin_key(e: Entity) -> tuple[str, str, str]:
    """What makes two entities twins: equal kind and descriptor (as the index holds it), or
    equal kind and ``canonical_name`` when there is no descriptor.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.4)"""
    if e.descriptor is not None:
        return (e.kind.value, "descriptor", e.descriptor.model_dump_json())
    return (e.kind.value, "name", e.canonical_name)


def _choose_path_carrier(candidates: Sequence[Entity]) -> Entity | None:
    """Choose the sole path-bearing descriptor identity, preserving ambiguity by file."""
    carriers = [
        e for e in candidates if e.descriptor is not None and e.descriptor.file_path is not None
    ]
    if len({e.descriptor.file_path for e in carriers if e.descriptor}) != 1:
        return None
    return min(carriers, key=_lookup_preference) if carriers else None


def _choose_pathless(candidates: Sequence[Entity]) -> Entity | None:
    """Apply path-carrying adoption, then the original exact-None-path fallback."""
    adopted = _choose_path_carrier(candidates)
    if adopted is not None:
        return adopted
    exact = [e for e in candidates if (e.descriptor.file_path if e.descriptor else None) is None]
    return min(exact, key=_lookup_preference) if exact else None


class DescriptorLookup:
    """One operation's lazy, parsed view of entity descriptor identities.

    Construction is cheap; the first lookup or concrete-entity access reads and parses rows
    once. The holder is intentionally short-lived and never retained by ``Store``.
    """

    def __init__(self, store: Store):
        self._store = store
        self._entities: tuple[Entity, ...] | None = None
        self._concrete_entities: tuple[Entity, ...] | None = None
        self._exact: dict[tuple[str, str | None], list[Entity]] = {}
        self._pathless: dict[str, list[Entity]] = {}

    def _read_entities(self) -> tuple[Entity, ...]:
        """Materialization seam: fetch and parse the entity table once for this holder."""
        with self._store._lock:
            rows = self._store._conn.execute("SELECT data FROM entities").fetchall()
        return tuple(Entity.model_validate_json(row["data"]) for row in rows)

    def _materialize(self) -> tuple[Entity, ...]:
        if self._entities is None:
            entities = self._read_entities()
            self._entities = entities
            for entity in entities:
                _name, file_path = _descriptor_name_and_path(entity)
                identity = _identity_name(entity)
                self._exact.setdefault((identity, file_path), []).append(entity)
                self._pathless.setdefault(identity, []).append(entity)
            self._concrete_entities = tuple(
                entity
                for entity in entities
                if entity.kind == EntityKind.CONCRETE and entity.descriptor is not None
            )
        return self._entities

    @property
    def concrete_entities(self) -> tuple[Entity, ...]:
        """Concrete entities with descriptors in the store's current row order."""
        self._materialize()
        assert self._concrete_entities is not None
        return self._concrete_entities

    def resolve_descriptor(self, name: str, file_path: str | None) -> Entity | None:
        """Resolve with Store's exact-path and pathless ambiguity rules."""
        self._materialize()
        if file_path:
            target = canonicalize(file_anchor_name(name, file_path))
            matches = self._exact.get((target, file_path), ())
            return min(matches, key=_lookup_preference) if matches else None

        keys = {canonicalize(name)}
        stripped = name.strip()
        if "/" in stripped:
            keys.add(canonicalize(stripped.rsplit("/", 1)[-1]))
        candidates_by_id: dict[str, Entity] = {}
        for key in keys:
            for entity in self._pathless.get(key, ()):
                candidates_by_id.setdefault(entity.entity_id, entity)
        candidates = [
            entity
            for entity in candidates_by_id.values()
            if canonicalize(file_anchor_name(name, _descriptor_name_and_path(entity)[1]))
            == _identity_name(entity)
        ]
        return _choose_pathless(candidates)


def _single_pending_revisions(rows: Sequence[Any]) -> set[str]:
    """Ids of the ``proposed`` rows (same-slug group) that are the ONE pending revision of an
    ``accepted`` holder in the group: such a revision reuses its holder's slug on purpose and is
    no conflict with it. Two revisions of one holder, or a revision of a non-accepted holder,
    are rivals and stay in the conflict."""
    accepted = {r["domain_id"] for r in rows if r["status"] == DomainStatus.ACCEPTED.value}
    by_holder: dict[str, list[str]] = {}
    for r in rows:
        if r["status"] == DomainStatus.PROPOSED.value and r["supersedes"] in accepted:
            by_holder.setdefault(r["supersedes"], []).append(r["domain_id"])
    return {ids[0] for ids in by_holder.values() if len(ids) == 1}


def live_slug_conflicts(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Slugs held by MORE than one live (``proposed``/``accepted``) domain, from rows carrying
    ``domain_id``, ``slug``, ``status`` and ``supersedes``. The one pending revision of an
    accepted holder is no rival (:func:`_single_pending_revisions`); superseded and dropped
    domains free their slug. ``Store.domain_slug_conflicts`` (over the index, for sync) and
    doctor's ``domain-slug-conflict`` (over the canonical files) both use this definition.

    Returns ``{"slug", "domain_ids"}`` dicts, sorted by slug, ids sorted (ULID, so creation
    order)."""
    live = (DomainStatus.PROPOSED.value, DomainStatus.ACCEPTED.value)
    by_slug: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        if row["status"] in live:
            by_slug.setdefault(row["slug"], []).append(row)
    out: list[dict] = []
    for slug, group in sorted(by_slug.items()):
        exempt = _single_pending_revisions(group)
        ids = [r["domain_id"] for r in group if r["domain_id"] not in exempt]
        if len(ids) > 1:
            out.append({"slug": slug, "domain_ids": sorted(ids)})
    return out


class SupersessionConflictError(ValueError):
    """A write refused a successor or a ratification. The message names record ids and
    the next step, and callers can map the structured reason without parsing it.
    See design/superpowers/specs/2026-11-17-portal-design.md (D7).
    """

    def __init__(
        self,
        message: str,
        *,
        reason: Literal[
            "not_current", "pending_successor", "pending_proposal", "evidence_conflict"
        ],
        head: str | None = None,
        pending: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.head = head
        self.pending = pending


class UnknownSupportError(ValueError):
    """``Store.add_fact`` refused: these ``supports`` positions name no decision. Raised before
    the fact is written; the message names positions only, never a caller-supplied id.
    # see design/superpowers/specs/2026-11-07-capture-unknown-supports-refusal-design.md D1
    """

    def __init__(self, positions: Sequence[int]) -> None:
        self.positions = tuple(positions)
        super().__init__(
            "supports references an unknown decision at position(s) "
            + ", ".join(str(p) for p in self.positions)
        )


FILE_BOUND_ORPHAN = "file-not-in-graph"
"""The reason a retirement's ``orphan_reason`` gives for an orphaned anchor whose existing file
the graph does not index: retrieval serves it now as ``[file-bound]`` for that exact file
(the same word ``anchoring.orphan_reason`` uses)."""


class RetireRefusedError(ValueError):
    """``Store.retire`` refused: the message names only record ids, statuses and the next step,
    so a host may show it as is."""


class _LexicalReserveError(Exception):
    """Roll back optional cache installation when ordinary writes need the remaining pages."""


class StoreBusyError(sqlite3.OperationalError):
    """The outermost mutation could not reserve SQLite before running its body."""


def canonical_digest(
    store_dir: Path,
) -> tuple[str, dict[tuple[str, str], tuple[int, int]]]:
    """sha256 over sorted (relpath, size, mtime_ns) of every canonical record file, plus
    the format marker — cheap enough to run on every open (hundreds/thousands of small
    JSONs). The marker is included like any other committed file. Layout creation
    writes it once; an explicit requirement raise rewrites it, changing this digest.

    Also covers every ``shards/*.shard`` file (packed-store spec §7.3), and
    ``archive/*.jsonl`` segments (design §7): a segment is write-once and
    never rewritten in place, but it is still new committed content the first time it
    shows up (freshly compacted locally, or absorbed from a teammate's branch via git
    pull) — without it here, a reopen after either would keep serving the stale index
    (missing the archived records / still showing their now-removed hot files) until
    something else happened to bust the digest.

    Returns ``(digest, stats)`` where ``stats`` maps every walked file's
    ``(subdir, stem)`` — every ``_CANONICAL_SUBDIRS`` entry plus ``archive/*.jsonl``
    segments, NOT the format marker (tracked by the requirement check and this digest
    rather than a ``canonical_stat`` row) — to its ``(size, mtime_ns)``,
    accumulated in this SAME walk (digest-integrity design, Task 3): the walk already
    stats every file for the digest itself, so this is free. ``_touch_digest`` compares
    ``stats`` against ``canonical_stat`` before stamping."""
    entries: list[str] = []
    stats: dict[tuple[str, str], tuple[int, int]] = {}
    marker = store_dir / _FORMAT_MARKER_NAME
    if marker.is_file():
        st = marker.stat()
        entries.append(f"{_FORMAT_MARKER_NAME}\0{st.st_size}\0{st.st_mtime_ns}")
    entries.append(f"identity-rule\0{_IDENTITY_RULE}")
    for sub in _CANONICAL_SUBDIRS:
        d = store_dir / sub
        if not d.is_dir():
            continue
        for f in d.iterdir():
            # By name, as the rebuild's ``*.json`` glob matches: a file named exactly ``.json``
            # has no suffix, and skipping it left a row the digest never saw.
            if not f.name.endswith(".json"):
                continue
            st = stat_entry(f)
            entries.append(f"{sub}/{f.name}\0{st.st_size}\0{st.st_mtime_ns}")
            stats[(sub, f.stem)] = (st.st_size, st.st_mtime_ns)
    archive_dir = store_dir / _ARCHIVE_SUBDIR
    if archive_dir.is_dir():
        for f in archive_dir.iterdir():
            if not f.name.endswith(".jsonl"):
                continue
            st = stat_entry(f)
            entries.append(f"{_ARCHIVE_SUBDIR}/{f.name}\0{st.st_size}\0{st.st_mtime_ns}")
            stats[(_ARCHIVE_SUBDIR, f.stem)] = (st.st_size, st.st_mtime_ns)
    # Every shard file, whatever its name or case (a stray or a case variant is read too),
    # listed as the inventory lists it; a store with no ``shards/`` adds nothing.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§7.3)
    found = list_shard_files(store_dir / SHARDS_SUBDIR, None)
    for f in sorted([*found.buckets.values(), *found.strays], key=lambda p: p.name):
        st = stat_entry(f)
        entries.append(f"{SHARDS_SUBDIR}/{f.name}\0{st.st_size}\0{st.st_mtime_ns}")
        stats[(SHARDS_SUBDIR, f.name.lower())] = (st.st_size, st.st_mtime_ns)
    entries.sort()
    h = hashlib.sha256()
    for e in entries:
        h.update(e.encode())
        h.update(b"\n")
    return h.hexdigest(), stats


def index_freshness(
    stored_digest: str | None, current_digest: str, stamped: str | None, expected: str
) -> Literal["fresh", "reload", "refuse"]:
    """What ``Store`` does at open with an index: ``reload`` it when its digest is missing or
    differs; else, when its ``schema_version`` stamp is not the expected one, ``reload`` for a
    stamp this code knows how to re-stamp and ``refuse`` for any other; ``fresh`` otherwise. One
    function, so ``sidegraph-migrate`` can decide on a copy of the index whether the open
    would refuse.
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D6)"""
    if stored_digest is None or stored_digest != current_digest:
        return "reload"
    if stamped == expected:
        return "fresh"
    if (
        stamped in _RELOADABLE_SCHEMA_VERSIONS
        or stamped in INDEX_STAMPS
        or stamped == FORMAT2_INDEX_STAMP
    ):
        return "reload"
    return "refuse"


def unknown_stamp_message(stamped: str | None, expected: str) -> str:
    return (
        f"store schema_version {stamped!r} != code {expected!r}; "
        "migration tooling is deferred — use a fresh store"
    )


_SUPPORT_CANDIDATE_SQL = "SELECT data FROM facts WHERE status IN (?, ?)"
"""The one query behind both support reads, so they can never filter differently."""


class Store:
    """Thin persistence layer that owns the invariants. Use as a context manager.

    ``Store(path)`` accepts a directory (canonical layout; created if missing — the
    convention, default ``.sidegraph``). A legacy single-file store (a bare ``*.db`` path, or a
    directory containing ``decisions.db``) is refused, never migrated (``_refuse_legacy_store``).
    ``creating=True`` explicitly declares new-store initialization when a Git probe times
    out. Ordinary opens refuse an unresolved timeout instead of replacing Git's marker.
    ``existing_only=True`` requires a recognized store and skips canonical housekeeping.
    See design/superpowers/specs/2026-11-17-portal-design.md (D1–D2, T-A8).
    """

    def __init__(
        self,
        path: str | Path = ".sidegraph",
        *,
        busy_timeout_seconds: float | None = None,
        stop_waiting_after_busy: bool = False,
        creating: bool = False,
        existing_only: bool = False,
        _allow_unmigrated_shards: bool = False,
    ) -> None:
        # ``_allow_unmigrated_shards`` is private to ``sidegraph.migrate``: it opens the one
        # shape every other opener refuses, a marker below major 2 (or none) beside
        # ``shards/*.shard``, and never refuses or backfills a marker. see
        # design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.1)
        raw = Path(path)
        self._allow_unmigrated_shards = _allow_unmigrated_shards
        self._creating = creating
        self._lock = threading.RLock()
        # domain id -> predecessors whose split its latest accept created or grew (see
        # ``domain_splits.split_added_by``); read once by ratify's activation note.
        self._split_added: dict[str, list[str]] = {}
        # Depth counter for `_mutation` (design D1/D2): only the OUTERMOST `_mutation` scope
        # commits or rolls back -- see that method's docstring. Lives beside `_lock` since
        # the two are set up together and only ever mutate together.
        self._mutation_depth = 0
        self._cache_restore: int | None = None
        self._savepoint_seq = 0
        # Twin map of ``bindings_for_entity_group``: entity id -> its group (lookup preference
        # first), built from one entities scan and valid for the ``PRAGMA data_version`` read
        # before that scan. ``_twin_group_hook`` is a test seam called at four points of a
        # group query. see design/superpowers/specs/2026-10-20-packed-store-format-design.md
        # (§6.4)
        self._twin_map: dict[str, tuple[str, ...]] | None = None
        self._twin_map_version: int | None = None
        self._twin_group_hook: Callable[[str], None] | None = None
        self._requirement: str | None = None
        self._major = 1
        self._marker_signature: _MarkerSignature | None = None
        self.path = raw
        # Per-handle policy is set before the legacy refusal or the canonical index open.
        # None preserves sqlite3's ordinary five-second connection default.
        self._busy_timeout_seconds = busy_timeout_seconds
        # A hook opens with a short wait and sets this: the first writer reservation that stays
        # refused for that wait switches the handle to no wait, so a run with several writes
        # (SessionStart makes five) waits for a held lock once, not once per write.
        self._stop_waiting_after_busy = stop_waiting_after_busy

        # A dangling link is not a directory and would skip the gate below.
        store_layout.refuse_outside_store_link(raw)
        root_identity = _store_root_identity(raw) if existing_only else None
        if raw.is_dir():
            refuse_symlinked_internals(raw)
            # Refuse before the legacy refusal, directory creation or debris cleanup.
            try:
                self._check_requirement(force=True)
            except StoreRequirementError as error:
                if (
                    existing_only
                    and error.kind == "malformed"
                    and not os.path.lexists(raw / _FORMAT_MARKER_NAME)
                    and has_shard_files(raw)
                ):
                    diagnostic = store_layout.unmigrated_shards_error(raw)
                    raise StoreRequirementError(str(diagnostic), kind="layout") from error
                raise

        self._refuse_interrupted_migration(raw)

        if raw.is_file():
            self._reject_file_inside_a_store(raw)
            try:
                self._refuse_legacy_store(raw)
            except sqlite3.DatabaseError as error:
                if not existing_only:
                    raise
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw) from error

        index = raw / "index.db"
        index_path = str(index)
        index_exists = False
        if existing_only:
            found = _has_existing_store(raw)
            if not found or root_identity is None or root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw)
        legacy = raw / "decisions.db"
        if legacy.is_file():
            self._refuse_legacy_store(legacy)

        if existing_only:
            marker = raw / _FORMAT_MARKER_NAME
            if not os.path.lexists(marker):
                checkout_window.await_marker(raw)
            self._check_requirement()
            if root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw)
            if self._marker_signature is None or self._marker_signature[0] is None:
                raise StoreRequirementError(f"format marker missing at {marker}", kind="layout")
            # Preserve the durability guarantee for later record writes through this handle.
            maintenance.fsync_dir(raw.parent, full=False)
            maintenance.fsync_dir(raw, full=False)
            index_exists = index.is_file()
            if index_exists:
                index_path = index.absolute().as_uri() + "?mode=rw"
            if root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw)
        else:
            self._ensure_canonical_subdirs()
            self._sweep_stale_tmp_files()
            self._ensure_format_marker()
            self._ensure_stamping_marker()
            self._ensure_gitignore()
        try:
            if busy_timeout_seconds is not None:
                self._conn = sqlite3.connect(
                    index_path,
                    timeout=busy_timeout_seconds,
                    check_same_thread=False,
                    uri=index_exists,
                )
            else:
                self._conn = sqlite3.connect(index_path, check_same_thread=False, uri=index_exists)
        except sqlite3.OperationalError as exc:
            if existing_only and root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw) from exc
            raise
        try:
            if existing_only and root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw)
            # First, before any write: a journal-mode change after the schema/freshness writes
            # would let those transactions create and delete the journal once per open. A
            # database another tool holds in WAL cannot switch (locked); stay in its mode.
            # Best effort, so a handle with a short wait (a hook) does not spend it here: a
            # refusal costs that connection one create-and-delete of the journal, a wait costs
            # the hook a lock wait for nothing.
            with contextlib.suppress(sqlite3.OperationalError):
                if busy_timeout_seconds is not None:
                    self._conn.execute("PRAGMA busy_timeout = 0")
                try:
                    self._conn.execute(INDEX_JOURNAL_PRAGMA)
                finally:
                    if busy_timeout_seconds is not None:
                        self._conn.execute(
                            f"PRAGMA busy_timeout = {int(busy_timeout_seconds * 1000)}"
                        )
            self._lexical_index_identity = _store_root_identity(index)
            self._lexical_read_only = False
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(_SCHEMA_SQL)
            if not existing_only:
                self._migrate_retrieval_events_agent()
            self._refresh_freshness()
            self._warn_skipped_files()
            self._delivery_available: bool | None = None
            self._delivery_write(delivery_ledger.create_schema, initialize=True)
            if existing_only and root_identity != _store_root_identity(raw):
                raise FileNotFoundError(errno.ENOENT, _STORE_MOVED_OR_MISSING, raw)
        except BaseException:
            self._conn.close()
            raise

    def _give_up_after_lock_refusal(self, failure: BaseException) -> None:
        """With ``stop_waiting_after_busy``, switch the handle to no wait after an outermost
        mutation that a held lock refused, whether at the reservation or at the commit (a reader
        blocks a commit while the reservation is granted). A refusal that did not wait (the
        optional no-wait evidence writes set the connection timeout to 0) leaves the policy alone.
        """
        if not self._stop_waiting_after_busy or not isinstance(failure, sqlite3.OperationalError):
            return
        code = getattr(failure, "sqlite_errorcode", 0)
        if not isinstance(code, int) or code & 0xFF not in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            return
        if self._conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0:
            self._give_up_waiting()

    def _give_up_waiting(self) -> None:
        """Make every later lock wait on this handle immediate, the rebuild's included. Called by
        ``_give_up_after_lock_refusal`` when ``stop_waiting_after_busy`` is set and a lock stayed
        refused for the handle's wait.
        see design/superpowers/specs/2026-11-05-hook-wait-and-digest-recheck.md (D1)"""
        with self._lock:
            self._busy_timeout_seconds = 0.0
            self._conn.execute("PRAGMA busy_timeout = 0")

    def _delivery_write(
        self,
        work: Callable[[sqlite3.Connection], None],
        *,
        initialize: bool = False,
    ) -> bool:
        """Optional derived evidence gets its own nonblocking outer mutation only."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._conn.in_transaction:
                return False
            with delivery_ledger.no_wait(self._conn):
                if initialize:
                    if delivery_ledger.available(self._conn):
                        self._delivery_available = True
                        return True
                elif self._delivery_available is False:
                    return False
                elif self._delivery_available is not True and not delivery_ledger.available(
                    self._conn
                ):
                    self._delivery_available = False
                    return False
                with self._mutation():
                    work(self._conn)
            self._delivery_available = True
            return True
        except Exception:
            # Optional schema/counters must never change core open or retrieval behavior.
            return False
        finally:
            self._lock.release()

    def record_drift_check(self, check: DriftCheck, *, clear_cached_advisory: bool = True) -> bool:
        """Publish immutable auxiliary evidence and remove only its cached advisory.

        The caller checks revision/scope under its enclosing mutation. Files stay outside
        the shared index digest: old writers cannot discard them or reset binding state.
        Returns whether an existing cache was changed; no full Git scan runs here.
        """
        check = DriftCheck.model_validate(check.model_dump())
        with self._mutation():
            refuse_symlinked_internals(self.path)
            path = _record_file(self.path, store_layout.VERIFICATIONS_SUBDIR, check.id)
            _mkdir_durable(path.parent)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
            try:
                _write_synced_tmp(tmp, check.model_dump_json(indent=2) + "\n")
                os.link(tmp, path)  # exclusive whole-file publication, never replace history
            finally:
                tmp.unlink(missing_ok=True)
            maintenance.fsync_dir(path.parent, full=False)
            raw = self.get_meta(store_layout.DRIFT_CACHE_KEY)
            try:
                payload = json.loads(raw) if raw is not None else None
            except (ValueError, RecursionError):
                return False
            if not isinstance(payload, dict):
                return False
            groups = payload.get("by_commit")
            if not isinstance(groups, dict) or not all(
                isinstance(key, str)
                and isinstance(ids, list)
                and all(isinstance(rid, str) for rid in ids)
                for key, ids in groups.items()
            ):
                return False
            listed = any(check.decision_id in ids for ids in groups.values())
            stamped = store_layout.parse_stamp(payload.get("first_seen_since")) is not None
            if not clear_cached_advisory:
                # The advisory stays for the next refresh to judge, and so does the stamp: the
                # record may still be drifted. A listed id is marked: if that refresh clears it,
                # the check ended the episode, so it leaves no tombstone and a re-drift is new
                # (the refresh consumes the mark either way). An id no longer listed has only a
                # tombstone, which the check ends here, as a clearing check would.
                if not stamped:
                    return False
                rewrite = False
                checked = payload.get("first_seen_checked", [])
                if listed and isinstance(checked, list) and check.decision_id not in checked:
                    payload["first_seen_checked"] = sorted(
                        {rid for rid in checked if isinstance(rid, str)} | {check.decision_id}
                    )
                    rewrite = True
                absent = payload.get("first_seen_absent")
                if isinstance(absent, dict) and check.decision_id in absent:
                    del absent[check.decision_id]
                    rewrite = True
                if rewrite:
                    self._conn.execute(
                        "INSERT INTO meta(key,value) VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (store_layout.DRIFT_CACHE_KEY, json.dumps(payload)),
                    )
                return False
            changed = listed
            # A check ends the record's drift episode: its first-seen stamp, tombstone and
            # mark go too, so a later re-drift is new. A cache without stamps keeps today's
            # path.
            pruned = False
            if stamped:
                for stamp_key in ("first_seen", "first_seen_absent"):
                    stamps = payload.get(stamp_key)
                    if isinstance(stamps, dict) and check.decision_id in stamps:
                        del stamps[check.decision_id]
                        pruned = True
                marks = payload.get("first_seen_checked")
                if isinstance(marks, list) and check.decision_id in marks:
                    payload["first_seen_checked"] = [m for m in marks if m != check.decision_id]
                    pruned = True
            if changed or pruned:
                payload["by_commit"] = {
                    key: [rid for rid in ids if rid != check.decision_id]
                    for key, ids in groups.items()
                }
                self._conn.execute(
                    "INSERT INTO meta(key,value) VALUES (?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (store_layout.DRIFT_CACHE_KEY, json.dumps(payload)),
                )
            return changed

    def record_delivery(self, delivery: delivery_ledger.Delivery) -> bool:
        """Append one observed answer, or leave new coverage unavailable without waiting."""
        return self._delivery_write(lambda conn: delivery_ledger.append(conn, delivery))

    def _migrate_retrieval_events_agent(self) -> None:
        """Add ``retrieval_events.agent`` to an index that predates it. Never fails the open.

        A fresh index gets the column from ``CREATE TABLE``; this reaches the ones built
        before it. The check is a read, so an up-to-date index pays no write lock. Two hook
        processes can both see the column missing and both ALTER: the loser's "duplicate
        column name" means the column is there, which is success. Any other failure (a locked
        or read-only index) is swallowed too: the column is a convenience for per-agent touch
        counts, and the next open retries.
        see design/superpowers/specs/2026-10-01-per-agent-hook-state-design.md (D3)
        """
        try:
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(retrieval_events)")}
            if "agent" not in columns:
                self._conn.execute("ALTER TABLE retrieval_events ADD COLUMN agent TEXT")
        except sqlite3.OperationalError:
            pass

    # -- canonical layout ----------------------------------------------------

    @staticmethod
    def _refuse_interrupted_migration(raw: Path) -> None:
        """Refuse a path whose Sidegraph 0.23.x migration did not finish: its sentinel names
        the staging directory that holds the records. Read-only; never cleans anything up."""
        sentinel = store_layout.interrupted_migration_sentinel(raw)
        if sentinel is None:
            return
        try:
            info = json.loads(sentinel.read_text(encoding="utf-8"))
            staging, backup = str(info["staging"]), str(info["backup"])
        except (OSError, ValueError, KeyError, TypeError):
            staging = backup = "(unreadable sentinel)"
        raise InterruptedMigrationError(
            f"an earlier migration of {raw} was interrupted (sentinel {sentinel}): the staged "
            f"export is at {staging} and the original is at {backup}. Finish the migration "
            "with Sidegraph 0.23.x, then upgrade."
        )

    @staticmethod
    def _refuse_legacy_store(legacy_file: Path) -> None:
        """Refuse a pre-0.1.0 single-file SQLite store, touching nothing. The stamp is cosmetic:
        one query on an immutable read-only connection (no sidecar files, no lock wait); any
        failure reports it as unknown."""
        stamped: str = "unknown"
        try:
            with legacy_file.open("rb") as fh:
                is_sqlite = fh.read(16) == b"SQLite format 3\x00"
        except OSError:
            is_sqlite = True  # unreadable: the refusal below still names the path
        if not is_sqlite:
            # Not a legacy store at all: keep the generic "file is not a database" error, so
            # the remedy "migrate with 0.23.x" is only ever offered for a real SQLite file.
            raise sqlite3.DatabaseError(f"{legacy_file}: file is not a database")
        try:
            conn = sqlite3.connect(
                f"{legacy_file.absolute().as_uri()}?mode=ro&immutable=1", uri=True, timeout=0
            )
            try:
                row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            finally:
                conn.close()
            if row:
                stamped = str(row[0])
        except sqlite3.Error:
            pass
        raise LegacyStoreError(
            f"{legacy_file} is a legacy single-file store (schema_version {stamped}). This "
            "store predates Sidegraph 0.1.0; open it once with Sidegraph 0.23.x to migrate "
            "it, then upgrade."
        )

    def _reject_file_inside_a_store(self, target: Path) -> None:
        """A file sitting inside a canonical store is an artifact OF that store — never a
        legacy single-file store.

        ``index.db`` is the obvious-looking "the database" file, so opening it instead of the
        store directory is an easy mistake. It used to be diagnosed as a legacy
        store, with a mismatch reported between two identical strings while advising the
        operator to discard a perfectly healthy store. Fail here instead,
        naming what to open.

        Detection is the format marker, not the filename: any artifact next to a valid marker
        is inside a store, whatever it is called.
        """
        marker = target.parent / _FORMAT_MARKER_NAME
        if not marker.is_file():
            return
        try:
            text = marker.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return  # unreadable marker: fall through, the ordinary paths will complain
        if not text.startswith(_FORMAT_MARKER_PREFIX):
            return
        raise ValueError(
            f"{target} is a file inside the sidegraph store at {target.parent} — open the "
            f"store DIRECTORY, not a file within it (e.g. Store({str(target.parent)!r})). "
            "Nothing is wrong with the store itself."
        )

    def _ensure_canonical_subdirs(self) -> None:
        for sub in _CANONICAL_SUBDIRS:
            _mkdir_durable(self.path / sub)
        # ``_mkdir_durable`` assumes a directory that already exists was made durable, which
        # a failed parent fsync or a paused concurrent creator can falsify. Flush the store's
        # own entry and its subdirectories' entries once per open, existing or not, so a
        # later write never rests on an unflushed directory; a failure raises.
        maintenance.fsync_dir(self.path.parent, full=False)
        maintenance.fsync_dir(self.path, full=False)

    def _unlink_if_stale(self, path: Path) -> None:
        """Remove ``path`` only if it is older than ``_TMP_DEBRIS_MIN_AGE_SECONDS`` (design
        D4) — the age gate that keeps the sweep below from ever seeing a live in-flight tmp
        buffer as a candidate for removal in the first place; see
        ``_sweep_stale_tmp_files``. Tolerates ``FileNotFoundError`` from ``stat`` the same
        TOCTOU way ``missing_ok=True`` already tolerates it on the unlink below: the file
        can vanish between the caller's glob and this stat (another opener's sweep, or its
        own writer's ``os.replace`` finally landing) — already gone is just as harmless as
        never having found it there."""
        try:
            st = stat_entry(path)
        except FileNotFoundError:
            return  # already gone -- another opener's sweep, or its os.replace consumed it
        if not is_regular_file(st):
            return  # a directory named ``*.tmp`` is not our debris, and ``unlink`` would raise
        age = time.time() - st.st_mtime
        if age > _TMP_DEBRIS_MIN_AGE_SECONDS:
            path.unlink(missing_ok=True)

    def _sweep_stale_tmp_files(self) -> None:
        """Remove stray ``*.tmp`` files left by a crash strictly between a writer's tmp
        write and its ``os.replace`` swap (see ``_atomic_write_text``/
        ``_atomic_write_text_race_tolerant``): the original file (or its absence) is
        already the durable truth, so a leftover tmp is pure crash debris — harmless to
        the invariants but left unswept it would accumulate forever and could confuse a
        naive directory listing. Covers both the canonical record dirs (a real ``*.tmp``
        glob -- every file there is ours) and the store root (only the glob patterns
        matching the store's OWN root-level tmp artifacts, ``_ROOT_TMP_GLOB_PATTERNS`` --
        never a blanket root-level ``*.tmp`` glob, which would delete a file a user
        happens to keep in the store root that was never ours; see review Minor-3).

        Age-gated (design D4): a bare ``*.tmp`` glob can't distinguish crash debris from
        another process's tmp file that is mid-write RIGHT NOW — this used to delete a live
        buffer out from under its writer, whose only defence was
        ``_atomic_write_text_race_tolerant``'s bounded retry, a constant (3) smaller than
        the number of concurrent openers it has to survive above that concurrency
        (``FileNotFoundError`` on ``os.replace``, 1/1000 opens measured). Every removal below
        goes through ``_unlink_if_stale``, which only unlinks a ``*.tmp`` file older than
        ``_TMP_DEBRIS_MIN_AGE_SECONDS`` — a live buffer exists for microseconds, so it is
        never old enough to match; only genuine crash debris is. This replaces the retry
        bound as the mechanism that keeps the sweep from destroying a live write; the retry
        loop itself stays (a writer that stalls past the age gate — e.g. the machine
        sleeps — still needs it, see design §5).

        ``_unlink_if_stale`` internally uses ``missing_ok=True`` on the actual unlink
        (review residual on Important-2a/Minor-3): a bare ``if f.is_file(): f.unlink()`` is
        a check-then-act TOCTOU against another concurrent opener's ``os.replace``
        consuming that exact tmp file between the check and the unlink -- a cross-process
        stress probe hit this reliably. ``unlink``ing a path that's already gone by the
        time the syscall runs is just as harmless as never having found it there at all, so
        tolerating that (rather than crashing this open entirely) is correct, not merely
        convenient.
        """
        for pattern in _ROOT_TMP_GLOB_PATTERNS:
            for f in self.path.glob(pattern):
                self._unlink_if_stale(f)
        for sub in _CANONICAL_SUBDIRS:
            d = self.path / sub
            if not d.is_dir():
                continue
            for f in d.glob("*.tmp"):
                self._unlink_if_stale(f)
        # archive/ is NOT one of _CANONICAL_SUBDIRS (see its definition) — it only exists
        # once a compact actually ran, and only its own *.tmp glob is swept, same as any
        # other canonical dir; segment .jsonl files themselves are never touched here.
        archive_dir = self.path / _ARCHIVE_SUBDIR
        if archive_dir.is_dir():
            for f in archive_dir.glob("*.tmp"):
                self._unlink_if_stale(f)
        # shards/ holds a maintenance run's ``*.tmp`` debris the same way (spec §6.2).
        shards_dir = self.path / SHARDS_SUBDIR
        if shards_dir.is_dir():
            for f in shards_dir.glob("*.tmp"):
                self._unlink_if_stale(f)

    def _check_requirement(self, *, force: bool = False) -> str | None:
        """Cache only an observation taken before its requirement was validated.

        A later replacement stays visible on the next refresh. A post-check stat could
        instead certify a different, refusing marker indefinitely.
        """
        signature = _format_marker_signature(self.path)
        if force or signature != self._marker_signature:
            required = check_store_requirement(
                self.path, allow_unmigrated_shards=self._allow_unmigrated_shards
            )
            # A second read of the marker, for its major. The signature above was taken before
            # both, so a marker replaced in between changes it and is checked again next time.
            self._requirement = required
            self._major = store_layout.store_major(self.path)
            self._marker_signature = signature
        return self._requirement

    def _ensure_format_marker(self) -> str | None:
        """Create a missing committed marker, then validate the marker that actually won.

        A missing marker on a fresh store (no record of any kind and no shard file; the test
        counts files, so the empty record directories just created do not change it, and a
        legacy migration has already run) is the format-2 marker; on a store that already
        holds records it is today's major-0 backfill, and when ``shards/*.shard`` exist it is
        refused, naming ``sidegraph-migrate``, rather than written. Exclusive creation cannot
        overwrite another opener's marker or explicit requirement (two openers racing on an
        empty directory both compute format 2 and the first publication stays). Existing
        markers go through the shared requirement check, refusing unknown majors, malformed
        markers, shards under a major below 2 and requirements above this Sidegraph. Returns
        the requirement, or ``None``. Backfill never runs while Git may be writing the marker.
        # see design/superpowers/specs/2026-10-28-format-marker-checkout-race-design.md
        # and design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.5)
        """
        marker = self.path / _FORMAT_MARKER_NAME
        # Under ``_allow_unmigrated_shards`` (migration) a missing marker is neither refused nor
        # backfilled: `sidegraph-migrate` publishes the format-2 marker itself, atomically.
        if _format_marker_signature(self.path)[0] is None and not self._allow_unmigrated_shards:
            # A checkout unlinks format before replacing it: never publish into that window.
            checkout_window.await_marker(self.path, creating=self._creating)
            if _format_marker_signature(self.path)[0] is None:
                if has_shard_files(self.path):
                    raise store_layout.unmigrated_shards_error(self.path)
                if not _store_has_any_records(self.path):
                    text = marker_text(2, new_store_requirement(), DEFAULT_SHARD_COUNT)
                else:
                    text = f"{_FORMAT_MARKER_PREFIX}{SCHEMA_VERSION}\n"
                _create_format_marker(marker, text)
        return self._check_requirement(force=True)

    def _ensure_stamping_marker(self) -> None:
        """Committed, git-visible creation marker (``<path>/stamping_live_since``, one
        line: an aware UTC ISO-8601 timestamp) recording the moment THIS store was
        genuinely new — written ONLY on the open that finds it new, never backfilled onto
        a pre-existing store (contrast ``_ensure_format_marker``, which explicitly DOES
        backfill).

        Why this exists: ``doctor.py``'s ``unratified-accept`` check scopes its scan to
        records created at/after the earliest ``ratified_at`` stamp anywhere in the store,
        because the signature it looks for (accepted, agent-sourced, no ratifier stamp) is
        indistinguishable from an ordinary pre-ratification-stamp record before that point
        (see that check's docstring). A store that has never ratified anything has no
        stamp to scope from, so it produces zero findings — forever, even after a later
        ratification arms the check, because every record already in the store predates
        that first stamp. A store adopting an auto-ratification policy from scratch starts
        exactly there: inside the blind window, at the moment the gate matters most. This
        marker gives that check an alternative scope-start that does not depend on any
        ratification ever having happened: the instant stamping became live for this
        store, recorded by a version that already writes this file.

        "Genuinely new" is derived, not assumed: a store is new here iff, at the moment
        this runs (after ``_ensure_canonical_subdirs`` has created the five canonical
        subdirectories, so they exist to check), it holds NO record of any kind —
        ``_store_has_any_records`` checks every hot canonical subdir AND ``archive/``,
        which together are the complete inventory of where a record can live (module
        docstring). That second half is deliberate: a store whose records were ALL moved
        into archive segments by ``Store.compact`` has empty hot directories but is an
        EXISTING store with real history, not a new one — treating it as new would stamp
        ``stamping_live_since`` at the moment of this open, years after the store (and its
        never-ratified records, if any) actually came into being, which is not "no
        backfill", it is exactly the backfill this marker must never do. A store that is
        merely emptied, never archived (nothing has ever been written to it), correctly
        has no records anywhere and correctly counts as new.

        Idempotent by construction, the same way ``_ensure_format_marker`` is: once
        written, the marker file itself is present, so every later open of this same
        store — however many records it accumulates in between — takes the `is_file()`
        branch below and never re-derives or rewrites it. A legacy store that already had
        records the very first time a stamping version opened it never has this file at
        all, on any subsequent open, ever — there is no path back into the "new" branch
        once records exist.

        Published KEEP-FIRST, not via ``_atomic_write_text_race_tolerant`` (review round 2,
        Minor 1 — a real bug, not a nit): two openers (worker threads, or two genuinely
        separate processes) can reach a store's first-ever open at once, and unlike the
        ``.gitignore`` (where every racer writes IDENTICAL content, so
        whoever's ``os.replace`` lands last is harmless), each racer here stamps its OWN
        ``datetime.now(UTC)``. ``_atomic_write_text_race_tolerant``'s ``os.replace`` is
        LAST-WRITER-WINS: forced interleaving (measured) shows opener A can pass the
        "no records yet" check, opener B then open, publish an EARLIER marker, and write a
        real bypass record — and A, resuming, unconditionally overwrites B's marker with
        A's LATER timestamp, leaving a record that predates the file that is supposed to
        bound "before this store existed". A marker whose entire job is "the earliest
        instant this store could have held a record" must never be replaced by a LATER
        one. So this publishes via ``os.link`` (an exclusive create — raises
        ``FileExistsError`` if ``marker`` already exists, never silently clobbers it,
        same idiom ``_write_archive_segment`` uses and for the same reason) onto a
        per-attempt UNIQUE tmp name (never a fixed one — a fixed shared tmp name would
        reopen the truncation-race hole ``_atomic_write_text_race_tolerant`` closes for
        its own callers). Whichever racer's ``os.link`` reaches the filesystem FIRST wins
        and stays forever: every later attempt — a losing racer finishing its own
        ``__init__`` right after, or any later ``Store`` open entirely — sees
        ``marker.is_file()`` true at THIS method's very first line and never attempts a
        write at all, so a published marker can never be replaced, only ever raced to be
        the first one written. (A losing racer's OWN computed timestamp can occasionally
        be a few microseconds smaller than the winner's — real-time submission order, not
        computation order, decides the race — but that residual imprecision is bounded to
        the width of a single first-open race, not "years later", and is exactly the
        "equally valid near-simultaneous now" case this marker's precision was always only
        good for.)

        Advisory write, never a load-bearing one (review round 2, Minor 2 — a regression
        this fix must not introduce): a read-only store directory or a full disk must
        raise on nothing here. ``format`` failing to write IS supposed to fail an open —
        it is a correctness gate ``_ensure_format_marker``'s own docstring describes as
        such. This marker only feeds one advisory doctor check; failing an open over it
        would make Store() strictly LESS robust than before this feature existed, on a
        plausible shape (a sandboxed/read-only-mounted project that has run sidegraph but
        recorded nothing yet — e.g. a SessionStart hook in a read-only sandbox). Any
        ``OSError`` anywhere in the attempt — the tmp write, or ``os.link`` raising
        anything other than ``FileExistsError`` — is swallowed; the store then behaves
        exactly like a legacy store (no marker), the safe direction, and a later open on
        writable storage still gets a real chance (the "no records yet" gate is re-checked
        fresh every open, not remembered from a failed attempt).
        """
        marker = self.path / _STAMPING_MARKER_NAME
        if marker.is_file():
            return
        if _store_has_any_records(self.path):
            return
        stamp = datetime.now(UTC).isoformat()
        tmp = marker.with_name(f"{marker.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
        with suppress(OSError):  # advisory write only -- never fail Store.open (Minor 2)
            _write_synced_tmp(tmp, f"{stamp}\n")
            try:
                os.link(tmp, marker)
            except FileExistsError:  # keep-first: another opener already won
                pass
            else:
                maintenance.fsync_dir(marker.parent, full=False)
        # The cleanup needs its own suppression, not the block above (fix round 2
        # re-review, Minor A): `missing_ok=True` only tolerates a MISSING file, so an
        # unlink that raises for any other reason -- a read-only directory being the
        # realistic one -- escaped and failed `Store.open` from the one write this method
        # promises can never do that. The debris it leaves behind is swept by
        # `_sweep_stale_tmp_files` on a later open, so skipping it costs nothing.
        with suppress(OSError):
            tmp.unlink(missing_ok=True)

    def _ensure_gitignore(self) -> None:
        """Committed layout convenience (design §1/§5): write ``<path>/.gitignore``
        (``index.db*`` + ``*.tmp``) when missing, so the derived index and any crash
        debris never show up in ``git status``. Written by ANY ``Store`` open that touches
        the canonical layout — not just ``sidegraph-init`` — so a bare
        ``sidegraph-mcp``/hook invocation against a pre-existing (pre-N2) store also
        leaves git clean. NEVER overwrites an existing ``.gitignore``: a user may have
        hand-edited it."""
        gitignore = self.path / _GITIGNORE_NAME
        if gitignore.is_file():
            return
        _atomic_write_text_race_tolerant(gitignore, _GITIGNORE_CONTENT)

    # -- canonical file writers (git-committed) ------------------------------

    def _record_canonical_stat(self, subdir: str, stem: str, st: os.stat_result) -> None:
        """Insert/update ``canonical_stat``'s row for ``(subdir, stem)`` — called from
        every one of the six canonical writers, in the SAME transaction as the canonical
        file write and (for five of the six) the caller's own index write (digest-integrity
        design, Task 1). Recording it HERE, beside the file write, rather than at the
        caller's index-write site, is what makes the ordering between the two stop
        mattering (design D4a): ``upsert_entity``/``_write_domain`` touch the digest BEFORE
        their index write while ``_write_decision``/``_write_fact`` do the reverse, and an
        id-based (or call-site-based) check would have refused the stamp on every new
        entity/domain. The stat row and the index row now always commit or roll back
        together regardless of which one the caller writes first."""
        self._conn.execute(
            "INSERT INTO canonical_stat (subdir, stem, size, mtime_ns) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(subdir, stem) DO UPDATE SET "
            "size=excluded.size, mtime_ns=excluded.mtime_ns",
            (subdir, stem, st.st_size, st.st_mtime_ns),
        )

    def _record_canonical_stat_values(
        self, subdir: str, stem: str, size: int, mtime_ns: int
    ) -> None:
        """``_record_canonical_stat`` for a stat the inventory took before it read the file."""
        self._conn.execute(
            "INSERT INTO canonical_stat (subdir, stem, size, mtime_ns) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(subdir, stem) DO UPDATE SET "
            "size=excluded.size, mtime_ns=excluded.mtime_ns",
            (subdir, stem, size, mtime_ns),
        )

    def _delete_canonical_stat(self, subdir: str, stem: str) -> None:
        """Remove ``canonical_stat``'s row for ``(subdir, stem)`` — called wherever a
        canonical file is actually removed (``compact``, Task 2): the row must not outlive
        the file it describes being GONE-by-design, mirroring the hot-file comparison's own
        skip (a file kept because it diverged from the archive keeps its row too — this is
        simply never called for that case)."""
        self._conn.execute(
            "DELETE FROM canonical_stat WHERE subdir = ? AND stem = ?", (subdir, stem)
        )

    def is_skipped(self, subdir: str, stem: str) -> bool:
        """True while the last reload left ``<subdir>/<stem>.json`` out of the index because it
        could not be read (it is in the meta skip list). The list is read here, not cached, so a
        long-lived process sees a list another process changed. A caller that is about to write
        by a record id the caller supplied asks this before it mints anything, so a refusal
        leaves no orphan behind (the MCP ``add_anchors`` does).
        A format-2 reload lists a quarantined identity by ``(type, id)`` (``"type"``/``"id"`` keys
        beside the path of the file or shard holding it), and that is what this matches; an
        entry without them (a format-1 reload, an unsafe file name, an archive segment) matches
        by path, as ever. An identity with no occurrence at all is never listed.
        see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D5
        see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.4)"""
        return self._skip_entry(subdir, stem) is not None

    def _skip_entry(self, subdir: str, stem: str) -> dict | None:
        """The skip-list entry that makes ``is_skipped(subdir, stem)`` true, or ``None``."""
        relpath = f"{subdir}/{stem}.json"
        record_type = _SUBDIR_RECORD_TYPES.get(subdir)
        for e in self._read_skip_list():
            if "type" in e or "id" in e:
                # a format-2 entry names the identity: a shard line has no per-record path
                if record_type is not None and (e.get("type"), e.get("id")) == (record_type, stem):
                    return e
            elif e["path"] == relpath:
                return e
        return None

    def skipped_refusal(self, subdir: str, stem: str) -> str:
        """The refusal text for ``(subdir, stem)``, naming the occurrence the reload left out
        (``skipped_refusal_text`` with this store's skip-list entry). For the MCP callers that
        check ``is_skipped`` first."""
        return skipped_refusal_text(subdir, stem, self._skip_entry(subdir, stem))

    def _refuse_if_skipped(self, subdir: str, stem: str) -> None:
        """Refuse to replace ``<subdir>/<stem>.json`` while the last reload left it out of the
        index: the index holds none of its content, so a recomputed write (a bindings file
        rebuilt from the index, say) would destroy what is in the file — a conflicted merge
        result a human has yet to resolve. Every canonical writer calls this before its
        atomic write; no legitimate flow writes a listed path.
        see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D5"""
        if self.is_skipped(subdir, stem):
            raise ValueError(self.skipped_refusal(subdir, stem))

    def _write_entity_canonical(self, entity: Entity) -> None:
        self._refuse_if_skipped("entities", entity.entity_id)
        st = _atomic_write_json(
            _record_file(self.path, "entities", entity.entity_id),
            _entity_identity_payload(entity),
        )
        self._record_canonical_stat("entities", entity.entity_id, st)

    def _write_decision_canonical(self, decision: Decision) -> None:
        self._refuse_if_skipped("decisions", decision.id)
        st = _atomic_write_json(
            _record_file(self.path, "decisions", decision.id), decision.model_dump(mode="json")
        )
        self._record_canonical_stat("decisions", decision.id, st)

    def _write_fact_canonical(self, fact: Fact) -> None:
        self._refuse_if_skipped("facts", fact.id)
        st = _atomic_write_json(
            _record_file(self.path, "facts", fact.id), fact.model_dump(mode="json")
        )
        self._record_canonical_stat("facts", fact.id, st)

    def _write_domain_canonical(self, domain: Domain) -> None:
        self._refuse_if_skipped("domains", domain.domain_id)
        st = _atomic_write_json(
            _record_file(self.path, "domains", domain.domain_id),
            _domain_canonical_payload(domain),
        )
        self._record_canonical_stat("domains", domain.domain_id, st)

    def _write_bindings_file(self, record_id: str, items: list[dict]) -> None:
        self._refuse_if_skipped("bindings", record_id)
        ordered = sorted(items, key=lambda x: (x["tier"], x["entity_id"]))
        st = _atomic_write_json(_record_file(self.path, "bindings", record_id), ordered)
        self._record_canonical_stat("bindings", record_id, st)

    def _write_bindings_canonical_for_record(self, record_id: str) -> None:
        """Recompute the FULL canonical anchor set for ``record_id`` from the index
        (source of truth for "current") and rewrite its bindings file. Called only when
        some binding's identity (entity_id/tier/relation/weight) actually changed — a pure
        status flip never reaches here (see ``add_binding``).

        Filters out any binding whose entity is DERIVED (``community:*`` abstract
        entities — see ``_is_derived_entity``): those are index-only snapshot labels and
        must never land in a committed file, even when a genuine (non-derived) identity
        change on the SAME record is what triggered this rewrite in the first place —
        this is also how a stale community entry left by pre-0.6.0 code (tolerated on
        reload) decays away, lazily, the next time this record's canonical file is
        legitimately rewritten. One ``get_entity`` lookup per binding here is fine —
        rewrites are rare (see design doc, Mechanics §1)."""
        items = []
        for b in self.bindings_for_record(record_id):
            entity = self.get_entity(b.entity_id)
            if entity is not None and _is_derived_entity(entity):
                continue
            items.append(_binding_identity_payload(b))
        self._write_bindings_file(record_id, items)

    # -- digest / freshness (design §3) --------------------------------------

    def _compute_canonical_digest(self) -> tuple[str, dict[tuple[str, str], tuple[int, int]]]:
        """The canonical digest of this store and the walk's stats: see :func:`canonical_digest`,
        which holds the rule (it needs no ``Store``, so ``sidegraph-migrate`` can decide the
        open without constructing one)."""
        return canonical_digest(self.path)

    def _canonical_stat_mismatch(self, stats: dict[tuple[str, str], tuple[int, int]]) -> bool:
        """True iff any ``(subdir, stem)`` the digest walk just saw has NO ``canonical_stat``
        row, or a row with a DIFFERENT ``(size, mtime_ns)`` — i.e. this index did not load
        that file in the state it is currently in on disk (design D1/D4). One-directional
        (design D2): a row whose file is now GONE is normal and never flags a mismatch —
        ``compact`` deletes those rows itself (Task 2), and a derived ``community:*`` entity
        or an archive-loaded row never had a canonical file to begin with."""
        if not stats:
            return False
        rows = self._conn.execute("SELECT subdir, stem, size, mtime_ns FROM canonical_stat")
        table = {(r["subdir"], r["stem"]): (r["size"], r["mtime_ns"]) for r in rows}
        return any(table.get(key) != st for key, st in stats.items())

    def _touch_digest(self) -> None:
        """Recompute + store the canonical digest right after a canonical-file write, so
        THIS process's own legitimate writes never look like an external change (git pull,
        manual edit) to the next Store that opens this path.

        Refuses to stamp — and CLEARS the existing stamp — when the digest walk saw a
        canonical file this index never loaded in its current state (digest-integrity
        design D1/D3, rev 4). An earlier draft merely withheld the new stamp, on the
        assumption that doing so always leaves ``stored`` behind ``current`` for the next
        open. That assumption is false, and needs no crash at all: S1 replaces a record's
        file; S2 replaces over it and FULLY completes, stamping a digest that validly
        matches current disk; S1 then lands its own (now stale) index write and refuses to
        stamp. Merely withholding changes nothing — S2's certificate still matches disk, so
        ``stored == current`` while the index has drifted under it, permanently, since
        nothing ever busts that digest again. Declining to issue a new certificate does
        nothing about the one already on the wall — a refusal means "this index may not
        match disk", and that has to invalidate the existing claim, not just withhold the
        next one. Deleting the ``canonical_digest`` meta row does that: ``stored`` becomes
        ``None``, and ``_refresh_freshness`` already treats a missing row as "reload"
        unconditionally, regardless of what ``current`` happens to compute to.

        Still not reloading mid-write (D3): that would nest a second transaction owner
        inside ``_mutation`` and drop the caller's own uncommitted work, since the reload
        drops and repopulates every record table. Clearing costs one reload on the next
        open — the existing, tested heal path, just entered unconditionally instead of by
        a value comparison that this scenario can defeat. ``BaseException`` is not needed
        here: this never raises on the refusal path, it silently clears and returns, by
        design (D7 — a refusal means another process wrote concurrently, which is normal in
        this project's shape and not worth a routine warning)."""
        digest, stats = self._compute_canonical_digest()
        if self._canonical_stat_mismatch(stats):
            self._conn.execute("DELETE FROM meta WHERE key = ?", (_CANONICAL_DIGEST_KEY,))
            return  # invalidate, don't merely withhold (D1/D3)
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_CANONICAL_DIGEST_KEY, digest),
        )

    def _refresh_freshness(self) -> None:
        """On open: missing/stale digest -> full reload of canonical files into the index,
        volatile fields reset to cold defaults (design §3). Digest match -> fast path, but
        still guard against a hand-corrupted ``schema_version`` stamp (the index's OWN
        claim of freshness is only trustworthy if its declared version agrees with the
        running code) — UNLESS the stamped version is a known-reloadable one
        (``_RELOADABLE_SCHEMA_VERSIONS``), in which case a full reload re-stamps it instead
        of hard-failing (see ``_RELOADABLE_SCHEMA_VERSIONS``). The expected stamp follows
        the marker requirement (``store_layout.index_stamp``)."""
        with self._lock:
            stored = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (_CANONICAL_DIGEST_KEY,)
            ).fetchone()
            current, _current_stats = self._compute_canonical_digest()
            stamped = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            expected = index_stamp(self._requirement, self._major)
            # The stamp is judged only for an index whose digest matches: a stale one is
            # rebuilt whatever it says. Others of this layout's pair (an older MCP server
            # reloaded a raised store and wrote SCHEMA_VERSION) are re-stamped by a reload.
            verdict = index_freshness(
                stored["value"] if stored is not None else None,
                current,
                stamped["value"] if stamped else None,
                expected,
            )
            if verdict == "reload":
                self._reload_index_from_canonical(current, recheck=True)
            elif verdict == "refuse":
                raise ValueError(
                    unknown_stamp_message(stamped["value"] if stamped else None, expected)
                )

            self._check_snapshot_signature()

            # No commit here: the rebuild owns its transaction (design D1/D9), as does a
            # changed snapshot's invalidation. The unchanged fast path opens no transaction.
            # This commit used to be the only thing
            # that closed the rebuild's implicit transaction; leaving it now would invite
            # removing the rebuild's own commit, which would silently restore mechanism 1.

    def refresh_if_stale(self) -> None:
        """Re-check the canonical files against the index and rebuild it when they changed.

        ``__init__`` does this once, and a ``Store`` held for a long time (the MCP server keeps
        one for the life of the process) never would again: a ``git pull`` or another process's
        write would stay invisible until a restart. A holder calls this before each unit of work.
        No change costs one digest walk (about 8 ms on a store of 1,500 files); a change costs a
        full rebuild (about 90 ms). It runs under the store's lock, so it cannot interleave with
        a read or a write on another thread. A changed format-marker observation is checked
        first, including an atomic replacement that preserves size and mtime. A refused
        requirement leaves the index intact and is checked again on every later call.
        A changed domain snapshot is noticed separately by ``_check_snapshot_signature``.
        see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D4)
        see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D6)
        """
        with self._lock:
            self._check_requirement()
            self._refresh_freshness()

    def _check_snapshot_signature(self) -> None:
        """Mark domain membership stale when ``domain-snapshot.json`` changed since this index
        last saw it: uncertify membership (``_uncertify_membership``: the next capture or
        drill-down rebuilds the index; a certification already names the old file's hash, so
        it would not match anyway) and set ``volatile_stale`` (the next sync runs a full pass
        and rebuilds the TOC). Nothing is reloaded. The snapshot stays out of the canonical
        digest because an older Sidegraph would never agree with a digest that includes it.
        Called under ``self._lock``.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.3)"""
        signature = store_layout.snapshot_signature(self.path)
        row = self._conn.execute(GET_META_SQL, (SNAPSHOT_SIGNATURE_KEY,)).fetchone()
        # A store that never had a snapshot has no row and reads as "absent", so an open of it
        # writes nothing (the hooks open stores constantly, and an open must not fail on a
        # write it does not need).
        seen = row["value"] if row is not None else "absent"
        if seen != signature:
            self._invalidate_membership(signature)

    def _invalidate_membership(self, signature: str) -> None:
        with self._mutation():
            self._uncertify_membership()
            for key, value in ((SNAPSHOT_SIGNATURE_KEY, signature), (VOLATILE_STALE_KEY, "1")):
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            self._conn.execute(_BUMP_STALE_GEN_SQL, (VOLATILE_STALE_GEN_KEY,))

    def invalidate_domain_membership(self) -> None:
        """What ``sidegraph-domains snapshot`` calls after it writes the file: the same
        invalidation a later open would make, now."""
        with self._lock:
            self._invalidate_membership(store_layout.snapshot_signature(self.path))

    def raise_requirement(self, version: str, *, running: str | None = None) -> RequirementChange:
        """Make this store refuse Sidegraph versions below ``version``: rewrite ``format`` as
        ``sidegraph-store 1.0.0`` plus ``requires-sidegraph >= <version>`` (spec D6); a format-2
        marker keeps its major and its ``shards N`` line, and the index keeps its
        ``0.7.0+format2`` stamp (packed-store spec §5.5).

        The read of the current requirement and the publish run under the writer reservation
        (``_mutation``), so two raises at once serialize: the second reads the first's
        requirement and never lowers it. Inside an outer ``_mutation()`` scope it joins that
        scope (one reservation, one commit), which is how a caller composes "validate, raise,
        publish". The marker is published with ``_atomic_write_text``; like every canonical
        publication it cannot be rolled back, so a caller raises before it publishes anything
        that depends on the requirement.

        Raises ``ValueError``, writing nothing, when ``version`` is not ``X.Y.Z``, when it is
        above ``running`` (default: this package's ``__version__``, compared by release), or
        when it is below the store's current requirement. A marker this version refuses raises
        its ``StoreRequirementError``. Asking for the current requirement again writes nothing.
        Sync, SessionStart and the MCP server never call it.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D6)"""
        if not store_layout.is_release_version(version):
            raise ValueError(f"a requirement must be a release version X.Y.Z, got {version!r}")
        marker = self.path / _FORMAT_MARKER_NAME
        with self._mutation():
            previous = check_store_requirement(self.path, running=running)
            held_marker = store_layout.store_marker(self.path)
            text = store_layout.requirement_marker_text(version, keep=held_marker)
            if not store_layout.requirement_met(version, running):
                raise ValueError(
                    f"cannot require Sidegraph >= {version}: this is "
                    f"{store_layout.running_version(running)}, and a store may only require a "
                    "version that is already installed where the requirement is raised; "
                    "upgrade first"
                )
            if previous is not None:
                wanted = store_layout.release_tuple(version)
                held = store_layout.release_tuple(previous)
                assert wanted is not None and held is not None  # both matched X.Y.Z
                if wanted < held:
                    raise ValueError(
                        f"the store already requires Sidegraph >= {previous}; a requirement is "
                        f"never lowered (asked for {version})"
                    )
                if wanted == held:
                    return RequirementChange(marker, previous, previous)
            st = _atomic_write_text(marker, text)
            self._marker_signature = (
                (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns),
                has_shard_files(self.path),
            )
            self._requirement = version
            self._major = 1 if held_marker is None else max(held_marker.major, 1)
            # Published with the outermost commit. A later rollback leaves the canonical
            # marker raised; the next open or refresh then repairs the index stamp.
            self._conn.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'",
                (index_stamp(version, self._major),),
            )
        return RequirementChange(marker, previous, version)

    def _warn_skipped_files(self) -> None:
        """Repeat the skip warning from meta on every open while the list is non-empty
        (design D4). Each listed file is stat-ed first: one that vanished or changed since
        the reload means the list is stale (a long-lived Store re-certified the digest after
        the user fixed the file, and ``_canonical_stat_mismatch`` is one-directional), so
        reload once, which rewrites the list."""
        entries = self._read_skip_list()
        if not entries:
            return
        for e in entries:
            try:
                st = stat_entry(self.path / e["path"])
                fresh = (st.st_size, st.st_mtime_ns) == (e["size"], e["mtime_ns"])
            except (OSError, KeyError, TypeError):
                fresh = False
            if not fresh:
                with self._lock:
                    current, _stats = self._compute_canonical_digest()
                    self._reload_index_from_canonical(current)
                entries = self._read_skip_list()
                break
        if entries:
            _warn_skipped_canonical(entries)

    def _read_skip_list(self) -> list[dict]:
        """The meta skip list, tolerating a missing key, bad JSON or a wrong shape as empty."""
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (SKIPPED_CANONICAL_KEY,)
        ).fetchone()
        return [] if row is None else parse_skip_list(row["value"])

    def _reload_index_from_canonical(self, digest: str, *, recheck: bool = False) -> None:
        """Rebuild the ENTIRE index from the canonical files on disk. Every volatile field
        resets to its cold default (design §3): entity ``last_seen_*`` -> None, binding
        ``status`` -> "live" ("bindings live-as-written"), domain ``communities`` -> [].
        The capture ledger and non-schema meta (e.g. ``last_synced_graph_version``,
        the TOC cache) are untouched — they are pure local bookkeeping with no canonical
        file to rebuild from, not tied to the digest at all.

        The RECORD tables (entities/decisions/facts/domains/anchor_bindings)
        are dropped and recreated here, not just cleared with ``DELETE FROM`` — a real
        pre-0.5.0 store's ``index.db`` was built by OLDER code against an OLDER
        ``_SCHEMA_SQL`` (e.g. ``anchor_bindings.decision_id`` before this branch renamed
        it to ``record_id``), and ``__init__``'s ``executescript(_SCHEMA_SQL)`` is
        ``CREATE TABLE IF NOT EXISTS`` — a no-op against an existing table, so it never
        heals column drift. These tables are fully DERIVED (every row is rebuilt below
        from the canonical files this loop reads), so dropping and recreating them is
        safe and heals any DDL drift; re-running the schema statements immediately after
        recreates exactly the dropped tables (``IF NOT EXISTS``) without touching
        ``meta`` or ``capture_sessions``, which are NOT record tables and must survive
        this reload untouched: ``meta`` is re-stamped by this same method below, and
        ``capture_sessions`` is the local once-per-session capture ledger — dropping it
        would replay capture nudges the store already saw.

        The whole body — the six DROPs, the CREATEs, every reload loop, the archive
        merge, the slug-conflict warning, and the three meta stamps — runs inside one
        explicit ``BEGIN IMMEDIATE`` … ``COMMIT`` (design D1). SQLite DDL is fully
        transactional; the previous code just never opened a transaction around it, so
        the bare ``DROP TABLE`` statements autocommitted one at a time and a concurrent
        reader could observe the record tables gone (``OperationalError: no such table:
        domains``, 2/1600 opens measured) — including a long-lived MCP server that never
        re-opens and so has no way to retry. Under one transaction, a concurrent reader
        instead sees the OLD committed rows for the entire rebuild and the NEW ones only
        after this method's ``commit()`` — never a missing table, on every platform, with
        no new file, lock, or timeout. An exception anywhere in the body rolls the whole
        rebuild back, so a failed reload leaves the previous index intact instead of
        half-dropped (see ``test_store_rebuild_atomicity.py``).

        The CREATEs are issued as individual ``execute()`` calls against
        ``_SCHEMA_STATEMENTS``, never ``self._conn.executescript(_SCHEMA_SQL)`` (design
        D2 — measured, not stylistic): ``executescript`` issues an implicit ``COMMIT``
        before running its script, which would publish the just-executed DROPs and
        restore exactly this bug. Do not bring ``executescript`` back into this method.

        ``recheck=True`` is for a caller whose ``digest`` came from a comparison made before
        this process held the reservation: another process may have been between publishing a
        canonical file and committing its index transaction, and has committed while this one
        waited. Under the reservation no other process can be mid-publish (``_mutation`` reserves
        before it publishes), so the stored digest and the files are read again, and an index
        that is already current is left alone (measured: one rebuild per write by another
        process, 58 of 60). A forced reload (a stale skip list) keeps ``recheck=False``.
        see design/superpowers/specs/2026-11-05-hook-wait-and-digest-recheck.md (D3)
        """
        with self._lock:
            # Two concurrent rebuilds serialize on SQLite's RESERVED lock. Ordinary handles
            # retain the historical 30s rebuild allowance; an explicit per-handle override
            # also bounds this cold path for hook-owned stores.
            previous_timeout = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
            rebuild_timeout = (
                30000
                if self._busy_timeout_seconds is None
                else int(self._busy_timeout_seconds * 1000)
            )
            self._conn.execute(f"PRAGMA busy_timeout = {rebuild_timeout}")
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    self._check_requirement()
                    if recheck:
                        settled, observed = self._compute_canonical_digest()
                        stored = self._conn.execute(
                            "SELECT value FROM meta WHERE key = ?", (_CANONICAL_DIGEST_KEY,)
                        ).fetchone()
                        stamped = self._conn.execute(
                            "SELECT value FROM meta WHERE key = 'schema_version'"
                        ).fetchone()
                        # A matching digest is not enough: a writer's stamp ignores a file that
                        # vanished since the index loaded it (a checkout removing a per-record
                        # override), so the index must also hold exactly the files seen now.
                        loaded = {
                            (row["subdir"], row["stem"])
                            for row in self._conn.execute("SELECT subdir, stem FROM canonical_stat")
                        }
                        if (
                            index_freshness(
                                stored["value"] if stored is not None else None,
                                settled,
                                stamped["value"] if stamped else None,
                                index_stamp(self._requirement, self._major),
                            )
                            == "fresh"
                            and loaded <= observed.keys()
                            and not self._canonical_stat_mismatch(observed)
                        ):
                            self._conn.rollback()
                            return
                        digest = settled
                    if self._major == 2:
                        # Format 2: the occurrence inventory (per-record files, shard lines,
                        # legacy archive lines) and the one effective-record rule. A major
                        # below 2 keeps today's reload below, unchanged.
                        # see design/superpowers/specs/2026-10-20-packed-store-format-design.md
                        # (§5.3)
                        inv = inventory_from_disk(self.path, validate=validate_record_body)
                        self._rebuild_index_in_transaction(inv, digest)
                    else:
                        self._rebuild_format1_in_transaction(digest)
                    self._conn.commit()
                except BaseException:
                    self._drop_twin_map()
                    self._conn.rollback()
                    raise
            finally:
                self._conn.execute(f"PRAGMA busy_timeout = {previous_timeout}")

    def _computed_leaf_statuses(self) -> dict[str, tuple[object, str]]:
        """``{entity id: (descriptor, leaf status)}`` for the entities of the index about to be
        rebuilt whose leaf status a sync computed. Read inside the rebuild's transaction, before
        the tables are dropped.

        An index that is not cold holds computed statuses in its leaf (tier 2) rows. A cold
        index holds placeholders (``live``), so there a verdict is a status an earlier rebuild
        kept, or a row status other than the placeholder (a sync after that rebuild wrote it).
        An entity's status is the worst of its verdicts; an entity with no verdict, or with one
        this code does not know, is left out. A cold index without the column (never rebuilt by
        this version), a first build and an unreadable index give nothing. A row that cannot be
        parsed costs its entity, never the rebuild. An entity whose descriptor was changed in
        place since the last rebuild (``DESCRIPTOR_CHANGED_PREFIX``) is left out: its statuses
        were computed for the old descriptor.
        """
        try:
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(anchor_bindings)")}
            if not columns:
                return {}
            cold = (
                self._conn.execute(
                    "SELECT 1 FROM meta WHERE key = ? AND value = '1'", (VOLATILE_STALE_KEY,)
                ).fetchone()
                is not None
            )
            has_kept = KEPT_STATUS_COLUMN in columns
            if cold and not has_kept:
                return {}
            kept_column = KEPT_STATUS_COLUMN if has_kept else "NULL"
            changed = {
                row[0]
                for row in self._conn.execute(
                    "SELECT substr(key, ?) FROM meta WHERE key >= ? AND key < ?",
                    (
                        len(DESCRIPTOR_CHANGED_PREFIX) + 1,
                        DESCRIPTOR_CHANGED_PREFIX,
                        DESCRIPTOR_CHANGED_PREFIX + "\U0010ffff",
                    ),
                )
            }
            verdicts: dict[str, list[object]] = {}
            for entity_id, data, kept in self._conn.execute(
                f"SELECT entity_id, data, {kept_column} FROM anchor_bindings"
            ):
                try:
                    binding = json.loads(data)
                    if binding.get("tier") != 2:
                        continue
                    status = binding.get("status")
                except Exception:
                    verdicts.setdefault(entity_id, []).append(None)
                    continue
                seen = verdicts.setdefault(entity_id, [])
                if not cold or status != "live":
                    seen.append(status)
                if cold and kept is not None:
                    seen.append(kept)
            found: dict[str, tuple[object, str]] = {}
            for entity_id, data in self._conn.execute("SELECT entity_id, data FROM entities"):
                known = verdicts.get(entity_id)
                if entity_id in changed or not known:
                    continue
                if any(verdict not in LEAF_STATUSES for verdict in known):
                    continue
                try:
                    descriptor = json.loads(data).get("descriptor")
                except Exception:
                    continue
                if descriptor:
                    worst = next(status for status in LEAF_STATUSES if status in known)
                    found[entity_id] = (descriptor, worst)
            return found
        except sqlite3.Error:
            return {}

    def _keep_leaf_statuses(self, kept: dict[str, tuple[object, str]]) -> None:
        """Write ``kept`` into the rebuilt rows: every leaf row of an entity that the rebuild
        left with the descriptor its status was computed for. A new record anchored to such an
        entity is therefore delivered at once; an entity that is new, or whose descriptor
        changed, stays without a kept status until a sync. The marks of descriptors changed
        in place have done their work and are deleted. Called inside the rebuild's
        transaction."""
        self._conn.execute(
            "DELETE FROM meta WHERE key >= ? AND key < ?",
            (DESCRIPTOR_CHANGED_PREFIX, DESCRIPTOR_CHANGED_PREFIX + "\U0010ffff"),
        )
        if not kept:
            return
        same: dict[str, str] = {}
        for entity_id, data in self._conn.execute("SELECT entity_id, data FROM entities"):
            held = kept.get(entity_id)
            if held is None:
                continue
            try:
                if json.loads(data).get("descriptor") == held[0]:
                    same[entity_id] = held[1]
            except Exception:
                continue
        # The rows were written by this rebuild, so their ``data`` is the model's own JSON.
        self._conn.executemany(
            f"UPDATE anchor_bindings SET {KEPT_STATUS_COLUMN} = ? "
            "WHERE entity_id = ? AND json_extract(data, '$.tier') = 2",
            [(status, entity_id) for entity_id, status in same.items()],
        )

    def _reset_record_tables(self) -> None:
        """DROP and recreate the record tables and ``canonical_stat`` inside the caller's open
        transaction (the first step of every rebuild; see ``_reload_index_from_canonical``)."""
        self._drop_twin_map()
        self._conn.execute("DROP TABLE IF EXISTS entities")
        self._conn.execute("DROP TABLE IF EXISTS decisions")
        self._conn.execute("DROP TABLE IF EXISTS facts")
        self._conn.execute("DROP TABLE IF EXISTS anchor_bindings")
        self._conn.execute("DROP TABLE IF EXISTS domains")
        # Stores written before 0.24 left an ``initiatives`` table in ``index.db``; the index is
        # derived, so the reset drops it and nothing recreates it.
        self._conn.execute("DROP TABLE IF EXISTS initiatives")
        self._conn.execute("DROP TABLE IF EXISTS domain_members")
        # canonical_stat is DROPped with the record tables, not upserted over:
        # a row for a file that is ABSENT during this reload must not survive it.
        # Left in place, a file returning later with an identical (size, mtime_ns)
        # -- mv out and back, rsync -a, a backup restore -- would match the stale
        # row and get certified as loaded, recreating the exact poisoned state
        # this design exists to kill, through this design's own mechanism
        # (branch review). Recreated by the _SCHEMA_STATEMENTS loop just below,
        # inside this same transaction, so a failed reload still rolls back whole.
        self._conn.execute("DROP TABLE IF EXISTS canonical_stat")
        for statement in _SCHEMA_STATEMENTS:
            self._conn.execute(statement)

    def _rebuild_format1_in_transaction(self, digest: str) -> None:
        """The reload of a store below major 2, inside the caller's open ``BEGIN IMMEDIATE``
        (no ``BEGIN``, no commit): every per-record file and archive segment, as it always was."""
        kept = self._computed_leaf_statuses()
        self._reset_record_tables()
        # Every loop below STATS the file BEFORE reading its content
        # (digest-integrity design §3's rule, applied to the reload): a
        # concurrent writer could replace the file between the stat and the
        # read, and stat-before-read means that race can only make the
        # recorded stat OLDER than the content this reload actually indexed --
        # never newer. An older stat is safe (it just fails to match on a
        # later digest walk and forces one more reload -- D3's tolerated heal
        # path); a stat taken AFTER the read could describe content NEWER than
        # what got parsed, which is the same lie in the other direction (§3).
        # A file whose identity does not hold (``_record_identity_problem``) is
        # NOT indexed but still gets its ``canonical_stat`` row -- this reload
        # did examine it in its current state, so a later write must not clear
        # the digest over it (design D3/D4) -- and joins the skip list.
        #
        # Each file's work is two steps (design/superpowers/specs/
        # 2026-10-03-store-survives-a-bad-file-design.md D1). Step 1, read and
        # validate, is guarded: a file that does not parse, validate or serialise
        # is skipped like one whose identity fails, and the rest loads. Step 2,
        # the ``_index_write_*`` call, is NOT guarded: an index write that raises
        # still aborts the rebuild and rolls it back.
        skipped: list[dict] = []
        indexed_stems: dict[str, set[str]] = {"decisions": set(), "domains": set()}

        def skip(subdir: str, f: Path, reason: str, st: os.stat_result) -> None:
            skipped.append(
                {
                    "path": f"{subdir}/{f.name}",
                    "reason": reason,
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                }
            )

        def load[M: BaseModel](subdir: str, f: Path, id_field: str, model: type[M]) -> M | None:
            st = stat_entry(f)
            record, problem = (
                (None, _non_file_reason(f, st))
                if not is_regular_file(st)
                else _parse_record_file(f, id_field, model)
            )
            self._record_canonical_stat(subdir, f.stem, st)
            if problem is not None:
                skip(subdir, f, problem, st)
                return None
            # After step 1, never before: a hot file that fails validation must
            # not hide its archived copy (D1).
            indexed_stems.get(subdir, set()).add(f.stem)
            return record

        for f in sorted((self.path / "entities").glob("*.json")):
            entity = load("entities", f, "entity_id", Entity)
            if entity is not None:
                self._index_write_entity(entity)
        for f in sorted((self.path / "decisions").glob("*.json")):
            decision = load("decisions", f, "id", Decision)
            if decision is not None:
                self._index_write_decision(decision)
        for f in sorted((self.path / "facts").glob("*.json")):
            fact = load("facts", f, "id", Fact)
            if fact is not None:
                self._index_write_fact(fact)
        for f in sorted((self.path / "domains").glob("*.json")):
            domain = load("domains", f, "domain_id", Domain)
            if domain is not None:
                self._index_write_domain(domain)
        for f in sorted((self.path / "bindings").glob("*.json")):
            record_id = f.stem
            st = stat_entry(f)
            reason = _non_file_reason(f, st)
            if reason is None and not is_safe_record_id(record_id):
                reason = SKIP_UNSAFE_FILENAME
            if reason is not None:
                skip("bindings", f, reason, st)
                self._record_canonical_stat("bindings", record_id, st)
                continue
            bindings = _parse_bindings_file(f)
            if bindings is None:
                skip("bindings", f, SKIP_PARSE_ERROR, st)
            else:
                for binding in bindings:
                    self._index_write_binding(binding)
            # An empty `[]` bindings file (hand edit / merge artifact — §3's
            # debris shape) produces no index rows above, but still gets its
            # row here: the check reads THIS table, not the record tables, so
            # there is no branch left to wedge on it (spec item 7). So does a
            # file that was skipped: this reload examined it in its current state.
            self._record_canonical_stat("bindings", record_id, st)

        # Archive segments (design Task 2 item 3): stat every segment BEFORE
        # `_archived_records()` reads its content below, same stat-before-read
        # rule as the loops above -- and record a row for EVERY segment file,
        # regardless of whether any of its individual records end up
        # hot-shadowed a few lines down: the row is at segment-FILE
        # granularity (this is what makes a `git pull`ed segment absorbed by
        # this reload get a row too, whether or not its records are shadowed).
        archive_dir = self.path / _ARCHIVE_SUBDIR
        archive_stats: dict[str, os.stat_result] = {}
        if archive_dir.is_dir():
            for f in sorted(archive_dir.glob("*.jsonl")):
                archive_stats[f.stem] = st = stat_entry(f)
                if not is_regular_file(st):  # a segment name is not an id
                    skip(_ARCHIVE_SUBDIR, f, NOT_A_FILE_REASON, st)

        # Archived decisions/domains (design §7): a hot file for the same id
        # ALWAYS wins (it was just indexed above) — either it's the
        # crash-window duplicate a compact leaves behind (identical modulo keys the
        # hot file lacks, silently a no-op here; ``Store.compact`` is what
        # actually cleans those up) or, if it differs, both copies are retained
        # and its structural cause is reported. Only ids with NO hot file are indexed
        # from the archive.
        # Tolerant here only (D4): a line that cannot be read costs that line,
        # and its segment joins the skip list once.
        bad_segments: list[Path] = []
        archived_decisions, archived_domains = self._archived_records(
            tolerate_corrupt_lines=True, bad_segments=bad_segments
        )
        for segment in bad_segments:
            st = archive_stats.get(segment.stem) or stat_entry(segment)
            skip(_ARCHIVE_SUBDIR, segment, SKIP_BAD_ARCHIVE_SEGMENT, st)
        # Built from the files actually indexed, not every stem: an archived
        # copy of a SKIPPED id must still load (design D3).
        hot_decision_ids = indexed_stems["decisions"]
        hot_domain_ids = indexed_stems["domains"]
        for did, payload in archived_decisions.items():
            hot_path = _record_file(self.path, "decisions", did)
            if did in hot_decision_ids:
                difference = hot_archive_difference(
                    json.loads(hot_path.read_text(encoding="utf-8")),
                    payload,
                    LEGACY_DEFAULTS.get("decision"),
                )
                if difference is not None:
                    _warn_hot_archive_mismatch("decision", did, reason=difference)
                continue
            self._index_write_decision(Decision.model_validate(payload))
        for dmid, payload in archived_domains.items():
            hot_path = _record_file(self.path, "domains", dmid)
            if dmid in hot_domain_ids:
                difference = hot_archive_difference(
                    json.loads(hot_path.read_text(encoding="utf-8")),
                    payload,
                    LEGACY_DEFAULTS.get("domain"),
                )
                if difference is not None:
                    _warn_hot_archive_mismatch("domain", dmid, reason=difference)
                continue
            self._index_write_domain(Domain.model_validate(payload))

        for stem, st in archive_stats.items():
            self._record_canonical_stat(_ARCHIVE_SUBDIR, stem, st)
        self._finish_rebuild(skipped, digest, kept)

    def _rebuild_index_in_transaction(self, inv: Inventory, digest: str) -> None:
        """Rebuild the whole index of a format-2 store from the occurrence inventory ``inv``,
        inside the caller's open ``BEGIN IMMEDIATE`` (no ``BEGIN``, no commit: the reload's
        wrapper, or a maintenance run's own mutation, owns the transaction and the commit).

        Every identity is indexed from its effective record (``store_rules.effective_all``: a
        per-record file, else a shard line, else a legacy archive line), so a record only packed
        in a shard loads and a writer's later per-record file wins. An identity the inventory
        quarantined (``Effective.reason`` is set) is left out and joins the skip list once, by
        ``(type, id)``, so every writer and MCP check refuses it. ``canonical_stat`` rows come
        from ``inv.stats``, taken before each read (a shard file under
        ``("shards", <lower-cased name>)``).
        # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§5.3, §5.4, §7.3)
        """
        kept = self._computed_leaf_statuses()
        self._reset_record_tables()
        skipped: list[dict] = []
        stats = inv.stats

        def entry(path: str, reason: str, **extra: str) -> dict:
            _ino, size, mtime_ns = stats.get(path, (0, 0, 0))
            return {"path": path, "reason": reason, "size": size, "mtime_ns": mtime_ns, **extra}

        for rel in sorted(stats):
            key = _canonical_stat_key(rel)
            if key is not None:
                _ino, size, mtime_ns = stats[rel]
                self._record_canonical_stat_values(key[0], key[1], size, mtime_ns)

        by_identity = inv.by_identity()
        effective = effective_all(inv)
        order = ("entity", "decision", "fact", "domain", "bindings")
        for (record_type, record_id), eff in sorted(
            effective.items(),
            key=lambda item: (
                order.index(item[0][0]) if item[0][0] in order else len(order),
                item[0][1],
            ),
        ):
            if eff.reason is not None:
                bad = _offending_occurrence(by_identity[(record_type, record_id)], eff.reason)
                if bad.kind == "file":
                    reason = _file_skip_reason(bad)  # the words a format-1 reload used
                elif eff.reason == "unreadable" and bad.error:
                    reason = bad.error
                else:
                    reason = eff.reason
                skipped.append(entry(bad.path, reason, type=record_type, id=record_id))
                continue
            if eff.raw is None or record_type not in order:
                continue  # no readable occurrence at all
            self._index_effective(record_type, record_id, eff.raw)
            if (
                record_type in ("decision", "domain")
                and eff.source is not None
                and eff.source.kind == "file"
                and isinstance(eff.raw, dict)
            ):
                archived = archive_candidate(by_identity[(record_type, record_id)])
                if archived is not None:
                    difference = hot_archive_difference(
                        eff.raw, archived.raw, LEGACY_DEFAULTS.get(record_type)
                    )
                    if difference is not None:
                        _warn_hot_archive_mismatch(record_type, record_id, reason=difference)

        # An entry with no identity (an unsafe file name) is skipped by its path, as ever.
        for occ in inv.occurrences:
            if occ.kind == "file" and occ.record_id is None and occ.error is not None:
                skipped.append(entry(occ.path, occ.error))
        # Archive segments: one entry per segment holding a line that could not be read, and
        # one for a segment name that is not a regular file.
        bad_segments: dict[str, None] = {}
        for occ in inv.occurrences:
            if occ.kind == "archive" and occ.error is not None:
                _warn_skipped_archive_line(Path(occ.path), f"line {occ.line_no} cannot be read")
                bad_segments[occ.path] = None
        skipped.extend(entry(path, SKIP_BAD_ARCHIVE_SEGMENT) for path in bad_segments)
        skipped.extend(
            entry(rel, NOT_A_FILE_REASON)
            for rel in sorted(stats)
            if rel.startswith(_ARCHIVE_SUBDIR + "/") and rel not in inv.images
        )

        self._finish_rebuild(skipped, digest, kept)

    def _index_effective(self, record_type: str, record_id: str, raw: object) -> None:
        """Index one effective record body (already validated by the inventory)."""
        if record_type == "entity":
            self._index_write_entity(Entity.model_validate(raw))
        elif record_type == "decision":
            self._index_write_decision(Decision.model_validate(raw))
        elif record_type == "fact":
            self._index_write_fact(Fact.model_validate(raw))
        elif record_type == "domain":
            self._index_write_domain(Domain.model_validate(raw))
        else:
            assert record_type == "bindings" and isinstance(raw, list)
            for item in raw:
                self._index_write_binding(
                    AnchorBinding.model_validate({**item, "record_id": record_id})
                )

    def _finish_rebuild(
        self, skipped: list[dict], digest: str, kept: dict[str, tuple[object, str]]
    ) -> None:
        """The end of every rebuild, in its transaction: the slug-conflict notice, the three meta
        stamps, the membership reset and the skip list."""
        # design §6: warn about a cross-branch domain-slug race NOW, with the
        # full, just-merged domain set in hand -- see
        # _compute_domain_slug_conflicts. This is a one-shot stderr notice for
        # whoever's process just did the reload; it is NOT persisted anywhere
        # (see Store.domain_slug_conflicts -- fix, review round 3: a
        # single-clone workflow with nothing else ever busting the digest would
        # otherwise never re-run this, so a resolved conflict could report as
        # unresolved forever. domain_slug_conflicts() recomputes live instead).
        # This also reads the tables THIS transaction just (re)wrote, so it
        # must run before the commit below — outside the transaction it would
        # be reading a rebuild that had already been published, the very race
        # D1 closes.
        for conflict in self._compute_domain_slug_conflicts():
            _warn_domain_slug_conflict(conflict["slug"], conflict["domain_ids"])

        for key, value in (
            ("schema_version", index_stamp(self._requirement, self._major)),
            (_CANONICAL_DIGEST_KEY, digest),
            (VOLATILE_STALE_KEY, "1"),
        ):
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
        self._conn.execute(_BUMP_STALE_GEN_SQL, (VOLATILE_STALE_GEN_KEY,))
        self._keep_leaf_statuses(kept)
        self._uncertify_membership()
        self._conn.execute("DELETE FROM meta WHERE key = ?", (MEMBERSHIP_POPULATED_KEY,))
        # In the reload's own transaction (design D4): the list is exactly as
        # current as the tables it explains.
        if skipped:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (SKIPPED_CANONICAL_KEY, json.dumps(skipped)),
            )
        else:
            self._conn.execute("DELETE FROM meta WHERE key = ?", (SKIPPED_CANONICAL_KEY,))

    def _compute_domain_slug_conflicts(self) -> list[dict]:
        """Slugs currently held by MORE than one LIVE (``proposed``/``accepted`` — the same
        "live" set ``_validate_domain_write``'s all-holders uniqueness query uses) domain at
        once. Superseded/dropped domains intentionally free their slug back up and are
        never part of a conflict — mirrors that method's own status filter exactly, so
        "would this write have been rejected had it happened in one process" and "is this
        flagged as a merge race" never disagree.

        Reads directly off the INDEX (not the canonical files), so it reflects whatever is
        CURRENTLY loaded — every hot file plus every merged-in archive entry, always
        up to date with the running process's own writes too (see ``domain_slug_conflicts``,
        the public, live-computing wrapper around this).

        Returns a list of ``{"slug": str, "domain_ids": list[str]}``, sorted by slug then
        by ``domain_id`` (ULID, so also creation order) for a deterministic report."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT domain_id, slug, status, supersedes FROM domains WHERE status IN (?, ?)",
                (DomainStatus.PROPOSED.value, DomainStatus.ACCEPTED.value),
            ).fetchall()
        return live_slug_conflicts(rows)

    def domain_slug_conflicts(self) -> list[dict]:
        """Slugs currently held by more than one live domain — see
        ``_compute_domain_slug_conflicts`` for the exact definition. Computed LIVE, on
        every call (review round 3 fix: an earlier version cached this at index-reload time
        only, in index meta — but nothing else in a single-clone workflow ever busts the
        digest to force a fresh reload, so a conflict resolved in-process, or even in a
        brand-new process against the same already-fresh store, would have kept reporting
        as unresolved forever). A single indexed ``SELECT`` is cheap enough to run on every
        ``sidegraph-sync`` pass without caching it at all.

        ``sidegraph-sync`` surfaces this list in its report (see
        ``sync.SyncReport.slug_conflicts``); ``Store.__init__`` also warns to stderr the
        moment a cold load/digest-mismatch reload detects one, for a bare CLI invocation
        that never looks at a report at all (see ``_warn_domain_slug_conflict``, called
        from ``_reload_index_from_canonical`` — that warning is a one-shot notice, never
        persisted; this method is the source of truth)."""
        return self._compute_domain_slug_conflicts()

    def _commit(self) -> None:
        self._conn.commit()

    @contextmanager
    def _mutation(self, *, immediate: bool = True, large_cache: bool = False) -> Iterator[None]:
        """Reserve the writer before state checks; only the outermost scope commits.

        SQLite's BEGIN IMMEDIATE serializes separate Store connections before canonical
        publication. The instance RLock serializes threads. Nested calls check the actual
        connection transaction, not depth: an explicitly deferred outer scope may only
        have read, so a nested immediate scope still needs to reserve.

        A failed outermost BEGIN can report StoreBusyError because its body has not run.
        It says nothing about earlier mutations in a multi-step caller. Body and COMMIT
        failures may follow canonical publication, which SQLite rollback cannot undo.
        COMMIT stays inside the try, and BaseException rollback releases the connection
        even on interruption. Every scope that takes the reservation itself re-checks the format
        marker under it, at any depth. Explicit immediate=False is for deferred composition only;
        public canonical writers use the immediate default.

        ``large_cache=True`` raises the page cache to 64 MB until the owning transaction
        commits or rolls back, including when a nested membership pass requested it. This
        prevents dirty-page spills from taking the exclusive lock before the commit.
        See the Graphify upgrade spec D5.3.
        """
        with self._lock:
            self._mutation_depth += 1
            try:
                if large_cache and self._cache_restore is None:
                    self._cache_restore = int(self._conn.execute("PRAGMA cache_size").fetchone()[0])
                    self._conn.execute(f"PRAGMA cache_size = {-_LARGE_PAGE_CACHE_KIB}")
                reserved = False
                if immediate and not self._conn.in_transaction:
                    try:
                        self._conn.execute("BEGIN IMMEDIATE")
                        reserved = True
                    except sqlite3.OperationalError as exc:
                        code = getattr(exc, "sqlite_errorcode", 0)
                        if (
                            self._mutation_depth == 1
                            and isinstance(code, int)
                            and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        ):
                            busy = StoreBusyError("store writer reservation is busy")
                            busy.sqlite_errorcode = code
                            busy.sqlite_errorname = getattr(exc, "sqlite_errorname", "SQLITE_BUSY")
                            raise busy from None
                        raise
                if reserved:
                    # A writer queued on the lock may hold a marker observed before another
                    # process raised the requirement or migrated the store: judge it again now
                    # that this writer is the one. An unchanged marker costs one lstat and a
                    # shard-directory listing. A changed one that is refused leaves the
                    # rollback below nothing to undo; one that is accepted (a format switch)
                    # is cached, and the next refresh reloads the index, as it does for a pull.
                    # A marker Git has unlinked for a checkout is awaited, as at open.
                    if (
                        not os.path.lexists(self.path / _FORMAT_MARKER_NAME)
                        and not self._allow_unmigrated_shards
                    ):
                        checkout_window.await_marker(self.path, creating=self._creating)
                    self._check_requirement()
                yield
                if self._mutation_depth == 1:
                    self._commit()
            except BaseException as failure:
                self._drop_twin_map()
                if self._mutation_depth == 1:
                    self._conn.rollback()
                    self._give_up_after_lock_refusal(failure)
                raise
            finally:
                if self._mutation_depth == 1 and self._cache_restore is not None:
                    previous, self._cache_restore = self._cache_restore, None
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute(f"PRAGMA cache_size = {previous}")
                self._mutation_depth -= 1

    @contextmanager
    def _savepoint(self) -> Iterator[None]:
        """A rollback-able scope inside an open ``_mutation()``: an exception undoes only the
        writes made inside it, and the outer transaction goes on (SQLite ``SAVEPOINT``). A
        nested ``_mutation()`` inside it joins the outer transaction, as everywhere.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.3)"""
        with self._lock:
            if not self._conn.in_transaction:
                raise RuntimeError("_savepoint needs an open _mutation()")
            self._savepoint_seq += 1
            name = f"sg_{self._savepoint_seq}"
            self._conn.execute(f"SAVEPOINT {name}")
            try:
                yield
            except BaseException:
                # An error SQLite answers by rolling the whole transaction back leaves nothing
                # to roll back to; the caller sees the original error either way.
                self._drop_twin_map()
                if self._conn.in_transaction:
                    self._conn.execute(f"ROLLBACK TO {name}")
                    self._conn.execute(f"RELEASE {name}")
                raise
            self._conn.execute(f"RELEASE {name}")

    def ensure_lexical_generation(self) -> bool:
        """Install optional ranked-read invalidation without waiting for a competing writer."""
        with self._lock:
            identity = self._lexical_index_identity
            if identity is None or identity != _store_root_identity(self.path / "index.db"):
                return False
            if lexical_generation.stamp(self._conn, identity) is not None:
                return True
            if self._conn.in_transaction or self._lexical_read_only:
                return False
            timeout = self._conn.execute("PRAGMA busy_timeout").fetchone()[0]
            self._conn.execute("PRAGMA busy_timeout = 0")
            try:
                with self._mutation():
                    if lexical_generation.stamp(self._conn, identity) is not None:
                        return True
                    if not lexical_generation.install(self._conn):
                        return False
                    # Check what installation actually consumed before committing it.
                    pages, limit, free = (
                        self._conn.execute(f"PRAGMA {name}").fetchone()[0]
                        for name in ("page_count", "max_page_count", "freelist_count")
                    )
                    if limit - pages + free < 5:
                        raise _LexicalReserveError
                    return True
            except _LexicalReserveError:
                return False
            except sqlite3.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", 0) & 0xFF
                if code == sqlite3.SQLITE_READONLY:
                    self._lexical_read_only = True
                if code not in (
                    sqlite3.SQLITE_BUSY,
                    sqlite3.SQLITE_LOCKED,
                    sqlite3.SQLITE_READONLY,
                    sqlite3.SQLITE_CANTOPEN,
                ):
                    raise
                return False
            finally:
                self._conn.execute(f"PRAGMA busy_timeout = {timeout}")

    def lexical_read_version(self) -> tuple[int, int]:
        """Fence candidate reads against writes on this handle and on other connections."""
        with self._lock:
            version = self._conn.execute("PRAGMA data_version").fetchone()[0]
            return version, self._conn.total_changes

    @contextmanager
    def lexical_read_snapshot(
        self, candidate_version: tuple[int, int], *, use_cache: bool
    ) -> Iterator[tuple[lexical_generation.LexicalCacheKey | None, tuple[int, int]]]:
        """Pin the index and reuse legacy candidates only if their version still holds."""
        with self._lock:
            if self.lexical_read_version() != candidate_version:
                raise RuntimeError("ranked candidates changed before lexical snapshot")
            own = not self._conn.in_transaction
            cache_ready = False
            read_only = False
            if own and use_cache:
                # Installing the cache can change only derived generation state on this handle.
                # A failed install still permits a fresh read of the scoring inputs.
                with contextlib.suppress(Exception):
                    read_only = self._lexical_read_only or bool(
                        self._conn.execute("PRAGMA query_only").fetchone()[0]
                    )
                    if not read_only:
                        cache_ready = self.ensure_lexical_generation()
                        read_only = self._lexical_read_only
            if own:
                self._conn.execute("BEGIN DEFERRED")
            expected = (candidate_version[0], self._conn.total_changes)
            try:
                # BEGIN DEFERRED alone does not pin the database.
                self._conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
                if self.lexical_read_version() != expected:
                    raise RuntimeError("ranked candidates changed while opening lexical snapshot")
                stamp: lexical_generation.LexicalCacheKey | None = None
                identity = self._lexical_index_identity
                if (cache_ready or read_only) and identity is not None:
                    with contextlib.suppress(Exception):
                        if identity == _store_root_identity(self.path / "index.db"):
                            # On this read-only handle every change requires a new snapshot,
                            # even when a writer changes only non-searchable data.
                            stamp = (
                                expected
                                if read_only
                                else lexical_generation.stamp(self._conn, identity)
                            )
                yield stamp, expected
            finally:
                if own:
                    self._conn.rollback()
            if self.lexical_read_version() != expected:
                raise RuntimeError("ranked candidates changed during lexical snapshot")

    # -- index writers (derived; index.db only) ------------------------------

    def _index_write_entity(self, entity: Entity) -> None:
        self._drop_twin_map()
        self._conn.execute(
            "INSERT INTO entities (entity_id, canonical_name, data) VALUES (?, ?, ?) "
            "ON CONFLICT(entity_id) DO UPDATE SET canonical_name=excluded.canonical_name, "
            "data=excluded.data",
            (entity.entity_id, entity.canonical_name, entity.model_dump_json()),
        )

    def _index_write_decision(self, decision: Decision) -> None:
        self._conn.execute(
            "INSERT INTO decisions (id, status, supersedes, data) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, data=excluded.data",
            (
                decision.id,
                decision.status.value,
                decision.supersedes,
                decision.model_dump_json(),
            ),
        )

    def _index_write_fact(self, fact: Fact) -> None:
        self._conn.execute(
            "INSERT INTO facts (id, status, supersedes, data) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, data=excluded.data",
            (
                fact.id,
                fact.status.value,
                fact.supersedes,
                fact.model_dump_json(),
            ),
        )

    def _index_write_domain(self, domain: Domain) -> None:
        self._conn.execute(
            "INSERT INTO domains (domain_id, slug, status, supersedes, data) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(domain_id) DO UPDATE SET slug=excluded.slug, "
            "status=excluded.status, supersedes=excluded.supersedes, data=excluded.data",
            (
                domain.domain_id,
                domain.slug,
                domain.status.value,
                domain.supersedes,
                domain.model_dump_json(),
            ),
        )

        if domain.status != DomainStatus.ACCEPTED:
            # Only an accepted domain has members: a drop or a supersede ends them here, in the
            # status change's own transaction.
            self._conn.execute(
                "DELETE FROM domain_members WHERE domain_id = ?", (domain.domain_id,)
            )

    def _uncertify_membership(self) -> None:
        """Uncertify the membership index: delete its certification and any recorded failure.
        Called inside the caller's own transaction (a domain status change's ``_mutation()``,
        the reload), so it commits or rolls back with it. Accepted domains' memberships depend
        on one another (a covered domain's snapshot entries go to its one accepted heir; two
        heirs hold none), so any status change uncertifies every domain.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.3)"""
        self._conn.execute(
            "DELETE FROM meta WHERE key IN (?, ?)", (MEMBERSHIP_STAMP_KEY, MEMBERSHIP_FAILED_KEY)
        )

    def _index_write_binding(self, binding: AnchorBinding) -> None:
        self._conn.execute(
            "INSERT INTO anchor_bindings (record_id, entity_id, data) VALUES (?, ?, ?) "
            "ON CONFLICT(record_id, entity_id) DO UPDATE SET data=excluded.data",
            (binding.record_id, binding.entity_id, binding.model_dump_json()),
        )

    def _index_get_binding(self, record_id: str, entity_id: str) -> AnchorBinding | None:
        row = self._conn.execute(
            "SELECT data FROM anchor_bindings WHERE record_id = ? AND entity_id = ?",
            (record_id, entity_id),
        ).fetchone()
        return AnchorBinding.model_validate_json(row["data"]) if row else None

    # -- entities -------------------------------------------------------------

    def upsert_entity(self, entity: Entity) -> Entity:
        """Persist an entity. Entities are created lazily by the capture path.

        The canonical file (``entities/<id>.json`` — identity only) is written ONLY when
        the entity is new, or one of its identity fields actually changed (e.g. a rename
        that moves its ``descriptor`` — see ``sync.rebind_entity``'s "moved" outcome). A
        pure engine-mapping refresh (``last_seen_node_id``/``last_seen_graph_version``/
        ``last_seen_community`` — see ``sync.py``) touches ONLY the index; the committed
        file is untouched (design §1: "sync never writes a committed file again").

        DERIVED entities (``community:*`` abstract entities — see ``_is_derived_entity``)
        never get a canonical file either, even on this direct path: the guard lives HERE,
        not just in ``get_or_create_abstract_entity``'s caller-side special case, so any
        current or future caller that constructs a brand-new ``community:*`` ``Entity`` and
        upserts it directly gets the same index-only treatment — the invariant is airtight
        by construction, not by caller discipline (see design/superpowers/specs/
        2026-07-10-derived-community-bindings-design.md)."""
        with self._mutation():
            existing = self.get_entity(entity.entity_id)
            identity_changed = existing is None or _entity_identity_payload(
                existing
            ) != _entity_identity_payload(entity)
            if identity_changed and not _is_derived_entity(entity):
                self._write_entity_canonical(entity)
                self._touch_digest()
            if existing is not None and existing.descriptor != entity.descriptor:
                # The leaf statuses the index holds for this entity were computed for the old
                # descriptor. Mark it: the next rebuild keeps no status for it, and the hook
                # index stops reading a kept one. A sync that moves a descriptor is marked
                # too, which costs that entity one cold window.
                self._conn.execute(
                    CLAIM_META_SQL, (DESCRIPTOR_CHANGED_PREFIX + entity.entity_id, "1")
                )
            self._index_write_entity(entity)
        return entity

    def get_entity(self, entity_id: str) -> Entity | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM entities WHERE entity_id = ?", (entity_id,)
            ).fetchone()
        return Entity.model_validate_json(row["data"]) if row else None

    def descriptor_lookup(self) -> DescriptorLookup:
        """Create a cheap, operation-scoped lazy descriptor lookup."""
        return DescriptorLookup(self)

    def find_entity(self, name: str, file_path: str | None) -> Entity | None:
        """Dedup lookup by canonical name + file_path (see schema.canonicalize).

        Deterministic under a duplicate (design D4): a duplicate logical identity is LEGAL
        (two branches each minting the same name produce two ULIDs -> two files -> a clean
        git merge, see D2), so more than one row can match here. The LOWEST ``entity_id``
        wins — ULIDs sort lexicographically by mint time, so "lowest" means "the one that
        existed first", and it is stable across processes and index rebuilds. Without this,
        a bare table scan returns whichever row SQLite happens to hand back first, which is
        an accident of insertion order, not a rule — see
        ``tests/test_entity_duplicate_resolution.py``'s inversion construction, which pins
        exactly that. Still a full Python scan (real, and a separate change — see spec §5);
        not this wave's subject.

        Both sides are folded by ``schema.file_anchor_name``; under several matches the
        basename spelling wins, then the lowest id."""
        target = canonicalize(file_anchor_name(name, file_path))
        with self._lock:
            rows = self._conn.execute("SELECT data FROM entities").fetchall()
        matches: list[Entity] = []
        for row in rows:
            e = Entity.model_validate_json(row["data"])
            desc_file = e.descriptor.file_path if e.descriptor else None
            if desc_file == file_path and _identity_name(e) == target:
                matches.append(e)
        return min(matches, key=_lookup_preference) if matches else None

    def get_or_create_entity(self, descriptor: Descriptor) -> Entity:
        """Atomic get-or-create for a CONCRETE entity (design D3).

        The lookup and the mint run in one ``BEGIN IMMEDIATE`` transaction, so a second
        process cannot execute its own lookup in between and mint a rival id for the same
        logical entity — ``self._lock`` is per-instance and never protected against that
        (external review, finding 2; see ``get_or_create_abstract_entity``'s docstring for
        the full mechanism). Collapses the longhand ``find_entity`` + ``upsert_entity``
        sequence that used to be written out at two call sites (``anchoring.py``,
        ``capture.py``) onto one place, so a third caller cannot repeat the same omission.

        The nested ``upsert_entity`` runs at depth 2 — it neither begins nor commits.

        A descriptor with NO ``file_path`` falls back to a name-only lookup before minting.
        ``find_entity`` matches on name AND path, so a path-less descriptor could never find
        the entity that already existed for that symbol with a real path — it minted a
        path-less twin that resolves to nothing in the graph, hiding every decision anchored
        through it (38 twin names across the four committed stores). ``doc_import`` produces
        exactly such descriptors for backticked mentions: it has no path it could know.
        Adoption requires the candidates to agree on ONE path — a name owned by two files is
        genuinely ambiguous and keeps the old behaviour rather than guessing (measured: all
        38 were unambiguous). Abstract entities carry no descriptor and are never adopted."""
        with self._mutation(immediate=True):
            existing = self.resolve_descriptor(descriptor.name, descriptor.file_path)
            if existing is not None:
                return existing
            name = file_anchor_name(descriptor.name, descriptor.file_path)
            if name != descriptor.name:
                descriptor = Descriptor(name=name, file_path=descriptor.file_path)
            return self.upsert_entity(Entity(canonical_name=descriptor.name, descriptor=descriptor))

    def resolve_descriptor(self, name: str, file_path: str | None) -> Entity | None:
        """One descriptor -> one existing entity: the lookup EVERY caller must use, read or
        write, or the two disagree.

        ``get_or_create_entity``'s find-half, exposed so the read path resolves a descriptor
        to the same entity the write path bound it to. Splitting them is how the twin bug
        worked in the first place, and re-splitting them broke capture's dedup: once the
        write adopts the carrier, a reader still keying on ``(name, None)`` finds nothing,
        so an identical re-proposal sails through ``_is_duplicate``/``_is_duplicate_fact``
        (external review, finding 1 — demonstrated, not theorised). Returns None when the
        descriptor names nothing yet; only ``get_or_create_entity`` mints.

        ONE scan for the path-less case, not two. This retained scan is the read/write
        equivalence oracle; retrieval uses ``DescriptorLookup`` to avoid repeating it per graph
        node. Asking ``_adopt_path_carrying_entity`` and then falling back to ``find_entity``
        would scan twice; both answers come out of the same candidate list instead.

        ``""`` counts as no path. Graphify emits ``source_file: ""`` — an empty STRING, not
        a missing key — for every path-less node (measured: 6646/6646 in airflow's graph,
        45/45 in this repo's), so a reader-fed lookup arrives as ``(name, "")``. Keying
        adoption on ``is None`` alone left the read path inert while the write path adopted,
        which is the very split this method exists to close; ``retrieval.py`` already
        documents the same trap for its own truthiness check. No entity can carry ``""`` as
        its ``file_path`` (descriptors hold a real path or None), so folding the two costs
        nothing elsewhere."""
        if file_path:
            return self.find_entity(name, file_path)
        candidates = self.find_entities_by_name(name)
        return _choose_pathless(candidates)

    def _adopt_path_carrying_entity(self, candidates: list[Entity]) -> Entity | None:
        """The CONCRETE entity a path-less descriptor should adopt, out of ``candidates``
        (every entity sharing its canonical name), when they agree on exactly one path.
        Returns None when nothing carries a path, or when two files do — the caller then
        falls back to the plain path-less lookup. Ties on one path resolve by lowest
        ``entity_id``, the store's one duplicate rule (design D4)."""
        return _choose_path_carrier(candidates)

    def find_entities_by_name(self, name: str) -> list[Entity]:
        """Name-only scan across all entities, ignoring ``file_path`` — the fallback
        ``find_entity`` (the MCP tool) uses when no exact descriptor match exists. May
        return more than one entity when a name is reused across files; the caller decides
        whether that's ambiguous (never guess which one the query meant)."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM entities").fetchall()
        out: list[Entity] = []
        for row in rows:
            e = Entity.model_validate_json(row["data"])
            _name, e_file = _descriptor_name_and_path(e)
            # The query is folded against each candidate's own file: a path-less
            # ``sidegraph/cli.py`` names ``cli.py`` only in a file whose path ends with it.
            if canonicalize(file_anchor_name(name, e_file)) == _identity_name(e):
                out.append(e)
        return out

    def identity_members(self, entity: Entity) -> list[Entity]:
        """``entity`` and its spelling twins: the entities of the same kind with the same folded
        name and the same file, ``entity`` itself included (lowest preference first). A record
        bound to a losing twin is reached through any member.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D2)"""
        key = (entity.kind, _identity_name(entity), _descriptor_name_and_path(entity)[1])
        with self._lock:
            rows = self._conn.execute("SELECT data FROM entities").fetchall()
        members = [Entity.model_validate_json(row["data"]) for row in rows]
        out = [
            e
            for e in members
            if (e.kind, _identity_name(e), _descriptor_name_and_path(e)[1]) == key
        ]
        if not any(e.entity_id == entity.entity_id for e in out):
            out.append(entity)
        return sorted(out, key=_lookup_preference)

    def find_identities_by_name(self, name: str) -> list[Entity]:
        """``find_entities_by_name`` with spelling twins read as one identity: one entity per
        kind, folded name and file, the one lookups prefer (``_lookup_preference``). Two entries
        are two files (or two kinds), which a caller must not choose between.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D2)"""
        best: dict[tuple[EntityKind, str, str | None], Entity] = {}
        for e in sorted(self.find_entities_by_name(name), key=_lookup_preference):
            _name, file_path = _descriptor_name_and_path(e)
            best.setdefault((e.kind, _identity_name(e), file_path), e)
        return list(best.values())

    def get_or_create_abstract_entity(self, canonical_name: str) -> Entity:
        """Get-or-create an abstract Entity (community / domain / tag / initiative anchor).
        Reused.

        The whole check-then-create sequence runs inside ONE ``BEGIN IMMEDIATE`` transaction
        (design D1/D3, entity-identity-uniqueness spec), not merely under ``self._lock``:
        ``self._lock`` is per-``Store``-instance, so it serializes two THREADS sharing one
        instance but does nothing at all across two separate ``Store`` instances (an MCP
        server, a hook, and a CLI each hold their own) — those raced their lookups straight
        through it and each minted a different id for the same logical entity (external
        review, finding 2). ``BEGIN IMMEDIATE`` takes SQLite's write lock before the lookup
        even runs, so a second connection's own ``BEGIN IMMEDIATE`` blocks until this one
        commits, and its lookup then sees this one's row instead of racing it.

        ``community:*`` names are DERIVED (see ``_is_derived_entity``): the new entity gets
        an index row only — never an ``entities/<id>.json`` canonical file — since Leiden
        renumbers communities on every rebuild and a committed file would just accumulate
        one dead entity per renumbering forever. Every other abstract name (``domain:*``,
        ``tag:*``, initiative anchors, ...) is unchanged: a brand-new one still writes its
        canonical file. The derived check itself now lives entirely in ``upsert_entity``
        (see its docstring) — this just calls it unconditionally. The nested
        ``upsert_entity`` runs at depth 2 — it neither begins nor commits (see
        ``_mutation``).

        Deterministic under a duplicate (design D4): sorts matches and returns the LOWEST
        ``entity_id`` — see ``find_entity``'s docstring for why. Left unsorted, this inline
        lookup could disagree with ``find_abstract_entity``'s own read path about which
        duplicate wins; sorting both the same way means the create path and the read path
        always agree."""
        with self._mutation(immediate=True):
            rows = self._conn.execute(
                "SELECT data FROM entities WHERE canonical_name = ?", (canonical_name,)
            ).fetchall()
            matches = [
                e
                for e in (Entity.model_validate_json(row["data"]) for row in rows)
                if e.kind == EntityKind.ABSTRACT
            ]
            if matches:
                return min(matches, key=lambda e: e.entity_id)
            entity = Entity(canonical_name=canonical_name, kind=EntityKind.ABSTRACT)
            return self.upsert_entity(entity)

    # -- decisions ----------------------------------------------------------

    def _check_supersede_target(
        self,
        table: str,
        id_col: str,
        noun: str,
        new_id: str,
        new_status: str,
        target_id: str,
        target_status: str,
        target_open: bool,
        *,
        allow_dropped: bool = False,
    ) -> None:
        """The write-time supersession invariant (decisions, facts, domains):

        A. a record is superseded only while it is the LIVE HEAD (``accepted`` and open).
           A pending proposal is refused ("drop it and propose again, or ratify it first");
           a closed record is refused with its live successor named when one can be found.
           ``allow_dropped`` is the one exception: a ``dropped`` domain may still be
           superseded (the mass-drop recovery).
        B. a record has at most one pending successor: ANY further successor (proposed, or
           accepted, which would strand the pending one) is refused while one exists —
           for a dropped domain too.

        Reads the ``supersedes`` column of ``table``; nothing is written."""
        if not (allow_dropped and target_status == "dropped"):
            if target_status == "proposed":
                raise SupersessionConflictError(
                    f"{noun} {target_id} is a pending proposal; amend it by dropping it and "
                    "proposing again, or ratify it first; if you did not write it in this "
                    "session, tell the owner",
                    reason="pending_proposal",
                    pending=target_id,
                )
            if target_status != "accepted" or not target_open:
                head = self._live_head_after(table, id_col, target_id)
                raise SupersessionConflictError(
                    f"{noun} {target_id} is no longer current; supersede its live successor "
                    f"{head} instead"
                    if head
                    else f"{noun} {target_id} is no longer current and cannot be superseded",
                    reason="not_current",
                    head=head,
                )
        pending = self._pending_successor(table, id_col, target_id, exclude_id=new_id)
        if pending is not None:
            raise SupersessionConflictError(
                f"{noun} {target_id} already has a pending successor {pending}; it waits for "
                "the owner's verdict. Tell the owner: it must be ratified or dropped first. Do "
                "not drop it yourself",
                reason="pending_successor",
                pending=pending,
            )

    def _pending_successor(
        self, table: str, id_col: str, record_id: str, *, exclude_id: str | None = None
    ) -> str | None:
        """The id of a ``proposed`` record superseding ``record_id`` (lowest id), or ``None``."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {id_col} FROM {table} WHERE supersedes = ? AND status = 'proposed' "
                f"AND {id_col} != ? ORDER BY {id_col} LIMIT 1",
                (record_id, exclude_id or ""),
            ).fetchone()
        return row[id_col] if row is not None else None

    def pending_decision_successor(
        self, decision_id: str, *, exclude_id: str | None = None
    ) -> str | None:
        """The id of a pending (``proposed``) decision superseding ``decision_id``, if any
        (other than ``exclude_id``)."""
        return self._pending_successor("decisions", "id", decision_id, exclude_id=exclude_id)

    def live_heads_after(
        self, record_ids: Iterable[str], *, fact: bool = False, at: datetime
    ) -> dict[str, str | None]:
        """For each id, the live head of the chain that continues that decision (or fact, with
        ``fact=True``) as a READER counts it: the last ``accepted`` record the ``supersedes``
        links lead to whose ``valid_to`` is unset or later than ``at``, or ``None`` when no
        branch holds one. This is the read side's "live" (a record is current until its
        ``valid_to`` passes); the write side's walk (``_live_head_after``) names only a record
        with no ``valid_to`` at all. The ids share one read of each record's successors, so a
        call costs one read per chain member however many of its members are asked about.
        Read-only.
        see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D7)
        """
        table = "facts" if fact else "decisions"
        children: dict[str, list[sqlite3.Row]] = {}

        def current(valid_to: str | None) -> bool:
            return valid_to is None or datetime.fromisoformat(valid_to) > at

        return {
            record_id: self._chain_head(table, "id", record_id, current, children)
            for record_id in dict.fromkeys(record_ids)
        }

    def _live_head_after(self, table: str, id_col: str, record_id: str) -> str | None:
        """The live head of the chain that continues ``record_id``: walk ALL of its
        ``accepted`` or ``superseded`` successors breadth-first (a merge can fork a chain;
        a visited set ends any cycle, so the walk is bounded by the table) and return the
        last ``accepted`` AND open record met (a closed one is passed through, never named),
        or ``None`` when no branch holds one. A domain has no ``valid_to``: always open."""
        return self._chain_head(table, id_col, record_id, lambda valid_to: valid_to is None, {})

    def _chain_head(
        self,
        table: str,
        id_col: str,
        record_id: str,
        is_open: Callable[[str | None], bool],
        children: dict[str, list[sqlite3.Row]],
    ) -> str | None:
        """The breadth-first walk of ``_live_head_after``; ``is_open`` says whether a record
        with this ``valid_to`` (or ``None``) can be named. ``children`` caches the successor
        rows read so far, by id: a caller walking several chains that share members passes one
        dict and reads each member's successors once."""
        head, seen, frontier = None, {record_id}, [record_id]
        while frontier:
            level: list[str] = []
            for current in frontier:
                rows = children.get(current)
                if rows is None:
                    with self._lock:
                        rows = children[current] = self._conn.execute(
                            f"SELECT {id_col}, status, json_extract(data, '$.valid_to') "
                            f"AS valid_to FROM {table} WHERE supersedes = ? "
                            f"AND status IN ('accepted', 'superseded') ORDER BY {id_col}",
                            (current,),
                        ).fetchall()
                for row in rows:
                    if row[id_col] in seen:
                        continue
                    seen.add(row[id_col])
                    level.append(row[id_col])
                    if row["status"] == "accepted" and is_open(row["valid_to"]):
                        head = row[id_col]
            frontier = level
        return head

    def _refuse_stale_predecessor(
        self,
        table: str,
        id_col: str,
        noun: str,
        record_id: str,
        predecessor_id: str,
        predecessor_status: str,
    ) -> None:
        """Refuse to accept ``record_id`` when its predecessor cannot be closed by it: the
        predecessor is itself still ``proposed`` (accepting would leave the accepted record it
        ultimately replaces open beside it), or the chain from the predecessor already has
        another live head (accepting too would leave two contradictory live successors).
        A dropped/rejected predecessor with no live head is fine: nothing to close."""
        if predecessor_status == "proposed":
            raise SupersessionConflictError(
                f"{noun} {record_id!r} cannot be ratified: its predecessor {predecessor_id} "
                "is still proposed; ratify or drop it first",
                reason="pending_proposal",
                pending=predecessor_id,
            )
        head = self._live_head_after(table, id_col, predecessor_id)
        if head is not None and head != record_id:
            raise SupersessionConflictError(
                f"{noun} {record_id!r} cannot be ratified: {predecessor_id} is already "
                f"superseded by {head}; supersede that one instead",
                reason="not_current",
                head=head,
            )

    def add_decision(self, decision: Decision) -> Decision:
        """Append a decision, enforcing the write-path invariants.

        One rule: a predecessor closes when its successor becomes accepted. If ``decision``
        supersedes another and is written in any status except ``proposed`` (``accepted``,
        or ``rejected`` for a doc-import ``status: rejected``), the predecessor is closed
        (its ``valid_to`` is set and its status flipped to ``superseded``) in the same
        transaction, at ``max(decision.valid_from, predecessor.valid_from)`` — keeping the
        "a superseded decision must have a successor" invariant true at all times. A
        ``proposed`` successor closes nothing: the predecessor stays exactly as it is
        until :meth:`ratify` accepts the successor, and :meth:`drop` never touches it.

        The close only ever applies to a predecessor that is STILL OPEN (``accepted`` or
        ``proposed``); a terminal one is never rewritten (its hot file may already sit in an
        archive segment — see :meth:`compact`). A terminal or pending target is in any case
        refused up front by :meth:`_check_supersede_target`: only the live head is superseded.

        The SUCCESSOR is written FIRST, and the predecessor is only flipped afterwards
        (mirrors :meth:`ratify`'s order): if the successor's write fails partway, nothing
        has flipped the predecessor's canonical file yet, so the store is left in the
        tolerated "deferred supersession" shape (both records still live, successor simply
        absent) rather than a durable "superseded with zero successors" record that a later
        digest reload would silently adopt as-is.

        The existence check below (``supersedes`` must reference a real decision) runs for
        every status; only the CLOSE side effect depends on it. See :meth:`ratify` for the
        deferred close and its two refusals.

        Raises if ``decision.id`` already exists: this method is append-only, and without
        the guard an existing id would silently rewrite the row via the ``ON CONFLICT DO
        UPDATE`` in ``_write_decision``, erasing history. Nothing legitimate re-adds the
        same id — ``ratify``/``drop`` and the supersede path above call ``_write_decision``
        directly.
        """
        with self._mutation():
            if self.get_decision(decision.id) is not None:
                raise ValueError(
                    f"decision {decision.id} already exists — add_decision is append-only; "
                    "use its supersedes field or ratify/drop instead"
                )
            predecessor = None
            if decision.supersedes:
                predecessor = self.get_decision(decision.supersedes)
                if predecessor is None:
                    raise ValueError(
                        f"supersedes references unknown decision {decision.supersedes!r}"
                    )
                self._check_supersede_target(
                    "decisions",
                    "id",
                    "decision",
                    decision.id,
                    decision.status.value,
                    predecessor.id,
                    predecessor.status.value,
                    predecessor.valid_to is None,
                )

            self._write_decision(decision)

            if (
                decision.status != DecisionStatus.PROPOSED
                and predecessor is not None
                and predecessor.status in (DecisionStatus.ACCEPTED, DecisionStatus.PROPOSED)
            ):
                predecessor.status = DecisionStatus.SUPERSEDED
                predecessor.valid_to = predecessor.valid_to or max(
                    decision.valid_from, predecessor.valid_from
                )
                self._write_decision(predecessor)
        return decision

    def _write_decision(self, decision: Decision) -> None:
        with self._lock:
            self._write_decision_canonical(decision)
            self._index_write_decision(decision)
            self._touch_digest()

    def _write_fact(self, fact: Fact) -> None:
        with self._lock:
            self._write_fact_canonical(fact)
            self._index_write_fact(fact)
            self._touch_digest()

    def get_decision(self, decision_id: str) -> Decision | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM decisions WHERE id = ?", (decision_id,)
            ).fetchone()
        return Decision.model_validate_json(row["data"]) if row else None

    def iter_decisions(self) -> Iterator[Decision]:
        with self._lock:
            rows = self._conn.execute("SELECT data FROM decisions").fetchall()
        for row in rows:
            yield Decision.model_validate_json(row["data"])

    def decisions_by_source(self, source: str) -> list[Decision]:
        """Every non-superseded decision of one provenance source, in one scan.

        The rationale importer reads its two idempotency keys once per run. Rejected and
        deprecated imports remain keys, as do accepted records and pending proposals.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM decisions WHERE status != ?",
                (DecisionStatus.SUPERSEDED.value,),
            ).fetchall()
        out: list[Decision] = []
        for row in rows:
            decision = Decision.model_validate_json(row["data"])
            if decision.provenance.source == source:
                out.append(decision)
        return out

    def find_decisions_by_ref(
        self, source: str, ref: str, *, statuses: tuple[DecisionStatus, ...] | None = None
    ) -> list[Decision]:
        """Idempotency lookup for doc-import (see doc_import.py): EVERY OPEN (status
        ``accepted`` or ``proposed``) decision whose ``provenance.source`` equals
        ``source`` and whose ``provenance.ref`` equals ``ref`` — title-AGNOSTIC.
        The rationale importer never supersedes and uses its title/ref key or exact
        context plus an engine-label comparison (``decisions_by_source``);
        doc-import must find every CURRENTLY-OPEN record for a given doc path, even when
        titles differ (the doc was edited) or a proposal is still awaiting ratification.

        Replaces the former singular ``find_decision_by_ref`` (returned only the FIRST
        non-superseded match in whatever order sqlite's full-table scan happened to
        produce). That was the root cause of a real regression: with ``--propose``, an
        edited ref can have TWO open records at once — a still-``accepted`` predecessor
        and a newer ``proposed`` draft — and the single-result lookup would return
        whichever came first in scan order (typically the older accepted row, since it was
        inserted first), silently hiding the pending proposal from the idempotency check.
        Re-running the importer then compared the fresh parse against the WRONG record,
        never matched, and proposed a fresh duplicate every single run. Returning the full
        set lets the caller compare against every open record and pick the right
        predecessor deliberately instead of trusting scan order.

        ``rejected`` (a human explicitly declined it via ``ratify``/``drop``) and
        ``superseded`` records are excluded — a dead-end draft or a closed predecessor
        must never block or feed a fresh import; only genuinely open state counts.

        ``statuses`` overrides that default set. Doc-import passes ``REJECTED`` alongside
        the open ones: a rejected record is invisible to the default filter, so an
        unchanged ``status: rejected`` document was re-imported as a brand-new record on
        every single run (review finding 1 — three runs, three identical records, and the
        report line said "0 existing").

        Deterministic order: sorted by ``id`` ascending (a ULID, so this is also creation
        order — oldest first). Full-table scan, like ``decisions_by_source``; same
        volume rationale.
        """
        wanted = statuses or (DecisionStatus.ACCEPTED, DecisionStatus.PROPOSED)
        placeholders = ", ".join("?" for _ in wanted)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT data FROM decisions WHERE status IN ({placeholders})",
                tuple(st.value for st in wanted),
            ).fetchall()
        out: list[Decision] = []
        for row in rows:
            d = Decision.model_validate_json(row["data"])
            if d.provenance.source == source and d.provenance.ref == ref:
                out.append(d)
        out.sort(key=lambda d: d.id)
        return out

    # -- facts ----------------------------------------------------------------
    #
    # Append-only, mirroring decisions: add_fact writes a brand-new row; supersession
    # closes the predecessor (status -> superseded) and writes the successor first, in the
    # same transaction (see add_decision for the parallel). A fact's `supports` links it to
    # the decision(s) it informed — every id must reference an existing Decision.

    def add_fact(self, fact: Fact) -> Fact:
        """Append a fact, enforcing the write-path invariants — mirrors :meth:`add_decision`.

        Every id in ``fact.supports`` must reference an existing :class:`Decision` (facts
        inform decisions; the reverse link isn't a thing). If ``fact`` supersedes another
        fact, the predecessor is closed (``valid_to`` set, status flipped to
        ``superseded``) in the same transaction — same "a superseded record must have a
        successor" guarantee ``add_decision`` gives, the same STILL-OPEN guard (only a
        predecessor with status ``accepted``/``proposed`` is closed) and the same rule: a
        ``proposed`` successor closes nothing until it is ratified. The SUCCESSOR is
        written FIRST, mirroring ``add_decision``'s crash-ordering rationale.

        Raises if ``fact.id`` already exists: append-only, mirroring ``add_decision`` — an
        existing id must never be silently rewritten via ``_index_write_fact``'s
        ``ON CONFLICT DO UPDATE``.
        """
        with self._mutation():
            if self.get_fact(fact.id) is not None:
                raise ValueError(
                    f"fact {fact.id} already exists — add_fact is append-only; "
                    "use its supersedes field instead"
                )
            missing = [i for i, sid in enumerate(fact.supports) if self.get_decision(sid) is None]
            if missing:
                raise UnknownSupportError(missing)

            predecessor = None
            if fact.supersedes:
                predecessor = self.get_fact(fact.supersedes)
                if predecessor is None:
                    raise ValueError(f"supersedes references unknown fact {fact.supersedes!r}")
                self._check_supersede_target(
                    "facts",
                    "id",
                    "fact",
                    fact.id,
                    fact.status.value,
                    predecessor.id,
                    predecessor.status.value,
                    predecessor.valid_to is None,
                )

            self._write_fact(fact)

            if (
                fact.status != DecisionStatus.PROPOSED
                and predecessor is not None
                and predecessor.status in (DecisionStatus.ACCEPTED, DecisionStatus.PROPOSED)
            ):
                predecessor.status = DecisionStatus.SUPERSEDED
                predecessor.valid_to = predecessor.valid_to or max(
                    fact.valid_from, predecessor.valid_from
                )
                self._write_fact(predecessor)
        return fact

    def get_fact(self, fact_id: str) -> Fact | None:
        with self._lock:
            row = self._conn.execute("SELECT data FROM facts WHERE id = ?", (fact_id,)).fetchone()
        return Fact.model_validate_json(row["data"]) if row else None

    def close_superseded_predecessor(self, successor_id: str) -> Decision | Fact:
        """Finish an interrupted supersession after its accepted successor was published.

        Call after refreshing the store from canonical files. Returns the closed predecessor.
        See design/superpowers/specs/2026-11-17-portal-design.md (D8).
        """
        with self._mutation():
            successor = self.get_decision(successor_id) or self.get_fact(successor_id)
            if successor is None or successor.status != DecisionStatus.ACCEPTED:
                raise ValueError(f"successor {successor_id!r} is missing or not accepted")
            if not successor.supersedes or successor.supersedes == successor_id:
                raise ValueError(f"successor {successor_id!r} does not name a predecessor")
            predecessor: Decision | Fact | None
            if isinstance(successor, Decision):
                predecessor = self.get_decision(successor.supersedes)
            else:
                predecessor = self.get_fact(successor.supersedes)
            if (
                predecessor is None
                or predecessor.status != DecisionStatus.ACCEPTED
                or predecessor.valid_to is not None
            ):
                raise ValueError(f"predecessor {successor.supersedes!r} is missing or not open")
            predecessor.status = DecisionStatus.SUPERSEDED
            predecessor.valid_to = max(successor.valid_from, predecessor.valid_from)
            if isinstance(predecessor, Decision):
                self._write_decision(predecessor)
            else:
                self._write_fact(predecessor)
            return predecessor

    def _require_unused_planned_record_id(self, record_id: str) -> None:
        """Refuse to reuse a planned ULID, including legacy spellings. Call inside a mutation."""
        occupied = self._conn.execute(
            "SELECT 1 FROM decisions WHERE id = ? COLLATE NOCASE "
            "UNION ALL SELECT 1 FROM facts WHERE id = ? COLLATE NOCASE "
            "UNION ALL SELECT 1 FROM anchor_bindings WHERE record_id = ? COLLATE NOCASE LIMIT 1",
            (record_id, record_id, record_id),
        ).fetchone()
        if occupied is not None:
            raise ValueError(f"record {record_id} already exists")

        subdirs = ("decisions", "facts", "bindings")
        paths = {f"{subdir}/{record_id}.json".lower() for subdir in subdirs}
        for entry in self._read_skip_list():
            skipped_id = entry.get("id")
            if entry["path"].lower() in paths or (
                entry.get("type") in ("decision", "fact", "bindings")
                and isinstance(skipped_id, str)
                and skipped_id.upper() == record_id
            ):
                raise ValueError(f"record {record_id} already exists")

        # A rolled-back publish can leave canonical files without index rows.
        for subdir in subdirs:
            try:
                _record_file(self.path, subdir, record_id).lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            raise ValueError(f"record {record_id} already exists")

    def record_types(self, ids: Iterable[str]) -> dict[str, Literal["decision", "fact"]]:
        """The type of each record id, from one read of ``index.db`` rather than one lookup per
        id: ``"decision"`` or ``"fact"``. An id found in neither table is ABSENT from the
        result, so the caller decides what a dangling id means. A repeated id is asked once.

        Parses no record, so it is the cheap way to ask "what is this binding's record?" before
        loading it. The ids go in chunks of :data:`_RECORD_TYPES_CHUNK`; below that it is one
        statement. An id in both tables (impossible for ULIDs minted per record) is a decision,
        which is the order ``get_entity_history`` always used.
        see design/superpowers/specs/2026-10-04-find-entity-unknown-record-type-design.md
        """
        wanted = list(dict.fromkeys(ids))
        out: dict[str, Literal["decision", "fact"]] = {}
        for start in range(0, len(wanted), _RECORD_TYPES_CHUNK):
            chunk = wanted[start : start + _RECORD_TYPES_CHUNK]
            marks = ", ".join("?" * len(chunk))
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT id, 'decision' AS kind FROM decisions WHERE id IN ({marks}) "
                    f"UNION ALL SELECT id, 'fact' AS kind FROM facts WHERE id IN ({marks})",
                    chunk + chunk,
                ).fetchall()
            for row in rows:
                if row["kind"] == "decision" or row["id"] not in out:
                    out[row["id"]] = row["kind"]
        return out

    def iter_facts(self) -> Iterator[Fact]:
        with self._lock:
            rows = self._conn.execute("SELECT data FROM facts").fetchall()
        for row in rows:
            yield Fact.model_validate_json(row["data"])

    def iter_proposed_facts(self) -> Iterator[Fact]:
        """Facts awaiting ratification (status == proposed) — mirrors :meth:`iter_proposed`."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM facts WHERE status = 'proposed'").fetchall()
        for row in rows:
            yield Fact.model_validate_json(row["data"])

    def facts_for_decision(self, decision_id: str) -> list[Fact]:
        """Live + proposed facts (status ACCEPTED/PROPOSED, any validity) whose
        ``supports`` contains ``decision_id`` — filtered in Python; volumes are small (same
        rationale as ``decisions_by_source``'s full-table scan)."""
        with self._lock:
            rows = self._conn.execute(
                _SUPPORT_CANDIDATE_SQL,
                (DecisionStatus.ACCEPTED.value, DecisionStatus.PROPOSED.value),
            ).fetchall()
        out: list[Fact] = []
        for row in rows:
            f = Fact.model_validate_json(row["data"])
            if decision_id in f.supports:
                out.append(f)
        return out

    def facts_by_supported_decision(self) -> dict[str, list[Fact]]:
        """Every live or proposed fact, grouped by each decision id it supports, in the order
        :meth:`facts_for_decision` returns them — one query, one validation per fact.

        Meant for ONE operation (``rank_decisions`` builds it lazily and drops it): a copy kept
        longer would go stale under an older Sidegraph writing the same store.
        # see design/superpowers/specs/2026-11-07-retrieval-support-map-design.md D1
        """
        with self._lock:
            rows = self._conn.execute(
                _SUPPORT_CANDIDATE_SQL,
                (DecisionStatus.ACCEPTED.value, DecisionStatus.PROPOSED.value),
            ).fetchall()
        out: dict[str, list[Fact]] = {}
        for row in rows:
            f = Fact.model_validate_json(row["data"])
            for sid in dict.fromkeys(f.supports):
                out.setdefault(sid, []).append(f)
        return out

    def decisions_with_live_support(self, decision_ids: Sequence[str]) -> set[str]:
        """Find which decisions have accepted, unexpired evidence for a delivery claim."""
        if not decision_ids:
            return set()
        marks = ", ".join("?" for _ in decision_ids)
        with self._lock:
            rows = self._conn.execute(
                "SELECT support.value, json_extract(facts.data, '$.valid_to') "
                "FROM facts, json_each(facts.data, '$.supports') AS support "
                f"WHERE facts.status = ? AND support.value IN ({marks})",
                (DecisionStatus.ACCEPTED.value, *decision_ids),
            ).fetchall()
        return {record_id for record_id, valid_to in rows if not is_expired(valid_to)}

    def valid_facts_for_entity(self, entity_id: str, as_of: datetime | None = None) -> list[Fact]:
        """Currently-valid, non-superseded facts bound to entity_id via a live|degraded
        binding (orphaned bindings are skipped) — mirrors :meth:`valid_decisions_for_entity`.
        ``as_of`` defaults to now (UTC)."""
        as_of = as_of or datetime.now(UTC)
        out: list[Fact] = []
        for b in self.bindings_for_entity_group(entity_id):
            if b.status not in ("live", "degraded"):
                continue
            f = self.get_fact(b.record_id)
            if f is None or f.status in (DecisionStatus.SUPERSEDED, DecisionStatus.REJECTED):
                continue
            if f.valid_to is None or f.valid_to > as_of:
                out.append(f)
        return out

    # -- anchor bindings ----------------------------------------------------

    def add_binding(
        self, binding: AnchorBinding, *, inherit_retained_from: str | None = None
    ) -> AnchorBinding:
        """Link a record (a decision OR a fact) to an entity. The entity must already
        exist, and ``binding.record_id`` must resolve to a real decision or fact —
        neither existing is a hard error.

        The canonical file (``bindings/<record_id>.json`` — the anchor set, no
        ``status``) is rewritten ONLY when this binding is new, or its identity
        (entity_id/tier/relation/weight) actually changed. A pure status flip (sync's
        live/degraded/orphaned transitions — see ``sync._set_leaf_status``,
        ``_reconcile_tier1_communities``) touches ONLY the index.

        On a new inherited binding, ``inherit_retained_from`` carries the source row's
        retained status in the index alongside the binding's current status when the
        index has that column.

        An identity change on a binding whose entity is DERIVED (a ``community:*``
        abstract entity — see ``_is_derived_entity``) never triggers a canonical rewrite
        either: community rebinding is index-only, at capture time as much as at sync
        time (see design/superpowers/specs/2026-07-10-derived-community-bindings-design.md).
        Such a binding would be filtered back out of the payload anyway (see
        ``_write_bindings_canonical_for_record``) — skipping the rewrite here just avoids
        a pointless write (and ``_touch_digest`` bump) whose result is byte-identical to
        what's already on disk.
        """
        with self._mutation():
            entity = self.get_entity(binding.entity_id)
            if entity is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
            if (
                self.get_decision(binding.record_id) is None
                and self.get_fact(binding.record_id) is None
            ):
                raise ValueError(f"binding references unknown record {binding.record_id!r}")
            existing = self._index_get_binding(binding.record_id, binding.entity_id)
            identity_changed = existing is None or _binding_identity_payload(
                existing
            ) != _binding_identity_payload(binding)
            self._index_write_binding(binding)
            if (
                existing is None
                and inherit_retained_from is not None
                and any(
                    row[1] == KEPT_STATUS_COLUMN
                    for row in self._conn.execute("PRAGMA table_info(anchor_bindings)")
                )
            ):
                self._conn.execute(
                    f"UPDATE anchor_bindings SET {KEPT_STATUS_COLUMN} = ("
                    f"SELECT {KEPT_STATUS_COLUMN} FROM anchor_bindings "
                    "WHERE record_id = ? AND entity_id = ?) "
                    "WHERE record_id = ? AND entity_id = ?",
                    (
                        inherit_retained_from,
                        binding.entity_id,
                        binding.record_id,
                        binding.entity_id,
                    ),
                )
            if identity_changed and not _is_derived_entity(entity):
                self._write_bindings_canonical_for_record(binding.record_id)
                self._touch_digest()
        return binding

    def bindings_for_entity(self, entity_id: str) -> list[AnchorBinding]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM anchor_bindings WHERE entity_id = ?", (entity_id,)
            ).fetchall()
        return [AnchorBinding.model_validate_json(r["data"]) for r in rows]

    def _drop_twin_map(self) -> None:
        """Forget the twin map: the entity rows it was built from may have changed."""
        self._twin_map = None
        self._twin_map_version = None

    def _twin_hook(self, point: str) -> None:
        if self._twin_group_hook is not None:
            self._twin_group_hook(point)

    def bindings_for_entity_group(self, entity_id: str) -> list[AnchorBinding]:
        """The bindings of ``entity_id`` and of every identical entity (its twins), one per
        record: the live binding wins over a degraded one over an orphaned one, then the twin a
        lookup prefers (``_lookup_preference``). Read-only; ``bindings_for_entity`` stays the
        exact accessor sync and capture write through.

        Twins share ``kind`` and ``descriptor``, or ``kind`` and ``canonical_name`` when they
        have no descriptor. The map of groups is per ``Store``; outside a transaction the query
        opens one read snapshot (``BEGIN DEFERRED``, a table read to fix it, then
        ``PRAGMA data_version``, the map rebuild if that version moved, the binding SELECTs,
        ``COMMIT``). Inside ``_mutation`` it uses the caller's transaction and never begins one.
        # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.4)"""
        with self._lock:
            own_snapshot = not self._conn.in_transaction
            if own_snapshot:
                self._conn.execute("BEGIN DEFERRED")
            try:
                self._twin_hook("after_begin")
                self._conn.execute("SELECT 1 FROM entities LIMIT 1").fetchone()
                self._twin_hook("after_first_read")
                version = int(self._conn.execute("PRAGMA data_version").fetchone()[0])
                self._twin_hook("after_pragma")
                if self._twin_map is None or self._twin_map_version != version:
                    self._twin_map = self._build_twin_map()
                    self._twin_map_version = version
                self._twin_hook("after_scan")
                group = self._twin_map.get(entity_id, (entity_id,))
                marks = ",".join("?" * len(group))
                rows = self._conn.execute(
                    f"SELECT data FROM anchor_bindings WHERE entity_id IN ({marks})", group
                ).fetchall()
            finally:
                if own_snapshot and self._conn.in_transaction:
                    # Ends a read-only snapshot; not a write path (``_mutation`` owns commits).
                    self._conn.execute("COMMIT")
        rank = {eid: i for i, eid in enumerate(group)}
        best: dict[str, tuple[int, int, AnchorBinding]] = {}
        for row in rows:
            b = AnchorBinding.model_validate_json(row["data"])
            key = (_BINDING_STATUS_RANK.get(b.status, len(_BINDING_STATUS_RANK)), rank[b.entity_id])
            held = best.get(b.record_id)
            if held is None or key < held[:2]:
                best[b.record_id] = (*key, b)
        return [entry[2] for entry in best.values()]

    def _build_twin_map(self) -> dict[str, tuple[str, ...]]:
        """Entity id -> the ids of its twins (itself included, lookup preference first), from
        one scan of the entities table."""
        groups: dict[tuple[str, str, str], list[Entity]] = {}
        for row in self._conn.execute("SELECT data FROM entities").fetchall():
            e = Entity.model_validate_json(row["data"])
            groups.setdefault(_twin_key(e), []).append(e)
        out: dict[str, tuple[str, ...]] = {}
        for members in groups.values():
            ids = tuple(e.entity_id for e in sorted(members, key=_lookup_preference))
            for eid in ids:
                out[eid] = ids
        return out

    def bindings_for_record(self, record_id: str) -> list[AnchorBinding]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM anchor_bindings WHERE record_id = ?", (record_id,)
            ).fetchall()
        return [AnchorBinding.model_validate_json(r["data"]) for r in rows]

    def binding_fingerprint(self) -> str:
        """Hash the binding identities, statuses and resolved node IDs in the index.

        See design/superpowers/specs/2026-11-17-portal-design.md (D11).
        """
        with self._lock:
            rows = [
                tuple(row)
                for row in self._conn.execute(
                    "SELECT b.record_id, b.entity_id, json_extract(b.data, '$.status'), "
                    "json_extract(e.data, '$.last_seen_node_id') "
                    "FROM anchor_bindings AS b "
                    "LEFT JOIN entities AS e ON b.entity_id = e.entity_id "
                    "ORDER BY b.record_id, b.entity_id"
                )
            ]
        return hashlib.sha256(store_format.encode_body(rows).encode("utf-8")).hexdigest()

    def anchor_names(self) -> dict[str, tuple[str, ...]]:
        """Record id -> the names a query can find the record by: the ``canonical_name`` and
        the descriptor ``file_path`` of every entity behind one of its searchable bindings, in
        binding order, each once. A label (an abstract entity: ``tag:<slug>``,
        ``initiative:<name>``) is given without its scheme, which says what
        kind of label it is and is not part of its name. A record with no such binding has no
        entry. Read-only: one pass over ``entities`` and ``anchor_bindings`` inside one read
        snapshot, so a caller pays no read per record and gets one point in time.
        Query matching skips ``domain:<slug>`` bindings, which organize the store for people.

        A binding is searchable when its status is ``live`` or ``degraded``, the statuses a
        record is delivered through (``valid_decisions_for_entity``). On a cold index
        (``VOLATILE_STALE_KEY``) a row status is a placeholder: a row whose status the last
        sync computed as ``orphaned``, kept by the rebuild (``KEPT_STATUS_COLUMN``), is left
        out. A row with no kept status was never judged and is searched, and so is one whose
        entity had its descriptor changed in place since (``DESCRIPTOR_CHANGED_PREFIX``): the
        kept status was computed for the old descriptor. A derived entity (``community:<n>``,
        see ``_is_derived_entity``) is left out: it exists only in a synced index, and its
        name is a snapshot label. A row that cannot be parsed is skipped, and so is a name or a
        path in it that is not a string.
        see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D5)
        """
        with self._lock:
            own_snapshot = not self._conn.in_transaction
            if own_snapshot:
                self._conn.execute("BEGIN DEFERRED")
            try:
                cold = (
                    self._conn.execute(
                        "SELECT 1 FROM meta WHERE key = ? AND value = '1'", (VOLATILE_STALE_KEY,)
                    ).fetchone()
                    is not None
                )
                kept_column = "NULL"
                changed: set[str] = set()
                if cold:
                    columns = {
                        row[1] for row in self._conn.execute("PRAGMA table_info(anchor_bindings)")
                    }
                    if KEPT_STATUS_COLUMN in columns:
                        kept_column = KEPT_STATUS_COLUMN
                    changed = {
                        row[0]
                        for row in self._conn.execute(
                            "SELECT substr(key, ?) FROM meta WHERE key >= ? AND key < ?",
                            (
                                len(DESCRIPTOR_CHANGED_PREFIX) + 1,
                                DESCRIPTOR_CHANGED_PREFIX,
                                DESCRIPTOR_CHANGED_PREFIX + "\U0010ffff",
                            ),
                        )
                    }
                entity_rows = self._conn.execute("SELECT entity_id, data FROM entities").fetchall()
                binding_rows = self._conn.execute(
                    f"SELECT record_id, entity_id, data, {kept_column} FROM anchor_bindings "
                    "ORDER BY rowid"
                ).fetchall()
            finally:
                if own_snapshot and self._conn.in_transaction:
                    # Ends a read-only snapshot; not a write path (``_mutation`` owns commits).
                    self._conn.execute("COMMIT")
        names: dict[str, tuple[str, ...]] = {}
        for entity_id, data in entity_rows:
            try:
                body = json.loads(data)
                if is_derived_entity_body(body):
                    continue
                found: list[str] = []
                label = body["canonical_name"]
                if isinstance(label, str):
                    if body.get("kind") == "abstract":
                        if label.startswith("domain:"):
                            continue
                        label = label.partition(":")[2] or label
                    found.append(label)
                path = (body.get("descriptor") or {}).get("file_path")
                if path and isinstance(path, str):
                    found.append(path)
            except Exception:
                continue
            names[entity_id] = tuple(found)
        out: dict[str, dict[str, None]] = {}
        for record_id, entity_id, data, kept in binding_rows:
            found_names = names.get(entity_id)
            if found_names is None:
                continue
            try:
                status = json.loads(data).get("status")
            except Exception:
                continue
            if status not in store_layout.DELIVERABLE_STATUSES:
                continue
            if kept == "orphaned" and entity_id not in changed:
                continue
            out.setdefault(record_id, {}).update(dict.fromkeys(found_names))
        return {record_id: tuple(held) for record_id, held in out.items()}

    def valid_decisions_for_entity(
        self, entity_id: str, as_of: datetime | None = None
    ) -> list[Decision]:
        """Currently-valid decisions (not superseded, rejected or retired) bound to entity_id via
        a live|degraded binding (orphaned bindings are skipped). ``as_of`` defaults to now
        (UTC)."""
        as_of = as_of or datetime.now(UTC)
        out: list[Decision] = []
        for b in self.bindings_for_entity_group(entity_id):
            if b.status not in ("live", "degraded"):
                continue
            d = self.get_decision(b.record_id)
            if d is None or d.status in _TERMINAL_DECISION_STATUSES:
                continue
            if d.valid_to is None or d.valid_to > as_of:
                out.append(d)
        return out

    def superseded_for_entity(self, entity_id: str) -> list[Decision]:
        """Superseded decisions bound to entity_id (for the 'tried, reverted' one-liner)."""
        out: list[Decision] = []
        for b in self.bindings_for_entity_group(entity_id):
            d = self.get_decision(b.record_id)
            if d is not None and d.status == DecisionStatus.SUPERSEDED:
                out.append(d)
        return out

    def decisions_by_scope(self, scope: Scope, as_of: datetime | None = None) -> list[Decision]:
        """Currently-valid decisions (not superseded, rejected or retired) with the given
        scope."""
        as_of = as_of or datetime.now(UTC)
        out: list[Decision] = []
        for d in self.iter_decisions():
            if (
                d.scope == scope
                and d.status not in _TERMINAL_DECISION_STATUSES
                and (d.valid_to is None or d.valid_to > as_of)
            ):
                out.append(d)
        return out

    def find_abstract_entity(self, canonical_name: str) -> Entity | None:
        """Read-only lookup of an abstract entity by canonical_name (never creates).

        Deterministic under a duplicate (design D4): returns the LOWEST ``entity_id`` when
        more than one row matches — see ``find_entity``'s docstring for the full reasoning
        (a duplicate is legal, D2; "lowest" is stable, not merely "first-returned")."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM entities WHERE canonical_name = ?", (canonical_name,)
            ).fetchall()
        matches = [
            e
            for e in (Entity.model_validate_json(row["data"]) for row in rows)
            if e.kind == EntityKind.ABSTRACT
        ]
        return min(matches, key=lambda e: e.entity_id) if matches else None

    def iter_concrete_entities(self) -> Iterator[Entity]:
        """Concrete entities with a descriptor — the sync job's rebind population."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM entities").fetchall()
        for row in rows:
            e = Entity.model_validate_json(row["data"])
            if e.kind == EntityKind.CONCRETE and e.descriptor is not None:
                yield e

    # -- domains --------------------------------------------------------------
    #
    # Append-only, mirroring decisions: add_domain writes a brand-new row; supersede_domain
    # closes the predecessor (status -> superseded) and writes a new row with `supersedes`
    # set in the same transaction (see add_decision for the parallel). Slug uniqueness is
    # enforced only against *live* domains (proposed | accepted) so a superseded or dropped
    # domain frees its slug back up — see docs/concepts/mind-model.md#domain-lifecycle.

    def add_domain(self, domain: Domain) -> Domain:
        """Append a new Domain, enforcing slug-uniqueness (among live domains) and
        parent existence + acyclicity.

        Raises if ``domain.domain_id`` already exists: append-only, mirroring
        ``add_decision`` — without the guard, an existing id would silently rewrite the
        row via the ``ON CONFLICT DO UPDATE`` in ``_write_domain``, erasing history.
        Reversal goes through ``supersede_domain`` instead.
        """
        with self._mutation():
            if self.get_domain(domain.domain_id) is not None:
                raise ValueError(f"domain {domain.domain_id} already exists — use supersede_domain")
            if domain.supersedes:
                raise ValueError(
                    "add_domain cannot write a successor; use supersede_domain, which "
                    "enforces the live-head invariant"
                )
            self._validate_domain_write(domain)
            self._write_domain(domain)
            if domain.status == DomainStatus.ACCEPTED:
                self._uncertify_membership()
        return domain

    def supersede_domain(self, old_id: str, new_domain: Domain) -> Domain:
        """Append-only reversal: write ``new_domain`` (whose ``supersedes`` must equal
        ``old_id``) and, unless it is a ``proposed`` successor of an accepted domain, close
        ``old_id`` (status -> superseded) in the same transaction; a proposed successor
        closes an accepted predecessor later, when :meth:`ratify_domains` accepts it. The
        same slug is allowed because the successor's slug-uniqueness check excludes
        ``old_id`` — see ``_validate_domain_write``'s ``exclude_id``.

        The successor is validated FIRST, before the predecessor's row is touched: if
        validation raises (e.g. a slug collision against some *other* live domain, or a
        bad parent), nothing has been written yet — neither the index nor a canonical
        file — so there is nothing to leak. Once validation passes, the SUCCESSOR is
        written first and the predecessor is flipped only afterwards (mirrors
        ``add_decision``/``ratify``'s order): a canonical-file write is a durable
        filesystem replace that ``self._conn.rollback()`` cannot undo, so flipping the
        predecessor FIRST (the old order) could leave a durable "superseded with zero
        successors" domain on disk if the successor's write then failed. Writing the
        successor first means a failure there leaves the predecessor untouched — the
        tolerated "both still live" shape — and the trailing rollback below still guards
        the INDEX transaction for the (now much narrower) window between the two writes.

        Also part of that up-front validation: ``new_domain.domain_id`` must not already
        exist. Without this guard a successor reusing ``old_id`` (or any THIRD domain's
        id) would silently rewrite that row in place via the ``ON CONFLICT DO UPDATE`` in
        ``_write_domain`` — erasing history for an id that was supposed to stay append-
        only, exactly like ``add_domain``'s own existing-id guard.
        """
        with self._mutation():
            old = self.get_domain(old_id)
            if old is None:
                raise ValueError(f"supersede references unknown domain {old_id!r}")
            if new_domain.supersedes != old_id:
                raise ValueError("new_domain.supersedes must equal old_id")
            if self.get_domain(new_domain.domain_id) is not None:
                raise ValueError(
                    f"domain {new_domain.domain_id} already exists — successor must be a new domain"
                )
            self._check_supersede_target(
                "domains",
                "domain_id",
                "domain",
                new_domain.domain_id,
                new_domain.status.value,
                old.domain_id,
                old.status.value,
                True,
                allow_dropped=True,
            )
            self._validate_domain_write(new_domain, exclude_id=old_id)
            self._write_domain(new_domain)
            # A predecessor closes when its successor is accepted: a proposed successor
            # leaves the accepted head alone until `ratify_domains` accepts it. The one
            # exception is a DROPPED predecessor (the mass-drop recovery): it holds no live
            # domain, and flipping it now is what frees its community.
            if new_domain.status != DomainStatus.PROPOSED or old.status == DomainStatus.DROPPED:
                old.status = DomainStatus.SUPERSEDED
                self._write_domain(old)
            self._uncertify_membership()
        return new_domain

    def _validate_domain_write(self, domain: Domain, *, exclude_id: str | None = None) -> None:
        """Slug-uniqueness (among live: proposed | accepted) + parent existence and
        acyclicity. Shared by add_domain and supersede_domain.

        ``exclude_id`` lets supersede_domain validate the successor while the
        predecessor is still live (not yet flipped to superseded): without it, a
        same-slug supersede would spuriously collide with its own still-live
        predecessor.

        Checks EVERY live holder of the slug, not just one (review round 3 fix: the prior
        version picked a single, arbitrary row via a bare ``SELECT`` with no ``ORDER BY``
        — harmless with at most one live holder, which write-time uniqueness normally
        guarantees, but a cross-branch merge can legitimately leave TWO live domains
        sharing a slug — see design §6 and ``domain_slug_conflicts``. In that shape, the
        old single-row check could non-deterministically raise or pass depending on which
        of the two rows sqlite happened to return, even when ``exclude_id`` correctly named
        the OTHER one: resolving the conflict via ``supersede_domain`` on either duplicate
        could spuriously fail. Naming every blocking id in the error is also strictly more
        useful than naming just whichever one won the race.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT domain_id, status, supersedes FROM domains "
                "WHERE slug = ? AND status IN (?, ?)",
                (domain.slug, DomainStatus.PROPOSED.value, DomainStatus.ACCEPTED.value),
            ).fetchall()
            # A lone pending revision of an accepted holder is not a separate claim on the slug.
            exempt = _single_pending_revisions(rows)
            blocking = sorted(
                r["domain_id"]
                for r in rows
                if r["domain_id"] not in (domain.domain_id, exclude_id, *exempt)
            )
            if blocking:
                raise ValueError(
                    f"slug {domain.slug!r} already used by a live domain ({', '.join(blocking)})"
                )
            if domain.parent_id is not None:
                self._check_domain_parent_acyclic(domain.domain_id, domain.parent_id)

    def _check_domain_parent_acyclic(self, domain_id: str, parent_id: str) -> None:
        """``parent_id`` must reference an existing domain, and walking the parent chain
        from it must never loop back to ``domain_id`` (self-parent included)."""
        seen: set[str] = set()
        current: str | None = parent_id
        while current is not None:
            if current == domain_id or current in seen:
                raise ValueError(f"parent_id {parent_id!r} would create a cycle")
            seen.add(current)
            parent = self.get_domain(current)
            if parent is None:
                raise ValueError(f"parent_id references unknown domain {current!r}")
            current = parent.parent_id

    def _write_domain(self, domain: Domain, *, write_canonical: bool = True) -> None:
        """``write_canonical=False`` is the volatile-only path: used exclusively by
        ``refresh_domain_communities`` to update ONLY the index (the canonical
        ``domains/<id>.json`` file never contains ``communities`` in the first place, so
        skipping it isn't just an optimization — it's what keeps a routine sync pass from
        touching a committed file at all)."""
        with self._lock:
            if write_canonical:
                self._write_domain_canonical(domain)
                self._touch_digest()
            self._index_write_domain(domain)

    def get_domain(self, domain_id: str) -> Domain | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM domains WHERE domain_id = ?", (domain_id,)
            ).fetchone()
        return Domain.model_validate_json(row["data"]) if row else None

    def find_domain_by_slug(self, slug: str) -> Domain | None:
        """Best non-superseded domain with this slug (mirrors the "non-superseded"
        convention used for decisions, e.g. decisions_by_source: only SUPERSEDED is
        excluded, so a dropped domain is still findable by slug).

        Deterministic preference among candidates: accepted > proposed > dropped, and
        newest first within a status (domain_id is a ULID, so it sorts by creation time).
        Without an explicit order, sqlite returns rows in rowid/insertion order, which
        previously meant a drop-then-recreate at the same slug could resolve back to the
        older, dropped row instead of the live recreation.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM domains WHERE slug = ? AND status != ? "
                "ORDER BY CASE status WHEN ? THEN 0 WHEN ? THEN 1 WHEN ? THEN 2 ELSE 3 END, "
                "domain_id DESC",
                (
                    slug,
                    DomainStatus.SUPERSEDED.value,
                    DomainStatus.ACCEPTED.value,
                    DomainStatus.PROPOSED.value,
                    DomainStatus.DROPPED.value,
                ),
            ).fetchall()
        for row in rows:
            return Domain.model_validate_json(row["data"])
        return None

    def find_domains_by_community(self, community_id: str) -> list[Domain]:
        """ALL ACCEPTED domains whose ``communities`` contains ``community_id``, newest
        first — the retrieval read path's bucket-C union (``retrieval.rank_decisions``,
        Gate-5 finding 2). Two accepted domains can legitimately cover the same community
        at once (not prevented at write time — an "orphan window" between one domain's
        acceptance and a later re-scope), and retrieval must surface every one of them: a
        decision tier-1-bound to an OLDER covering domain must still surface even after a
        NEWER domain also claims the community. ``domain_id`` is a ULID, so ``ORDER BY
        domain_id DESC`` is newest-first (matters only to callers that want just the
        newest — see ``find_domain_by_community`` below).
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM domains WHERE status = ? ORDER BY domain_id DESC",
                (DomainStatus.ACCEPTED.value,),
            ).fetchall()
        out: list[Domain] = []
        for row in rows:
            d = Domain.model_validate_json(row["data"])
            if community_id in d.communities:
                out.append(d)
        return out

    def find_domain_by_community(self, community_id: str) -> Domain | None:
        """The single newest ACCEPTED domain covering ``community_id`` — what
        ``anchoring.resolve_and_bind`` uses to pick ONE Tier-1 binding target at capture
        time. This is deliberately narrower than ``find_domains_by_community`` above: a
        binding write is a one-time pick, and "newest accepted domain" is a fine,
        deterministic tie-break for it — the asymmetry with retrieval (which needs the
        FULL set, not just this newest one) is why the two methods exist side by side
        rather than retrieval calling this one and taking ``[0]`` itself.
        """
        domains = self.find_domains_by_community(community_id)
        return domains[0] if domains else None

    def replace_domain_members(
        self, domain_id: str, members: Iterable[tuple[str, str | None, str | None]]
    ) -> bool:
        """Set ``domain_id``'s effective membership: one ``(node_id, file_path, community)``
        per member node of the current graph. Index-only, like
        ``refresh_domain_communities``. ``False``, and no write, when the rows are unchanged.
        # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.3)
        """
        rows = sorted(
            {n: (domain_id, n, f or None, c) for n, f, c in members}.values(), key=lambda r: r[1]
        )
        with self._mutation():
            current = sorted(
                (
                    (r["domain_id"], r["node_id"], r["file_path"], r["community"])
                    for r in self._conn.execute(
                        "SELECT domain_id, node_id, file_path, community FROM domain_members "
                        "WHERE domain_id = ?",
                        (domain_id,),
                    )
                ),
                key=lambda r: r[1],
            )
            if current == rows:
                return False
            self._conn.execute("DELETE FROM domain_members WHERE domain_id = ?", (domain_id,))
            self._conn.executemany(
                "INSERT INTO domain_members (domain_id, node_id, file_path, community) "
                "VALUES (?, ?, ?, ?)",
                rows,
            )
        return True

    def domain_member_ids(self, domain_id: str) -> set[str]:
        """The node ids of ``domain_id``'s effective membership."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id FROM domain_members WHERE domain_id = ?", (domain_id,)
            ).fetchall()
        return {r["node_id"] for r in rows}

    def domain_member_files(self, domain_id: str) -> set[str]:
        """The files of ``domain_id``'s member nodes (a path-less node has none)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT file_path FROM domain_members "
                "WHERE domain_id = ? AND file_path IS NOT NULL",
                (domain_id,),
            ).fetchall()
        return {r["file_path"] for r in rows}

    def find_domains_for_node(self, node_id: str) -> list[Domain]:
        """ALL ACCEPTED domains whose effective membership holds ``node_id``, newest first:
        the node-level counterpart of ``find_domains_by_community``."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT d.data FROM domain_members m JOIN domains d ON d.domain_id = m.domain_id "
                "WHERE m.node_id = ? AND d.status = ? ORDER BY d.domain_id DESC",
                (node_id, DomainStatus.ACCEPTED.value),
            ).fetchall()
        return [Domain.model_validate_json(r["data"]) for r in rows]

    def member_communities(self, domain_ids: Iterable[str]) -> set[str]:
        """Every community holding a member node of one of ``domain_ids``."""
        out: set[str] = set()
        with self._lock:
            for domain_id in domain_ids:
                out.update(
                    r["community"]
                    for r in self._conn.execute(
                        "SELECT DISTINCT community FROM domain_members "
                        "WHERE domain_id = ? AND community IS NOT NULL",
                        (domain_id,),
                    )
                )
        return out

    def refresh_domain_communities(self, domain_id: str, communities: list[str]) -> Domain:
        """Sanctioned mutable-field update for ``Domain.communities`` — the domain analog
        of ``Entity.last_seen_*`` (see CLAUDE.md): a durable->engine mapping refreshed by
        ``sync``, NOT content. Updates ONLY the ``communities`` field in place; title,
        summary, parent_id, and status are untouched and stay governed exclusively by
        ``supersede_domain``/``ratify_domains``. No-ops (no write) when the value is
        unchanged, so repeated sync passes over a stable graph never touch the row —
        writes ONLY the index (the canonical ``domains/<id>.json`` file never contains
        ``communities`` — see ``_write_domain``), so this never dirties git.
        """
        with self._mutation():
            d = self.get_domain(domain_id)
            if d is None:
                raise ValueError(f"domain {domain_id!r} not found")
            if d.communities == communities:
                return d
            updated = d.model_copy(update={"communities": communities})
            self._write_domain(updated, write_canonical=False)
        return updated

    def iter_domains(self, status: DomainStatus | None = None) -> Iterator[Domain]:
        with self._lock:
            if status is None:
                rows = self._conn.execute("SELECT data FROM domains").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT data FROM domains WHERE status = ?", (status.value,)
                ).fetchall()
        for row in rows:
            yield Domain.model_validate_json(row["data"])

    def take_split_added(self, domain_id: str) -> list[str] | None:
        """The predecessors whose split this process's accept of ``domain_id`` created or grew
        (``domain_splits.split_added_by``), read once; ``None`` when this process did not accept
        it. Ratify's activation note uses it to say a split came to exist and to stay silent on
        a plain revision of a part, which a later read of the store cannot tell apart."""
        with self._lock:
            return self._split_added.pop(domain_id, None)

    def ratify_domains(
        self,
        accept: list[str] | None = None,
        drop: list[str] | None = None,
        *,
        actor: str | None = None,
        relayed: bool = False,
        drop_needs_verdict: bool = False,
    ) -> dict[str, str]:
        """Bulk ratification of proposed domains — mirrors the decisions ratify result
        shape (server.py's ``_ratify_impl``): a dict of domain_id -> outcome
        string ("accepted" | "dropped" | "error: ..."), so a batch partially succeeds
        instead of one bad id aborting the rest.

        ``actor`` (keyword-only, design D2/T17) stamps every domain accepted in this
        call with that identity instead of the git one — the auto-ratify caller's
        ``"auto:<policy>"`` stamp. Forwarded to ``_ratifier_identity`` unconditionally
        (even at its default ``None``, which that function treats exactly like never
        having called it with an argument at all): every existing caller (MCP,
        ``sidegraph-ratify``) passes nothing, so behavior is byte-identical to before —
        the git identity lookup runs unchanged.

        ``relayed`` (keyword-only): set by the MCP ``ratify`` tool. The stamp becomes
        ``agent-relayed:<name>`` (``agent-relayed`` alone when no name resolves) instead
        of the bare name: an agent passed the verdict on, nobody verified a person.
        Exclusive with an explicit actor (``ValueError``, nothing written).

        ``drop_needs_verdict`` (keyword-only): the call carried no owner's verdict, so a drop
        must not retire an ACCEPTED domain. Checked on the status read inside the drop's own
        transaction, where another writer's accept since the caller's earlier read is seen: that
        id gets an ``error:`` entry and nothing is written for it. Off by default, so
        ``sidegraph-ratify`` and every other caller drop an accepted domain as before.

        Accepting flips proposed -> accepted (PROPOSED only) AND mints (get-or-create,
        idempotent) the paired abstract entity ``domain:<slug>`` so AnchorBinding machinery
        works unchanged.

        Dropping flips proposed OR accepted -> dropped; no entity is minted (an already-
        minted ``domain:<slug>`` abstract entity from a prior accept is left as-is — see
        CLAUDE.md invariant #2, entities are never deleted either). Extended beyond
        proposed-only in review round 3 (design §6, resolving a cross-branch slug
        conflict — see ``domain_slug_conflicts``): two branches can each independently
        ACCEPT a domain with the same slug, and ``supersede_domain`` cannot resolve that
        shape at all (a successor keeping the same slug would just collide with the OTHER
        still-live duplicate — see ``_validate_domain_write``). Domains are the owned
        abstraction layer, not a memory record — unlike ``Decision``, whose drop is
        deliberately proposal-only (see :meth:`drop`, UNCHANGED by this), retiring an
        accepted ``Domain`` is a legitimate, append-only-safe operation: the file stays,
        only its status flips, and it remains fully retrievable (and, once terminal,
        compactable — see design §7) via ``DomainStatus.DROPPED``, which already existed
        for exactly this "no longer wanted" case.

        Each accept/drop item is wrapped in its OWN ``_mutation()`` (design D2a) — not one
        shared transaction for the whole batch (that's the point: one bad id must not abort
        the rest), and deliberately not the whole METHOD in a single ``_mutation()`` either:
        that would roll back an EARLIER item that already committed the moment a LATER one
        failed, which is exactly the behavior this method's own contract rules out. Within a
        single accept, the entity mint's nested call (``get_or_create_abstract_entity`` ->
        ``upsert_entity`` -> its own ``_mutation()``) runs at depth 2 and so does not commit
        or roll back on its own (design D2/D2a) — only the item's own outermost
        ``_mutation()`` (depth 1) does, committing the domain's status flip and the entity
        mint together, once, at the end of that item. What *is* shared across the whole call
        is lock scope, not transaction scope: the entire loop still runs under
        ``self._lock`` (an outer acquisition around both loops, not replaced by each item's
        own nested one — ``RLock`` makes nesting the two free), so no other thread's write
        interleaves mid-batch.
        """
        _refuse_relayed_actor(actor, relayed)
        out: dict[str, str] = {}
        with self._lock:
            for domain_id in accept or []:
                try:
                    with self._mutation():
                        d = self.get_domain(domain_id)
                        if d is None or d.status != DomainStatus.PROPOSED:
                            raise ValueError(f"domain {domain_id!r} is not proposed")
                        rival = self._conn.execute(
                            "SELECT domain_id FROM domains WHERE slug = ? AND status = ? "
                            "AND domain_id NOT IN (?, ?) ORDER BY domain_id LIMIT 1",
                            (d.slug, DomainStatus.ACCEPTED.value, d.domain_id, d.supersedes or ""),
                        ).fetchone()
                        if rival is not None:
                            raise ValueError(
                                f"slug {d.slug!r} is already held by accepted domain "
                                f"{rival['domain_id']}; drop one of them first"
                            )
                        models_before = {m.domain_id: m for m in self.iter_domains()}
                        d.status = DomainStatus.ACCEPTED
                        d.ratified_at = datetime.now(UTC)
                        who = _ratifier_identity(actor)
                        d.ratified_by = _relayed_stamp(who) if relayed else who
                        self._write_domain(d)
                        if d.supersedes:
                            old = self.get_domain(d.supersedes)
                            if old is not None and old.status in (
                                DomainStatus.PROPOSED,
                                DomainStatus.ACCEPTED,
                            ):
                                old.status = DomainStatus.SUPERSEDED
                                self._write_domain(old)
                        self.get_or_create_abstract_entity(f"domain:{d.slug}")
                        self._uncertify_membership()
                        self._split_added[d.domain_id] = split_added_by(
                            models_before,
                            {m.domain_id: m for m in self.iter_domains()},
                            d.domain_id,
                        )
                    out[domain_id] = "accepted"
                except ValueError as e:
                    out[domain_id] = f"error: {e}"
            for domain_id in drop or []:
                if domain_id in out:
                    out[domain_id] = f"{out[domain_id]} (drop ignored)"
                    continue
                try:
                    with self._mutation():
                        d = self.get_domain(domain_id)
                        if d is None or d.status not in (
                            DomainStatus.PROPOSED,
                            DomainStatus.ACCEPTED,
                        ):
                            raise ValueError(f"domain {domain_id!r} is not proposed or accepted")
                        if drop_needs_verdict and d.status == DomainStatus.ACCEPTED:
                            raise ValueError(
                                f"domain {domain_id!r} was accepted in the meantime; "
                                "dropping it needs the owner's verdict"
                            )
                        d.status = DomainStatus.DROPPED
                        self._write_domain(d)
                        self._uncertify_membership()
                    out[domain_id] = "dropped"
                except ValueError as e:
                    out[domain_id] = f"error: {e}"
        return out

    # -- ratification (Stage 5) ----------------------------------------------

    def iter_proposed(self) -> Iterator[Decision]:
        """Decisions awaiting ratification (status == proposed)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM decisions WHERE status = 'proposed'"
            ).fetchall()
        for row in rows:
            yield Decision.model_validate_json(row["data"])

    def pending_ratification_counts(self) -> tuple[int, int, int]:
        """``(decisions, standalone_facts, domains)`` awaiting ratification — the queue
        SessionStart's pending-ratification line summarizes. See design/superpowers/specs/
        2026-07-10-ratification-ux-and-mcp-gaps-design.md.

        Mirrors ``server._list_proposed_impl``'s decomposition (same "items to review"
        mental model): proposed decisions; proposed facts NOT supporting any proposed
        decision (facts riding a proposed decision's cascade are covered by it and must
        not be double-counted — see ``Store.ratify``); proposed domains."""
        proposals = list(self.iter_proposed())
        nested = {
            f.id
            for d in proposals
            for f in self.facts_for_decision(d.id)
            if f.status == DecisionStatus.PROPOSED
        }
        standalone = [f for f in self.iter_proposed_facts() if f.id not in nested]
        domains = list(self.iter_domains(status=DomainStatus.PROPOSED))
        return (len(proposals), len(standalone), len(domains))

    def ratify(
        self,
        decision_id: str,
        *,
        actor: str | None = None,
        relayed: bool = False,
        cascade_guard: Callable[[Sequence[Fact]], bool] | None = None,
    ) -> tuple[Decision, list[Fact]]:
        """Flip a proposed decision to accepted (the human's one-tap gesture).

        Deferred supersession (design §3 option (b), shared by every ratify path — MCP
        ``ratify`` and ``sidegraph-ratify`` alike, since both route
        through this method): a ``proposed`` successor closes nothing at write time (see
        :meth:`add_decision`), so when the now-accepted decision ``supersedes`` a predecessor
        that is STILL OPEN (status ``accepted``), that predecessor is closed (``valid_to`` +
        status ``superseded``) in this SAME operation, at the ratification time. A
        predecessor that's already ``superseded`` (a store written before the close was
        deferred) is left alone — a no-op here, not a double-close. Dropping the proposal
        instead (:meth:`drop`) never touches the predecessor at all.

        Two refusals (:class:`SupersessionConflictError`, nothing written): the predecessor
        is itself still ``proposed`` ("ratify or drop it first" — accepting the successor
        would leave the accepted record at the chain's root open beside it), or the
        predecessor's chain already has another live head, followed through superseded records
        ("supersede that one instead" — two accepted successors would contradict each other).
        A dropped predecessor is no conflict: accepting closes nothing. Every proposed fact
        this decision's ratification would cascade gets the same check first, before anything
        is written, and two cascaded facts superseding the same fact (a merge can attach both)
        refuse the whole ratification, naming both and the drop remedy.

        ``actor`` (keyword-only, design D2/T17): an explicit stamp for this ratification,
        used by auto-ratification (the ``"auto:<policy>"`` stamp, never called by a human
        path) instead of the git identity. Forwarded to ``_ratifier_identity``
        unconditionally, including at its default ``None`` — every existing caller
        passes nothing, so behavior is byte-identical to before it existed: the git
        identity lookup runs unchanged. A blank/whitespace ``actor`` is handled by
        ``_ratifier_identity`` itself (falls back to the git identity, never stores the
        blank string).

        ``relayed`` (keyword-only): set by the MCP ``ratify`` tool. The stamp becomes
        ``agent-relayed:<name>`` (``agent-relayed`` alone when no name resolves) instead
        of the bare name: an agent passed the verdict on, nobody verified a person.
        Exclusive with an explicit actor (``ValueError``, nothing written).

        ``cascade_guard`` receives the proposed evidence fresh under the same writer
        reservation as human ratification. A refused guard leaves every canonical file
        unchanged. Human calls omit the guard but still reserve before checking status.

        Cascade (facts layer, design §2026-07-10): every still-``proposed`` :class:`Fact`
        whose ``supports`` names this decision rides its verdict — flipped to ``accepted``
        here, in the same locked body, and returned alongside the decision. The cascaded
        facts inherit ``ratified_by`` directly from ``d`` below, so an explicit ``actor``
        reaches them the same way the git identity always did — no separate threading.
        """
        _refuse_relayed_actor(actor, relayed)
        with self._mutation():
            d = self.get_decision(decision_id)
            if d is None or d.status != DecisionStatus.PROPOSED:
                raise ValueError(f"decision {decision_id!r} is not proposed")

            if d.supersedes:
                self._refuse_conflicting_successor(d)
            # Preflight every cascaded fact before anything is written. A merge can attach two
            # successors of one fact; accepting both would leave two live heads, so the whole
            # ratification is refused, as ``ratify_fact`` refuses the second after the first.
            claimed: dict[str, str] = {}
            for fact in self.iter_proposed_facts():
                if decision_id in fact.supports and fact.supersedes:
                    self._refuse_conflicting_fact_successor(fact)
                    first = claimed.setdefault(fact.supersedes, fact.id)
                    if first != fact.id:
                        raise SupersessionConflictError(
                            f"decision {decision_id!r} cannot be ratified: its evidence facts "
                            f"{first} and {fact.id} both supersede {fact.supersedes}; drop one "
                            f"of them (in a separate call), then ratify {decision_id} again",
                            reason="evidence_conflict",
                        )

            if cascade_guard is not None:
                cascade_candidates = [
                    fact for fact in self.iter_proposed_facts() if decision_id in fact.supports
                ]
                if not cascade_guard(cascade_candidates):
                    raise ValueError(
                        f"cascade guard refused auto-ratification of decision {decision_id!r}"
                    )

            d.status = DecisionStatus.ACCEPTED
            d.ratified_at = datetime.now(UTC)
            who = _ratifier_identity(actor)
            d.ratified_by = _relayed_stamp(who) if relayed else who
            self._write_decision(d)
            if d.supersedes:
                predecessor = self.get_decision(d.supersedes)
                if predecessor is not None and predecessor.status in (
                    DecisionStatus.ACCEPTED,
                    DecisionStatus.PROPOSED,
                ):
                    predecessor.status = DecisionStatus.SUPERSEDED
                    predecessor.valid_to = predecessor.valid_to or max(
                        datetime.now(UTC), predecessor.valid_from
                    )
                    self._write_decision(predecessor)

            cascaded: list[Fact] = []
            for fact in self.iter_proposed_facts():
                if decision_id in fact.supports:
                    fact.status = DecisionStatus.ACCEPTED
                    fact.ratified_at = d.ratified_at
                    fact.ratified_by = d.ratified_by
                    self._write_fact(fact)
                    self._close_fact_predecessor(fact)
                    cascaded.append(fact)
        return d, cascaded

    def _refuse_conflicting_successor(self, d: Decision) -> None:
        """Run :meth:`_refuse_stale_predecessor` for decision ``d`` (a no-op when its
        predecessor record is missing)."""
        assert d.supersedes
        predecessor = self.get_decision(d.supersedes)
        if predecessor is not None:
            self._refuse_stale_predecessor(
                "decisions", "id", "decision", d.id, predecessor.id, predecessor.status.value
            )

    def _refuse_conflicting_fact_successor(self, f: Fact) -> None:
        """The fact twin of :meth:`_refuse_conflicting_successor`."""
        assert f.supersedes
        predecessor = self.get_fact(f.supersedes)
        if predecessor is not None:
            self._refuse_stale_predecessor(
                "facts", "id", "fact", f.id, predecessor.id, predecessor.status.value
            )

    def drop(self, decision_id: str) -> tuple[Decision, list[Fact]]:
        """Reject a proposed decision. Append-only: sets valid_to + rejected, never deletes.

        Cascade (facts layer, design §2026-07-10): every still-``proposed`` :class:`Fact`
        for which ALL ``supports`` targets are now ``rejected`` is dropped too (``valid_to``
        + status ``rejected``) — a fact with any surviving supporter is kept; a fact with no
        supporters at all (``supports == []``) never cascades. Runs in the same locked body,
        after the decision flip, and the dropped facts are returned alongside it.
        """
        with self._mutation():
            d = self.get_decision(decision_id)
            if d is None or d.status != DecisionStatus.PROPOSED:
                raise ValueError(f"decision {decision_id!r} is not proposed")
            d.status = DecisionStatus.REJECTED
            d.valid_to = d.valid_to or max(datetime.now(UTC), d.valid_from)
            self._write_decision(d)

            cascaded: list[Fact] = []
            for fact in self.iter_proposed_facts():
                if self._all_supporters_rejected(fact):
                    fact.status = DecisionStatus.REJECTED
                    fact.valid_to = fact.valid_to or max(datetime.now(UTC), fact.valid_from)
                    self._write_fact(fact)
                    cascaded.append(fact)
        return d, cascaded

    def _all_supporters_rejected(self, fact: Fact) -> bool:
        """Drop-cascade predicate: true iff ``fact.supports`` is non-empty and every
        decision it names is now ``rejected`` — an empty ``supports`` never cascades."""
        if not fact.supports:
            return False
        return all(
            (dec := self.get_decision(sid)) is not None and dec.status == DecisionStatus.REJECTED
            for sid in fact.supports
        )

    def retire(
        self,
        decision_id: str,
        reason: str,
        duplicate_of: str | None = None,
        *,
        orphan_reason: Callable[[Entity], str | None] | None = None,
    ) -> tuple[Decision, list[AnchorBinding]]:
        """Retire an accepted decision: status ``deprecated``, ``valid_to`` set to now unless
        already set, and ``retired = {reason, duplicate_of}``. Append-only: the record stays,
        as history.

        For a decision with nothing new to say in a successor: a duplicate of another live
        record (``duplicate_of``, an open ``accepted`` decision other than this one), or a rule
        whose subject is gone. For a duplicate, the kept record first gains a binding to every
        entity the duplicate reaches (a ``live`` or ``degraded`` binding the kept record does
        not already have, or has only as an orphaned or weaker one, which the duplicate's
        binding replaces), so the rule keeps surfacing where the duplicate did. An orphaned
        binding of the duplicate's is copied as orphaned to an entity the kept record does not
        bind at all, so it heals with the entity on the next sync once the graph holds it;
        ``orphan_reason`` (None: copy every one, as with no graph) names why an orphaned
        anchor is still worth having (it heals, or still serves its exact file) and returns
        None for a dead one, which does not spread. An accepted, open fact that supports the
        duplicate and could lose its only route into retrieval (see
        :meth:`_facts_stranded_by`) gains the duplicate's bindings the same way, or the kept
        record's when the duplicate has none to give (see :meth:`_has_own_route`: a global
        decision, or one bound only to abstract entities): new binding files,
        the fact record itself is not rewritten. Every binding written is returned with the
        retired decision.

        Refused (:class:`RetireRefusedError`, nothing written) while the store requires less
        than ``RECORD_FIELDS_REQUIREMENT`` (an older client would not know ``retired``), and
        for an unknown id, a record that is not ``accepted``, a blank ``reason``, a bad
        ``duplicate_of``, a pending successor or a proposed fact that supports the decision
        (ratify or drop it first), and for a duplicate whose fact neither it nor the kept record
        can give an anchor (anchor the fact first). An id is named in a refusal only when it is
        a stored record. The caller redacts ``reason``.
        see docs/reference/stability.md ("Mixed versions")
        """
        with self._mutation():
            required = self._check_requirement()
            have = store_layout.release_tuple(required) if required is not None else None
            need = store_layout.release_tuple(store_layout.RECORD_FIELDS_REQUIREMENT)
            if have is None or need is None or have < need:
                held = (
                    f"this store requires Sidegraph >= {required}"
                    if required is not None
                    else "this store sets no minimum Sidegraph"
                )
                raise RetireRefusedError(
                    f"{held}; run `sidegraph-require --sidegraph "
                    f"{store_layout.RECORD_FIELDS_REQUIREMENT}` and commit `.sidegraph/format` "
                    "before retiring"
                )
            d = self.get_decision(decision_id)
            if d is None:
                raise RetireRefusedError("id names no decision")
            if d.status != DecisionStatus.ACCEPTED:
                raise RetireRefusedError(
                    f"decision {decision_id} is {d.status.value}, not accepted; only an "
                    "accepted decision can be retired (drop a proposal with ratify)"
                )
            if not reason.strip():
                raise RetireRefusedError("a reason is required to retire a decision")
            if duplicate_of is not None:
                if duplicate_of == decision_id:
                    raise RetireRefusedError("a decision cannot be a duplicate of itself")
                kept = self.get_decision(duplicate_of)
                if kept is None:
                    raise RetireRefusedError("duplicate_of names no decision")
                if kept.status != DecisionStatus.ACCEPTED or kept.valid_to is not None:
                    raise RetireRefusedError(
                        f"duplicate_of: decision {duplicate_of} is not an accepted, open "
                        "decision; name the live record that stays"
                    )
            pending = self.pending_decision_successor(decision_id)
            if pending is not None:
                raise RetireRefusedError(
                    f"decision {decision_id} has a pending successor {pending}; it waits for "
                    "the owner's verdict. Tell the owner: it must be ratified or dropped "
                    "first. Do not drop it yourself"
                )
            for fact in self.iter_proposed_facts():
                if decision_id in fact.supports:
                    raise RetireRefusedError(
                        f"decision {decision_id} has pending evidence: proposed fact {fact.id} "
                        "supports it; ratify or drop it first"
                    )
            # Plan every fact's anchor source before anything is written, so a refusal leaves
            # the store as it was: the duplicate's anchors, else the kept record's (a global
            # duplicate has none to give), else no route is left and the retirement waits.
            carries: list[tuple[str, str]] = []
            if duplicate_of is not None:
                for fact in self._facts_stranded_by(decision_id, orphan_reason):
                    source = next(
                        (
                            rid
                            for rid in (decision_id, duplicate_of)
                            if self._has_own_route(rid, orphan_reason, served_now=False)
                        ),
                        None,
                    )
                    if source is None:
                        raise RetireRefusedError(
                            f"retiring decision {decision_id} would leave fact {fact.id} with no "
                            f"way into retrieval: neither it nor {duplicate_of} has an anchor to "
                            f"give it; anchor the fact first (add_anchors(record_id={fact.id!r}, "
                            "...)) or anchor the kept record"
                        )
                    carries.append((source, fact.id))
            added: list[AnchorBinding] = []
            if duplicate_of is not None:
                added += self._carry_bindings(decision_id, duplicate_of, orphan_reason)
                for source, fact_id in carries:
                    added += self._carry_bindings(source, fact_id, orphan_reason)
            d.status = DecisionStatus.DEPRECATED
            d.valid_to = d.valid_to or max(datetime.now(UTC), d.valid_from)
            d.retired = Retirement(reason=reason, duplicate_of=duplicate_of)
            self._write_decision(d)
        return d, added

    def _carry_bindings(
        self,
        source_id: str,
        target_id: str,
        orphan_reason: Callable[[Entity], str | None] | None = None,
    ) -> list[AnchorBinding]:
        """Give ``target_id`` a binding to every entity ``source_id`` binds that the target
        lacks or holds only weaker; returns the bindings written. A target binding to the same
        entity counts only when it is at least as strong: an orphaned or degraded one would
        leave the entity with less than it had. An orphaned source binding is copied as
        orphaned, only where the target has no binding to that entity at all, and only when
        ``orphan_reason`` (None: always) gives a reason for its entity (sync heals a leaf by
        its entity once the graph holds it, or the file is served as ``[file-bound]``): a dead
        anchor must not spread."""
        strength = {"live": 2, "degraded": 1, "orphaned": 0}
        target_strength = {
            b.entity_id: strength.get(b.status, 0) for b in self.bindings_for_record(target_id)
        }
        added: list[AnchorBinding] = []
        for b in self.bindings_for_record(source_id):
            if (
                b.status not in strength
                or target_strength.get(b.entity_id, -1) >= strength[b.status]
            ):
                continue
            if b.status == "orphaned" and orphan_reason is not None:
                entity = self.get_entity(b.entity_id)
                if entity is None or orphan_reason(entity) is None:
                    continue
            added.append(
                self.add_binding(
                    AnchorBinding(
                        record_id=target_id,
                        entity_id=b.entity_id,
                        tier=b.tier,
                        weight=b.weight,
                        status=b.status,
                        relation=b.relation,
                    )
                )
            )
            target_strength[b.entity_id] = strength[b.status]
        return added

    def _has_own_route(
        self,
        record_id: str,
        orphan_reason: Callable[[Entity], str | None] | None,
        *,
        served_now: bool = True,
    ) -> bool:
        """Whether a record reaches retrieval through one of its own bindings, mirroring the
        seeds ``retrieval`` collects records through: a binding to a concrete entity with a
        descriptor that is ``live`` or ``degraded``, or ``orphaned`` with a file the graph does
        not index (``orphan_reason`` says :data:`FILE_BOUND_ORPHAN`; served as ``[file-bound]``
        for that exact file). An abstract entity (``community:*``, ``domain:*``, ``tag:*``)
        seeds decisions only, never standalone facts or their evidence, so it never counts.
        A degraded binding without a file is an ambiguous name and seeds nothing.

        ``served_now=False`` asks instead whether :meth:`_carry_bindings` from this record
        would give a target such a route, now or once the next sync heals it: any orphaned
        binding ``orphan_reason`` lets through (None: every one, as with no graph)."""
        for b in self.bindings_for_record(record_id):
            entity = self.get_entity(b.entity_id)
            if entity is None or entity.kind != EntityKind.CONCRETE or entity.descriptor is None:
                continue
            if b.status in ("live", "degraded"):
                if b.status == "degraded" and entity.descriptor.file_path is None:
                    continue
                return True
            if b.status != "orphaned":
                continue
            reason = orphan_reason(entity) if orphan_reason is not None else None
            if served_now and reason == FILE_BOUND_ORPHAN:
                return True
            if not served_now and (orphan_reason is None or reason is not None):
                return True
        return False

    def _facts_stranded_by(
        self, decision_id: str, orphan_reason: Callable[[Entity], str | None] | None
    ) -> list[Fact]:
        """Accepted, open facts that retrieval may reach only as evidence of ``decision_id``:
        no route of their own (:meth:`_has_own_route`), and no other accepted, open decision
        among their ``supports`` that surfaces with its evidence: a global one (served
        whatever the seeds) or one with a route of its own. A proposed supporter does not
        count: it leaves the proposal window or is dropped later, and nothing would carry the
        fact then."""
        stranded: list[Fact] = []
        for fact in self.facts_for_decision(decision_id):
            if fact.status != DecisionStatus.ACCEPTED or fact.valid_to is not None:
                continue
            if self._has_own_route(fact.id, orphan_reason):
                continue
            if any(
                (other := self.get_decision(sid)) is not None
                and other.status == DecisionStatus.ACCEPTED
                and other.valid_to is None
                and (other.scope == Scope.GLOBAL or self._has_own_route(sid, orphan_reason))
                for sid in fact.supports
                if sid != decision_id
            ):
                continue
            stranded.append(fact)
        return stranded

    def ratify_fact(self, fact_id: str, *, actor: str | None = None, relayed: bool = False) -> Fact:
        """Flip a proposed fact to accepted directly (no supporting decision involved).

        ``actor`` (keyword-only, design D2/T17): same contract as :meth:`ratify` — an
        explicit stamp for auto-ratification's standalone-fact path, defaulting to
        ``None`` so every existing caller (which passes nothing) is unaffected and still
        gets the plain git-identity lookup.

        ``relayed`` (keyword-only): set by the MCP ``ratify`` tool. The stamp becomes
        ``agent-relayed:<name>`` (``agent-relayed`` alone when no name resolves) instead
        of the bare name: an agent passed the verdict on, nobody verified a person.
        Exclusive with an explicit actor (``ValueError``, nothing written).
        """
        _refuse_relayed_actor(actor, relayed)
        with self._mutation():
            f = self.get_fact(fact_id)
            if f is None or f.status != DecisionStatus.PROPOSED:
                raise ValueError(f"fact {fact_id!r} is not proposed")
            if f.supersedes:
                self._refuse_conflicting_fact_successor(f)
            f.status = DecisionStatus.ACCEPTED
            f.ratified_at = datetime.now(UTC)
            who = _ratifier_identity(actor)
            f.ratified_by = _relayed_stamp(who) if relayed else who
            self._write_fact(f)
            self._close_fact_predecessor(f)
        return f

    def _close_fact_predecessor(self, fact: Fact) -> None:
        """Close the still-open fact ``fact`` supersedes, now that ``fact`` is accepted."""
        if not fact.supersedes:
            return
        predecessor = self.get_fact(fact.supersedes)
        if predecessor is not None and predecessor.status in (
            DecisionStatus.ACCEPTED,
            DecisionStatus.PROPOSED,
        ):
            predecessor.status = DecisionStatus.SUPERSEDED
            predecessor.valid_to = predecessor.valid_to or max(
                datetime.now(UTC), predecessor.valid_from
            )
            self._write_fact(predecessor)

    def drop_fact(self, fact_id: str) -> Fact:
        """Reject a proposed fact directly. Append-only: sets valid_to + rejected."""
        with self._mutation():
            f = self.get_fact(fact_id)
            if f is None or f.status != DecisionStatus.PROPOSED:
                raise ValueError(f"fact {fact_id!r} is not proposed")
            f.status = DecisionStatus.REJECTED
            f.valid_to = f.valid_to or max(datetime.now(UTC), f.valid_from)
            self._write_fact(f)
        return f

    # -- capture ledger (Stage 5) --------------------------------------------
    #
    # Local-only bookkeeping (design §1: "capture ledger" is explicitly volatile) — no
    # canonical file, index.db only.

    def was_captured(self, session_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM capture_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return row is not None

    def mark_captured(self, session_id: str) -> None:
        with self._mutation():
            self._conn.execute(
                "INSERT OR IGNORE INTO capture_sessions (session_id, captured_at) VALUES (?, ?)",
                (session_id, datetime.now(UTC).isoformat()),
            )

    # -- retrieval telemetry (design/superpowers/specs/
    # 2026-07-25-retrieval-telemetry-design.md) -----------------------------
    #
    # Local-only bookkeeping, index.db only — no canonical file. Same precedent as the
    # capture ledger above: derived state that must survive `_reload_index_from_canonical`
    # (its DROP list names the six record tables explicitly), because losing the history on
    # every `git pull` would make the counts meaningless for the long-lived question they
    # answer.

    def record_retrieval(self, record_ids: Iterable[str], seeds: Iterable[str]) -> None:
        """Count records that reached a render, and areas that were asked about.
        (The PreToolUse hook bumps the same counter per block it prints, via
        ``hot_index.SHOW_UPSERT_SQL``.)

        Derived state, index-only: this is a *read* path, and writing anything canonical
        here would make retrieval dirty git — the sync-clean invariant's most direct
        possible violation. Deduped per call: one render showing a record twice is one
        showing, and a seed counts once per query however many records came back, or the
        ratio the doctor check rests on stops meaning anything.
        """
        now = datetime.now(UTC).isoformat()
        with self._mutation():
            for rid in dict.fromkeys(record_ids):
                self._conn.execute(SHOW_UPSERT_SQL, (rid, now))
            for seed in dict.fromkeys(seeds):
                self._conn.execute(
                    "INSERT INTO retrieval_seeds (seed, queries, last_seen_at) "
                    "VALUES (?, 1, ?) ON CONFLICT(seed) DO UPDATE SET "
                    "queries = queries + 1, last_seen_at = excluded.last_seen_at",
                    (seed, now),
                )

    def retrieval_shows(self) -> dict[str, int]:
        with self._lock:
            return {
                row["record_id"]: row["shows"]
                for row in self._conn.execute("SELECT record_id, shows FROM retrieval_shows")
            }

    def retrieval_seed_queries(self) -> dict[str, int]:
        with self._lock:
            return {
                row["seed"]: row["queries"]
                for row in self._conn.execute("SELECT seed, queries FROM retrieval_seeds")
            }

    # -- coverage telemetry: the ordered journal (design/superpowers/specs/
    # 2026-07-26-retrieval-coverage-telemetry-design.md, D1) ------------------
    #
    # Same index-only contract as the two counter tables above, for the same reason: this
    # is a read path, and writing anything canonical here would make retrieval dirty git.
    # What the counters cannot express is *when* and *in which session*, which is the whole
    # question this journal exists to answer.

    def _append_event(
        self,
        session_id: str,
        kind: str,
        key: str,
        detail: str | None,
        agent: str | None = None,
    ) -> None:
        with self._mutation():
            self._conn.execute(
                INSERT_EVENT_SQL,
                (session_id, datetime.now(UTC).isoformat(), kind, key, detail, agent),
            )

    def record_touch(self, session_id: str, path: str, tool: str, agent: str | None = None) -> None:
        """Record that a file was touched during a session.

        All four values are **opaque** to the core: ``session_id`` is whatever the host
        calls a session, ``tool`` whatever it calls the tool and ``agent`` whatever it calls
        an agent inside that session (``None`` for the session's own agent). The core never
        interprets any of them — this keeps the host seam one-directional (see CLAUDE.md;
        ``capture_sessions`` is the precedent). ``path`` must already be repo-relative;
        normalizing it is the host's job, because only the host knows the root it was given
        (D3). The agent never changes which session the row belongs to, so session counts
        stay what they were.
        see design/superpowers/specs/2026-10-01-per-agent-hook-state-design.md (D3)
        """
        self._append_event(session_id, "touch", path, tool, agent)

    def record_retrieval_events(
        self,
        session_id: str,
        seeds: Iterable[str],
        shows: Iterable[tuple[str, str]],
        *,
        at: str | None = None,
    ) -> None:
        """Record what a retrieval asked about and what it surfaced.

        ``at`` is the call's timestamp when the caller shares one with the call's render row
        (``server._record`` does, so stats can tell one call from two); default is now.

        ``shows`` are ``(record_id, anchored_file_path)`` pairs — one event per pair, since
        a record anchored to three files can be reached by a touch of any of them. Both
        sequences are deduped per call: one render showing a record twice is one showing.
        """
        now = at or datetime.now(UTC).isoformat()
        with self._mutation():
            for seed in dict.fromkeys(seeds):
                self._conn.execute(
                    "INSERT INTO retrieval_events (session_id, at, kind, key, detail) "
                    "VALUES (?, ?, 'seed', ?, NULL)",
                    (session_id, now, seed),
                )
            for record_id, path in dict.fromkeys(shows):
                self._conn.execute(
                    "INSERT INTO retrieval_events (session_id, at, kind, key, detail) "
                    "VALUES (?, ?, 'show_anchor', ?, ?)",
                    (session_id, now, path, record_id),
                )

    def retrieval_events(self, session_id: str | None = None) -> list[dict[str, str | None]]:
        """Journal rows in insertion order, optionally scoped to one session."""
        sql = "SELECT session_id, at, kind, key, detail FROM retrieval_events"
        params: tuple[str, ...] = ()
        if session_id is not None:
            sql += " WHERE session_id = ?"
            params = (session_id,)
        sql += " ORDER BY id"
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params)]

    def record_render_event(
        self,
        session_id: str,
        *,
        intent: str | None,
        selected: int,
        emitted: int,
        degraded: int,
        dropped_for_budget: int,
        chars_used: int,
        had_rejected: bool,
        had_superseded: bool,
        at: str | None = None,
    ) -> None:
        """Record what one retrieval render selected and what survived the budget.

        ``degraded`` and ``dropped_for_budget`` are kept apart deliberately: the ranker
        retries a detailed line at the tight tier before giving up, so one "dropped" number
        would conflate a record that shrank with one that vanished — the two demand opposite
        fixes (design/superpowers/specs/2026-09-18-usage-stats-design.md, D5).
        """
        with self._mutation():
            self._conn.execute(
                "INSERT INTO render_events (session_id, at, intent, selected, emitted, "
                "degraded, dropped_for_budget, chars_used, had_rejected, had_superseded) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    at or datetime.now(UTC).isoformat(),
                    intent,
                    selected,
                    emitted,
                    degraded,
                    dropped_for_budget,
                    chars_used,
                    int(had_rejected),
                    int(had_superseded),
                ),
            )

    def render_events(self, session_id: str | None = None) -> list[dict[str, object]]:
        """Render-journal rows in insertion order, optionally scoped to one session.

        See design/superpowers/specs/2026-09-18-usage-stats-design.md, D5.
        """
        sql = (
            "SELECT session_id, at, intent, selected, emitted, degraded, "
            "dropped_for_budget, chars_used, had_rejected, had_superseded FROM render_events"
        )
        params: tuple[str, ...] = ()
        if session_id is not None:
            sql += " WHERE session_id = ?"
            params = (session_id,)
        sql += " ORDER BY id"
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params)]

    def record_session_transcript(
        self, session_id: str, path: str, host: str, *, at: str | None = None
    ) -> None:
        """Remember where a session's host transcript is; a repeat refreshes its row.

        see design/superpowers/specs/2026-11-07-stats-cited-back-and-asked-design.md (D4)
        """
        with self._mutation():
            self._conn.execute(
                "INSERT INTO session_transcripts (session_id, at, host, path) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(session_id, path) DO UPDATE SET "
                "at = excluded.at, host = excluded.host",
                (session_id, at or datetime.now(UTC).isoformat(), host, path),
            )

    def session_transcripts(self) -> list[dict[str, str]]:
        """Recorded transcript paths in ``at`` order (for tests; stats reads the index itself)."""
        with self._lock:
            return [
                dict(row)
                for row in self._conn.execute(
                    "SELECT session_id, at, host, path FROM session_transcripts "
                    "ORDER BY at, session_id, path"
                )
            ]

    def record_body_hash(self, record_id: str) -> str | None:
        """Hash the effective canonical body.

        See design/superpowers/specs/2026-11-17-portal-design.md (D9).
        """
        with self._lock:
            inventory = inventory_from_disk(self.path, validate=validate_record_body)
            legacy_format = inventory.marker is None or inventory.marker.major < 2
            for record_type in ("decision", "fact", "domain"):
                body = effective(inventory, record_type, record_id).raw
                if body is None and legacy_format:
                    # A skipped format-1 file does not shadow its archived copy.
                    archived = archive_candidate(
                        [
                            occurrence
                            for occurrence in inventory.occurrences
                            if occurrence.record_type == record_type
                            and occurrence.record_id == record_id
                        ]
                    )
                    if archived is not None:
                        body = archived.raw
                if isinstance(body, dict):
                    if record_type == "domain":
                        body = {key: value for key, value in body.items() if key != "communities"}
                    try:
                        return hashlib.sha256(
                            store_format.encode_body(body).encode("utf-8")
                        ).hexdigest()
                    except store_format.UnencodableBody:
                        return None
        return None

    def write_advice(
        self, items: list[tuple[str, str, str]], session_id: str | None
    ) -> dict[str, str]:
        """Record local advice for pending proposals.

        See design/superpowers/specs/2026-11-17-portal-design.md (D9).
        """
        if not items:
            return {}
        results: dict[str, str] = {}
        with self._mutation():
            inventory = inventory_from_disk(self.path, validate=validate_record_body)
            if inventory.marker is None or inventory.marker.major < 2:
                # A skipped format-1 file does not shadow its archived copy.
                inventory.occurrences = [
                    item for item in inventory.occurrences if item.kind != "file" or item.readable
                ]
            bodies = effective_all(inventory)
            at = datetime.now(UTC).isoformat()
            for record_id, verdict, reason in items:
                body = None
                for record_type in ("decision", "fact", "domain"):
                    record = bodies.get((record_type, record_id))
                    if record is not None and isinstance(record.raw, dict):
                        body = record.raw
                        break
                if body is None or body.get("status", "proposed") != "proposed":
                    results[record_id] = "error: record is not proposed"
                    continue
                if record_type == "domain":
                    body = {key: value for key, value in body.items() if key != "communities"}
                try:
                    body_hash = hashlib.sha256(
                        store_format.encode_body(body).encode("utf-8")
                    ).hexdigest()
                except store_format.UnencodableBody:
                    results[record_id] = "error: record body is unavailable"
                    continue
                self._conn.execute(
                    "INSERT INTO ratify_advice (record_id, verdict, reason, record_hash, "
                    "session_id, at) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(record_id) DO UPDATE SET verdict = excluded.verdict, "
                    "reason = excluded.reason, record_hash = excluded.record_hash, "
                    "session_id = excluded.session_id, at = excluded.at",
                    (record_id, verdict, reason, body_hash, session_id, at),
                )
                results[record_id] = "recorded"
        return results

    def advice_rows(self) -> list[dict[str, str | None]]:
        """Return local advice ordered by record id.

        See design/superpowers/specs/2026-11-17-portal-design.md (D9).
        """
        with self._lock:
            return [
                dict(row)
                for row in self._conn.execute("SELECT * FROM ratify_advice ORDER BY record_id")
            ]

    def advice_fingerprint(self) -> str:
        """Hash the fields which drive advice change events.

        See design/superpowers/specs/2026-11-17-portal-design.md (D9).
        """
        with self._lock:
            rows = [
                tuple(row)
                for row in self._conn.execute(
                    "SELECT record_id, verdict, reason, record_hash, at "
                    "FROM ratify_advice ORDER BY record_id"
                )
            ]
        return hashlib.sha256(store_format.encode_body(rows).encode("utf-8")).hexdigest()

    def put_operation(
        self,
        op_key: str,
        request_digest: str,
        draft_id: str | None,
        record_id: str | None,
        planned: list[str],
    ) -> None:
        """Reserve planned ids, replacing a different unstarted plan.

        Replaying the same key and digest keeps the ids already reserved. A
        settled draft keeps its plan so an interrupted operation can recover.

        See design/superpowers/specs/2026-11-17-portal-design.md (D8).
        """
        with self._mutation():
            previous = self.get_operation(op_key)
            if previous is not None:
                if previous["request_digest"] == request_digest:
                    return
                raise sqlite3.IntegrityError("portal operation key already exists")
            if (
                draft_id is not None
                and (
                    plan := self._conn.execute(
                        "SELECT planned FROM portal_operations WHERE draft_id = ? "
                        "AND state = 'planned'",
                        (draft_id,),
                    ).fetchone()
                )
                is not None
            ):
                digest, _ = self._compute_canonical_digest()
                if digest != self.canonical_digest():
                    # The canonical rejection may have survived a rollback of the started mark.
                    raise StoreBusyError("refresh the store before replacing an operation plan")
                draft = self.get_decision(draft_id) or self.get_fact(draft_id)
                if draft is not None and draft.status != DecisionStatus.PROPOSED:
                    ids = json.loads(plan["planned"])
                    published = (
                        (self.get_decision(ids[0]) or self.get_fact(ids[0])) if ids else None
                    )
                    raise SupersessionConflictError(
                        "draft is no longer proposed",
                        reason="not_current",
                        head=published.id if published is not None else None,
                    )
            planned_json = json.dumps(planned)
            at = datetime.now(UTC).isoformat()
            # A single statement replaces the unstarted plan without an intermediate delete.
            replaced = self._conn.execute(
                "UPDATE portal_operations SET op_key = ?, request_digest = ?, record_id = ?, "
                "planned = ?, at = ? WHERE draft_id = ? AND state = 'planned'",
                (op_key, request_digest, record_id, planned_json, at, draft_id),
            ).rowcount
            if replaced:
                return
            self._conn.execute(
                "INSERT INTO portal_operations (op_key, request_digest, draft_id, record_id, "
                "planned, state, at) VALUES (?, ?, ?, ?, ?, 'planned', ?)",
                (op_key, request_digest, draft_id, record_id, planned_json, at),
            )

    def get_operation(self, op_key: str) -> dict | None:
        """Return the local operation and its planned ids.

        See design/superpowers/specs/2026-11-17-portal-design.md (D8).
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM portal_operations WHERE op_key = ?", (op_key,)
            ).fetchone()
        if row is None:
            return None
        operation = dict(row)
        operation["planned"] = json.loads(operation["planned"])
        return operation

    def set_operation_state(
        self, op_key: str, state: Literal["planned", "started", "done"]
    ) -> None:
        """Set the operation state in the caller's transaction, or raise if it is gone.

        See design/superpowers/specs/2026-11-17-portal-design.md (D8).
        """
        with self._mutation():
            updated = self._conn.execute(
                "UPDATE portal_operations SET state = ? WHERE op_key = ?", (state, op_key)
            ).rowcount
            if not updated:
                raise ValueError("portal operation not found")

    def release_operation(self, op_key: str) -> None:
        """Remove a plan which has not started.

        See design/superpowers/specs/2026-11-17-portal-design.md (D8).
        """
        with self._mutation():
            self._conn.execute(
                "DELETE FROM portal_operations WHERE op_key = ? AND state = 'planned'", (op_key,)
            )

    # Every journal table. The prune sweeps this list, so a journal added
    # without being listed here would grow without bound -- the reason it is one constant.
    _JOURNAL_TABLES: tuple[str, ...] = (
        "retrieval_events",
        "render_events",
        "session_transcripts",
        "ratify_advice",
        "portal_operations",
    )

    def prune_telemetry_events(self, older_than_days: int = 30) -> int:
        """Delete events older than the retention window across EVERY journal table.

        Called once per session from ``SessionStart`` (D7) — an append-only journal with no
        pruning is a predictable disk-growth bug, and doing it off every hot path keeps the
        cost invisible. Was ``prune_retrieval_events``, which named one table and so gave a
        second journal no retention at all (usage-stats spec, D4).
        """
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()
        deleted = 0
        with self._mutation():
            # Safe to interpolate: a private constant of literal identifiers, never input.
            for table in self._JOURNAL_TABLES:
                deleted += self._conn.execute(
                    f"DELETE FROM {table} WHERE at < ?", (cutoff,)
                ).rowcount
        # Keep optional child retention out of the legacy timestamp transaction.
        self._delivery_write(delivery_ledger.prune)
        return deleted

    # -- compaction (design §7) ------------------------------------------------
    #
    # Terminal-status decisions/domains never change again under append-only rules, so they
    # need neither mergeability nor PR review. ``compact`` packs them into an immutable
    # ``archive/<date>-<seq>.jsonl`` segment and removes their individual hot files in the
    # same operation — CLAUDE.md invariant #2 (append-only) still holds: the records MOVE,
    # they are never lost or mutated (``_reload_index_from_canonical`` above and the loader
    # helpers below still surface them exactly as before). Entities and bindings
    # stay hot in v1 — a compacted decision's bindings remain live, ordinary hot
    # files (retrieval of superseded history still needs them). Explicit, human-run
    # maintenance only: nothing in sync/retrieval/ratify calls this.

    def _list_archive_segments(self) -> list[Path]:
        archive_dir = self.path / _ARCHIVE_SUBDIR
        if not archive_dir.is_dir():
            return []
        # ``is_file``: a directory or FIFO named like a segment is not one (the reload lists it)
        return sorted(f for f in archive_dir.glob("*.jsonl") if f.is_file())

    @staticmethod
    def _read_archive_segment(
        path: Path,
        *,
        tolerate_corrupt_lines: bool = False,
        bad_lines: list[int] | None = None,
    ) -> list[dict]:
        """Parse every line of one archive segment. The segment is read as bytes and decoded
        line by line, so one line of invalid UTF-8 costs only that line.

        A malformed line (review Minor-5: a merge-mangled segment, truncated write, or hand
        edit) raises a ``ValueError`` naming the offending segment PATH and LINE NUMBER — a
        bare ``JSONDecodeError`` gives no clue which of potentially many segments is at fault.

        With ``tolerate_corrupt_lines`` the line is skipped instead, with a warning, and its
        number is appended to ``bad_lines`` when one is given: only the reload asks for this,
        because a compaction is a mutation and must not run over a segment it cannot fully read
        (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D4)."""
        out: list[dict] = []
        for lineno, raw_line in enumerate(path.read_bytes().splitlines(), start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line.decode("utf-8")))
            except _UNPARSEABLE as e:
                if not tolerate_corrupt_lines:
                    raise ValueError(f"corrupt archive segment {path} at line {lineno}: {e}") from e
                _warn_skipped_archive_line(path, f"line {lineno} cannot be read")
                if bad_lines is not None:
                    bad_lines.append(lineno)
        return out

    def _archived_records(
        self,
        *,
        tolerate_corrupt_lines: bool = False,
        bad_segments: list[Path] | None = None,
    ) -> tuple[dict[str, dict], dict[str, dict]]:
        """Every archived decision/domain payload (``record_type`` stripped), keyed by id,
        across ALL segments — oldest segment first, first occurrence wins. Two segments
        legitimately containing the same id (e.g. compaction run independently on two
        branches, later merged) are guaranteed byte-identical by design (terminal records
        never change once archived), so which one wins is never a correctness question —
        see design §7.

        ``tolerate_corrupt_lines`` (the reload only; see ``_read_archive_segment``) also skips
        a line whose payload fails the model, and appends each segment that had any such line
        to ``bad_segments``, once, for the skip list
        (design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D4)."""
        decisions: dict[str, dict] = {}
        domains: dict[str, dict] = {}
        for segment in self._list_archive_segments():
            bad_lines: list[int] = []
            unreadable = False
            for raw in self._read_archive_segment(
                segment, tolerate_corrupt_lines=tolerate_corrupt_lines, bad_lines=bad_lines
            ):
                # One bad line in an immutable segment must wedge nothing (design D8): a
                # non-object, or an id that is not a safe filename stem, is skipped with a
                # warning before ``setdefault`` (a list id would raise ``TypeError``).
                if not isinstance(raw, dict):
                    _warn_skipped_archive_line(segment, "not a JSON object")
                    continue
                record_type = raw.get("record_type")
                payload = {k: v for k, v in raw.items() if k != "record_type"}
                problem = _archive_line_problem(record_type, payload)
                if problem is not None:
                    _warn_skipped_archive_line(segment, problem)
                    continue
                if tolerate_corrupt_lines:
                    problem = _archive_payload_problem(record_type, payload)
                    if problem is not None:
                        _warn_skipped_archive_line(segment, problem)
                        unreadable = True
                        continue
                if record_type == "decision":
                    decisions.setdefault(payload["id"], payload)
                elif record_type == "domain":
                    domains.setdefault(payload["domain_id"], payload)
                # an unrecognized record_type is silently skipped -- forward-compat with a
                # future record kind this version of the code doesn't know how to load yet,
                # rather than a hard failure that blocks opening the whole store.
            if (bad_lines or unreadable) and bad_segments is not None:
                bad_segments.append(segment)
        return decisions, domains

    def _archived_record_ids(self) -> tuple[set[str], set[str]]:
        decisions, domains = self._archived_records()
        return set(decisions), set(domains)

    def _leftover_archived_hot(
        self, archived_decisions: dict[str, dict], archived_domains: dict[str, dict]
    ) -> tuple[set[str], set[str], int]:
        """Ids whose hot canonical file duplicates an ALREADY-archived record
        (modulo keys the hot file lacks) — crash-window debris from a compact that durably
        wrote its segment but was interrupted before removing the hot file (see
        :meth:`compact`). These are safe to
        remove without writing a new segment: the archive already has them.

        A hot file that instead differs from its archived counterpart is retained and its
        structural cause is surfaced via a stderr warning. Returns
        ``(decision_ids_safe_to_remove, domain_ids_safe_to_remove,
        mismatch_count)``.
        """
        safe_decisions: set[str] = set()
        safe_domains: set[str] = set()
        mismatches = 0
        listed = frozenset(e["path"] for e in self._read_skip_list())
        for did, archived_payload in archived_decisions.items():
            hot = _record_file(self.path, "decisions", did)
            match = (
                None
                if _hot_file_skipped_by_reload(hot, "id", listed)
                else _hot_file_comparison(hot, archived_payload, "decision")
            )
            if match == "match":
                safe_decisions.add(did)
            elif match in {"extra-fields", "different-values"}:
                mismatches += 1
                _warn_hot_archive_mismatch("decision", did, reason=match)
        for dmid, archived_payload in archived_domains.items():
            hot = _record_file(self.path, "domains", dmid)
            match = (
                None
                if _hot_file_skipped_by_reload(hot, "domain_id", listed)
                else _hot_file_comparison(hot, archived_payload, "domain")
            )
            if match == "match":
                safe_domains.add(dmid)
            elif match in {"extra-fields", "different-values"}:
                mismatches += 1
                _warn_hot_archive_mismatch("domain", dmid, reason=match)
        return safe_decisions, safe_domains, mismatches

    def _next_archive_seq(self, archive_dir: Path, date_str: str) -> int:
        """The next unused ``<seq>`` for ``date_str``, given segments already on disk —
        re-globbed fresh on every call (see ``_write_archive_segment``'s retry loop: a
        concurrent writer may have just published between one call and the next, and
        "next available" must reflect that, not a stale snapshot)."""
        existing = [
            seq
            for f in archive_dir.glob(f"{date_str}-*.jsonl")
            if (seq := _parse_segment_seq(f.stem, date_str)) is not None
        ]
        return max(existing, default=0) + 1

    def _write_archive_segment(self, decisions: list[Decision], domains: list[Domain]) -> str:
        """Write ONE new segment containing every one of ``decisions``/``domains``,
        ULID-sorted together, one record per line (see ``_archive_record_line``). Segments
        are write-once (design §7) and this always creates a brand-new file — but unlike
        every other committed file, publishing one is NOT a plain tmp+``os.replace``:

        Review Important-1 (fault-injection finding): the original implementation used a
        FIXED tmp filename and unconditional ``os.replace``. Two compacts racing (two
        processes, or two threads via fastmcp's worker dispatch) could both open that same
        fixed tmp name for writing at once — one writer's truncating ``open(mode="w")``
        can zero out bytes the other had already written, and ``os.replace`` would then
        atomically install that TRUNCATED (even 0-byte) content as "the segment" while the
        caller had already unlinked the hot files it was supposed to be a durable copy of
        — silent, permanent data loss on the next cold reload. ``os.replace`` unconditionally
        overwriting an existing target is also a second problem on its own: it can clobber
        an already-published segment, violating "write once, never rewritten".

        Fixed by: (1) writing to a tmp file with a per-attempt UNIQUE name (pid+uuid, same
        convention as ``_atomic_write_text_race_tolerant`` — no two writers, in this
        process or any other, ever share a tmp path, so no truncation race is possible);
        (2) fsync-ing that tmp file's content before it is ever reachable under a real
        name (review Minor-3 — compaction is the one operation where a power-loss gap
        between "hot files gone" and "segment durable" would delete the only surviving
        copy of a record); (3) publishing via ``os.link`` (an exclusive create — raises
        ``FileExistsError`` if the target name is already taken, never silently clobbers
        it) instead of ``os.replace``; (4) on that ``FileExistsError``, recomputing the
        next available ``<seq>`` and retrying under a NEW name, up to
        ``_ARCHIVE_SEGMENT_PUBLISH_ATTEMPTS`` times; (5) fsync-ing the archive DIRECTORY
        after a successful link, so the new directory entry itself survives a crash, not
        just the file's bytes. The tmp file is always unlinked afterward (its content
        lives on under the published name via the hard link) — success, failure, or
        exhausted retries alike.

        The published name is ``<date>-<seq>-<hash12>.jsonl`` (review Minor-4 amendment —
        see ``_ARCHIVE_SUBDIR``'s docstring for why the content hash is part of the name).
        Any OTHER exception from the publish attempt (anything but ``FileExistsError`` —
        e.g. a genuine disk error) propagates immediately: the caller (``compact``) must
        never proceed to remove a single hot file once this raises, since there is then no
        durable segment guaranteed to contain their content.

        Returns the new segment's path relative to ``self.path``.
        """
        records: list[tuple[str, str]] = [
            (d.id, _archive_record_line("decision", d.model_dump(mode="json"))) for d in decisions
        ] + [
            (dom.domain_id, _archive_record_line("domain", _domain_canonical_payload(dom)))
            for dom in domains
        ]
        records.sort(key=lambda item: item[0])
        text = "\n".join(line for _, line in records) + "\n"
        content_bytes = text.encode("utf-8")
        content_hash12 = hashlib.sha256(content_bytes).hexdigest()[:12]

        archive_dir = self.path / _ARCHIVE_SUBDIR
        _mkdir_durable(archive_dir)
        date_str = datetime.now(UTC).date().isoformat()

        tmp = archive_dir / f"archive-segment.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp"
        target: Path | None = None
        try:
            with open(tmp, "wb") as fh:
                fh.write(content_bytes)
                fh.flush()
                os.fsync(fh.fileno())

            for _ in range(_ARCHIVE_SEGMENT_PUBLISH_ATTEMPTS):
                seq = self._next_archive_seq(archive_dir, date_str)
                candidate = archive_dir / f"{date_str}-{seq}-{content_hash12}.jsonl"
                try:
                    os.link(tmp, candidate)
                    target = candidate
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError(
                    f"could not publish archive segment for {date_str} after "
                    f"{_ARCHIVE_SEGMENT_PUBLISH_ATTEMPTS} attempts (persistent seq "
                    "collision with concurrent writers)"
                )
        finally:
            tmp.unlink(missing_ok=True)

        try:
            dir_fd = os.open(archive_dir, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass  # best-effort directory-entry durability -- unsupported on some platforms

        assert target is not None  # the loop always sets it before falling through to here
        # Record the stat row only AFTER the link has actually won (digest-integrity design
        # §3): the retry loop above can change the final name, so recording any earlier
        # candidate name would describe a name that was never published. `target` and `tmp`
        # are hard links to the SAME inode, so `target.stat()` here is identical to a stat
        # taken on `tmp` right after its fsync -- either way it is THIS process's own
        # published bytes, never a later replace (archive segments are write-once and never
        # replaced again, so there is no "later writer" window to lose a race in at all).
        self._record_canonical_stat(_ARCHIVE_SUBDIR, target.stem, target.stat())
        return f"{_ARCHIVE_SUBDIR}/{target.name}"

    def maintain(
        self,
        *,
        settled_days: int,
        dry_run: bool,
        any_branch: bool,
        fold_checks: bool = False,
    ) -> maintenance.MaintenanceReport:
        """Run maintenance on a format-2 store: fold settled per-record files and archive
        segments into the shards, move misplaced lines, remove what the shards now hold, and
        rebuild the index (design §6.2). The git clock runs before the mutation, the dirty set
        and everything that writes inside it, so writers wait only for the publishing steps.

        A run that refuses (an entry condition, ``HEAD`` moving, no clock without
        ``settled_days == 0`` outside git) or stops early returns a report whose ``stopped``
        names why; ``dry_run`` writes nothing, preparation included. A store entry that is a
        symlink (also one made after this handle opened) is refused before any write, and the
        publisher checks again before its first write and before its first unlink; the window
        between the last check and one replace or unlink is the accepted R12-class window
        (fd-anchored directory handles are out of scope). An
        ``OSError`` from a publish or an fsync propagates and skips the index rebuild: the
        shards stay loadable and the next open reloads through the digest. Phase C
        canonicalises a non-canonical bucket it did not otherwise edit (sorted, CR and blank
        lines dropped); a skipped identity's line keeps its bytes but may move within its file.
        The default-branch condition belongs to the command, which passes ``any_branch`` for
        its message; this method never runs git outside the work tree it was asked about.
        ``fold_checks`` also plans the drift-check fold (``plan.checks``) and, when the record
        run completed (``report.stopped`` is ``None``), publishes it after the record deletions:
        the store requirement is raised and flushed first, the packed image is published, and
        only then are the check files removed (``maintenance.publish_check_fold``).

        # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.1, §6.2)
        # see design/superpowers/specs/2026-10-29-packed-drift-checks-design.md (§6.1)"""
        del any_branch  # enforced by sidegraph-compact before it calls
        marker = store_layout.store_marker(self.path)
        if marker is None or marker.major != 2 or marker.shards is None:
            raise ValueError(f"{self.path} is not a format-2 store: maintenance needs 'shards N'")
        n = marker.shards
        wt = maintenance_clock.resolve_work_tree(self.path)
        if wt is None and settled_days != 0:
            report = maintenance.MaintenanceReport(dry_run=dry_run)
            report.stopped = "outside a git work tree there is no clock: use --settled-days 0"
            return report
        head0 = maintenance_clock.read_head(wt) if wt is not None else None
        landing = maintenance_clock.landing_times(wt) if wt is not None else None
        now = int(time.time())
        maintenance.stage("between_pass_and_mutation")
        with self._mutation():
            report = maintenance.MaintenanceReport(
                shallow=wt.shallow if wt is not None else False, dry_run=dry_run
            )

            def head_moved(step: str) -> bool:
                if wt is None or maintenance_clock.read_head(wt) == head0:
                    return False
                report.stopped = f"HEAD moved {step}: run maintenance again"
                return True

            planned = maintenance.plan_run(
                self.path,
                wt,
                head0,
                landing,
                now,
                settled_days=settled_days,
                n=n,
                validate=validate_record_body,
                report=report,
                head_moved=head_moved,
                fold_checks=fold_checks,
            )
            if planned is None:
                return report
            inv, plan = planned
            if dry_run:
                preview = maintenance.report_from_plan(plan, shallow=report.shallow, dry_run=True)
                images = {self.path / rel: data for rel, data in inv.images.items()}
                preview.wrote, preview.empty_created = maintenance.simulate_writes(
                    self.path, plan, images
                )
                if plan.checks is not None:
                    maintenance.preview_check_fold(
                        plan.checks,
                        held_requirement=marker.requirement,
                        report=preview,
                    )
                    self._note_unlanded(wt, preview, preview.checks_packed)
                return preview
            maintenance.stage("after_head_reread")
            expected = {self.path / rel: data for rel, data in inv.images.items()}
            report = maintenance.publish_plan(self.path, plan, expected, wt, head0)
            if plan.checks is not None and report.stopped is None:

                def raise_requirement() -> str | None:
                    held = store_layout.store_marker(self.path)
                    if not maintenance.check_requirement_needs_raise(
                        held.requirement if held is not None else None
                    ):
                        return None
                    if not store_layout.requirement_met(store_layout.PACKED_CHECKS_REQUIREMENT):
                        raise ValueError(maintenance.too_old_runtime_message())
                    self.raise_requirement(store_layout.PACKED_CHECKS_REQUIREMENT)
                    maintenance.fsync_path(self.path / _FORMAT_MARKER_NAME)
                    maintenance.fsync_dir(self.path)
                    return store_layout.PACKED_CHECKS_REQUIREMENT

                maintenance.publish_check_fold(
                    self.path,
                    plan.checks,
                    raise_requirement=raise_requirement,
                    head_changed=lambda: (
                        wt is not None and maintenance_clock.read_head(wt) != head0
                    ),
                    report=report,
                )
                self._note_unlanded(wt, report, report.checks_packed)
            digest, _stats = self._compute_canonical_digest()
            self._rebuild_index_in_transaction(
                inventory_from_disk(self.path, validate=validate_record_body), digest
            )
            return report

    def _note_unlanded(
        self,
        wt: maintenance_clock.WorkTree | None,
        report: maintenance.MaintenanceReport,
        packed: list[str],
    ) -> None:
        """Fill ``checks_unlanded``: the packed check files absent from the tree of the merge
        base with ``origin/<default>`` (spec section 6.4). Outside git there is nothing to
        compare; a missing remote ref, or a git failure after the store was written, only sets
        ``checks_unlanded_unchecked`` to the reason.
        # see design/superpowers/specs/2026-10-29-packed-drift-checks-design.md (§6.4)"""
        if wt is None or not packed:
            return
        prefix = f"{wt.store_rel}/"
        try:
            lost = maintenance_clock.unlanded_paths(wt, [prefix + rel for rel in packed])
        except maintenance_clock.ClockError as exc:
            report.checks_unlanded_unchecked = str(exc)
            return
        if lost is None:
            report.checks_unlanded_unchecked = "no origin/<default> ref to compare with"
        else:
            report.checks_unlanded = [p.removeprefix(prefix) for p in lost]

    def compact(
        self, *, older_than_days: int | None = None, dry_run: bool = False
    ) -> CompactReport:
        """Pack every TERMINAL-status decision/domain into a new archive segment and remove
        its hot canonical file, in one operation (design §7; see the class-level comment
        above this section for the append-only guarantee this preserves).

        Facts are NOT compacted in this wave (deferred) — ``facts/`` stays entirely hot
        regardless of status; a compacted fact is future scope, not this task's.

        Terminal = decisions ``superseded``/``rejected``/``deprecated``, domains
        ``superseded``/``dropped`` (see ``_TERMINAL_DECISION_STATUSES`` /
        ``_TERMINAL_DOMAIN_STATUSES``) — statuses append-only rules guarantee can never
        change again. ``proposed``/``accepted`` records of either kind are never touched.

        ``older_than_days``, when given, additionally requires the record's best available
        TERMINAL timestamp to be at least that many days in the past:

        - a decision's ``valid_to`` — always stamped the moment ``add_decision``/``ratify``/
          ``drop`` actually closes it, so this is a reliable signal for every real record.
          Excluded decisions (too young, or defensively when ``valid_to`` is unexpectedly
          ``None`` despite a terminal status) are counted in
          ``CompactReport.skipped_age_filtered``.
        - a domain has NO field anywhere that records when it entered a terminal status (no
          ``valid_to``, nothing in ``Provenance`` either) — rather than guess from e.g. its
          ULID's creation timestamp (which is when it was PROPOSED, not when it became
          superseded/dropped — those can be arbitrarily far apart), every domain is
          conservatively EXCLUDED (kept hot) whenever ``older_than_days`` is set. Counted
          separately, in ``CompactReport.domains_excluded_age_unknown`` (review Minor-7:
          "too recent" and "no timestamp exists to check at all" are different situations
          and read confusingly merged into one number).

        Excluded-by-age records of either kind are left completely untouched — not
        archived, not removed.

        ``dry_run=True`` computes and returns the full report (including which records WOULD
        be archived/cleaned up or kept on mismatch) without writing or removing anything — not
        the new segment, not a hot file, not even the digest.

        Idempotent / crash-safe: a prior run that durably wrote its segment but crashed
        before removing the now-redundant hot files leaves those files as harmless
        duplicates of their archived copy (modulo keys the hot file lacks). This run detects them
        (see ``_leftover_archived_hot``) and removes them WITHOUT writing a second, duplicate
        segment for records that are already durably archived — ``CompactReport.
        cleaned_up_hot_files`` counts these separately from freshly-archived records.

        Every hot-file removal (fresh candidates AND crash-window leftovers alike) is
        gated on the file's ON-DISK content still matching what got archived
        (``hot_matches_archive``; review Minor-6): a candidate is read from the INDEX,
        which should always mirror its hot file, but a removal is destructive enough that
        this never just trusts that
        invariant — a mismatch (something changed the file out from under this pass, e.g.
        an external hand edit) leaves the file in place and surfaces a warning instead of
        silently discarding newer state nothing else preserved a copy of.

        Refused on a format-2 store, which never writes an archive line: its maintenance is
        ``sidegraph-compact --settled-days`` (the CLI never reaches this method there).
        # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§7.1)
        """
        with self._mutation():
            # Judged under the writer reservation, from the marker as it is now: a handle held
            # open across a migration pull must not fold a format-2 store into archive lines.
            self._check_requirement()
            if self._major == 2:
                raise StoreRequirementError(
                    "this store is format 2 and never writes archive segments; "
                    "run sidegraph-compact --settled-days DAYS instead",
                    kind="layout",
                )
            archived_decisions, archived_domains = self._archived_records()

            cutoff = (
                datetime.now(UTC) - timedelta(days=older_than_days)
                if older_than_days is not None
                else None
            )

            new_decisions: list[Decision] = []
            new_domains: list[Domain] = []
            skipped_age_filtered = 0
            domains_excluded_age_unknown = 0

            for d in self.iter_decisions():
                if d.status not in _TERMINAL_DECISION_STATUSES or d.id in archived_decisions:
                    continue
                if cutoff is not None and (d.valid_to is None or d.valid_to > cutoff):
                    skipped_age_filtered += 1
                    continue
                new_decisions.append(d)

            for dom in self.iter_domains():
                if dom.status not in _TERMINAL_DOMAIN_STATUSES or dom.domain_id in archived_domains:
                    continue
                if cutoff is not None:
                    # No terminal-timestamp field exists on Domain at all -- always
                    # conservative when age-filtering is active.
                    domains_excluded_age_unknown += 1
                    continue
                new_domains.append(dom)

            new_decisions.sort(key=lambda d: d.id)
            new_domains.sort(key=lambda dom: dom.domain_id)

            items = sorted(
                [
                    CompactedRecord(
                        ulid=d.id, kind="decision", status=d.status.value, title=d.title[:60]
                    )
                    for d in new_decisions
                ]
                + [
                    CompactedRecord(
                        ulid=dom.domain_id,
                        kind="domain",
                        status=dom.status.value,
                        title=dom.title[:60],
                    )
                    for dom in new_domains
                ],
                key=lambda item: item.ulid,
            )

            safe_decisions, safe_domains, kept_hot_files = self._leftover_archived_hot(
                archived_decisions, archived_domains
            )

            if dry_run:
                for d in new_decisions:
                    comparison = _hot_file_comparison(
                        _record_file(self.path, "decisions", d.id),
                        d.model_dump(mode="json"),
                        "decision",
                    )
                    if comparison in {"extra-fields", "different-values"}:
                        kept_hot_files += 1
                        _warn_hot_archive_mismatch(
                            "decision", d.id, reason=comparison, prospective_archive=True
                        )
                for dom in new_domains:
                    comparison = _hot_file_comparison(
                        _record_file(self.path, "domains", dom.domain_id),
                        _domain_canonical_payload(dom),
                        "domain",
                    )
                    if comparison in {"extra-fields", "different-values"}:
                        kept_hot_files += 1
                        _warn_hot_archive_mismatch(
                            "domain", dom.domain_id, reason=comparison, prospective_archive=True
                        )
                return CompactReport(
                    segment_path=None,
                    decisions_compacted=len(new_decisions),
                    domains_compacted=len(new_domains),
                    skipped_age_filtered=skipped_age_filtered,
                    domains_excluded_age_unknown=domains_excluded_age_unknown,
                    cleaned_up_hot_files=len(safe_decisions) + len(safe_domains),
                    kept_hot_files=kept_hot_files,
                    items=items,
                    dry_run=True,
                )

            segment_relpath = None
            if new_decisions or new_domains:
                segment_relpath = self._write_archive_segment(new_decisions, new_domains)

            # Fresh candidates: only remove a hot file if its ON-DISK content still
            # matches what was just archived, modulo keys it lacks (Minor-6) -- never trust the
            # INDEX snapshot alone for a destructive removal. Its canonical_stat row is removed
            # in the SAME step (digest-integrity design Task 2): a file kept because it
            # MISMATCHED (the `continue` below) keeps its row too -- mirroring
            # the comparison's own skip exactly, so a diverged-but-kept file is never
            # treated as though this index stopped having loaded it.
            for d in new_decisions:
                p = _record_file(self.path, "decisions", d.id)
                comparison = _hot_file_comparison(p, d.model_dump(mode="json"), "decision")
                if comparison in {"extra-fields", "different-values"}:
                    kept_hot_files += 1
                    _warn_hot_archive_mismatch("decision", d.id, reason=comparison)
                    continue
                p.unlink(missing_ok=True)
                self._delete_canonical_stat("decisions", d.id)
            for dom in new_domains:
                p = _record_file(self.path, "domains", dom.domain_id)
                comparison = _hot_file_comparison(p, _domain_canonical_payload(dom), "domain")
                if comparison in {"extra-fields", "different-values"}:
                    kept_hot_files += 1
                    _warn_hot_archive_mismatch("domain", dom.domain_id, reason=comparison)
                    continue
                p.unlink(missing_ok=True)
                self._delete_canonical_stat("domains", dom.domain_id)
            # Crash-window leftovers: _leftover_archived_hot already did the compare above.
            for did in safe_decisions:
                (_record_file(self.path, "decisions", did)).unlink(missing_ok=True)
                self._delete_canonical_stat("decisions", did)
            for dmid in safe_domains:
                (_record_file(self.path, "domains", dmid)).unlink(missing_ok=True)
                self._delete_canonical_stat("domains", dmid)

            cleaned_up = len(safe_decisions) + len(safe_domains)
            if new_decisions or new_domains or cleaned_up:
                self._touch_digest()

            return CompactReport(
                segment_path=segment_relpath,
                decisions_compacted=len(new_decisions),
                domains_compacted=len(new_domains),
                skipped_age_filtered=skipped_age_filtered,
                domains_excluded_age_unknown=domains_excluded_age_unknown,
                cleaned_up_hot_files=cleaned_up,
                kept_hot_files=kept_hot_files,
                items=items,
                dry_run=False,
            )

    @property
    def schema_version(self) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
        return row["value"]

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(GET_META_SQL, (key,)).fetchone()
        return row["value"] if row else None

    def meta_with_prefix(self, prefix: str) -> dict[str, str]:
        """Every ``meta`` row whose key starts with ``prefix``, as ``{key: value}``.

        A primary-key range (``prefix <= key < prefix with its last character + 1``), not
        ``LIKE``: ``_`` is a ``LIKE`` wildcard and the host's prefixes contain it. An empty
        prefix is refused.
        see design/superpowers/specs/2026-10-11-session-attribution-design.md (D4)
        """
        if not prefix:
            raise ValueError("an empty prefix matches every meta key; name what to read")
        upper = prefix[:-1] + chr(ord(prefix[-1]) + 1)
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM meta WHERE key >= ? AND key < ?", (prefix, upper)
            ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    def canonical_digest(self) -> str | None:
        """The digest this index is certified against: the stamp of the canonical files as
        this process last wrote or loaded them (see ``_touch_digest``), or ``None`` when it
        was cleared (a write that could not be certified) and the next open will reload.

        It moves on every canonical write and on every reload, and on nothing else, so a
        derived value that depends only on canonical records can record it and later ask
        whether the store changed, without walking the files. ``None`` means "cannot tell".
        # see design/superpowers/specs/2026-10-01-session-start-text-design.md (D2b)
        """
        return self.get_meta(_CANONICAL_DIGEST_KEY)

    def clear_volatile_stale(self, seen: str) -> None:
        """Clear the stale mark only for the generation the sync saw (``"0"`` if absent).

        see design/superpowers/specs/2026-11-20-retrieval-anchor-sync-fixes-design.md (C)
        """
        with self._mutation():
            self._conn.execute(
                "UPDATE meta SET value = '0' WHERE key = ? AND "
                "COALESCE((SELECT value FROM meta WHERE key = ?), '0') = ?",
                (VOLATILE_STALE_KEY, VOLATILE_STALE_GEN_KEY, seen),
            )

    def set_meta(self, key: str, value: str) -> None:
        if key == "schema_version":
            raise ValueError(
                "schema_version is stamped at store creation and must not be overwritten"
            )
        with self._mutation():
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            if key == VOLATILE_STALE_KEY and value == "1":
                self._conn.execute(_BUMP_STALE_GEN_SQL, (VOLATILE_STALE_GEN_KEY,))

    def replace_graph_files(self, paths: Iterable[str], stamp: str) -> None:
        """Replace the graph's file membership and stamp in a single index mutation."""
        with self._mutation(), self._savepoint():
            self._conn.execute("DELETE FROM graph_files")
            self._conn.executemany(
                "INSERT INTO graph_files (path) VALUES (?)", ((path,) for path in sorted(paths))
            )
            self.set_meta(GRAPH_FILES_STAMP_KEY, stamp)

    def claim_meta(self, key: str, value: str) -> bool:
        """Set ``key`` only if it is absent; True iff this call set it.

        One statement, so two processes claiming the same key at once cannot both win: a
        ``get_meta`` followed by a ``set_meta`` leaves a window between them in which both
        read "absent". A hook that nudges once per agent claims its key here and nudges only
        on True. Refuses ``schema_version``, as ``set_meta`` does.
        see design/superpowers/specs/2026-10-01-per-agent-hook-state-design.md (D2)
        """
        if key == "schema_version":
            raise ValueError(
                "schema_version is stamped at store creation and must not be overwritten"
            )
        with self._mutation():
            cursor = self._conn.execute(CLAIM_META_SQL, (key, value))
            return cursor.rowcount == 1

    def claim_meta_many(self, keys: Iterable[str], value: str) -> None:
        """Claim absent derived keys atomically, preserving existing values.

        See design/superpowers/specs/2026-11-07-mcp-redelivery-backreference-design.md (D3).
        """
        wanted = tuple(keys)
        if "schema_version" in wanted:
            raise ValueError(
                "schema_version is stamped at store creation and must not be overwritten"
            )
        with self._mutation():
            self._conn.executemany(CLAIM_META_SQL, ((key, value) for key in wanted))

    def update_meta_if(self, key: str, decide: Callable[[str | None], str | None]) -> bool:
        """Read ``key``, let ``decide`` choose the new value, and write it, all under one
        ``BEGIN IMMEDIATE``; True iff a value was written.

        ``decide`` gets the current value (``None`` when the row is absent) and returns the
        string to store, or ``None`` to leave the row untouched. A ``get_meta`` followed by a
        ``set_meta`` is two transactions, so two processes can both read the old value and
        both decide to write; here the second one waits for the first's commit and decides
        against what it wrote. An exception from ``decide`` rolls back and propagates. The
        store never names the key or parses the value: the host passes both. Refuses
        ``schema_version``, as ``set_meta`` does.
        see design/superpowers/specs/2026-10-02-session-start-dedupe-atomic-design.md (D1)
        """
        if key == "schema_version":
            raise ValueError(
                "schema_version is stamped at store creation and must not be overwritten"
            )
        with self._mutation(immediate=True):
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            new = decide(row["value"] if row else None)
            if new is None:
                return False
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, new),
            )
            return True

    def prune_meta_prefixes(self, prefixes: Iterable[str], older_than: timedelta) -> int:
        """Delete one-shot meta rows under ``prefixes`` that have expired; return how many.

        A row has expired when its value is an ISO timestamp older than ``older_than``, or
        the legacy ``"1"`` that one-shot keys carried before they held a timestamp. Any other
        value is kept. Keys are matched with ``substr`` and never ``LIKE``: ``_`` is a
        ``LIKE`` wildcard and the host's prefixes contain it. An empty prefix would match
        every key and is refused; ``schema_version`` is never deleted.
        see design/superpowers/specs/2026-10-01-per-agent-hook-state-design.md (D4)
        """
        wanted = tuple(prefixes)
        if any(not prefix for prefix in wanted):
            raise ValueError("an empty prefix matches every meta key; name what to prune")
        cutoff = (datetime.now(UTC) - older_than).isoformat()
        deleted = 0
        with self._mutation():
            for prefix in wanted:
                deleted += self._conn.execute(
                    "DELETE FROM meta WHERE substr(key, 1, ?) = ? AND key != 'schema_version' "
                    "AND (value = '1' OR (value GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-"
                    "[0-9][0-9]T*' AND value < ?))",
                    (len(prefix), prefix, cutoff),
                ).rowcount
        return deleted

    def delete_meta(self, key: str) -> None:
        """Remove a derived meta key (a no-op when absent). Refuses ``schema_version``, as
        ``set_meta`` does."""
        if key == "schema_version":
            raise ValueError("schema_version is stamped at store creation and must not be removed")
        with self._mutation():
            self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def delete_meta_prefix(self, prefix: str) -> int:
        """Delete derived keys under a literal prefix, always preserving schema_version.

        See design/superpowers/specs/2026-11-07-mcp-redelivery-backreference-design.md (D6).
        """
        if not prefix:
            raise ValueError("an empty prefix matches every meta key; name what to delete")
        upper = prefix[:-1] + chr(ord(prefix[-1]) + 1)
        with self._mutation():
            return self._conn.execute(
                "DELETE FROM meta WHERE key >= ? AND key < ? AND key != 'schema_version'",
                (prefix, upper),
            ).rowcount

    def delete_meta_prefix_stamped(
        self,
        prefix: str,
        stamp_key: str,
        stamp_value: str,
        skip: Callable[[str | None], bool],
        extra_prefixes: Sequence[str] = (),
    ) -> int | None:
        """Delete the derived keys under a literal prefix once per stamp, in ONE transaction.

        Under the writer reservation: read ``stamp_key``; when ``skip(its value)`` is true,
        change nothing and return ``None``; otherwise delete every key under the prefixes (as
        ``delete_meta_prefix`` does), set ``stamp_key`` to ``stamp_value`` and return how many
        keys went. The read, the deletion and the stamp commit or roll back together. Two
        callers that arrive at once therefore cannot both find no stamp: the second waits for
        the reservation and reads the first one's. ``stamp_key`` must lie outside every prefix.
        """
        if stamp_key.startswith((prefix, *extra_prefixes)):
            raise ValueError("the stamp key must lie outside the prefix it guards")
        with self._mutation():
            row = self._conn.execute(GET_META_SQL, (stamp_key,)).fetchone()
            if skip(row["value"] if row is not None else None):
                return None
            deleted = sum(self.delete_meta_prefix(scope) for scope in (prefix, *extra_prefixes))
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (stamp_key, stamp_value),
            )
            return deleted

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
