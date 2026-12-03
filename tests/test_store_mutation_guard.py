"""Every store write commits or rolls back — nothing in between (design D1/D2).

The defect: a failure mid-write returned control with the connection still owning an
uncommitted transaction, so a long-lived MCP server kept the write lock and every hook and
CLI after it got `database is locked`. Measured before the fix:
`{'caught': True, 'connection_in_transaction': True}`.

Two of the tests below are declared exceptions to "every new/changed test is red-first
against unfixed code" (spec §4 item 10) — see their docstrings: the success-path test
passes today by construction, and the two reentrancy tests cannot run at all before
``Store._mutation`` exists.
"""

from __future__ import annotations

import ast
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import sidegraph.store as store_module
from sidegraph.delivery import Delivery
from sidegraph.schema import (
    AnchorBinding,
    Decision,
    DecisionStatus,
    Descriptor,
    DriftCheck,
    Entity,
    Fact,
    Provenance,
)
from sidegraph.store import Store
from sidegraph.store_format import marker_text
from sidegraph.store_layout import VOLATILE_STALE_KEY
from tests.store_format2_support import format1_store
from tests.store_record_support import _decision, _domain, _fact

_SOURCE_PATH = Path(store_module.__file__)


def _proposed_decision(store: Store, title: str) -> Decision:
    return store.add_decision(_decision(title, status=DecisionStatus.PROPOSED))


def _proposed_fact(store: Store, statement: str) -> Fact:
    return store.add_fact(_fact(statement, status=DecisionStatus.PROPOSED))


# -- 1. mechanical guard on the call sites ---------------------------------------------------
#
# A hand-written list of "methods that commit" catches nothing added later -- that is
# exactly how sixteen of seventeen public writes drifted unguarded from the one
# (`supersede_domain`) that had a rollback guard. Two assertions, not one: `_commit`'s own
# body IS `self._conn.commit()` (store.py:1204), so a single combined pattern (e.g. "no
# self._conn.commit() anywhere but _mutation") would flag `_commit`'s own definition and
# fail against a CORRECT implementation -- the same mistake an earlier draft of the design
# spec itself made (spec §4 item 1).


def _attr_chain(func: ast.expr) -> tuple[str, ...]:
    """``self._commit`` -> ``("self", "_commit")``; ``self._conn.commit`` ->
    ``("self", "_conn", "commit")``. Anything else (a bare name, a subscript, ...) -> ``()``,
    which matches no chain we care about."""
    names: list[str] = []
    node = func
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        names.append(node.id)
    else:
        return ()
    names.reverse()
    return tuple(names)


def _methods_calling(class_name: str, attr_chain: tuple[str, ...]) -> set[str]:
    """Every method of ``class_name`` (in store.py) whose body contains a textual call
    matching ``attr_chain`` (e.g. ``("self", "_commit")``) -- an AST walk, not a regex, so a
    docstring that happens to mention ``self._commit()`` in prose can never produce a false
    positive or a false negative."""
    tree = ast.parse(_SOURCE_PATH.read_text(encoding="utf-8"))
    class_node = next(
        n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    hits: set[str] = set()
    for node in class_node.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and _attr_chain(call.func) == attr_chain:
                hits.add(node.name)
    return hits


def _txn_statement_callers(source: str, class_name: str = "Store") -> dict[str, set[str]]:
    """``{function: {"BEGIN", "COMMIT"}}`` for every method of ``class_name`` in ``source`` that
    runs ``self._conn.execute("BEGIN ...")`` or ``execute("COMMIT")`` with a literal (or an
    f-string led by a literal) statement. ``.commit()`` is the other test's business."""
    tree = ast.parse(source)
    class_node = next(
        n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    out: dict[str, set[str]] = {}
    for fn in class_node.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for call in ast.walk(fn):
            if not (
                isinstance(call, ast.Call)
                and _attr_chain(call.func) == ("self", "_conn", "execute")
                and call.args
            ):
                continue
            arg = call.args[0]
            if isinstance(arg, ast.JoinedStr) and arg.values:
                arg = arg.values[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                word = arg.value.split(maxsplit=1)[0].upper() if arg.value.strip() else ""
                if word in ("BEGIN", "COMMIT"):
                    out.setdefault(fn.name, set()).add(word)
    return out


# Where a transaction may be opened or ended by SQL text: the writer scope, the reload, and the
# read snapshots of ``bindings_for_entity_group`` and ``anchor_names`` (read-only,
# BEGIN DEFERRED ... COMMIT). The lexical snapshot pins the generation and its inputs together
# and closes only the snapshot it opened, through the connection's rollback method.
_TXN_STATEMENT_ALLOWED = {
    "_mutation": {"BEGIN"},
    "_reload_index_from_canonical": {"BEGIN"},
    "bindings_for_entity_group": {"BEGIN", "COMMIT"},
    "anchor_names": {"BEGIN", "COMMIT"},
    "lexical_read_snapshot": {"BEGIN"},
}


def test_transaction_statements_only_in_the_allowlisted_functions():
    found = _txn_statement_callers(_SOURCE_PATH.read_text(encoding="utf-8"))
    for name, words in found.items():
        assert words <= _TXN_STATEMENT_ALLOWED.get(name, set()), (
            f"{name} runs {sorted(words)} through execute(); allowed: {_TXN_STATEMENT_ALLOWED}"
        )


def test_the_transaction_statement_guard_flags_a_stray_commit():
    source = (
        "class Store:\n"
        "    def stray(self):\n"
        "        self._conn.execute('COMMIT')\n"
        "    def stray_begin(self):\n"
        '        self._conn.execute(f"BEGIN {mode}")\n'
        "    def fine(self):\n"
        "        self._conn.execute('SELECT 1')\n"
    )
    assert _txn_statement_callers(source) == {"stray": {"COMMIT"}, "stray_begin": {"BEGIN"}}


def test_no_bare_commit_call_sites_outside_the_helper():
    commit_helper_callers = _methods_calling("Store", ("self", "_commit"))
    assert commit_helper_callers <= {"_mutation"}, (
        f"self._commit( called outside _mutation: {sorted(commit_helper_callers - {'_mutation'})}"
    )

    raw_commit_callers = _methods_calling("Store", ("self", "_conn", "commit"))
    allowed = {"_commit", "_reload_index_from_canonical"}
    assert raw_commit_callers <= allowed, (
        f"self._conn.commit() called outside {sorted(allowed)}: "
        f"{sorted(raw_commit_callers - allowed)}"
    )


# -- 2-4: rollback behavior ------------------------------------------------------------------


def test_a_failed_write_rolls_back(tmp_path, monkeypatch):
    """Inject a failure inside add_decision's PREDECESSOR write (the second of its two
    ``_write_decision`` calls -- the successor is always written first, design's ordering
    comment). Against unfixed code the exception propagates but the transaction stays open,
    and that is not merely a cosmetic flag: an INDEPENDENT ``Store`` on the same directory
    must complete a write straight after.

    ``other`` is opened BEFORE the failure is induced, while canonical/index state still
    agrees, and its ``busy_timeout`` lowered right away -- this isolates the assertion to
    "another store's ORDINARY write blocks on the leaked lock" (the actual defect). Opening
    ``other`` only AFTER the failure would also trip a digest mismatch (the failed write's
    successor canonical file is already durably on disk with no matching index row --
    tolerated, see ``_mutation``'s docstring) and send it through
    ``_reload_index_from_canonical``, whose OWN 30s busy_timeout (design D3, untouched by
    this task) would make even the fixed/green case slow for a reason unrelated to what this
    test is pinning."""
    store = Store(tmp_path / "s")
    predecessor = store.add_decision(_decision("first"))

    other = Store(tmp_path / "s")
    other._conn.execute("PRAGMA busy_timeout = 300")

    calls = {"n": 0}
    original = Store._write_decision

    def _flaky(self, decision):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk on fire")
        return original(self, decision)

    monkeypatch.setattr(Store, "_write_decision", _flaky)
    successor = _decision("second")
    successor.supersedes = predecessor.id

    with pytest.raises(RuntimeError):
        store.add_decision(successor)
    assert store._conn.in_transaction is False

    try:
        other.add_decision(_decision("third"))
    except sqlite3.OperationalError as e:
        pytest.fail(f"a second Store could not write after the first store's failure: {e}")
    finally:
        other.close()


def test_a_failed_commit_rolls_back(tmp_path, monkeypatch):
    """H1: the commit itself is where SQLITE_BUSY lands, so a failing commit must roll back
    too, not propagate untouched. Red-first-runnable against TODAY's ``add_decision``: a
    failing ``_commit`` currently leaves ``in_transaction is True``."""
    store = Store(tmp_path / "s")

    def _boom(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "_commit", _boom)
    with pytest.raises(sqlite3.OperationalError):
        store.add_decision(_decision())
    assert store._conn.in_transaction is False


def test_the_success_path_still_commits(tmp_path):
    """Trivially true today (add_decision's own trailing ``self._commit()``), and must stay
    true — a helper that never commits would pass the rollback tests above perfectly.
    NOT red-first evidence (spec §4 item 10, declared exception): this passes against
    unfixed code too."""
    store = Store(tmp_path / "s")
    store.add_decision(_decision())
    assert store._conn.in_transaction is False


# -- 6. reentrancy (D2/D2a) ------------------------------------------------------------------
#
# Both tests below cannot run AT ALL against unfixed code -- there is no ``Store._mutation``
# to nest yet (``AttributeError``, not a real red-first failure). Declared exception, spec
# §4 item 10.


def test_nested_mutation_commits_once_at_the_outermost_exit(tmp_path, monkeypatch):
    store = Store(tmp_path / "s")
    commit_calls = {"n": 0}
    original_commit = Store._commit

    def _counting_commit(self):
        commit_calls["n"] += 1
        return original_commit(self)

    monkeypatch.setattr(Store, "_commit", _counting_commit)
    with store._mutation(), store._mutation():
        pass
    assert commit_calls["n"] == 1
    assert store._conn.in_transaction is False
    assert store._mutation_depth == 0


def test_an_exception_in_a_nested_mutation_rolls_back_the_whole_thing(tmp_path):
    store = Store(tmp_path / "s")
    with pytest.raises(RuntimeError), store._mutation(), store._mutation():
        raise RuntimeError("boom")
    assert store._conn.in_transaction is False
    assert store._mutation_depth == 0


# -- Task 2: every remaining write method also rolls back ------------------------------------
#
# "The write API" is derived from the SAME scan `test_no_bare_commit_call_sites_outside_the_
# helper` runs, not hand-listed: whichever mechanism a method currently uses -- the old bare
# `with self._lock: ... self._commit()` or the new `with self._mutation():` -- it shows up in
# one of these two scans, so a method mid-migration from one to the other, or a brand-new
# write method added later, is covered by construction (spec §4 item 1's whole point) instead
# of by remembering to update a hand-written list.
#
# ``ratify_domains`` is deliberately excluded from this generic set: design D2a wraps it PER
# ITEM inside its two loops, not once around the whole method, so one bad item must NOT roll
# back items already durably committed -- the opposite of what this generic assertion checks.
# It gets its own dedicated test below instead (mirroring the reentrancy tests above).


def _write_api_methods() -> set[str]:
    return (
        _methods_calling("Store", ("self", "_commit"))
        | _methods_calling("Store", ("self", "_mutation"))
    ) - {"_mutation"}


class _FailAfterMarker:
    """Stand-in for ``store._conn``: delegates everything to the real connection. On the
    ``(skip + 1)``-th ``execute`` call whose SQL contains ``marker``, it lets the statement
    run for real FIRST and THEN raises -- not before. Raising before delegating would mean
    the real connection never actually performed the write, so `in_transaction` could stay
    False for a reason that has nothing to do with rollback (a vacuous pass — measured: with
    an eager raise, ``add_fact``/``ratify``/``mark_captured``/etc. all "passed" against
    UNFIXED code, because their very first SQL write was the intercepted one and nothing
    ever touched the real connection). Executing for real first guarantees there is always
    something genuine to roll back, so the assertion means what it says for every case.

    ``sqlite3.Connection`` is a C extension type -- both ``sqlite3.Connection.execute = ...``
    and ``some_conn.execute = ...`` raise ``TypeError: ... immutable type`` / ``...
    read-only``, so it cannot be monkeypatched directly. Swapping the plain (mutable)
    ``Store._conn`` attribute for a proxy is the generic way around that, and gives every
    rollback case the SAME failure-injection mechanism, keyed only on "which table does this
    write touch" -- the same fact the mechanical guard test's own SQL literals already
    document, so no method needs its own bespoke monkeypatch target."""

    def __init__(self, real: sqlite3.Connection, marker: str, skip: int = 0) -> None:
        self._real = real
        self._marker = marker
        self._skip = skip
        self.fired = False

    def execute(self, sql: str, *args: object, **kwargs: object) -> object:
        result = self._real.execute(sql, *args, **kwargs)
        if self._marker in sql:
            if self._skip > 0:
                self._skip -= 1
            else:
                self.fired = True
                raise RuntimeError(f"injected failure: {self._marker!r}")
        return result

    def executemany(self, sql: str, rows: object) -> object:
        if self._marker in sql:
            for row in rows:
                self.execute(sql, row)
        return self._real.executemany(sql, rows)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def _raise_when_sql_contains(store: Store, marker: str, *, skip: int = 0) -> _FailAfterMarker:
    failure = _FailAfterMarker(store._conn, marker, skip=skip)
    store._conn = failure
    return failure


def _case_add_decision(store: Store) -> tuple[str, object]:
    return "INSERT INTO decisions", lambda: store.add_decision(_decision("case-add-decision"))


def _case_close_superseded_predecessor(store: Store) -> tuple[str, object]:
    predecessor = store.add_decision(_decision())
    successor = _decision(supersedes=predecessor.id)
    with store._mutation():
        store._write_decision(successor)
    return "INSERT INTO decisions", lambda: store.close_superseded_predecessor(successor.id)


def _case_upsert_entity(store: Store) -> tuple[str, object]:
    return "INSERT INTO entities", lambda: store.upsert_entity(
        Entity(canonical_name="case-upsert-entity")
    )


def _case_get_or_create_abstract_entity(store: Store) -> tuple[str, object]:
    # Injected AFTER skip=1 lets the lookup SELECT through for real (empty, so the method
    # proceeds to mint) -- the marker below fires on the mint's own INSERT.
    return "INSERT INTO entities", lambda: store.get_or_create_abstract_entity(
        "tag:case-get-or-create-abstract"
    )


def _case_get_or_create_entity(store: Store) -> tuple[str, object]:
    return "INSERT INTO entities", lambda: store.get_or_create_entity(
        Descriptor(name="case-get-or-create-entity", file_path="case.py")
    )


def _case_add_fact(store: Store) -> tuple[str, object]:
    return "INSERT INTO facts", lambda: store.add_fact(_fact("case-add-fact"))


def _case_add_binding(store: Store) -> tuple[str, object]:
    entity = store.upsert_entity(Entity(canonical_name="case-binding-entity"))
    source = store.add_decision(_decision("case-binding-source"))
    decision = store.add_decision(_decision("case-binding-target"))
    binding = AnchorBinding(record_id=source.id, entity_id=entity.entity_id, tier=2)
    store.add_binding(binding)
    return "UPDATE anchor_bindings SET kept_status", lambda: store.add_binding(
        binding.model_copy(update={"record_id": decision.id}), inherit_retained_from=source.id
    )


def _case_add_domain(store: Store) -> tuple[str, object]:
    return "INSERT INTO domains", lambda: store.add_domain(_domain("case-add-domain"))


def _case_refresh_domain_communities(store: Store) -> tuple[str, object]:
    domain = store.add_domain(_domain("case-refresh-domain"))
    return "INSERT INTO domains", lambda: store.refresh_domain_communities(
        domain.domain_id, ["community-1"]
    )


def _case_ratify(store: Store) -> tuple[str, object]:
    d = _proposed_decision(store, "case-ratify-target")
    return "INSERT INTO decisions", lambda: store.ratify(d.id)


def _case_drop(store: Store) -> tuple[str, object]:
    d = _proposed_decision(store, "case-drop-target")
    return "INSERT INTO decisions", lambda: store.drop(d.id)


def _case_ratify_fact(store: Store) -> tuple[str, object]:
    f = _proposed_fact(store, "case-ratify-fact-target")
    return "INSERT INTO facts", lambda: store.ratify_fact(f.id)


def _case_drop_fact(store: Store) -> tuple[str, object]:
    f = _proposed_fact(store, "case-drop-fact-target")
    return "INSERT INTO facts", lambda: store.drop_fact(f.id)


def _case_mark_captured(store: Store) -> tuple[str, object]:
    return "INSERT OR IGNORE INTO capture_sessions", lambda: store.mark_captured("case-session")


def _case_record_retrieval(store: Store) -> tuple[str, object]:
    return "INSERT INTO retrieval_shows", lambda: store.record_retrieval(["r1"], ["seed1"])


def _case_append_event(store: Store) -> tuple[str, object]:
    return "INSERT INTO retrieval_events", lambda: store._append_event(
        "case-session", "touch", "case.py", "Read"
    )


def _case_record_retrieval_events(store: Store) -> tuple[str, object]:
    return "INSERT INTO retrieval_events", lambda: store.record_retrieval_events(
        "case-session", ["seed1"], [("rec-1", "case.py")]
    )


def _case_record_render_event(store: Store) -> tuple[str, object]:
    return "INSERT INTO render_events", lambda: store.record_render_event(
        "case-session",
        intent=None,
        selected=1,
        emitted=1,
        degraded=0,
        dropped_for_budget=0,
        chars_used=10,
        had_rejected=False,
        had_superseded=False,
    )


def _case_record_session_transcript(store: Store) -> tuple[str, object]:
    return "INSERT INTO session_transcripts", lambda: store.record_session_transcript(
        "case-session", "/x/case.jsonl", "claude"
    )


def _case_delivery_write(store: Store) -> tuple[str, object]:
    return "INSERT INTO delivery_occurrences", lambda: store.record_delivery(
        Delivery("query_decisions")
    )


def _case_prune_telemetry_events(store: Store) -> tuple[str, object]:
    store.record_touch("case-prune-session", "old.py", "Read")
    store.record_render_event(
        "case-prune-session",
        intent=None,
        selected=1,
        emitted=1,
        degraded=0,
        dropped_for_budget=0,
        chars_used=10,
        had_rejected=False,
        had_superseded=False,
    )
    # The marker is the LAST journal table swept, so the injected failure lands after the
    # earlier table's DELETE already ran: one rolled-back transaction must undo both.
    return "DELETE FROM render_events", lambda: store.prune_telemetry_events(older_than_days=0)


def _case_retire(store: Store) -> tuple[str, object]:
    import sidegraph
    from sidegraph.store_layout import RECORD_FIELDS_REQUIREMENT

    d = store.add_decision(_decision("case-retire-target"))
    store.raise_requirement(RECORD_FIELDS_REQUIREMENT, running=RECORD_FIELDS_REQUIREMENT)

    def thunk() -> object:
        # Run as the release that added ``retired``; a development build only refuses.
        running = sidegraph.__version__
        sidegraph.__version__ = RECORD_FIELDS_REQUIREMENT
        try:
            return store.retire(d.id, reason="obsolete")
        finally:
            sidegraph.__version__ = running

    return "INSERT INTO decisions", thunk


def _case_raise_requirement(store: Store) -> tuple[str, object]:
    # The only SQL inside raise_requirement's reservation is BEGIN IMMEDIATE itself: the failure
    # lands after the reservation opens and before the marker is published.
    return "BEGIN IMMEDIATE", lambda: store.raise_requirement("0.1.0", running="0.14.0")


def _case_claim_meta(store: Store) -> tuple[str, object]:
    return "INSERT INTO meta", lambda: store.claim_meta("case-claim-key", "v1")


def _case_claim_meta_many(store: Store) -> tuple[str, object]:
    return "INSERT INTO meta", lambda: store.claim_meta_many(["batch:a", "batch:b"], "v")


def _case_delete_meta_prefix(store: Store) -> tuple[str, object]:
    store.set_meta("batch:a", "v")
    return "DELETE FROM meta", lambda: store.delete_meta_prefix("batch:")


def _case_delete_meta_prefix_stamped(store: Store) -> tuple[str, object]:
    # The failure lands on the stamp, after the deletion ran: both must roll back.
    store.set_meta("batch:a", "v")
    return "INSERT INTO meta", lambda: store.delete_meta_prefix_stamped(
        "batch:", "stamp:batch", "now", lambda raw: False
    )


def _case_update_meta_if(store: Store) -> tuple[str, object]:
    return "INSERT INTO meta", lambda: store.update_meta_if("case-cond-key", lambda cur: "v1")


def _case_prune_meta_prefixes(store: Store) -> tuple[str, object]:
    store.set_meta("case-prune:legacy", "1")
    return "DELETE FROM meta", lambda: store.prune_meta_prefixes(
        ("case-prune:",), older_than=timedelta(days=30)
    )


def _case_set_meta(store: Store) -> tuple[str, object]:
    return "INSERT INTO meta", lambda: store.set_meta("case-custom-key", "v1")


def _case_replace_graph_files(store: Store) -> tuple[str, object]:
    store.replace_graph_files(["old.py"], "v1")
    return "INSERT INTO meta", lambda: store.replace_graph_files(["new.py"], "v2")


def _case_compact(store: Store) -> tuple[str, object]:
    old = store.add_decision(_decision("case-compact-old"))
    store.add_decision(_decision("case-compact-new", supersedes=old.id))  # closes `old`
    # The only SQL write compact() ever does is the trailing digest touch (design: archive
    # segment + hot-file removal are filesystem operations, not index rows) -- so that is
    # the one marker available to inject a mid-operation failure here.
    return "INSERT INTO meta", lambda: store.compact()


def _case_maintain(store: Store) -> tuple[str, object]:
    # Maintenance needs a format-2 marker: switch this empty store's, then fail the index
    # rebuild's meta stamp (its last SQL step). The shard files it published stay, as compact's
    # archive segment does; the SQL transaction rolls back and releases the reservation.
    (store.path / "format").write_text(marker_text(2, "0.17.0", 64), encoding="utf-8")
    return "INSERT INTO meta", lambda: store.maintain(
        settled_days=0, dry_run=False, any_branch=True
    )


def _case_delete_meta(store: Store) -> tuple[str, object]:
    store.set_meta("case-custom-key", "v1")
    return "DELETE FROM meta", lambda: store.delete_meta("case-custom-key")


def _case_supersede_domain(store: Store) -> tuple[str, object]:
    old = store.add_domain(_domain("case-supersede-old", status="accepted"))
    new = _domain("case-supersede-new", supersedes=old.domain_id)
    return "INSERT INTO domains", lambda: store.supersede_domain(old.domain_id, new)


def _case_replace_domain_members(store: Store) -> tuple[str, object]:
    # The rows go in through executemany, which the marker patch does not intercept: fail on
    # the DELETE that precedes them, once it has run.
    domain = store.add_domain(_domain("case-replace-domain-members"))
    return "DELETE FROM domain_members", lambda: store.replace_domain_members(
        domain.domain_id, [("n1", "a.py", "1")]
    )


def _case_invalidate_membership(store: Store) -> tuple[str, object]:
    return "INSERT INTO meta", lambda: store._invalidate_membership("sha256:case")


def _case_record_drift_check(store: Store) -> tuple[str, object]:
    decision = store.add_decision(_decision("check mutation rollback"))
    store.set_meta(
        "code_drift_cache", '{"head":"h","by_commit":{"capture":["' + decision.id + '"]}}'
    )
    check = DriftCheck(
        schema_version=1,
        decision_id=decision.id,
        checked_at=datetime.now(UTC),
        checked_commit="a" * 40,
        provenance=Provenance(source="agent", commit="a" * 40),
        rationale="Synthetic rollback check.",
        required_files=["code.py"],
        checked_files=[{"path": "code.py", "blob_id": "b" * 40, "mode": "100644"}],
        subject_digest="c" * 64,
    )
    # Publication precedes the SQL cache prune. Failure rolls SQL back and releases the
    # reservation; immutable published evidence survives, like other canonical writes.
    return "INSERT INTO meta", lambda: store.record_drift_check(check)


def _case_write_advice(store: Store) -> tuple[str, object]:
    draft = _proposed_decision(store, "case-write-advice")
    return "INSERT INTO ratify_advice", lambda: store.write_advice(
        [(draft.id, "accept", "Reviewed.")], None
    )


def _case_clear_volatile_stale(store: Store) -> tuple[str, object]:
    from sidegraph.store_layout import VOLATILE_STALE_GEN_KEY

    store.set_meta(VOLATILE_STALE_KEY, "1")
    seen = store.get_meta(VOLATILE_STALE_GEN_KEY)
    assert seen is not None
    return "UPDATE meta SET value = '0'", lambda: store.clear_volatile_stale(seen)


def _case_put_operation(store: Store) -> tuple[str, object]:
    store.put_operation("first", "digest", "draft", None, ["new"])
    return "UPDATE portal_operations", lambda: store.put_operation(
        "second", "other", "draft", None, ["replacement"]
    )


def _case_set_operation_state(store: Store) -> tuple[str, object]:
    store.put_operation("key", "digest", "draft", None, ["new"])
    return "UPDATE portal_operations", lambda: store.set_operation_state("key", "started")


def _case_release_operation(store: Store) -> tuple[str, object]:
    store.put_operation("key", "digest", "draft", None, ["new"])
    return "DELETE FROM portal_operations", lambda: store.release_operation("key")


def _case_ensure_lexical_generation(store: Store) -> tuple[str, object]:
    return "CREATE TRIGGER IF NOT EXISTS lexical_generation_", store.ensure_lexical_generation


# name -> (store) -> (sql_marker, zero-arg thunk to invoke under the marker patch). Setup
# (creating any prerequisite decision/entity/domain) always happens BEFORE the caller installs
# the patch, over the real connection -- only the returned thunk is meant to run under it.
_ROLLBACK_CASES = {
    "add_decision": _case_add_decision,
    "ensure_lexical_generation": _case_ensure_lexical_generation,
    "close_superseded_predecessor": _case_close_superseded_predecessor,
    "retire": _case_retire,
    "record_drift_check": _case_record_drift_check,
    "upsert_entity": _case_upsert_entity,
    "get_or_create_abstract_entity": _case_get_or_create_abstract_entity,
    "get_or_create_entity": _case_get_or_create_entity,
    "add_fact": _case_add_fact,
    "add_binding": _case_add_binding,
    "add_domain": _case_add_domain,
    "refresh_domain_communities": _case_refresh_domain_communities,
    "ratify": _case_ratify,
    "drop": _case_drop,
    "ratify_fact": _case_ratify_fact,
    "drop_fact": _case_drop_fact,
    "mark_captured": _case_mark_captured,
    "record_retrieval": _case_record_retrieval,
    "_append_event": _case_append_event,
    "record_retrieval_events": _case_record_retrieval_events,
    "record_render_event": _case_record_render_event,
    "record_session_transcript": _case_record_session_transcript,
    "write_advice": _case_write_advice,
    "put_operation": _case_put_operation,
    "set_operation_state": _case_set_operation_state,
    "release_operation": _case_release_operation,
    "_delivery_write": _case_delivery_write,
    "prune_telemetry_events": _case_prune_telemetry_events,
    "compact": _case_compact,
    "maintain": _case_maintain,
    "set_meta": _case_set_meta,
    "claim_meta": _case_claim_meta,
    "claim_meta_many": _case_claim_meta_many,
    "delete_meta_prefix": _case_delete_meta_prefix,
    "delete_meta_prefix_stamped": _case_delete_meta_prefix_stamped,
    "raise_requirement": _case_raise_requirement,
    "update_meta_if": _case_update_meta_if,
    "prune_meta_prefixes": _case_prune_meta_prefixes,
    "delete_meta": _case_delete_meta,
    "supersede_domain": _case_supersede_domain,
    "replace_domain_members": _case_replace_domain_members,
    "replace_graph_files": _case_replace_graph_files,
    "_invalidate_membership": _case_invalidate_membership,
    "clear_volatile_stale": _case_clear_volatile_stale,
}


@pytest.mark.parametrize(
    "method_name", sorted((_write_api_methods() | _ROLLBACK_CASES.keys()) - {"ratify_domains"})
)
def test_every_write_method_rolls_back_on_failure(tmp_path, method_name):
    """Every method the mechanical scan calls part of the write API (`_write_api_methods`)
    must roll back on a mid-operation failure -- the behavioral counterpart to the syntactic
    guard above. A method with no case registered fails loudly by name, rather than silently
    dropping out of coverage, so this stays complete as methods are converted (Task 2) or
    added (later)."""
    store = Store(format1_store(tmp_path / "s"))
    case = _ROLLBACK_CASES.get(method_name)
    if case is None:
        pytest.fail(
            f"{method_name!r} is part of the write API (calls _commit or _mutation) but has "
            "no rollback case registered in _ROLLBACK_CASES -- add one so it stays covered"
        )
    marker, thunk = case(store)
    failure = _raise_when_sql_contains(store, marker)
    if method_name == "_delivery_write":
        # Optional telemetry reports False instead of propagating the injected error.
        # The marker ran a real header INSERT first, so empty rows prove rollback.
        assert thunk() is False
        assert failure.fired, "a skipped optional write would not exercise rollback"
        assert store._conn.execute("SELECT COUNT(*) FROM delivery_occurrences").fetchone()[0] == 0
    else:
        with pytest.raises(RuntimeError):
            thunk()
    assert store._conn.in_transaction is False, method_name
    if method_name == "ensure_lexical_generation":
        assert failure.fired
        assert store.get_meta("lexical_generation") is None
        assert not store._conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'trigger' "
            "AND name GLOB 'lexical_generation_*'"
        ).fetchall()
    if method_name == "clear_volatile_stale":
        assert store.get_meta(VOLATILE_STALE_KEY) == "1"
    if method_name == "add_binding":
        assert store._conn.execute("SELECT COUNT(*) FROM anchor_bindings").fetchone()[0] == 1
    if method_name == "record_drift_check":
        assert len(list((store.path / "verifications").glob("*.json"))) == 1
        assert store.get_meta("code_drift_cache") is not None


# -- ratify_domains (D2a): commits per item, not once for the whole batch ---------------------


def test_ratify_domains_commits_per_item_so_one_bad_id_leaves_earlier_items_durable(tmp_path):
    """D2a: one ``_mutation()`` PER ITEM, inside the loop -- not one around the whole method.
    A mid-item failure on the SECOND item must not undo the FIRST item's already-committed
    accept, and must roll back the SECOND item's own (uncommitted) index change instead of
    leaking an open transaction.

    ``ratify_domains``'s per-item ``except ValueError`` does not catch this injected
    ``RuntimeError`` (unchanged by this task -- a non-``ValueError`` failure was always going
    to propagate out of the whole call, so it does here too). What D2a actually changes: that
    propagation does NOT also retroactively undo the FIRST item -- which one ``_mutation()``
    wrapped around the whole method would have done -- and the second item's own partial
    write still rolls back rather than leaking the lock the same way any other write does.
    """
    store = Store(tmp_path / "s")
    good = store.add_domain(_domain("case-ratify-domains-good"))
    bad = store.add_domain(_domain("case-ratify-domains-bad"))

    # Let the FIRST accept's domain-index write through for real (skip=1, so `good` commits
    # normally); the SECOND's (`bad`'s) own index write executes for real too, then raises --
    # a genuine partial write to roll back, not merely an exception with nothing behind it.
    _raise_when_sql_contains(store, "INSERT INTO domains", skip=1)

    with pytest.raises(RuntimeError):
        store.ratify_domains(accept=[good.domain_id, bad.domain_id])

    assert store._conn.in_transaction is False
    # `good`'s accept already committed, in its OWN earlier `_mutation()` scope, before
    # `bad`'s failure -- unaffected by it (the D2a property: per-item, not whole-method).
    assert store.get_domain(good.domain_id).status.value == "accepted"
    # `bad`'s own index row is the one that must have rolled back -- read from THIS store
    # (the index that owns the transaction), not a fresh reread: `bad`'s canonical FILE
    # already flipped durably before the injected failure (write-then-raise, matching where
    # a real failure lands, after `_write_domain_canonical`), so a fresh store would
    # self-heal via `_reload_index_from_canonical` and pick it up off disk -- a different,
    # already-tested concern (see `_reload_index_from_canonical`'s own tests), not what this
    # test pins.
    assert store.get_domain(bad.domain_id).status.value == "proposed"


@pytest.mark.parametrize("operation", ["claim", "delete"])
def test_batch_meta_failure_restores_rows_and_releases_writer(tmp_path, monkeypatch, operation):
    store = Store(tmp_path / "s")
    store.set_meta("batch:old", "old")
    if operation == "claim":
        _raise_when_sql_contains(store, "INSERT INTO meta", skip=1)

        def action():
            return store.claim_meta_many(["batch:a", "batch:b"], "new")
    else:

        def fail_commit():
            raise RuntimeError("commit failed")

        monkeypatch.setattr(store, "_commit", fail_commit)

        def action():
            return store.delete_meta_prefix("batch:")

    with pytest.raises(RuntimeError):
        action()
    assert store.meta_with_prefix("batch:") == {"batch:old": "old"}
    assert not store._conn.in_transaction
    with Store(store.path) as writer:
        writer.set_meta("independent", "ok")
    assert store.get_meta("independent") == "ok"
