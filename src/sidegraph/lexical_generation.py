"""Track edits to searchable data in the existing derived index."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import NamedTuple

from .store_layout import DESCRIPTOR_CHANGED_PREFIX, KEPT_STATUS_COLUMN, VOLATILE_STALE_KEY

GENERATION_KEY = "lexical_generation"
_PREFIX = "lexical_generation_v1_"
_BUMP = f"""
    INSERT INTO meta (key, value) VALUES ('{GENERATION_KEY}', lower(hex(randomblob(16))))
    ON CONFLICT(key) DO UPDATE SET value = excluded.value
"""


class LexicalStamp(NamedTuple):
    """Cross-connection identity of a verified lexical source snapshot."""

    identity: tuple[int, int]
    schema: int
    generation: str


type LexicalCacheKey = LexicalStamp | tuple[int, int]


def _json(row: str, path: str) -> str:
    return f"CASE WHEN json_valid({row}.data) THEN json_extract({row}.data, '$.{path}') END"


def _entity(row: str) -> str:
    name = _json(row, "canonical_name")
    return (
        f"NOT ({_json(row, 'kind')} IS 'abstract' AND "
        f"(substr({name}, 1, 10) = 'community:' "
        f"OR substr({name}, 1, 7) = 'domain:'))"
    )


def _meta(row: str) -> str:
    return (
        f"({row}.key = '{VOLATILE_STALE_KEY}' OR "
        f"substr({row}.key, 1, {len(DESCRIPTOR_CHANGED_PREFIX)}) = '{DESCRIPTOR_CHANGED_PREFIX}')"
    )


def _changed(*expressions: tuple[str, str]) -> str:
    return " OR ".join(f"({old}) IS NOT ({new})" for old, new in expressions)


def _watches() -> Iterator[tuple[str, str, str]]:
    for table, fields in (
        ("decisions", ("title", "context", "choice", "rejected", "consequences")),
        ("facts", ("statement", "source")),
    ):
        yield table, "INSERT", "1"
        yield table, "DELETE", "1"
        yield (
            table,
            "UPDATE",
            _changed(
                ("OLD.id", "NEW.id"), *((_json("OLD", name), _json("NEW", name)) for name in fields)
            ),
        )
    for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        yield "entities", event, _entity(row)
        yield (
            "anchor_bindings",
            event,
            (
                f"EXISTS (SELECT 1 FROM entities AS e WHERE e.entity_id = {row}.entity_id "
                f"AND {_entity('e')})"
            ),
        )
        yield "meta", event, _meta(row)
    entity_changed = _changed(
        ("OLD.entity_id", "NEW.entity_id"),
        (_json("OLD", "canonical_name"), _json("NEW", "canonical_name")),
        (_json("OLD", "kind"), _json("NEW", "kind")),
        (_json("OLD", "descriptor.file_path"), _json("NEW", "descriptor.file_path")),
    )
    yield "entities", "UPDATE", f"({_entity('OLD')} OR {_entity('NEW')}) AND ({entity_changed})"
    binding_changed = _changed(
        ("OLD.record_id", "NEW.record_id"),
        ("OLD.entity_id", "NEW.entity_id"),
        (_json("OLD", "status"), _json("NEW", "status")),
        (f"OLD.{KEPT_STATUS_COLUMN}", f"NEW.{KEPT_STATUS_COLUMN}"),
    )
    yield (
        "anchor_bindings",
        "UPDATE",
        (
            f"({binding_changed}) AND EXISTS (SELECT 1 FROM entities AS e "
            f"WHERE e.entity_id IN (OLD.entity_id, NEW.entity_id) AND {_entity('e')})"
        ),
    )
    yield (
        "meta",
        "UPDATE",
        (
            f"({_meta('OLD')} OR {_meta('NEW')}) "
            "AND (OLD.key IS NOT NEW.key OR OLD.value IS NOT NEW.value)"
        ),
    )


def _trigger_name(table: str, event: str) -> str:
    return f"{_PREFIX}{table}_{event.lower()}"


_TRIGGERS = {_trigger_name(table, event) for table, event, _ in _watches()}


def _installed(conn: sqlite3.Connection) -> set[str]:
    return {
        name
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='trigger' AND substr(name, 1, ?) = ?",
            (len(_PREFIX), _PREFIX),
        )
    }


def stamp(conn: sqlite3.Connection, identity: tuple[int, int]) -> LexicalStamp | None:
    """A token is trustworthy only while the complete source trigger set exists."""
    token = conn.execute("SELECT value FROM meta WHERE key = ?", (GENERATION_KEY,)).fetchone()
    if token is None or _installed(conn) != _TRIGGERS:
        return None
    return LexicalStamp(identity, conn.execute("PRAGMA schema_version").fetchone()[0], token[0])


def install(conn: sqlite3.Connection) -> bool:
    """Install the optional generation machinery within the caller's write transaction."""
    if KEPT_STATUS_COLUMN not in {
        row[1] for row in conn.execute("PRAGMA table_info(anchor_bindings)")
    }:
        return False
    for table, event, condition in _watches():
        name = _trigger_name(table, event)
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON {table} "
            f"WHEN {condition} BEGIN {_BUMP}; END"
        )
    conn.execute(_BUMP)
    return True
