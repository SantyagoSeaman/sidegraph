import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import sidegraph.host.hooks as hooks

FIXTURE = Path(__file__).parent / "fixtures" / "mini_graph.json"


def _existing_store(path):
    """Prepare an existing store for map, dedupe and freshness controls."""
    from sidegraph.store import Store

    Store(path).close()
    return path


@pytest.mark.parametrize("layout", ["git-root", "git-nested", "non-git", "absolute"])
def test_missing_store_reports_setup_without_constructing_store(
    tmp_path, monkeypatch, capsys, layout
):
    root = tmp_path / "project"
    root.mkdir()
    if layout != "non-git":
        (root / ".git").mkdir()
    launch = root
    if layout == "git-nested":
        launch = root / "nested"
        launch.mkdir()
    selected = root / ".sidegraph"
    monkeypatch.chdir(launch)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(launch))
    monkeypatch.setenv("SIDEGRAPH_DIR", str(selected) if layout == "absolute" else ".sidegraph")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id":"setup"}'))
    opened = []

    def forbidden_store(*args, **kwargs):
        opened.append(args)
        raise AssertionError("SessionStart must not construct a missing Store")

    monkeypatch.setattr("sidegraph.store.Store", forbidden_store)
    hooks.session_start()

    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert opened == []
    assert "sidegraph-init" in result["systemMessage"]
    assert str(selected) in result["systemMessage"]
    assert "creating new store" not in captured.err
    assert not selected.exists()
    assert not (launch / ".sidegraph").exists()


def test_session_start_emits_additional_context(tmp_path, monkeypatch, capsys):
    _existing_store(tmp_path / "s.db")
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "get_task_context" in ctx
    assert ctx.split(f"\n\n{hooks.version_line()}", 1)[0] == (
        "Before you search or read files to answer a question about this project or to "
        'plan a change, call retrieve_decisions(query="…") with a few words that name the topic.\n'
        "Sidegraph is a plugin that keeps this project's decision graph: decisions, rejected "
        "alternatives and gotchas, anchored to the code and shared by sessions and agents. "
        "Use it to learn why things are the way they are before you change them, and to record "
        "what you learn.\n"
        "Read: For files or symbols you are about to change, call get_task_context(files=[…]) with "
        'repo-relative paths, or get_task_context(entities=[{"name": "…"}]) when you know a '
        "symbol's name and not its file; there is no need to search for the path first. "
        "Before a non-trivial change, run the sidegraph check-plan skill if it is available.\n"
        "Record: call propose_decisions for a choice you made, an approach you abandoned or a "
        "trap you found; call supersede_decision when a record became false.\n"
        "If a tool is listed only by name, load it first."
    )


def test_session_start_never_raises(tmp_path, monkeypatch, capsys):
    _existing_store(tmp_path / "s.db")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))

    # force an internal failure: session_start imports top_tier_sections from the retrieval
    # module at call time, so patching the source symbol makes the build blow up.
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr("sidegraph.retrieval.top_tier_sections", boom)

    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    assert out == {}  # degraded, never raised


def test_session_start_relative_store_anchors_to_claude_project_dir_and_graph_follows_it(
    tmp_path, monkeypatch, capsys
):
    """The store is anchored to ``CLAUDE_PROJECT_DIR``; a relative graph is resolved against
    the STORE's own project (its parent), like the CLI and the MCP server, not against
    ``CLAUDE_PROJECT_DIR``."""
    import shutil

    project_dir = tmp_path / "project"
    (project_dir / "sub").mkdir(parents=True)
    shutil.copy(FIXTURE, project_dir / "sub" / "graph.json")
    _existing_store(project_dir / "sub" / "s.db")
    monkeypatch.setenv("SIDEGRAPH_HOST", "claude")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project_dir))
    monkeypatch.setenv("SIDEGRAPH_DIR", "sub/s.db")
    monkeypatch.setenv("SIDEGRAPH_GRAPH", "graph.json")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "## Communities" in ctx  # the graph beside the store, `project/sub/graph.json`
    assert (project_dir / "sub" / "s.db").exists()  # store opened under project dir


def test_session_start_with_domain_cache_shows_global_mistakes(tmp_path, monkeypatch, capsys):
    from sidegraph.retrieval import TOC_CACHE_KEY, build_toc
    from sidegraph.schema import DecisionKind, Domain, Provenance, Scope
    from sidegraph.store import Store
    from tests.store_record_support import _decision

    db = tmp_path / "s.db"
    store = Store(db)
    d = store.add_domain(
        Domain(
            slug="payments",
            title="Payments",
            summary="Handles settlement and refunds.",
            provenance=Provenance(source="manual"),
        )
    )
    store.ratify_domains(accept=[d.domain_id])
    store.add_decision(
        _decision("Never retry settlement", kind=DecisionKind.GOTCHA, scope=Scope.GLOBAL)
    )
    store.set_meta(TOC_CACHE_KEY, json.dumps(build_toc(store)))
    store.close()

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "## Domains" not in ctx
    assert "mistake(s)" not in ctx
    assert "## Communities" not in ctx
    assert "## Global mistakes & constraints" in ctx
    assert "Never retry settlement" in ctx


def test_session_start_augments_stale_domain_cache_with_live_unratified_memory(
    tmp_path, monkeypatch, capsys
):
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.schema import (
        Decision,
        DecisionKind,
        DecisionStatus,
        Domain,
        Provenance,
        Scope,
    )
    from sidegraph.store import Store
    from tests.store_record_support import _decision

    db = tmp_path / "s.db"
    store = Store(db)
    domain = store.add_domain(
        Domain(
            slug="payments",
            title="Payments",
            summary="Live domain summary.",
            provenance=Provenance(source="manual"),
        )
    )
    store.ratify_domains(accept=[domain.domain_id])
    store.add_decision(_decision("Record settlement policy"))
    proposal = store.add_decision(
        Decision(
            title="Recheck global retry policy",
            kind=DecisionKind.GOTCHA,
            status=DecisionStatus.PROPOSED,
            context="c",
            choice="ch",
            scope=Scope.GLOBAL,
            valid_from=datetime.now(UTC),
            provenance=Provenance(source="agent"),
        )
    )
    store.set_meta(
        TOC_CACHE_KEY,
        json.dumps(
            {
                "domains": [
                    {
                        "slug": "payments",
                        "title": "Payments",
                        "summary": "Cached accepted summary.",
                        "parent_slug": None,
                        "mistakes": 7,
                        "subdomains": 0,
                    }
                ],
                "global_mistakes": [],
            }
        ),
    )

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(tmp_path / "no-graph.json"))
    monkeypatch.setenv("SIDEGRAPH_RATIFY_NUDGE", "off")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    hooks.session_start()

    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "## Domains" not in ctx
    assert "Record settlement policy" not in ctx
    assert "## Unratified proposals" in ctx
    assert f"[unratified] {proposal.title}" in ctx


def test_session_start_instruction_names_the_real_call_and_the_deferred_tool(
    tmp_path, monkeypatch, capsys
):
    """The line used to teach ``get_task_context(seeds)``, a parameter the tool does not have
    (its schema takes ``files`` and ``entities`` and forbids extra properties), so an agent
    following it made a call that failed validation. It now names the real parameter, points
    at the check-plan skill, and tells the agent to load a tool that is listed only by name."""
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "get_task_context(files=" in ctx
    assert "(seeds)" not in ctx
    assert "check-plan skill" in ctx
    assert "listed only by name" in ctx


def test_session_start_instruction_names_the_call_for_a_symbol_with_no_known_file() -> None:
    """A task often names a symbol and no file. Told to pass repo-relative paths only, an agent
    searched for the path first and asked memory second. The instruction names the call that
    needs no path, in the sentence about the files and symbols about to change, and says
    there is no need to search for the path first. The tool's own description says the same
    about ``file_path``."""
    text = " ".join(hooks.SESSION_START_INSTRUCTION.split())
    assert 'get_task_context(entities=[{"name": "…"}])' in text
    assert "when you know a symbol's name and not its file" in text
    assert "there is no need to search for the path first" in text
    from sidegraph import server

    described = " ".join((server.get_task_context.__doc__ or "").split())
    assert "``file_path`` is optional" in described
    assert "pass the name alone instead of searching for the path first" in described


def test_session_start_instruction_orders_retrieve_decisions_before_the_search() -> None:
    """Told only "before you plan a change or answer a question", eight of eighteen live
    sessions asked memory first: in every miss the agent searched or read first. Told "before
    you search or read files", and handed ``retrieve_decisions(query=…)`` as the call for a
    question or a plan, fifteen of eighteen did. So the instruction orders that call before
    the search for a question or a plan, and keeps ``get_task_context`` for the files and
    symbols about to change, which a question does not name.

    The clause is the first line. Given a bare file name, the agent asked memory first in 0 of
    6 sessions with the clause below an introduction, and in 6 of 6 with it first (a private
    sandbox corpus, 2026-12-03)."""
    text = " ".join(hooks.SESSION_START_INSTRUCTION.split())
    assert hooks.SESSION_START_INSTRUCTION.startswith(
        "Before you search or read files to answer a question about this project or to "
        'plan a change, call retrieve_decisions(query="…")'
    )
    assert hooks.SESSION_START_INSTRUCTION.index("\n") < hooks.SESSION_START_INSTRUCTION.index(
        "Sidegraph is a plugin"
    )
    assert text.index("retrieve_decisions(query=") < text.index("get_task_context(")
    assert "For files or symbols you are about to change, call get_task_context(files=[…])" in text
    # The order is for a question or a plan, not for every grep.
    assert "before any grep" not in text
    assert "When you need to find or understand" not in text


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_session_start_omits_empty_cached_map_without_rebuilding_toc(
    tmp_path, monkeypatch, capsys, host
):
    """``build_toc`` walks every domain; SessionStart only needs its ``unratified`` section,
    which is a few global-mistake lines. Reading it through the full build made every session
    start pay for the per-domain counts twice (the sync pass and this one)."""
    import sidegraph.retrieval as retrieval
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.schema import Domain, Provenance
    from sidegraph.store import Store
    from sidegraph.store_layout import MEMORY_GUARD_LINE
    from tests.store_record_support import _decision

    db = tmp_path / "s.db"
    store = Store(db)
    d = store.add_domain(
        Domain(
            slug="payments",
            title="Payments",
            summary="Handles settlement.",
            provenance=Provenance(source="manual"),
        )
    )
    store.ratify_domains(accept=[d.domain_id])
    store.add_decision(_decision("Record settlement policy"))
    store.set_meta(
        TOC_CACHE_KEY,
        json.dumps(
            {
                "domains": [
                    {
                        "slug": "payments",
                        "title": "Payments",
                        "summary": "Handles settlement.",
                        "parent_slug": None,
                        "mistakes": 0,
                        "subdomains": 0,
                    }
                ],
                "global_mistakes": [],
            }
        ),
    )
    calls: list[int] = []
    real_build_toc = retrieval.build_toc

    def spy(*args, **kwargs):
        calls.append(1)
        return real_build_toc(*args, **kwargs)

    monkeypatch.setattr(retrieval, "build_toc", spy)
    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(tmp_path / "no-graph.json"))  # reader=None
    monkeypatch.setenv("SIDEGRAPH_HOST", host)
    event_key = "hook_event_name" if host == "codex" else "hookEventName"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({event_key: "SessionStart"})))
    hooks.session_start()

    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(f"{hooks.SESSION_START_INSTRUCTION}\n\n{hooks.version_line()}")
    assert "# Sidegraph — project memory" not in ctx
    assert MEMORY_GUARD_LINE not in ctx
    assert "Record settlement policy" not in ctx
    assert calls == []


def test_session_start_standing_instruction_precedes_cached_map(tmp_path, monkeypatch, capsys):
    """The introduction leads the injected context, ahead of the cached map."""
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.schema import DecisionKind, Domain, Provenance, Scope
    from sidegraph.store import Store
    from tests.store_record_support import _decision

    db = tmp_path / "s.db"
    store = Store(db)
    d = store.add_domain(
        Domain(
            slug="payments",
            title="Payments",
            summary="Handles settlement and refunds.",
            provenance=Provenance(source="manual"),
        )
    )
    store.ratify_domains(accept=[d.domain_id])
    store.add_decision(
        _decision("Do not retry settled payments", kind=DecisionKind.GOTCHA, scope=Scope.GLOBAL)
    )
    store.set_meta(
        TOC_CACHE_KEY,
        json.dumps(
            {
                "domains": [
                    {
                        "slug": "payments",
                        "title": "Payments",
                        "summary": "Handles settlement and refunds.",
                        "parent_slug": None,
                        "mistakes": 0,
                        "subdomains": 0,
                    }
                ],
                "global_mistakes": [],
            }
        ),
    )

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(tmp_path / "no-graph.json"))  # reader=None
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(hooks.SESSION_START_INSTRUCTION)
    assert ctx.index(hooks.SESSION_START_INSTRUCTION) < ctx.index("# Sidegraph — project memory")
    assert "Do not retry settled payments" in ctx


def test_session_start_standing_instruction_precedes_fallback_map(tmp_path, monkeypatch, capsys):
    """The introduction also leads the community fallback when there are no domains."""
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(hooks.SESSION_START_INSTRUCTION)
    assert ctx.index(hooks.SESSION_START_INSTRUCTION) < ctx.index("## Communities")


def test_session_start_falls_back_to_legacy_map_when_cache_has_no_domains(
    tmp_path, monkeypatch, capsys
):
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.store import Store

    db = tmp_path / "s.db"
    store = Store(db)
    store.set_meta(TOC_CACHE_KEY, json.dumps({"domains": [], "global_mistakes": []}))

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "## Domains" not in ctx
    assert "## Communities" in ctx  # legacy top_tier_map rendered instead


def test_session_start_malformed_toc_cache_degrades_to_legacy_map(tmp_path, monkeypatch, capsys):
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.store import Store

    db = tmp_path / "s.db"
    store = Store(db)
    store.set_meta(TOC_CACHE_KEY, "not valid json")

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "## Communities" in ctx  # never crashes; degrades to legacy map


def test_session_start_malformed_toc_shape_degrades_to_legacy_map_not_empty(
    tmp_path, monkeypatch, capsys
):
    """Valid JSON, truthy ``domains``, but the wrong inner shape (not a list of dicts) must
    make ``render_toc`` raise -- caught locally so the hook falls back to the legacy
    ``top_tier_map``, not all the way out to the outer handler's ``{}`` (which would lose
    the store-only content too, not just the domain TOC).

    Stamps ``last_synced_graph_version`` to the fixture's own sync stamp first so the lazy
    sync inside ``session_start`` is a no-op and does not itself overwrite the malformed
    cache with a freshly (validly) rebuilt one before the read-back below."""
    from sidegraph.engine.reader import GraphifyReader
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.store import Store
    from sidegraph.sync import LAST_SYNCED_KEY

    db = tmp_path / "s.db"
    store = Store(db)
    store.set_meta(LAST_SYNCED_KEY, GraphifyReader(FIXTURE).sync_stamp())
    store.set_meta(
        TOC_CACHE_KEY,
        json.dumps({"domains": "not-a-list-of-dicts", "global_mistakes": []}),
    )

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    assert out != {}  # never degrades all the way to a blank payload
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "## Communities" in ctx  # legacy map rendered, not a crash


def test_session_start_malformed_toc_keeps_repo_decisions(tmp_path, monkeypatch, capsys):
    from sidegraph.retrieval import TOC_CACHE_KEY
    from sidegraph.store import Store
    from tests.store_record_support import _decision

    db = tmp_path / "s.db"
    with Store(db) as store:
        store.add_decision(_decision("Keep settlement and refunds separate"))
        store.set_meta(TOC_CACHE_KEY, json.dumps({"domains": "bad-shape"}))

    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(tmp_path / "no-graph.json"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()

    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "## Recorded decisions" in ctx
    assert "Keep settlement and refunds separate" in ctx


def _store_with_pending(tmp_path):
    from datetime import UTC, datetime

    from sidegraph.schema import Decision, DecisionKind, DecisionStatus, Provenance
    from sidegraph.store import Store

    store = Store(tmp_path / "s.db")
    store.add_decision(
        Decision(
            title="t",
            kind=DecisionKind.ADR,
            status=DecisionStatus.PROPOSED,
            context="c",
            choice="ch",
            valid_from=datetime.now(UTC),
            provenance=Provenance(source="agent"),
        )
    )
    return store


def test_session_start_shows_pending_ratification_line(tmp_path, monkeypatch, capsys):
    _store_with_pending(tmp_path)
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(tmp_path / "no-graph.json"))  # reader=None
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "1 record(s) awaiting ratification" in ctx
    assert "(1 decisions, 0 facts, 0 domains; oldest 0 days)" in ctx


def test_session_start_no_pending_line_when_queue_empty(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "awaiting ratification" not in ctx


def test_session_start_ratify_nudge_off_suppresses_line(tmp_path, monkeypatch, capsys):
    _store_with_pending(tmp_path)
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("SIDEGRAPH_RATIFY_NUDGE", "off")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "awaiting ratification" not in ctx


def test_session_start_pending_count_failure_keeps_map(tmp_path, monkeypatch, capsys):
    _store_with_pending(tmp_path)
    monkeypatch.setenv("SIDEGRAPH_DB", str(tmp_path / "s.db"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr("sidegraph.store.Store.pending_ratification_counts", boom)
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]  # map survived, no crash
    assert "awaiting ratification" not in ctx


def test_session_start_malformed_graph_degrades_to_store_only(tmp_path, monkeypatch, capsys):
    from sidegraph.schema import Decision, DecisionKind, DecisionStatus, Provenance, Scope
    from sidegraph.store import Store

    # a store with a global constraint (store-only content, needs no reader)
    db = tmp_path / "s.db"
    Store(db).add_decision(
        Decision(
            title="Trading Core stays async",
            kind=DecisionKind.CONSTRAINT,
            status=DecisionStatus.ACCEPTED,
            scope=Scope.GLOBAL,
            context="c",
            choice="ch",
            valid_from=datetime.now(UTC),
            provenance=Provenance(source="manual"),
        )
    )
    # valid JSON but the wrong shape (nodes is a str -> AttributeError on parse)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"built_at_commit": "x", "nodes": "not-a-list"}))
    monkeypatch.setenv("SIDEGRAPH_DB", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(bad))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]["additionalContext"]  # NOT {} — store-only survived
    assert "Trading Core" in ctx
    assert "get_task_context" in ctx


# -- D7.2: double-injection dedupe (E7 observation) ----------------------------------------


def _run_session_start(monkeypatch, capsys, db, session_id=None, *, source=None):
    monkeypatch.setenv("SIDEGRAPH_DIR", str(db))
    payload = {"session_id": session_id} if session_id is not None else {}
    if source is not None:
        payload["source"] = source
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    hooks.session_start()
    return json.loads(capsys.readouterr().out)


def test_second_session_start_within_window_same_session_is_silent(tmp_path, monkeypatch, capsys):
    db = _existing_store(tmp_path / "s.db")
    first = _run_session_start(monkeypatch, capsys, db, session_id="dup-1")
    assert "hookSpecificOutput" in first  # the first call emits normally

    second = _run_session_start(monkeypatch, capsys, db, session_id="dup-1")
    assert second == {}  # the duplicate exits silently


@pytest.mark.parametrize(
    ("first_source", "second_source", "delivered"),
    [
        ("startup", "compact", True),
        ("compact", "compact", False),
        (None, "compact", False),
        (None, None, False),
        ("startup", None, False),
    ],
    ids=["new-source", "same-source", "old-ledger", "both-absent", "incoming-absent"],
)
def test_session_start_duplicate_respects_the_notice_source(
    tmp_path, monkeypatch, capsys, first_source, second_source, delivered
):
    """The four duplicate guards keep same-source and two-field ledger compatibility."""
    from sidegraph.host import hook_log
    from sidegraph.store import Store

    now = datetime(2026, 11, 20, 9, tzinfo=UTC)
    instant = now

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant

    monkeypatch.setattr(hooks, "datetime", Clock)
    db = _existing_store(tmp_path / ".sidegraph")
    if first_source is None and second_source is not None:
        with Store(db) as store:
            store.set_meta(hooks._SESSION_START_KEY, f"same|{now.isoformat()}")
    else:
        first = _run_session_start(monkeypatch, capsys, db, "same", source=first_source)
        assert "hookSpecificOutput" in first
    before = hook_log.read_runs(db)
    instant += timedelta(seconds=5)
    second = _run_session_start(monkeypatch, capsys, db, "same", source=second_source)
    rows = hook_log.read_runs(db)
    assert len(rows) == len(before) + 1
    assert rows[:-1] == before
    row = rows[-1]
    assert row.hook == "SessionStart"
    if delivered:
        assert "hookSpecificOutput" in second
        assert (row.outcome, row.detail) == ("delivered", None)
    else:
        assert second == {}
        assert (row.outcome, row.detail) == ("empty", "duplicate")


def test_session_start_emits_for_a_different_session_id(tmp_path, monkeypatch, capsys):
    db = _existing_store(tmp_path / "s.db")
    _run_session_start(monkeypatch, capsys, db, session_id="dup-2a")
    second = _run_session_start(monkeypatch, capsys, db, session_id="dup-2b")
    assert "hookSpecificOutput" in second  # a different session is never a duplicate


def test_session_start_emits_again_after_dedupe_window_expires(tmp_path, monkeypatch, capsys):
    from sidegraph.store import Store

    db = tmp_path / "s.db"
    stale = (datetime.now(UTC) - timedelta(seconds=61)).isoformat()
    monkeypatch.setenv("SIDEGRAPH_DIR", str(db))
    Store(db).set_meta(hooks._SESSION_START_KEY, f"dup-3|{stale}")

    out = _run_session_start(monkeypatch, capsys, db, session_id="dup-3")
    assert "hookSpecificOutput" in out  # window expired -- not a duplicate


def test_session_start_naive_stamp_is_not_suppressed_and_self_heals(tmp_path, monkeypatch, capsys):
    """CORRECTION-6 (code review): a naive-but-parseable prev_stamp used to raise
    TypeError on the `now - prev_dt` subtraction, escape past the inner except (which only
    catches ValueError), and skip the set_meta write entirely -- the ledger got stuck on
    the bad stamp forever. Fixed: treated as "not a duplicate", AND the ledger
    self-heals (rewritten to a fresh, valid, AWARE stamp) so the next call compares
    correctly."""
    from sidegraph.store import Store

    db = tmp_path / "s.db"
    naive = datetime.now().isoformat()  # no tzinfo -- schema requires aware, this doesn't have it
    monkeypatch.setenv("SIDEGRAPH_DIR", str(db))
    Store(db).set_meta(hooks._SESSION_START_KEY, f"dup-naive|{naive}")

    out = _run_session_start(monkeypatch, capsys, db, session_id="dup-naive")
    assert "hookSpecificOutput" in out  # not suppressed

    store = Store(db)
    raw = store.get_meta(hooks._SESSION_START_KEY)
    _, _, rewritten_stamp = raw.partition("|")
    assert datetime.fromisoformat(rewritten_stamp).tzinfo is not None  # self-healed to aware
    store.close()


def test_session_start_dedupe_ignores_payload_without_session_id(tmp_path, monkeypatch, capsys):
    """Every existing session_start test omits session_id entirely — the dedupe guard
    must never touch that path (design D7.2 is gated on a real session id)."""
    db = _existing_store(tmp_path / "s.db")
    first = _run_session_start(monkeypatch, capsys, db)
    second = _run_session_start(monkeypatch, capsys, db)
    assert "hookSpecificOutput" in first
    assert "hookSpecificOutput" in second  # never silenced without a session id


def test_session_start_duplicate_helper_never_raises_on_store_failure(monkeypatch):
    """Direct unit test of `_session_start_duplicate`'s own resilience (best-effort, per
    its docstring): a `get_meta` failure returns False (never a duplicate) rather than
    propagating -- this is what actually protects `session_start()`'s call site, which has
    no wrapping try/except of its own around this call. The read fails first here, so the
    write path is covered by the next test."""

    class _BrokenStore:
        def get_meta(self, key):
            raise RuntimeError("boom")

        def set_meta(self, key, value):
            raise RuntimeError("boom")

    assert hooks._session_start_duplicate(_BrokenStore(), "s1", datetime.now(UTC)) is False


def test_session_start_duplicate_helper_never_raises_when_the_atomic_write_fails():
    """The lock-free read succeeds (an empty ledger), so the decision reaches
    ``update_meta_if`` -- the path every first start takes. A failure there (a lock timeout
    after the busy wait) is "not a duplicate", never an exception out of the hook."""

    class _LockedStore:
        def get_meta(self, key):
            return None

        def update_meta_if(self, key, decide):
            raise RuntimeError("database is locked")

    assert hooks._session_start_duplicate(_LockedStore(), "s1", datetime.now(UTC)) is False


def test_session_start_duplicate_ignores_a_stamp_far_in_the_future(tmp_path):
    """A future stamp is not a duplicate: the ledger is re-stamped with `now`."""
    from sidegraph.store import Store

    store = Store(tmp_path / "s.db")
    now = datetime.now(UTC)
    future = (now + timedelta(hours=1)).isoformat()
    store.set_meta(hooks._SESSION_START_KEY, f"dup-future|{future}")

    assert hooks._session_start_duplicate(store, "dup-future", now) is False
    assert store.get_meta(hooks._SESSION_START_KEY) == f"dup-future|{now.isoformat()}"
    store.close()


def test_session_start_duplicate_true_for_a_recent_same_session_stamp(tmp_path):
    from sidegraph.store import Store

    store = Store(tmp_path / "s.db")
    now = datetime.now(UTC)
    store.set_meta(
        hooks._SESSION_START_KEY, f"dup-recent|{(now - timedelta(seconds=10)).isoformat()}"
    )

    assert hooks._session_start_duplicate(store, "dup-recent", now) is True
    store.close()


def test_session_start_duplicate_tolerates_a_stamp_one_second_ahead(tmp_path):
    """A parallel sibling hook may commit a later `now` first: a genuine duplicate can
    carry a small negative age and must still be suppressed."""
    from sidegraph.store import Store

    store = Store(tmp_path / "s.db")
    now = datetime.now(UTC)
    store.set_meta(hooks._SESSION_START_KEY, f"dup-skew|{(now + timedelta(seconds=1)).isoformat()}")

    assert hooks._session_start_duplicate(store, "dup-skew", now) is True
    store.close()


# --- a stale graph says so ------------------------------------------------------------------
# see design/superpowers/specs/2026-10-01-stale-graph-visible-design.md (D4, T9-T10)


def _session_context(fx, tmp_path, monkeypatch, capsys) -> str:
    """Run SessionStart over a repository from ``tests.graph_repo_support`` and return the
    additionalContext it printed."""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(fx.repo))
    monkeypatch.setenv("SIDEGRAPH_DIR", str(_existing_store(tmp_path / "store")))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(fx.graph))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    hooks.session_start()
    out = json.loads(capsys.readouterr().out)
    return out["hookSpecificOutput"]["additionalContext"]


def test_session_start_says_the_graph_is_stale(tmp_path, monkeypatch, capsys):
    """T9. Red against unfixed code: no line about the graph at all."""
    from tests.graph_repo_support import stale_repo

    fx = stale_repo(tmp_path)

    ctx = _session_context(fx, tmp_path, monkeypatch, capsys)

    assert "the code graph is stale" in ctx
    assert f"built at {fx.first[:7]}, 1 commit behind HEAD, 1 file changed since" in ctx
    assert "graphify update ." in ctx


def test_session_start_is_silent_about_a_fresh_graph(tmp_path, monkeypatch, capsys):
    """T10. Red against nothing: a guard against a line on every session (mutation M4)."""
    from tests.graph_repo_support import make_repo

    fx = make_repo(tmp_path)

    ctx = _session_context(fx, tmp_path, monkeypatch, capsys)

    assert "the code graph is stale" not in ctx
    assert "graphify update" not in ctx


def test_session_start_is_silent_when_the_comparison_is_unknown(tmp_path, monkeypatch, capsys):
    from tests.graph_repo_support import stale_repo, write_graph

    fx = stale_repo(tmp_path)
    write_graph(fx.graph, "abc123", ["pkg/m.py"])  # not a full commit id

    ctx = _session_context(fx, tmp_path, monkeypatch, capsys)

    assert "the code graph is stale" not in ctx


def test_session_start_survives_a_failing_freshness_check(tmp_path, monkeypatch, capsys):
    """The stale line has its own try/except: a failure there must never cost the map."""
    from tests.graph_repo_support import stale_repo

    fx = stale_repo(tmp_path)

    def boom(self, *a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr("sidegraph.engine.reader.GraphifyReader.freshness", boom)

    ctx = _session_context(fx, tmp_path, monkeypatch, capsys)

    assert "get_task_context" in ctx
    assert "the code graph is stale" not in ctx


def test_later_zero_domain_sessions_do_not_repeat_the_setup_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Guard against a runtime reminder: the name-domains-offer design keeps it in setup."""
    from sidegraph.store import Store

    db = _existing_store(tmp_path / ".sidegraph")
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    for session in ("onboarding-first", "onboarding-later"):
        out = _run_session_start(monkeypatch, capsys, db, session_id=session)
        context = out["hookSpecificOutput"]["additionalContext"]
        assert "## Communities" in context
        assert "sidegraph:name-domains" not in json.dumps(out)
        assert len(context) <= hooks.HOOK_CONTEXT_MAX_CHARS
        assert len((json.dumps(out) + "\n").encode()) <= hooks.SESSION_START_OUTPUT_BUDGET
    store = Store(db)
    try:
        assert list(store.iter_domains()) == []
    finally:
        store.close()


@pytest.mark.parametrize("source", ["startup", "compact", "clear"])
@pytest.mark.parametrize("codex", [False, True])
def test_sent_state_reset_precedes_duplicate_gate(tmp_path, monkeypatch, capsys, source, codex):
    from sidegraph.store import Store

    thread = "12345678-1234-1234-1234-123456789abc"
    canonical = f"rollout-2026-11-08T10-00-00-{thread}" if codex else "session-main"
    db = _existing_store(tmp_path / ".sidegraph")
    monkeypatch.setenv("SIDEGRAPH_DIR", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    if codex:
        monkeypatch.setenv("SIDEGRAPH_HOST", "codex")
    payload = {"session_id": thread if codex else canonical, "source": source}
    if codex:
        payload["transcript_path"] = str(tmp_path / f"{canonical}.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    hooks.session_start()
    capsys.readouterr()
    main_keys = (
        {f"mcp_sent:{canonical}:-:r1", f"mcp_sent:{thread}:-:r2"}
        if codex
        else {f"mcp_sent:{canonical}:-:r1"}
    )
    keep_keys = {f"mcp_sent:{canonical}:a1:r1", f"mcp_sent:{thread}:a1:r2", "mcp_sent:other:-:r1"}
    with Store(db) as store:
        now = datetime.now(UTC).isoformat()
        for key in main_keys | keep_keys:
            store.set_meta(key, now)
    instant = datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant + timedelta(seconds=1)

    monkeypatch.setattr(hooks, "datetime", Clock)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    hooks.session_start()
    assert json.loads(capsys.readouterr().out) == {}
    with Store(db) as store:
        for key in main_keys:
            assert (store.get_meta(key) is not None) == (source == "startup")
        for key in keep_keys:
            assert store.get_meta(key) is not None


def test_session_start_expires_sent_state_with_telemetry_off(tmp_path, monkeypatch, capsys):
    from sidegraph.store import Store

    db = _existing_store(tmp_path / ".sidegraph")
    with Store(db) as store:
        store.set_meta("mcp_sent:old:-:r", (datetime.now(UTC) - timedelta(days=31)).isoformat())
        store.set_meta("mcp_sent:current:-:r", datetime.now(UTC).isoformat())
    monkeypatch.setenv("SIDEGRAPH_DIR", str(db))
    monkeypatch.setenv("SIDEGRAPH_GRAPH", str(FIXTURE))
    monkeypatch.setenv("SIDEGRAPH_TELEMETRY", "off")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id":"prune"}'))
    hooks.session_start()
    capsys.readouterr()
    with Store(db) as store:
        assert store.get_meta("mcp_sent:old:-:r") is None
        assert store.get_meta("mcp_sent:current:-:r") is not None


def test_t10_session_start_prunes_day_old_caller_rows(tmp_path, monkeypatch, capsys):
    from sidegraph.store import Store

    db = _existing_store(tmp_path / ".sidegraph")
    now = datetime.now(UTC)
    fresh = f"{(now - timedelta(hours=12)).isoformat()}|prune|a7"
    with Store(db) as store:
        store.set_meta("mcp_caller:old", f"{(now - timedelta(days=2)).isoformat()}|prune|-")
        store.set_meta("mcp_caller:fresh", fresh)
        store.set_meta("mcp_sent:keep:-:r", (now - timedelta(days=2)).isoformat())
    _run_session_start(monkeypatch, capsys, db, "prune", source="startup")
    with Store(db) as store:
        assert store.meta_with_prefix("mcp_caller:") == {"mcp_caller:fresh": fresh}
        assert store.get_meta("mcp_sent:keep:-:r") is not None
