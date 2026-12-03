"""Ranked MCP leads use only the slots and bytes that legacy retrieval leaves."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from sidegraph import server
from sidegraph import store as store_module
from sidegraph.config import CURRENT_SESSION, SessionHint
from sidegraph.lexical import Evidence, LexicalIndex, literal_component_words
from sidegraph.schema import AnchorBinding, Decision, Entity, Fact, Provenance
from sidegraph.store import Store
from tests.test_host_stop import _run as run_stop
from tests.test_host_stop import _substantial

QUERY = "cancelled archive zebra"
MISS = "cancelling archives zebra"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SIDEGRAPH_PROPOSAL_WINDOW_DAYS", "0")
    monkeypatch.setenv("SIDEGRAPH_TELEMETRY", "off")
    with Store(tmp_path / "store") as memory:
        monkeypatch.setattr(server, "_get_store", lambda: memory)
        yield memory


def _decision(
    store, title="Cancel archive", *, choice="keep", context="c", status="accepted", age=0
):
    return store.add_decision(
        Decision(
            title=title,
            kind="gotcha",
            choice=choice,
            context=context,
            status=status,
            valid_from=datetime.now(UTC) - timedelta(seconds=age),
            provenance=Provenance(source="manual"),
        )
    )


def _fact(store, statement):
    return store.add_fact(
        Fact(
            statement=statement,
            source="manual",
            status="accepted",
            valid_from=datetime.now(UTC),
            provenance=Provenance(source="manual"),
        )
    )


def _public(query=QUERY, **args):
    return server.retrieve_decisions(query=query, **args).content[0].text


def _legacy(store, query=QUERY, **args):
    return server._decision_listing_result(store, None, query=query, **args)[0]


def test_legacy_rows_precede_ranked_rows_and_only_leads_consume_the_cap(store):
    old = [_decision(store, f"Cancelled archive {i}") for i in range(7)]
    for i in range(9):
        _decision(store, f"Cancel archive {i}")
    base = json.loads(_legacy(store))
    wire = json.loads(_public())
    legacy = wire["decisions"][:7]
    additions = wire["decisions"][7:]
    assert legacy == base["decisions"]
    assert {row["id"] for row in legacy} == {row.id for row in old}
    assert wire["returned"] == 7
    assert len(additions) == 6 and all(row["match"] == "ranked" for row in additions)
    assert len(json.loads(_public(limit=8))["decisions"]) == 8


def test_mixed_arrays_preserve_wire_order_and_prioritize_accepted_selection(store):
    proposed = _decision(store, status="proposed")
    legacy = _fact(store, "cancelling archives")
    accepted = _fact(store, "cancel archive")
    wide = json.loads(_public(MISS, limit=3))
    assert [(row["id"], row.get("match")) for row in wide["decisions"] + wide["facts"]] == [
        (proposed.id, "ranked"),
        (legacy.id, None),
        (accepted.id, "ranked"),
    ]
    tight = json.loads(_public(MISS, limit=2))
    assert tight["decisions"] == []
    assert [row["id"] for row in tight["facts"]] == [legacy.id, accepted.id]


def test_an_omitted_full_match_blocks_ranking(store):
    full = _decision(store, "Policy on a cancelled archive and zebra", choice="x" * 5000)
    _decision(store, "Cancel archive")
    args = {"limit": 1, "budget_chars": 4000}
    base = _legacy(store, "cancelled", **args)
    assert json.loads(base)["omitted_ids"] == [full.id]
    assert _public("cancelled", **args) == base


def test_ranked_facts_need_a_legacy_facts_array(store):
    _fact(store, "cancel archive")
    base = _legacy(store, MISS)
    assert "facts" not in json.loads(base)
    assert _public(MISS) == base


def test_own_literal_decision_keeps_priority_with_an_incidental_anchor(store):
    decision = _decision(store, "Keep the guard", choice="Use quartzguard")
    anchor = store.upsert_entity(Entity(canonical_name="quartz"))
    store.add_binding(AnchorBinding(record_id=decision.id, entity_id=anchor.entity_id, tier=0))
    _fact(store, "Use quartzguard")

    answer = json.loads(_public("quartz_guard", limit=1))
    (row,) = answer["decisions"]
    assert row["id"] == decision.id and row["match"] == "ranked"
    assert "matched_anchors" not in row
    candidates = server._retrieve_decisions_impl(store) + server._list_facts_impl(store)
    documents = server._lexical_inputs(store, include_facts=True, stamp=None)
    rows = server._ranked_query(
        server.analyse_query("quartz_guard"),
        candidates,
        LexicalIndex.build(documents),
        include_provenance=False,
        sent=frozenset(),
    )
    assert next(iter(rows))["id"] == decision.id


@pytest.mark.parametrize(("query", "found"), [("36.1", False), ("0.36", True), ("0.36.1", True)])
def test_version_in_a_path_uses_version_boundaries(store, query, found):
    decision = _decision(store, choice="Pin refs/v０.３６.１")
    assert not json.loads(_legacy(store, query))["decisions"]
    rows = json.loads(_public(query))["decisions"]
    assert [(row["id"], row["match"]) for row in rows] == (
        [(decision.id, "ranked")] if found else []
    )


@pytest.mark.parametrize("query", ["./main", ".\\main"])
def test_relative_single_segment_path_needs_path_evidence(store, query):
    _decision(store, "Keep the main store")
    path = _decision(store, "Keep the file", choice="Scan src/main")
    assert not json.loads(_legacy(store, query))["decisions"]
    (row,) = json.loads(_public(query))["decisions"]
    assert row["id"] == path.id and row["match"] == "ranked"


@pytest.mark.parametrize(
    ("query", "source_path"),
    [
        ("./main.config", "src/main.config"),
        ("./cache_policy", "src/cache_policy"),
        ("/main.config", r"\main.config"),
        ("../cache_policy", r"..\cache_policy"),
    ],
)
def test_compound_single_segment_path_requires_path_evidence(store, query, source_path):
    _decision(store, "Keep the settings", choice="Read cache policy and main config")
    assert not json.loads(_public(query))["decisions"]
    path = _decision(store, "Keep the file", choice=f"Scan {source_path}")
    (row,) = json.loads(_public(query))["decisions"]
    assert row["id"] == path.id and row["match"] == "ranked"


def test_stemming_cache_plural_and_proceeding():
    assert literal_component_words("caches") == literal_component_words("cache")
    (stem,) = literal_component_words("proceeding")
    assert literal_component_words(stem) == (stem,)


@pytest.mark.parametrize("verb", ["caching", "cached"])
def test_ranked_cache_inflections_retrieve_the_plural(store, verb):
    plural = _decision(store, "Caches reports")
    assert literal_component_words(verb) == literal_component_words("cache")
    (row,) = json.loads(_public(f"{verb} report zebra"))["decisions"]
    assert row["id"] == plural.id and row["match"] == "ranked"


def test_read_only_extended_error_reuses_postings(store, monkeypatch):
    lead = _decision(store)
    attempts = []

    def readonly_install(conn):
        attempts.append(conn)
        err = sqlite3.OperationalError("attempt to write a readonly database")
        err.sqlite_errorcode = sqlite3.SQLITE_READONLY_DIRECTORY
        raise err

    monkeypatch.setattr(store_module.lexical_generation, "install", readonly_install)
    wire = _public(MISS)
    assert json.loads(wire)["decisions"][0]["id"] == lead.id

    def unexpected_build(documents):
        pytest.fail("the unchanged read-only snapshot must reuse its postings")

    monkeypatch.setattr(LexicalIndex, "build", unexpected_build)
    assert _public(MISS) == wire
    assert attempts == [store._conn]


def test_read_only_ranked_cache_reuses_postings_until_another_connection_writes(store, monkeypatch):
    lead = _decision(store, "Cancel archive")
    reader = sqlite3.connect(store.path.joinpath("index.db").as_uri() + "?mode=ro", uri=True)
    reader.row_factory = sqlite3.Row
    trace = []
    reader.set_trace_callback(trace.append)
    builds = []
    build = LexicalIndex.build

    def record_build(documents):
        builds.append(True)
        return build(documents)

    monkeypatch.setattr(LexicalIndex, "build", record_build)
    with closing(reader), monkeypatch.context() as patch:
        patch.setattr(store, "_conn", reader)
        assert _public(lead.title) == _legacy(store, lead.title)
        assert not any(sql.startswith("BEGIN IMMEDIATE") for sql in trace)
        before = _public(MISS)
        assert json.loads(before)["decisions"][0]["id"] == lead.id
        assert _public(MISS) == before
        assert _public(lead.title) == _legacy(store, lead.title)
        assert builds == [True]
        assert sum(sql.startswith("BEGIN IMMEDIATE") for sql in trace) <= 1
        with Store(store.path) as writer:
            new = _decision(writer, "Cancel archive retained")
        assert new.id in _public(MISS)
        assert builds == [True, True]


def test_session_claim_checks_validate_only_relevant_accepted_facts(store, monkeypatch):
    unsupported = _decision(store, "claim fixture one")
    supported = _decision(store, "claim fixture two")
    now = datetime.now(UTC)
    for supporters, status, valid_to in (
        ([supported.id], "accepted", None),
        ([unsupported.id], "accepted", now),
        ([unsupported.id], "proposed", None),
        ([], "accepted", None),
    ):
        store.add_fact(
            Fact(
                statement=f"{status} evidence for {supporters}",
                source="manual",
                status=status,
                supports=supporters,
                valid_from=now - timedelta(days=1),
                valid_to=valid_to,
                provenance=Provenance(source="manual"),
            )
        )
    validate = Fact.model_validate_json
    validated = []

    def record_validation(data):
        fact = validate(data)
        validated.append(fact.supports)
        return fact

    monkeypatch.setattr(Fact, "model_validate_json", record_validation)
    token = CURRENT_SESSION.set(SessionHint("claim-fixture", "codex", agent_exact=True))
    try:
        text = server.retrieve_decisions(kind="gotcha").content[0].text
        assert {row["id"] for row in json.loads(text)["decisions"]} == {
            unsupported.id,
            supported.id,
        }
        assert list(store.meta_with_prefix("mcp_sent:claim-fixture:-:")) == [
            f"mcp_sent:claim-fixture:-:{unsupported.id}"
        ]
        assert validated == []
    finally:
        CURRENT_SESSION.reset(token)


def test_ranked_cache_refreshes_after_an_external_canonical_edit(store):
    lead = _decision(store, "Cancel archive")
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
    assert store.get_meta("lexical_generation")
    canonical = store.path / "decisions" / f"{lead.id}.json"
    data = json.loads(canonical.read_text())
    canonical.write_text(json.dumps(data | {"title": "Shift spindle"}) + "\n")
    store.refresh_if_stale()

    assert not json.loads(_public(MISS))["decisions"]
    (row,) = json.loads(_public("shifting spindles zebra"))["decisions"]
    assert row["id"] == lead.id and row["match"] == "ranked"


def test_ranked_installation_leaves_five_pages_for_the_next_claim(store):
    decisions = [
        _decision(store, "Case Cancel archive" if i == 0 else f"Case policy {i}")
        for i in range(100)
    ]
    pages = store._conn.execute("PRAGMA page_count").fetchone()[0]
    store._conn.execute(f"PRAGMA max_page_count = {pages + 5}")
    token = CURRENT_SESSION.set(SessionHint("capacity", "codex", agent_exact=True))
    try:
        server.retrieve_decisions(ids=[decisions[0].id])
        assert json.loads(_public(MISS))["decisions"][0]["match"] == "ranked"
        _public("case", limit=100, budget_chars=40000)
        assert len(store.meta_with_prefix("mcp_sent:capacity:-:")) == 100
        assert store.get_meta("lexical_generation") is None
    finally:
        CURRENT_SESSION.reset(token)


@pytest.mark.parametrize(("page_size", "reserve"), [(1024, 4), (4096, 5)])
def test_lexical_install_checks_actual_reserve_before_commit(store, page_size, reserve):
    class RollbackMeasurement(Exception):
        pass

    conn = store._conn
    conn.execute(f"PRAGMA page_size = {page_size}")
    conn.execute("VACUUM")

    def used_pages():
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        free_count = conn.execute("PRAGMA freelist_count").fetchone()[0]
        return page_count - free_count

    before = used_pages()
    # SQLite versions can lay out the schema differently. Measure the real install's cost.
    with pytest.raises(RollbackMeasurement), store._mutation():
        assert store_module.lexical_generation.install(conn)
        after = used_pages()
        raise RollbackMeasurement
    limit = after + reserve
    assert conn.execute(f"PRAGMA max_page_count = {limit}").fetchone()[0] == limit

    assert store.ensure_lexical_generation() is (reserve >= 5)
    if reserve < 5:
        assert used_pages() == before
        assert store.get_meta("lexical_generation") is None
    else:
        assert limit - used_pages() == reserve
        assert store.get_meta("lexical_generation")


def test_unlisted_omissions_and_raw_legacy_bytes_are_preserved(store, monkeypatch):
    kept = _decision(store, 'Cancelled archive café "[x]"')
    kept_fact = _fact(store, 'Cancelled archive 🧪 "[]".')
    omitted = _decision(store, "Cancelled archive omitted")
    lead = _decision(store)
    fact_lead = _fact(store, "Cancel archive")
    renderer = server._bounded_records

    def omit_without_id(pool, **kwargs):
        result = renderer([row for row in pool if row["id"] != omitted.id], **kwargs)
        return " \n" + (
            result.replace('"omitted":0', '"omitted":1,"omitted_ids_unlisted":1', 1).replace(
                '"hint":', '"hint" :'
            )
        )

    monkeypatch.setattr(server, "_bounded_records", omit_without_id)
    base = _legacy(store)
    packed = _public()
    assert omitted.id not in packed and "café" in packed and "🧪" in packed
    assert '\\"[x]\\"' in packed and '\\"[]\\"' in packed
    decode = json.JSONDecoder().raw_decode
    spans = []
    for field, kept_id, lead_id in (
        ("decisions", kept.id, lead.id),
        ("facts", kept_fact.id, fact_lead.id),
    ):
        at = packed.index(f'"{field}":[') + len(field) + 4
        retained, separator = decode(packed, at)
        assert retained["id"] == kept_id and packed[separator] == ","
        appended, end = decode(packed, separator + 1)
        assert appended["id"] == lead_id and appended["match"] == "ranked"
        assert packed[end] == "]"
        spans.append((separator, end))
    for start, end in sorted(spans, reverse=True):
        packed = packed[:start] + packed[end:]
    assert packed.encode() == base.encode()


def test_first_oversized_ranked_row_ends_placement(store):
    small = _decision(store, "Cancel archive beta", age=5)
    large = _decision(store, "Cancel archive alfa", choice="x" * 5000)
    wide = json.loads(_public(MISS))
    assert [row["id"] for row in wide["decisions"]] == [large.id, small.id]
    assert _public(MISS, budget_chars=4000) == _legacy(store, MISS, budget_chars=4000)
    first = _public(MISS, limit=1)
    assert _public(MISS, budget_chars=len(first)) == first
    assert _public(MISS, budget_chars=len(first) - 1) == _legacy(
        store, MISS, budget_chars=len(first) - 1
    )


def test_disk_full_retries_fresh_and_failed_retry_preserves_legacy(store, monkeypatch):
    lead = _decision(store)
    base = _legacy(store, MISS)
    pages = store._conn.execute("PRAGMA page_count").fetchone()[0]
    install = store_module.lexical_generation.install

    def fill_during_install(conn):
        conn.execute(f"PRAGMA max_page_count = {pages}")
        return install(conn)

    with monkeypatch.context() as patch:
        patch.setattr(store_module.lexical_generation, "install", fill_during_install)
        with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
            store.ensure_lexical_generation()
    reply = json.loads(_public(MISS))
    assert reply["decisions"][0]["id"] == lead.id
    assert reply["decisions"][0]["match"] == "ranked"
    assert store.get_meta("lexical_generation") is None

    existing = server._retrieve_decisions_impl

    def unreadable(*args, **kwargs):
        if kwargs.get("all_proposals"):
            raise RuntimeError("fresh rank inputs could not be read")
        return existing(*args, **kwargs)

    monkeypatch.setattr(server, "_retrieve_decisions_impl", unreadable)
    assert _public(MISS) == base


def test_ranked_session_reads_claims_without_claiming_or_recording_ranked_ids(store, monkeypatch):
    monkeypatch.delenv("SIDEGRAPH_TELEMETRY")
    lead = _decision(store)
    ranked_only, ordinary = "ranked-only", "ordinary"
    events = []
    journal_texts = []
    keep = server._record_listing
    journal = server._journal_listing

    def record(store, tool, ids):
        events.append(tuple(ids))
        keep(store, tool, ids)

    def journal_listing(store, tool, text, field):
        journal_texts.append(text)
        journal(store, tool, text, field)

    monkeypatch.setattr(server, "_record_listing", record)
    monkeypatch.setattr(server, "_journal_listing", journal_listing)
    token = CURRENT_SESSION.set(SessionHint(ordinary, "codex", agent_exact=True))
    try:
        legacy_wire = _public(lead.title)
        assert "choice" in json.loads(legacy_wire)["decisions"][0]
        row = json.loads(_public(MISS))["decisions"][0]
        assert row["match"] == "ranked" and row["sent_earlier"] and row["compact"]
        assert "choice" not in row
        assert events == [(lead.id,), ()]
        assert journal_texts == [legacy_wire, _legacy(store, MISS)]
    finally:
        CURRENT_SESSION.reset(token)
    token = CURRENT_SESSION.set(SessionHint(ranked_only, "codex", agent_exact=True))
    try:
        row = json.loads(_public(MISS))["decisions"][0]
        assert row["match"] == "ranked" and "choice" in row
        assert store.meta_with_prefix(f"mcp_sent:{ranked_only}:") == {}
        assert events[-1] == ()
        assert journal_texts[-1] == _legacy(store, MISS)
        assert _public(lead.title) == legacy_wire
        assert events[-1] == (lead.id,)
    finally:
        CURRENT_SESSION.reset(token)


def test_literal_component_fallback_applies_the_relative_floor(store):
    title = _decision(store, "Cache widget")
    middle = _decision(store, "Moderate match", context="cache widget")
    _decision(
        store, "Weak match", context="cache widget " + " ".join(f"token{i}" for i in range(120))
    )
    reply = json.loads(_public("cacheWidget"))
    assert [(row["id"], row["match"]) for row in reply["decisions"]] == [
        (title.id, "ranked"),
        (middle.id, "ranked"),
    ]


def test_accounted_eligible_row_sets_floor_before_placement(store, monkeypatch):
    accounted = _decision(store, "Cancelled archive")
    lead = _decision(store, "Cancel archive strong")
    weak = _decision(store, "Cancel archive weak")
    ineligible = _decision(store, "Cancel archive retired", status="deprecated")
    scores = {accounted.id: 10, lead.id: 6, weak.id: 5, ineligible.id: 50}
    monkeypatch.setattr(
        LexicalIndex,
        "evidence",
        lambda _index, _query: {
            ("decision", rid): Evidence(score, ("cancel", "archiv"), False, False, ())
            for rid, score in scores.items()
        },
    )
    rows = json.loads(_public())["decisions"]
    assert [(row["id"], row.get("match"), row.get("compact")) for row in rows] == [
        (accounted.id, None, None),
        (lead.id, "ranked", True),
    ]


def test_cap_and_body_allowance_are_shared_by_both_arrays(store):
    decisions = [_decision(store, f"Cancel archive {i}") for i in range(4)]
    facts = [_fact(store, f"Cancel archive {i}") for i in range(4)]
    legacy = _fact(store, "cancelling archives")
    reply = json.loads(_public(MISS))
    assert {row["id"] for row in reply["decisions"]} == {d.id for d in decisions}
    assert reply["facts"][0]["id"] == legacy.id
    assert len(reply["facts"][1:]) == 2
    assert {row["id"] for row in reply["facts"][1:]} <= {f.id for f in facts}
    ranked = reply["decisions"] + reply["facts"][1:]
    assert all(row["match"] == "ranked" for row in ranked)
    assert sum(not row.get("compact", False) for row in ranked) == 2


def test_occupied_array_charges_the_separator(store):
    _decision(store, "Cancelled archive")
    _decision(store, "Cancel archive", choice="x" * 4000)
    wide = _public()
    assert json.loads(wide)["decisions"][1]["match"] == "ranked"
    assert _public(budget_chars=len(wide)) == wide
    tight = len(wide) - 1
    assert _public(budget_chars=tight) == _legacy(store, budget_chars=tight)


def test_explicit_ids_and_a_refused_claim_use_the_legacy_retry(store, monkeypatch):
    monkeypatch.delenv("SIDEGRAPH_TELEMETRY")
    lead = _decision(store)
    other = _decision(store, "Another choice")
    token = CURRENT_SESSION.set(
        SessionHint("identified", "codex", agent="worker", agent_exact=True)
    )
    try:
        _public(lead.title)
        row = json.loads(_public(MISS, ids=[lead.id]))["decisions"][0]
        assert row["match"] == "ranked" and "choice" in row and "sent_earlier" not in row
        journal_inputs = []
        attempts = []

        def refuse(keys, _at):
            attempts.extend(keys)
            raise RuntimeError("claim refused")

        monkeypatch.setattr(store, "claim_meta_many", refuse)
        monkeypatch.setattr(
            server,
            "_journal_listing",
            lambda _store, _tool, text, _field: journal_inputs.append(text),
        )
        expected = _legacy(store, None, status="accepted")
        assert _public(None, status="accepted") == expected
        assert journal_inputs == [expected]
        assert attempts == [f"mcp_sent:identified:worker:{other.id}"]
        assert list(store.meta_with_prefix("mcp_sent:identified:worker:")) == [
            f"mcp_sent:identified:worker:{lead.id}"
        ]
    finally:
        CURRENT_SESSION.reset(token)


@pytest.mark.parametrize("use_cache", [True, False], ids=["cached", "fresh"])
@pytest.mark.parametrize("write_point", ["before_snapshot", "during_snapshot"])
def test_concurrent_retirement_and_anchor_edit_drop_the_ranked_suffix(
    store, monkeypatch, use_cache, write_point
):
    target = _decision(store, "Old operating instruction")
    stable = _decision(store)
    base = _legacy(store, MISS)
    assert [row["id"] for row in json.loads(_public(MISS))["decisions"]] == [stable.id]
    if not use_cache:
        monkeypatch.setattr(store, "ensure_lexical_generation", lambda: False)
    with Store(store.path) as writer:
        if write_point == "during_snapshot":
            # WAL lets this commit interleave with the pinned read on the other handle.
            assert store._conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        written = False

        def edit_from_other_handle():
            nonlocal written
            if not written:
                with writer._mutation():
                    writer.retire(target.id, "Obsolete")
                    anchor = writer.get_or_create_abstract_entity("tag:cancel archive")
                    writer.add_binding(
                        AnchorBinding(record_id=target.id, entity_id=anchor.entity_id, tier=0)
                    )
                written = True

        if write_point == "before_snapshot":
            match = server.match_query

            def match_then_edit(*args, **kwargs):
                result = match(*args, **kwargs)
                edit_from_other_handle()
                return result

            monkeypatch.setattr(server, "match_query", match_then_edit)
        else:
            inputs = server._lexical_inputs

            def edit_then_collect(*args, **kwargs):
                if not written:
                    assert (kwargs["stamp"] is not None) == use_cache
                    edit_from_other_handle()
                return inputs(*args, **kwargs)

            monkeypatch.setattr(server, "_lexical_inputs", edit_then_collect)
        assert _public(MISS) == base
        assert written
    assert [row["id"] for row in json.loads(_public(MISS))["decisions"]] == [stable.id]


def test_second_handle_edit_invalidates_a_warm_cache(store):
    lead = _decision(store, "Archive policy")
    assert _public(MISS) == _legacy(store, MISS)
    with Store(store.path) as writer:
        anchor = writer.get_or_create_abstract_entity("tag:cancel archive")
        writer.add_binding(AnchorBinding(record_id=lead.id, entity_id=anchor.entity_id, tier=0))
    row = json.loads(_public(MISS))["decisions"][0]
    assert (row["id"], row["matched_anchors"]) == (lead.id, ["cancel archive"])


def test_ranked_snapshot_keeps_pending_outer_write(store):
    lead = _decision(store)
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
    store._conn.execute("BEGIN")
    try:
        store._conn.execute("INSERT INTO meta (key, value) VALUES ('pending_outer_write', 'set')")
        assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
        assert store._conn.in_transaction and store.get_meta("pending_outer_write") == "set"
    finally:
        store._conn.rollback()
    assert store.get_meta("pending_outer_write") is None


def test_ranked_suffix_reuses_the_legacy_candidate_list(store, monkeypatch):
    lead = _decision(store)
    match, append = server.match_query, server._append_ranked_rows
    seen = []

    def remember(store, candidates, *args):
        seen.append(candidates)
        return match(store, candidates, *args)

    def assert_same(text, store, query, candidates, *args, **kwargs):
        assert candidates is seen[0]
        return append(text, store, query, candidates, *args, **kwargs)

    monkeypatch.setattr(server, "match_query", remember)
    monkeypatch.setattr(server, "_append_ranked_rows", assert_same)
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id


def test_stop_capture_during_scoring_commits_with_default_journal(
    store, tmp_path, monkeypatch, capsys
):
    lead = _decision(store)
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
    assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "truncate"
    legacy = _legacy(store, MISS)
    transcript = _substantial(tmp_path, name="stop-during-score.jsonl")
    payload = {"session_id": "stop-during-score", "transcript_path": transcript}
    monkeypatch.setattr("sys.argv", ["sidegraph-stop"])
    evidence = LexicalIndex.evidence
    prompts = []

    def capture_then_score(index, query):
        prompts.append(run_stop(monkeypatch, capsys, payload, store.path))
        return evidence(index, query)

    monkeypatch.setattr(LexicalIndex, "evidence", capture_then_score)
    reply = _public(MISS)
    assert [prompt.get("decision") for prompt in prompts] == ["block"]
    assert store.was_captured("stop-during-score")
    assert reply == legacy


def test_one_failed_query_analysis_retries_fresh(store, monkeypatch):
    lead = _decision(store)
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
    analyse = server.analyse_query
    queries = []

    def fail_first(query):
        queries.append(query)
        if len(queries) == 1:
            raise MemoryError("transient allocation failure")
        return analyse(query)

    def no_cache():
        pytest.fail("a fresh retry must bypass generation lookup")

    monkeypatch.setattr(server, "analyse_query", fail_first)
    monkeypatch.setattr(store, "ensure_lexical_generation", no_cache)
    rows = json.loads(_public(MISS))["decisions"]
    assert [(row["id"], row["match"]) for row in rows] == [(lead.id, "ranked")]
    assert queries == [MISS, MISS]


def test_failed_second_cache_identity_check_scores_fresh(store, monkeypatch):
    lead = _decision(store)
    assert json.loads(_public(MISS))["decisions"][0]["id"] == lead.id
    identity = store_module._store_root_identity
    lookups = []
    built = []
    build = LexicalIndex.build

    def fail_second(path):
        if path == store.path / "index.db":
            lookups.append(path)
            if len(lookups) == 2:
                raise OSError("transient identity stat failure")
        return identity(path)

    def observe_build(documents):
        built.append(True)
        return build(documents)

    monkeypatch.setattr(store_module, "_store_root_identity", fail_second)
    monkeypatch.setattr(LexicalIndex, "build", observe_build)
    rows = json.loads(_public(MISS))["decisions"]
    assert [(row["id"], row["match"]) for row in rows] == [(lead.id, "ranked")]
    assert len(lookups) == 2 and built == [True]
