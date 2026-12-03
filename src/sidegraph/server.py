"""The decision MCP — the tools agents call (Stage 1).

Engine-independent: this server exposes the owned store over MCP so decisions can be added,
superseded, and retrieved with no engine present yet. Anchor resolution against Graphify
arrives in Stage 3; retrieval merge + budgeting in Stage 4.

Run with ``uv run sidegraph-mcp`` (stdio transport).
"""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import os
import posixpath
import queue
import re
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from functools import wraps
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path, PurePosixPath
from types import EllipsisType, MappingProxyType
from typing import Annotated, Literal, cast, get_args

import anyio.to_thread
import mcp.types as mt
from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import FunctionTool, Tool, ToolResult
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from ulid import ULID

from . import delivery as delivery_ledger
from . import (
    domain_snapshot,
    drift_checks,
    md_sections,
    nearest_anchored,
    seed_ladder,
    worktree_seeds,
)
from .anchoring import anchor_descriptor, anchor_roots, orphan_reason, resolve_and_bind
from .anchoring import entity_summaries as _entity_summaries
from .capture import (
    AutoEligibility,
    RatifyPolicy,
    _anchor_signal,
    _auto_ratify,
    _bind_initiative,
    _bind_orphaned,
    _capture_commit,
    _clean_initiative,
    _resolves_to_live_decision,
    _session_id_fallback,
    _unknown_support_positions,
    auto_ratify_eligible,
    format_communities_sample,
    format_evidence_line,
    format_fact_proposal,
    format_path_prefixes,
    format_proposal,
    format_seed_anchors_sample,
    normalize_tags,
    parse_ratify_policy,
    propose,
    propose_facts,
    redact,
    resolve_session,
)
from .capture import propose_domains as _propose_domain_drafts
from .config import (
    CURRENT_SESSION,
    DEFAULT_GRAPH,
    UNATTRIBUTED_SESSION,
    _interrupted,
    _present_by_lstat,
    _repository_boundary,
    _store_project_root,
    borrowed_graph_candidate,
    default_graph_path,
    main_checkout_root,
    missing_store_message,
    path_is_file,
    path_state,
    repository_root,
    resolve_store_location,
)
from .domains import DEFAULT_CANDIDATE_LIMIT, collect_domain_candidates, community_group_path
from .emulation_types import Preparation, ToolEmulation
from .engine.reader import GraphifyReader, ReaderCache, open_borrowed_reader
from .freshness import staleness_phrase
from .githooks import GRAPH_REBUILD
from .input_limits import MAX_DRAFTS, InputLimitError, preflight_direct, preflight_drafts
from .lexical import (
    Evidence,
    LexicalIndex,
    Query,
    RecordKey,
    SearchDocument,
    analyse_query,
    literal_component_words,
)
from .lexical_generation import LexicalCacheKey
from .retrieval import (
    _STANDING_SUPERSEDE_HINT,
    MEMORY_GUARD_LINE,
    TOC_CACHE_KEY,
    RetrievalBudget,
    Seed,
    TaskContext,
    _entities_by_node,
    build_toc,
    proposal_surfaces,
    resolve_seeds,
)
from .retrieval import drill_down as _drill_down
from .retrieval import get_task_context as _retrieve
from .retrieval import query_structure as _query_structure
from .schema import (
    AnchorBinding,
    CheckedCodeFile,
    Decision,
    DecisionKind,
    DecisionStatus,
    DeclaredSection,
    DeclaredSectionFile,
    Descriptor,
    Domain,
    DomainStatus,
    DriftCheck,
    Entity,
    Fact,
    Provenance,
    Relation,
    Scope,
    file_anchor_descriptors,
    is_safe_record_id,
)
from .store import (
    _STORE_MOVED_OR_MISSING,
    FILE_BOUND_ORPHAN,
    VOLATILE_STALE_KEY,
    Store,
    SupersessionConflictError,
    UnknownSupportError,
    _has_existing_store,
    _is_derived_entity,
    settled_after_failure,
    settled_ratify_result,
)
from .store_layout import (
    LegacyStoreError,
    StoreLinkRefused,
    StoreRequirementError,
    is_expired,
    refuse_outside_store_link,
)
from .sync import (
    activate_accepted_domain,
    ensure_domain_membership,
    maybe_sync,
    report_as_dict,
    sync,
)
from .tool_rate_limit import ToolCallRateLimit
from .validation_errors import SafeWriteError
from .verify import find_store_project_repo, verify_snapshot
from .write_boundary import (
    CONFIGURATION_ERROR,
    WRITE_FAILURE,
    _arguments_validator,
    is_safe_write,
    safe_write,
    validate_write_arguments,
)


def _server_version() -> str:
    """Sidegraph's own installed package version, for FastMCP's ``serverInfo.version`` (Gate-5
    finding N1) — the ``initialize`` handshake previously fell through to fastmcp's default
    (its OWN package version, not ours), which misidentified sidegraph to any MCP client that
    surfaces server version. ``PackageNotFoundError`` (e.g. running from a source checkout
    with no installed distribution metadata) falls back to a clearly-synthetic placeholder
    rather than crashing server startup over a cosmetic field."""
    try:
        return _pkg_version("sidegraph")
    except PackageNotFoundError:
        return "0.0.0-dev"


mcp = FastMCP("sidegraph", version=_server_version())
mcp.add_middleware(ToolCallRateLimit())

# What every tool tells a host about itself. A host with an auto-reviewer (Codex) reviews an MCP
# call unless the tool is read-only, or non-destructive and closed-world: an unannotated tool
# takes the MCP defaults (destructive, open-world) and has had memory reads denied. No tool
# sends anything off the machine (``openWorldHint`` false) and none deletes a record
# (``destructiveHint`` false: the store is append-only, a write adds a record or closes one with
# ``valid_to``). ``readOnlyHint`` is true only for a tool that never changes a tracked file:
# index maintenance and bookkeeping in ``.sidegraph/index.db`` and the first open of a store
# do not count. Advice writes change what a person sees in the ratification queue and use
# the write boundary. The tools that run the lazy sync
# (``_synced_reader``) are not read-only: its moved rung can adopt a moved symbol into a tracked
# entity file. ``tests/test_server_borrowed_graph.py::test_t2_*`` holds the read-only set to it.
# Starting a local process with ``open_portal`` is a side effect too.
# see design/superpowers/specs/2026-10-04-tool-annotations-and-argument-names-design.md (D1, D2)
_READ_ONLY = mt.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_LOCAL_WRITE = mt.ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

# One process-wide store, created LAZILY on first use -- never as a side effect of merely
# importing this module. A bare eager `_store = Store(...)` at import time used to
# materialize a stray store (e.g. "sidegraph.db" in whatever the current working directory
# happened to be) just from `import sidegraph.server`, which is exactly the kind of
# import-time side effect a library module must not have. Path resolution is shared with
# the CLI and the Claude Code hooks via config.resolve_store_location (SIDEGRAPH_DIR primary,
# SIDEGRAPH_DB honored for back-compat, default ".sidegraph") -- see
# docs/reference/configuration.md. The server is a host surface: launched in a subdirectory,
# a relative store that is absent there is looked up in the ancestors, inside the repository
# (design/superpowers/specs/2026-10-01-subdirectory-launch-design.md D3).
_store: Store | None = None

# Guards `_get_store()`'s memoization (review Important-2b): fastmcp 3 dispatches sync
# @mcp.tool calls onto worker threads (see store.py's own threading note), so a cold-start
# process can have several requests race the check-then-set below at once. A bare
# `if _store is None: _store = Store(...)` is not atomic -- two threads can both observe
# None, both construct a Store (leaking the loser's open sqlite connection), and callers
# end up disagreeing on which instance is "the" store.
_store_lock = threading.Lock()

_PORTAL_MODULE = "sidegraph.portal"
_portal_lock = threading.Lock()
_portal_child: tuple[subprocess.Popen[bytes], int, str] | None = None


def _missing_store_setup(path: str) -> str | None:
    """Refuse implicit creation below or outside the selected logical Git root, and a store
    path that leaves its repository through a link."""
    try:
        refuse_outside_store_link(path)
    except StoreLinkRefused as error:
        return f"Sidegraph: the store path {error}"
    if not _present_by_lstat(path) and not _interrupted(path):
        parent = os.path.dirname(os.path.abspath(path))
        if _repository_boundary(parent) != parent:
            return missing_store_message(path)
    return None


def _get_store(*, existing_only: bool = False) -> Store:
    """Lazily create and memoize the process-wide Store on first actual use.

    A missing destination must sit directly in its logical Git root; otherwise explicit
    CLI initialization is required. Existing non-Git stores remain usable.
    An existing-only caller without a cached store owns its handle for that one call.

    Double-checked locking: the lock is only taken on the (rare) cold-start race window:
    once `_store` is set, every later call reads it lock-free.
    """
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                location = resolve_store_location(search_ancestors=True, warn_on_create=False)
                if existing_only:
                    return Store(location.path, existing_only=True)
                else:
                    setup = _missing_store_setup(location.path)
                    if setup is not None:
                        raise ValueError(setup)
                    _store = Store(location.path)
    return _store


def _refresh_store(store: Store | None = None) -> None:
    """Re-check the open store against the record files.

    A store that is not open yet is not refreshed: the tool body that needs it opens it, and a
    fresh open is current by construction. A filesystem error (``OSError``) does not fail the
    tool call: a git checkout, pull or compact creates and deletes record files while the digest
    walk lists and stats them, and the walk can lose that race. The reload is one transaction,
    so the previous index is intact; the tool answers from it, one line says so on stderr, and
    the next call checks again. Anything else (a schema mismatch, an index failure) propagates:
    a tool call fails loudly rather than answer from an index it could not verify.
    see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D4)
    """
    if store is None:
        store = _store
    if store is None:
        return
    try:
        store.refresh_if_stale()
    except OSError as exc:
        print(
            f"sidegraph: could not re-check the record files ({exc}); "
            "answering from the previous index",
            file=sys.stderr,
        )


class _RefreshStore(Middleware):
    """Before every tool call, bring the open store up to date with the record files on disk.

    ``_get_store()`` memoizes one ``Store`` for the life of the process and a ``Store`` checks
    the record files only when it is constructed, so a record that arrives mid-session (a
    ``git pull``, a teammate's write through another process) would stay invisible to every tool
    until a restart. Middleware, not a call inside ``_get_store()``: that accessor runs two or
    three times per tool, once after ``maybe_sync`` in ``get_task_context``, where a rebuild
    would reset the synced bindings right before retrieval. Middleware also covers every tool,
    including one added later, without a decorator anyone could forget. The check is a digest
    walk with a rebuild only when the files changed; it runs on a worker thread so the event loop
    never waits on the store's lock.
    see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D4)
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        await anyio.to_thread.run_sync(_refresh_store)
        return await call_next(context)


mcp.add_middleware(_RefreshStore())


# The tools that take seeds (``files`` / ``entities``): the only ones that also accept
# ``paths`` and ``seeds``. Broader aliasing would hide a real mistake on a tool that has no
# such parameter.
_SEED_TOOLS = frozenset({"get_task_context", "query_decisions", "query_structure"})
# The extensions that make a seed without a ``/`` a file path. A list, not "any short suffix":
# ``Store.close`` and ``View.body`` end in what looks like a suffix and are symbols. Lowercase;
# a seed's extension is lowercased before the lookup. Single letters that are also common member
# names (``m``, ``r``, ``d``) are left out.
_FILE_EXTENSIONS = frozenset(
    """
    py pyi pyx ipynb js jsx mjs cjs ts tsx vue svelte java kt kts scala groovy gradle swift go rs
    rb php cs c h cc cpp cxx hh hpp mm dart lua pl ex exs erl hs ml clj zig nim jl sql sh bash zsh
    ps1 bat proto graphql tf cmake mk
    json jsonc yaml yml toml ini cfg conf env properties xml plist lock csv tsv
    md mdx rst adoc txt tex html htm css scss sass less svg pdf log
    """.split()  # noqa: SIM905 -- a word list reads better than 100 quoted strings
)
_NO_FREE_TEXT_QUERY = (
    "There is no free-text query: pass files or entities. intent is only a label for statistics."
)


def _seed_strings(name: str, value: object) -> list[str]:
    """The strings in a ``paths`` / ``seeds`` argument: a list of them, or one bare string. A
    string that starts with ``[`` and parses as a JSON list of strings is that list (an agent
    passed the list as its text); any other string, whatever it looks like, is one seed."""
    if isinstance(value, str):
        if value.startswith("["):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):  # nesting too deep for the parser: not a list
                return [value]
            if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
                return parsed
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise ToolError(f"`{name}` must be a list of strings, or one string.")


def _looks_like_a_path(seed: str) -> bool:
    """A seed with no whitespace that holds a ``/``, or ends in a known file extension
    (:data:`_FILE_EXTENSIONS`), is a file path; a symbol (``RetryPolicy``, ``Store.close``), an
    issue id (``ABC-42``) or free text is not.
    see design/superpowers/specs/2026-10-04-tool-annotations-and-argument-names-design.md (D3, A1)
    """
    if re.search(r"\s", seed) is not None:
        return False
    if "/" in seed:
        return True
    _, dot, extension = seed.rpartition(".")
    return bool(dot) and extension.lower() in _FILE_EXTENSIONS


def _extend(args: dict, key: str, routed: list) -> None:
    """Append ``routed`` to ``args[key]``, order kept and duplicates dropped. A value of any
    other type than a list is left for the tool's own validation to refuse."""
    if not routed:
        return
    current = args.get(key)
    if current is not None and not isinstance(current, list):
        return
    merged: list = []
    for item in [*(current or []), *routed]:
        if item not in merged:
            merged.append(item)
    args[key] = merged


def _check_entity_fields(entities: object) -> None:
    """Refuse an ``entities`` item whose ``name`` or ``file_path`` is not text (``null`` is a
    missing field and passes). Without it ``{"name": 5}`` reached ``.strip()`` as an unhandled
    ``AttributeError``. An item that is not a dict is left for the tool's own validation."""
    if not isinstance(entities, list):
        return
    for index, item in enumerate(entities):
        if not isinstance(item, dict):
            continue
        for field in ("name", "file_path"):
            value = item.get(field)
            if value is not None and not isinstance(value, str):
                raise ToolError(
                    f"`entities[{index}].{field}` must be a string, got {type(value).__name__}."
                )


def _route_seed_aliases(args: dict) -> dict:
    """``paths`` is ``files``; each ``seeds`` item goes to ``files`` or, as ``{"name": seed}``,
    to ``entities`` by its shape. Both are appended to any explicit ``files`` / ``entities``."""
    args = dict(args)
    _check_entity_fields(args.get("entities"))
    files: list[str] = []
    entities: list[dict] = []
    if "paths" in args:
        files += _seed_strings("paths", args.pop("paths"))
    if "seeds" in args:
        for seed in _seed_strings("seeds", args.pop("seeds")):
            if _looks_like_a_path(seed):
                files.append(seed)
            else:
                entities.append({"name": seed})
    _extend(args, "files", files)
    _extend(args, "entities", entities)
    return args


def _unknown_argument_error(tool: str, unknown: list[str], parameters: list[str]) -> ToolError:
    """The error for an argument that is not a parameter: it names the argument and lists the
    ones the tool has, so an agent can correct itself in one retry."""
    names = ", ".join(f"`{u}`" for u in unknown)
    noun = "argument" if len(unknown) == 1 else "arguments"
    listed = (
        f"Its parameters are: {', '.join(parameters)}." if parameters else "It takes no parameters."
    )
    message = f"Unknown {noun} {names} for `{tool}`. {listed}"
    if "task" in unknown and tool in _SEED_TOOLS:
        message += f"\n{_NO_FREE_TEXT_QUERY}"
    return ToolError(message)


_WRITE_TOOLS = frozenset(
    {
        "record_drift_check",
        "add_decision",
        "supersede_decision",
        "retire_decision",
        "add_fact",
        "supersede_fact",
        "propose_decisions",
        "ratify",
        "advise_ratification",
        "add_domain",
        "supersede_domain",
        "propose_domains",
        "sync_anchors",
        "add_anchors",
    }
)
_READ_TOOLS = frozenset(
    {
        "list_facts",
        "find_entity",
        "get_entity_history",
        "list_proposed",
        "list_domain_candidates",
        "list_domains",
        "verify_store",
    }
)
_LAZY_READ_TOOLS = frozenset(
    {
        "retrieve_decisions",
        "get_task_context",
        "query_structure",
        "query_decisions",
        "drill_down",
        "open_portal",
    }
)


def _classify_tool(tool: Tool) -> bool:
    """Classify only audited names, annotations and exact registered callable identities."""
    if not isinstance(tool, FunctionTool):
        raise ToolError(CONFIGURATION_ERROR)
    expected = _REGISTERED_CALLABLES.get(tool.name)
    fn = tool.fn
    annotations = tool.annotations
    if (
        expected is None
        or fn is not expected
        or annotations is None
        or annotations.destructiveHint is not False
        or annotations.openWorldHint is not False
    ):
        raise ToolError(CONFIGURATION_ERROR)
    if tool.name in _READ_TOOLS and annotations.readOnlyHint is True:
        return False
    if tool.name in _LAZY_READ_TOOLS and annotations.readOnlyHint is False:
        return False
    if tool.name in _WRITE_TOOLS and annotations.readOnlyHint is False and is_safe_write(fn):
        return True
    raise ToolError(CONFIGURATION_ERROR)


class _ArgumentNames(Middleware):
    """Accept the argument names agents try, and refuse the rest with a message they can act on.

    The seed tools take ``paths`` as ``files`` and route each ``seeds`` item by shape (a path to
    ``files``, anything else to ``entities``). ``task`` is not an alias: ``intent`` is a
    statistics label that never affects the answer, and the field's ``task`` values were
    queries, so renaming one into the other would turn a query into a seedless call that looks
    successful; it gets the unknown-argument error with a line saying there is no free-text
    query. Read tools name an unknown argument and list their real parameters. Logical
    writes keep parameter help but never repeat the unknown name. Their identity-bound
    registration, raw admission and argument-only validation run before dispatch; guarded
    callables stop arbitrary exception text from reaching framework warning/error logging.
    Nothing is dropped silently.
    see design/superpowers/specs/2026-10-04-tool-annotations-and-argument-names-design.md (D3)
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        fastmcp_context = context.fastmcp_context
        if fastmcp_context is None:
            raise ToolError(CONFIGURATION_ERROR)
        try:
            tool = await fastmcp_context.fastmcp.get_tool(context.message.name)
        except NotFoundError:
            tool = None
        except Exception:
            raise ToolError(CONFIGURATION_ERROR) from None
        if tool is None:
            if context.message.name not in _REGISTERED_CALLABLES:
                raise ToolError("Unknown tool. Call tools/list for available tools.")
            raise ToolError(CONFIGURATION_ERROR)
        write = _classify_tool(tool)
        sent = context.message.arguments or {}
        args = _route_seed_aliases(sent) if tool.name in _SEED_TOOLS else sent
        parameters = list((tool.parameters or {}).get("properties", {}))
        unknown = [name for name in args if name not in parameters]
        if unknown:
            if write:
                raise ToolError(
                    "Unknown write argument. Its parameters are: " + ", ".join(parameters) + "."
                )
            raise _unknown_argument_error(tool.name, unknown, parameters)
        if write:
            validate_write_arguments(tool, args)
            if _store is None:
                # Refuse before the body guard masks arbitrary exceptions. This check opens
                # nothing; actual lazy creation stays in _get_store, after validation.
                try:
                    location = resolve_store_location(search_ancestors=True, warn_on_create=False)
                    setup = _missing_store_setup(location.path)
                except Exception:
                    raise ToolError(WRITE_FAILURE) from None
                if setup is not None:
                    raise ToolError(setup)
        if args is not sent and args != sent:
            message = context.message.model_copy(update={"arguments": args})
            context = context.copy(message=message)
        result = await call_next(context)
        payload = result.structured_content
        if isinstance(payload, dict) and (
            (
                tool.name == "sync_anchors"
                and payload.get("synced") is False
                and isinstance(payload.get("error"), str)
            )
            or (tool.name == "add_anchors" and payload == {"error": "unknown record"})
        ):
            return result.model_copy(update={"is_error": True})
        return result


mcp.add_middleware(_ArgumentNames())


def _commit_hint(store: Store) -> str | None:
    """The sentence a write tool adds to its result: the store sits inside a git repository, so
    a record in it is stranded on this checkout until the change that produced it is committed.
    ``None`` outside a repository, and ``None`` for a store whose real location lies outside it
    (git commits a link, not the records behind it, so the advice would be false). The second
    case is a safeguard: a store path that leaves its repository through a link is refused when
    the store opens, so no store reaches this function that way. The prefix
    is the store's path relative to the repository root, lexical like ``repository_root``: no
    subprocess, and a symlinked store keeps the name its project knows it by.
    # see design/superpowers/specs/2026-10-02-stranded-store-writes-design.md (D3)"""
    try:
        root = repository_root(store.path)
        if root is None:
            return None
        if not Path(store.path).resolve().is_relative_to(root.resolve()):
            return None  # safeguard: see the docstring
        prefix = Path(os.path.abspath(store.path)).relative_to(root).as_posix()
    except (OSError, ValueError):
        return None
    return (
        f"Commit {prefix}/ in the same change as the work that produced this record, so it "
        "reaches other checkouts and teammates."
    )


def _with_commit_hint(store: Store, result: dict) -> dict:
    """``result`` with a ``commit_hint`` key when the store is inside a repository."""
    hint = _commit_hint(store)
    if hint is not None:
        result["commit_hint"] = hint
    return result


def _hint_elements(store: Store, results: list[dict], status: str) -> list[dict]:
    """``results`` with a ``commit_hint`` on each element whose ``status`` is ``status`` (the one
    that wrote a record), when the store is inside a repository."""
    hint = _commit_hint(store)
    if hint is not None:
        for element in results:
            if element.get("status") == status:
                element["commit_hint"] = hint
    return results


def _graph_path(store: Store | None = None) -> str:
    """The graph ``_load_reader()`` reads: ``$SIDEGRAPH_GRAPH`` (empty counts as unset) or
    ``graphify-out/graph.json``, a relative value resolved against the store's project --
    the same rule as the CLI, so both always read the graph belonging to the store they
    write to. Factored out so ``sync_anchors`` can name where it looked."""
    return str(default_graph_path((store or _get_store()).path))


# The server lives for the whole host session, so it keeps the reader it built while the graph
# file is unchanged instead of parsing the same ``graph.json`` on every tool call. Both the store's
# own graph and a worktree's borrowed one go through it.
# see design/superpowers/specs/2026-11-16-mcp-reader-reuse-design.md (D2)
_READERS = ReaderCache()


def _load_reader(store: Store | None = None) -> GraphifyReader | None:
    """Best-effort reader over the store's own graph (see :func:`_graph_path`). None if absent.
    The reader is shared by every call while ``graph.json`` is unchanged (``_READERS``).
    see design/superpowers/specs/2026-11-16-mcp-reader-reuse-design.md (D2)"""
    try:
        return _READERS.get(_graph_path(store))
    except Exception:
        return None


def _unreadable_graph_error(store: Store) -> str:
    """``sync_anchors``'s error when no reader could be built: names the resolved path and,
    when the same relative value exists beside the process cwd, says how to use it."""
    value = os.environ.get("SIDEGRAPH_GRAPH") or DEFAULT_GRAPH
    try:
        graph = _graph_path(store)
    except OSError:  # a relative store path resolves against the cwd, which is unreadable
        return f"graph not readable ({value})"
    msg = f"graph not readable ({graph})"
    if os.path.isabs(value):
        return msg
    try:
        here = Path(os.path.abspath(value))  # getcwd() raises when the cwd is unreadable
    except OSError:
        return msg
    if (
        str(here) != graph
        and path_state(Path(graph))
        == "missing"  # a corrupt or unreadable graph is not a missing one
        and path_is_file(here)
    ):
        msg += (
            f"; {here} exists beside the server's cwd -- "
            "set SIDEGRAPH_GRAPH to an absolute path to use it"
        )
    return msg


# The only legal AnchorBinding.relation values (Relation is a Literal, not an enum) — used
# to validate `anchors[i]["relation"]` BEFORE any store write (see _validate_anchors).
_VALID_RELATIONS = frozenset(get_args(Relation))


def _redact_fields(*fields: str | None) -> tuple[list[str | None], int]:
    """Scrub every text field through ``capture.redact`` (``None`` passes through).

    The direct write paths (``add_decision``/``supersede_decision``) used to commit their
    text verbatim while the propose/import pipelines redacted first — a gap against the
    redact-first rule for a repo-committed store (2026-07-10 audit). Returns
    ``(clean_fields, total_replacement_count)``.
    """
    out: list[str | None] = []
    total = 0
    for field in fields:
        if field is None:
            out.append(None)
        else:
            clean, n = redact(field)
            out.append(clean)
            total += n
    return out, total


def _validate_anchors(anchors: list[dict] | None) -> None:
    """Raise ``ValueError`` before any store write if the anchor list is invalid: an anchor's
    ``relation`` is not a legal ``Relation``; a named anchor's ``(name, file_path)`` is not a
    valid ``Descriptor``; or a non-empty list has no named anchor at all. Every anchor-taking
    write path calls this first, so a call either writes with its anchors or writes nothing
    (see design/superpowers/specs/2026-09-22-pre-write-anchor-validation-design.md).
    """
    if not anchors:
        return
    for raw in anchors:
        relation = raw.get("relation")
        if relation is not None and relation not in _VALID_RELATIONS:
            raise SafeWriteError("relation", "enum")
        name = raw.get("name")
        if name:
            try:
                Descriptor(name=name, file_path=raw.get("file_path"))
            except ValidationError:
                raise SafeWriteError("anchors", "string_type") from None
    if not any(raw.get("name") for raw in anchors):
        raise SafeWriteError("anchors", "no_named_anchor")


def _require_fact_reachability(store, anchors: list[dict] | None, supports: list[str]) -> None:
    """Anchorless fact-write gate (design D8): a fact with no anchors must have at least one
    ``supports`` id resolving to a LIVE (accepted/proposed) decision, or it is unreachable the
    moment it lands — exactly the shape doctor's tightened ``dangling-record`` check (D4/D5/
    D6) would flag. A fact WITH an anchor is untouched.

    Raise before ANY write, same discipline as ``_validate_anchors`` above. Shared by
    ``_add_fact_impl`` and ``_supersede_fact_impl``'s no-anchors path — the two human-asked
    fact-writing entry points — mirroring ``capture.py``'s own anchorless-fact gate for the
    agent-initiated path (``_resolves_to_live_decision``, imported from there, is the one
    shared definition of "live" all three write paths use).
    """
    if anchors:
        return
    if not _resolves_to_live_decision(store, supports):
        if unknown := _unknown_support_positions(store, supports):
            raise UnknownSupportError(unknown)
        raise SafeWriteError("supports", "no_live_support")


def _copy_bindings(store: Store, source_id: str, target_id: str) -> int:
    """Copy a record's bindings verbatim, skipping entities already bound to the target."""
    with store._mutation():
        if not store.record_types([source_id]):
            raise ValueError("source_id must name an existing decision or fact")
        if store.is_skipped("bindings", source_id):
            raise ValueError(store.skipped_refusal("bindings", source_id))
        existing = {binding.entity_id for binding in store.bindings_for_record(target_id)}
        pending = [
            binding
            for binding in store.bindings_for_record(source_id)
            if binding.entity_id not in existing
        ]
        for binding in pending:
            if store.get_entity(binding.entity_id) is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
        for binding in pending:
            store.add_binding(
                binding.model_copy(update={"record_id": target_id}),
                inherit_retained_from=source_id,
            )
        return len(pending)


def _add_decision_impl(
    store,
    reader,
    title: str,
    kind: str,
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    author: str | None = None,
    session_id: str | None = None,
    anchors: list[dict] | None = None,
    initiative: str | None = None,
    tags: list[str] | str | None = None,
    layer: str | None = None,
    record_id: str | None = None,
    scope: str | None = None,
    inherit_from: str | None = None,
) -> dict:
    """Testable core: redact, write the decision, then best-effort multi-anchor it (+ tag it).

    A planned ``record_id`` supports recovery after publication. ``inherit_from`` copies
    bindings in the record's mutation (Portal design D8).
    """
    preflight_direct(
        title,
        kind,
        context,
        choice,
        rejected,
        consequences,
        author,
        session_id,
        anchors,
        initiative,
        tags,
        layer,
        record_id,
        scope,
        inherit_from,
    )
    if record_id is not None:
        try:
            record_id = str(ULID.from_str(record_id))
        except (TypeError, ValueError):
            raise SafeWriteError("record_id", "string_pattern_mismatch") from None
    if inherit_from is not None and anchors is not None:
        raise ValueError("anchors and inherit_from are mutually exclusive")
    _validate_anchors(anchors)
    # title/context/choice are required (non-Optional) here, so they're redacted directly
    # (keeps them typed `str`, not the `str | None` `_redact_fields` returns uniformly);
    # only the genuinely optional pair goes through `_redact_fields`.
    title, n1 = redact(title)
    context, n2 = redact(context)
    choice, n3 = redact(choice)
    (rejected, consequences), n4 = _redact_fields(rejected, consequences)
    redactions = n1 + n2 + n3 + n4
    graph_version = reader.graph_version() if reader is not None else None
    # I1 (R1 improvement wave §1): the D7.3 marker fallback, extended to the "add" pair --
    # same rule _supersede_decision_impl already applies (see its own comment): explicit
    # param wins, fallback only fills absence. No design rationale on record for why a
    # direct add made mid-session deserved worse attribution than a propose.
    if session_id is None:
        session_id = _session_id_fallback(store)
    decision = Decision(
        title=title,
        kind=DecisionKind(kind),
        status=DecisionStatus.ACCEPTED,
        context=context,
        choice=choice,
        rejected=rejected,
        consequences=consequences,
        # `layer` is a free-form MCP-tool string; Decision.layer is the strict Literal —
        # pydantic validates/rejects at construction (same as `DecisionKind(kind)` above),
        # this cast only satisfies the static type, it changes no runtime behavior.
        layer=cast(Literal["business", "technical"] | None, layer),
        scope=Scope(scope) if scope is not None else Scope.REPO,
        valid_from=datetime.now(UTC),
        provenance=Provenance(
            source="human",
            author=author,
            session_id=session_id,
            graph_version=graph_version,
            # П0 (git-bindings design, Blocker 1): the "add" pair's commit stamp, same
            # helper _supersede_decision_impl already uses -- mechanical I1 twin.
            commit=_capture_commit(store),
        ),
        **({"id": record_id} if record_id is not None else {}),
    )
    with store._mutation():
        if inherit_from is not None and not store.record_types([inherit_from]):
            raise ValueError("inherit_from must name an existing decision or fact")
        if inherit_from is not None and store.is_skipped("bindings", inherit_from):
            raise ValueError(store.skipped_refusal("bindings", inherit_from))
        inherited = store.bindings_for_record(inherit_from) if inherit_from is not None else []
        for binding in inherited:
            if store.get_entity(binding.entity_id) is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
        if record_id is not None:
            store._require_unused_planned_record_id(record_id)
        store.add_decision(decision)
        if inherit_from is not None:
            _copy_bindings(store, inherit_from, decision.id)

    anchors_skipped, anchors_orphaned = _resolve_anchors(decision.id, anchors, reader, store)
    # Decision-level, so it binds whatever the reader and the anchors: cleaned like every
    # other prose field, and before the bindings summary below so the result includes it.
    clean_initiative, n5 = _clean_initiative(initiative)
    redactions += n5
    if clean_initiative:
        _bind_initiative(store, decision.id, clean_initiative)
    tag_slugs, tag_redactions = normalize_tags(tags or [])
    redactions += tag_redactions
    for slug in tag_slugs:
        tag_entity = store.get_or_create_abstract_entity(f"tag:{slug}")
        store.add_binding(
            AnchorBinding(
                record_id=decision.id,
                entity_id=tag_entity.entity_id,
                tier=0,
            )
        )
    bindings = store.bindings_for_record(decision.id)
    return _with_commit_hint(
        store,
        {
            "id": decision.id,
            "status": decision.status.value,
            "bindings": len(bindings),
            "entities": _entity_summaries(store, bindings),
            "anchors_skipped": anchors_skipped,
            "anchors_orphaned": anchors_orphaned,
            "redactions": redactions,
        },
    )


def _anchor_dicts(anchors: list[dict], reader, store: Store) -> list[dict]:
    """``anchors`` with each named anchor's ``name``/``file_path`` read the way the store keys
    it (``anchoring.anchor_descriptor``), so lookups after the write find what the write bound.
    Other keys pass through; an unnamed entry is left alone. Callers validate first."""
    out: list[dict] = []
    root = anchor_roots(store.path)
    for raw in anchors:
        name = raw.get("name")
        if not name:
            out.append(raw)
            continue
        ref = anchor_descriptor(
            Descriptor(name=name, file_path=raw.get("file_path")), reader, store, root=root
        )
        out.append({**raw, "name": ref.name, "file_path": ref.file_path})
    return out


def _resolve_anchors(
    record_id: str,
    anchors: list[dict] | None,
    reader,
    store,
) -> tuple[list[dict], list[dict]]:
    """Resolve+bind every anchor ref, returning ``(ambiguous, orphaned)`` as feedback.

    ``ambiguous`` (Gate-5 finding S3) is
    ``[{"name", "reason": "ambiguous", "candidates": [...capped 5]}]`` — matched more than
    one node. An eligible shared-community anchor can get a degraded leaf.

    ``orphaned`` is the entity summary of every leaf bound for an anchor that resolved to
    NOTHING. That leaf is written with status ``orphaned``. ``valid_decisions_for_entity``,
    ``drill_down`` and the PreToolUse hook skip orphaned bindings. No Tier-1 community
    fallback is created because there is no resolved node. Exact missing-file applicability
    can still deliver eligible records as ``[file-bound]``, without verifying the anchor.
    Reporting it is the whole point: an unresolved anchor used to come back as
    ``bindings: 1``, an entity summary and an empty ``anchors_skipped`` — indistinguishable from
    success. Measured cost of that
    silence: 29% of Tier-2 bindings orphaned-at-birth on the airflow corpus against 0-4%
    everywhere else (``design/testing/2026-08-03-delivery-gap-remeasure.md``).

    The bucket names mirror ``add_anchors``, which already reports
    ``bound``/``orphaned``/``ambiguous`` separately — one vocabulary for one fact.

    ``resolve_and_bind`` already carries the ``reader.resolve()`` outcome on its return
    value (``anchoring.AnchorResolution``), so this reads the outcome directly. With no
    reader, each named anchor binds an orphaned Tier-2 leaf (``_bind_orphaned``, as
    ``propose_decisions`` does) and is reported in ``orphaned`` with reason ``"no-graph"``;
    the next sync heals it once a graph holds the name.
    """
    skipped: list[dict] = []
    orphaned: list[dict] = []
    if anchors:
        anchors = _anchor_dicts(anchors, reader, store)
    if anchors and reader is None:
        for raw in anchors:
            if not raw.get("name"):
                continue
            before = {b.entity_id for b in store.bindings_for_record(record_id)}
            _bind_orphaned(
                record_id,
                Descriptor(name=raw["name"], file_path=raw.get("file_path")),
                store,
                relation=raw.get("relation"),
            )
            orphaned.extend(
                {**s, "reason": "no-graph"}
                for s in _entity_summaries(
                    store,
                    [
                        b
                        for b in store.bindings_for_record(record_id)
                        if b.tier == 2 and b.entity_id not in before
                    ],
                )
            )
    if anchors and reader is not None:
        for raw in anchors:
            name = raw.get("name")
            if not name:
                continue
            ref = Descriptor(name=name, file_path=raw.get("file_path"))
            result = resolve_and_bind(
                record_id,
                ref,
                reader,
                store,
                relation=raw.get("relation"),
            )
            if result.status == "ambiguous":
                skipped.append(
                    {
                        "name": name,
                        "reason": "ambiguous",
                        "candidates": result.candidates[:5],
                    }
                )
            elif result.status == "unresolved":
                # Summarize only the leaves THIS anchor just produced, never the record's
                # whole binding set: a record can carry earlier live anchors, and a bucket
                # that reported those as orphaned would be worse than no bucket at all.
                reason = orphan_reason(ref, reader)
                orphaned.extend(
                    {**s, "reason": reason}
                    for s in _entity_summaries(store, [b for b in result if b.tier == 2])
                )
    return skipped, orphaned


_Heading = Annotated[str, StringConstraints(min_length=1, max_length=200)]
_Chain = Annotated[list[_Heading], Field(min_length=1, max_length=6)]


class SectionFileInput(BaseModel):
    """One file's declared sections: heading suffixes the agent read, plus siblings to watch."""

    model_config = ConfigDict(extra="forbid", strict=True)

    file: str = Field(min_length=1, max_length=1024)
    headings: list[_Chain] = Field(min_length=1, max_length=32)
    also_watch: list[_Chain] = Field(default_factory=list, max_length=32)


class SectionsInput(BaseModel):
    """The ``sections`` argument of ``record_drift_check``; cross-item rules live elsewhere."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sections: list[SectionFileInput] = Field(min_length=1, max_length=16)


_SECTION_CHECK_MAX_LINES = 20_000
_SECTION_RESERVE = 1.0  # seconds that must remain for the Git steps after resolution
_REASON_CODES = {
    "too_large": "section_file_too_large",
    "too_many_lines": "section_file_too_large",
    "scope_cap": "section_scope_too_large",
    "not_utf8": "section_text_unavailable",
    "unavailable": "section_text_unavailable",
}


def _check_section_inputs(sections: SectionsInput, files: list[str]) -> None:
    """Cross-item rules of ``sections`` that need no Git; plain checks, not model validators
    (a ``ValueError`` raised in a validator would lose its code)."""
    seen_files: set[str] = set()
    total = 0
    for item in sections.sections:
        if item.file not in files:
            raise SafeWriteError("sections", "section_file_not_in_files")
        if not item.file.endswith((".md", ".markdown")):
            raise SafeWriteError("sections", "section_file_not_markdown")
        if item.file in seen_files:
            raise SafeWriteError("sections", "duplicate_section_file")
        seen_files.add(item.file)
        chains = [tuple(chain) for chain in (*item.headings, *item.also_watch)]
        if len(set(chains)) != len(chains):
            raise SafeWriteError("sections", "duplicate_section")
        if len(chains) > 32:
            raise SafeWriteError("sections", "too_many_sections")
        total += len(chains)
    if total > 64:
        raise SafeWriteError("sections", "too_many_sections")


def _resolve_declared_sections(
    root: Path,
    tree: dict[str, tuple[str, str]],
    sections: SectionsInput,
    remaining: Callable[[], float],
) -> tuple[list[DeclaredSectionFile], list[dict]]:
    """Resolve the agent's heading suffixes against the HEAD blobs: the capsule entries
    (hashes only) and the readable echo for the tool result.
    # see design/superpowers/specs/2026-10-27-declared-section-drift-checks-design.md (5.6)"""
    oids = {tree[item.file][0] for item in sections.sections}
    try:
        reads = drift_checks.read_blob_texts(
            root,
            oids,
            remaining(),
            file_max_bytes=drift_checks.FILE_MAX_BYTES,
            file_max_lines=drift_checks.FILE_MAX_LINES,
            total_max_bytes=drift_checks.SCAN_MAX_BYTES,
            total_max_lines=_SECTION_CHECK_MAX_LINES,
        )
    except ValueError:
        raise SafeWriteError("sections", "section_text_unavailable") from None
    for read in reads.values():
        if read.reason is not None:
            raise SafeWriteError("sections", _REASON_CODES[read.reason])
    entries: list[DeclaredSectionFile] = []
    echo: list[dict] = []
    docs: dict[str, md_sections.ParsedDoc] = {}  # one parse per distinct blob
    for item in sections.sections:
        oid = tree[item.file][0]
        text = reads[oid].text
        assert text is not None
        if remaining() <= 0:
            raise SafeWriteError("sections", "section_text_unavailable")
        if oid not in docs:
            try:
                docs[oid] = md_sections.parse_md1(text, remaining)
            except md_sections.Unsupported as unsupported:
                code = (
                    "section_text_unavailable"
                    if unsupported.gate == "budget"
                    else "section_file_unsupported"
                )
                raise SafeWriteError("sections", code) from None
        doc = docs[oid]
        declared: list[DeclaredSection] = []
        shown: list[dict] = []
        seen: set[str] = set()
        for role, group in (("declared", item.headings), ("watch", item.also_watch)):
            for chain in group:
                try:
                    heading = md_sections.resolve_suffix(doc, chain)
                except md_sections.SectionResolveError as error:
                    raise SafeWriteError("sections", error.code) from None
                if heading.hash in seen:
                    raise SafeWriteError("sections", "duplicate_section")
                seen.add(heading.hash)
                if remaining() <= 0:
                    raise SafeWriteError("sections", "section_text_unavailable")
                if md_sections.footnote_ref(doc, heading):
                    raise SafeWriteError("sections", "section_file_unsupported")
                declared.append(
                    DeclaredSection(
                        heading_hash=heading.hash,
                        role=role,
                        text_hash=md_sections.section_text_hash(doc, heading),
                    )
                )
                shown.append(
                    {
                        "heading": " > ".join(segment[:200] for segment in heading.chain),
                        "role": role,
                        "first_line": heading.first_line + 1,
                        "lines": min(heading.end_line, doc.total_lines) - heading.first_line,
                    }
                )
        entries.append(
            DeclaredSectionFile(
                path=item.file, scheme="md1", refs_hash=doc.refs_hash, sections=declared
            )
        )
        echo.append(
            {"path": item.file, "scheme": "md1", "total_lines": doc.total_lines, "sections": shown}
        )
    if remaining() < _SECTION_RESERVE:
        raise SafeWriteError("sections", "section_text_unavailable")
    return entries, echo


def _record_drift_check_impl(
    store: Store,
    decision_id: str,
    checked_commit: str,
    files: list[str],
    rationale: str,
    sections: list[dict] | None = None,
) -> dict:
    """Record one explicit agent assertion, without changing or ratifying its subject."""
    preflight_direct(decision_id, checked_commit, files, rationale, sections)
    if not is_safe_record_id(decision_id):
        raise SafeWriteError("decision_id")
    if (
        not isinstance(files, list)
        or not 1 <= len(files) <= 256
        or any(not isinstance(path, str) for path in files)
    ):
        raise SafeWriteError("files")
    if len(set(files)) != len(files) or sum(len(p.encode("utf-8")) for p in files) > 16_384:
        raise SafeWriteError("files")
    for path in files:
        CheckedCodeFile(path=path, blob_id="0" * 40, mode="100644")
    declared_input: SectionsInput | None = None
    if sections is not None:
        declared_input = SectionsInput(sections=sections)  # type: ignore[arg-type]
        _check_section_inputs(declared_input, files)
    clean, redactions = redact(rationale)
    with store._mutation():
        expires = time.monotonic() + 3.0

        def remaining() -> float:
            return expires - time.monotonic()

        root = find_store_project_repo(store.path, timeout=remaining())
        if root is None:
            raise SafeWriteError("checked_commit")
        try:
            head = drift_checks.head_revision(root, remaining())
        except ValueError:
            raise SafeWriteError("checked_commit") from None
        if checked_commit != head:
            raise SafeWriteError("checked_commit")
        if store.is_skipped("decisions", decision_id) or store.is_skipped("bindings", decision_id):
            raise SafeWriteError("decision_id")
        decision = store.get_decision(decision_id)
        if decision is None or decision.status not in {
            DecisionStatus.PROPOSED,
            DecisionStatus.ACCEPTED,
        }:
            raise SafeWriteError("decision_id")
        # A check is accepted only for a record the drift scan compares: one with a capture
        # commit, or one whose graph build commit lies in this HEAD's past. A check the scan
        # would never compare must not be written.
        # see design/superpowers/specs/2026-11-16-drift-graph-commit-fallback-design.md (D4)
        from .doctor import drift_baseline, graph_build_state

        baseline = drift_baseline(decision.provenance)
        if baseline is None:
            raise SafeWriteError("checked_commit")
        if baseline[1] == "graph":
            try:
                state = graph_build_state(root, baseline[0], head, remaining)
            except ValueError:
                raise SafeWriteError("checked_commit") from None
            if state != "ancestor":
                raise SafeWriteError("checked_commit")
        bindings = store.bindings_for_record(decision_id)
        entities = {
            b.entity_id: entity.model_dump(mode="json")
            for b in bindings
            if (entity := store.get_entity(b.entity_id)) is not None
        }
        statuses = {(decision_id, b.entity_id): b.status for b in bindings}
        if any(b.tier == 2 and b.entity_id not in entities for b in bindings):
            raise SafeWriteError("files", "unavailable_anchor_scope")
        leaves, candidates = drift_checks.scope_leaves(
            decision_id, [b.model_dump(mode="json") for b in bindings], entities, statuses
        )
        try:
            tree = drift_checks.tree_entries(root, head, set(files) | candidates, remaining())
        except ValueError:
            # This lookup precedes check creation and publication; no check was written.
            raise SafeWriteError("checked_commit", "git_scope_unavailable") from None
        required = sorted(candidates & tree.keys())
        if not required:
            raise SafeWriteError("files", "no_checkable_files")
        if not set(required) <= set(files):
            raise SafeWriteError("files", "missing_required_files")
        if not set(files) <= tree.keys():
            raise SafeWriteError("files", "untracked_files")
        declared_files: list[DeclaredSectionFile] = []
        echo: list[dict] = []
        if declared_input is not None:
            declared_files, echo = _resolve_declared_sections(root, tree, declared_input, remaining)
        check = DriftCheck(
            schema_version=1,
            decision_id=decision_id,
            checked_at=datetime.now(UTC),
            checked_commit=head,
            provenance=Provenance(source="agent", commit=head),
            rationale=clean,
            required_files=required,
            checked_files=[
                CheckedCodeFile(path=p, blob_id=tree[p][0], mode=tree[p][1]) for p in files
            ],
            subject_digest=drift_checks.subject_digest(decision.model_dump(mode="json"), leaves),
            declared_sections=declared_files,
        )
        # Recheck the inspected source, not unrelated dirty files. This reads real file
        # hashes as well as index differences, so index skip flags cannot certify dirt.
        if not drift_checks.clean_inspected_files(
            root, head, {path: tree[path] for path in files}, remaining()
        ):
            # A budget that ran out reads as dirty files; tell the agent which it was.
            if declared_input is not None and remaining() <= 0:
                raise SafeWriteError("sections", "section_text_unavailable")
            raise SafeWriteError("files")
        try:
            final_head = drift_checks.head_revision(root, remaining())
        except ValueError:
            if declared_input is None:
                raise
            raise SafeWriteError("sections", "section_text_unavailable") from None
        if final_head != head:
            raise SafeWriteError("checked_commit")
        # Capture also observes unusual lower-tier descriptors and non-regular/missing
        # anchor paths. Do not prune their cached warning before a normal full refresh.
        capture_paths = {
            descriptor["file_path"]
            for binding in bindings
            if binding.status != "orphaned"
            for descriptor in [entities.get(binding.entity_id, {}).get("descriptor")]
            if isinstance(descriptor, dict)
            and isinstance(descriptor.get("file_path"), str)
            and descriptor["file_path"]
        }
        cleared = store.record_drift_check(check, clear_cached_advisory=capture_paths <= set(files))
    result = {
        "id": check.id,
        "decision_id": decision_id,
        "checked_commit": head,
        "required_files": required,
        "checked_files": sorted(files),
        "provenance": check.provenance.model_dump(mode="json"),
        "cache_cleared": cleared,
        "redactions": redactions,
    }
    if declared_input is not None:
        result["declared_sections"] = echo
    return result


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def record_drift_check(
    decision_id: str,
    checked_commit: str,
    files: list[str],
    rationale: str,
    sections: list[dict] | None = None,
) -> dict:
    """Record that you inspected an existing decision and it still holds at this revision.

    Inspect the decision and every supplied file first. Supply exact current HEAD and
    all required anchored files plus inspected dependencies; source files must be clean.
    The attributed assertion preserves original capture history and does not ratify or
    establish semantic truth. Later checked code/mode/scope changes re-arm the advisory.

    ``sections`` optionally narrows a markdown file in ``files`` to the sections you read:
    ``[{"file": "docs/spec.md", "headings": [["55.2 Rules"]], "also_watch": [["56.4 Amend"]]}]``.
    Each chain is the trailing part of a heading chain, outermost first. Afterwards the
    record re-arms on that file only when a declared or also-watched section, or the file's
    link definitions, change. Add ``also_watch`` for sections elsewhere in the file that the
    claim depends on. Never declare a section you did not read. Check the returned
    ``declared_sections`` echo (``first_line``, ``lines``): a section spanning most of the
    file gains nothing, and a ``first_line`` that is not where the heading sits in your
    viewer means you should make a whole-file check instead. Other files compare as before.
    """
    return _record_drift_check_impl(
        _get_store(), decision_id, checked_commit, files, rationale, sections
    )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def add_decision(
    title: str,
    kind: str,
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    author: str | None = None,
    session_id: str | None = None,
    anchors: list[dict] | None = None,
    initiative: str | None = None,
    tags: list[str] | str | None = None,
    layer: str | None = None,
) -> dict:
    """Append a decision (ADR / lesson / constraint / gotcha) to the store.

    ``rejected`` is what was tried and abandoned, and why. ``anchors`` is a list of
    ``{"name": ..., "file_path": ..., "relation": ...}`` refs to the code entities the
    decision is about (``relation`` optional: creates|modifies|affects|deprecates|
    considered, defaults to "affects"); each is resolved against the current Graphify graph
    and multi-anchored (leaf + domain/community). Anchoring is best-effort: with no graph
    present, the decision still writes. ``initiative``, when given, is bound as a Tier-0
    ``initiative:<name>`` entity on every call, with or without a graph or anchors. A
    malformed anchor list — an invalid ``relation``, a non-string ``name``/``file_path``, or
    a non-empty list with no named anchor — is rejected before anything is written, graph or not.

    Every text field (title/context/choice/rejected/consequences, tag text before
    slugification, and ``initiative``; a blank or all-secret initiative binds nothing) is
    redacted first — same secret patterns as the propose/import
    pipelines; the scrubbed text is the only text that reaches the repo-committed store.

    ``tags`` are free-form labels; a bare comma-separated string is accepted too. If the raw
    string contains both a matched secret and a comma, all its tags are omitted conservatively.
    Use a list for explicit boundaries. Safe tags are slugified (lowercase, spaces->'-',
    ``[a-z0-9-]`` only) into durable ``tag:<slug>`` entities (tier-0, many-to-many — a decision
    can carry several, and ``get_entity_history`` finds it via any of them, same as an
    initiative).
    ``layer`` optionally marks the decision "business" or "technical" — a filter axis for
    mixed corpora.

    Returns ``{"id", "status", "bindings", "entities", "anchors_skipped", "anchors_orphaned",
    "redactions"}`` (``redactions`` = secret replacements made across all text fields) —
    ``entities`` is ``[{"entity_id", "canonical_name", "tier"}, ...]``, one per binding created,
    so a caller can chain straight into ``find_entity``/``get_entity_history`` without touching
    the store.
    ``anchors_skipped`` is ``[{"name", "reason": "ambiguous", "candidates"}, ...]`` — the
    anchors whose name matched more than one graph node (candidates capped at 5), so no
    precise Tier-2 leaf was created for them; empty when every anchor resolved cleanly or no
    graph is present. ``anchors_orphaned`` is
    ``[{"entity_id", "canonical_name", "tier": 2, "reason"}, ...]`` — the anchors that resolved
    to nothing; with no graph present every anchor lands here with reason ``"no-graph"`` and
    heals on the next sync.
    The leaf is still written. Graph-bound retrieval, ``drill_down`` and the PreToolUse
    hook skip that binding. An exact file request can still return eligible memory as
    ``[file-bound]`` when an available graph lacks the declared file; its symbol anchors
    remain unverified. Read ``reason`` first: ``file-not-in-graph`` usually means a
    stale graph (run `graphify update .` with the environment variable
    `GRAPHIFY_NO_AUTO_REFRESH=1` set, then re-anchor), ``name-not-in-file`` means the
    name is wrong (``find_entity`` says what is there), ``no-file-path`` means pass
    ``file_path``. Repair with ``add_anchors`` — no duplicate record, no content-free
    supersession.
    """
    return _add_decision_impl(
        _get_store(),
        _load_reader(),
        title,
        kind,
        context,
        choice,
        rejected=rejected,
        consequences=consequences,
        author=author,
        session_id=session_id,
        anchors=anchors,
        initiative=initiative,
        tags=tags,
        layer=layer,
    )


def _supersede_decision_impl(
    store,
    reader,
    old_decision_id: str,
    title: str,
    kind: str,
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    anchors: list[dict] | None = None,
    session_id: str | None = None,
    author: str | None = None,
    source: str = "agent",
    ratify_policy: RatifyPolicy = RatifyPolicy.MANUAL,
    record_id: str | None = None,
    inherit_from: str | None = None,
    layer: str | None | EllipsisType = ...,
    scope: str | None = None,
) -> dict:
    """Testable core: write the successor, then anchor it (explicit anchors, or inherit).

    Inherit the predecessor's layer and scope when omitted. An explicit ``layer=None``
    clears the layer.

    See CLAUDE.md gap notes: an unanchored successor was invisible to task-seeded retrieval
    exactly where a reversal matters most. Two paths, never both:

    - ``anchors`` given -> resolve_and_bind the successor to ONLY those refs (same as
      add_decision; best-effort, orphaned leaves if no reader). Reuses ``_resolve_anchors`` so this
      path reports the same per-anchor ``anchors_skipped`` feedback ``add_decision`` does
      (Gate finding: this used to discard ``resolve_and_bind``'s per-anchor result outright,
      so an ambiguous explicit anchor on a supersede silently produced no Tier-2 leaf and no
      feedback about why).
    - ``anchors`` omitted -> copy existing bindings verbatim in the successor's mutation.
      Inheritance defaults to the predecessor. A portal edit can pass ``inherit_from`` to
      copy the draft's bindings instead (Portal design D8). Inheritance never resolves
      against the graph, so ``anchors_skipped`` is always ``[]`` here.

    ``source`` decides the landing status as well as the provenance stamp. Only the exact
    value ``"human"`` (the owner asked for this reversal and dictated or approved the
    successor's text) writes the successor ``accepted``, which closes the predecessor in
    the same mutation. Any other value, the default ``"agent"`` included, writes it
    ``proposed``: the predecessor stays accepted and open until the successor is
    accepted, and a drop leaves it untouched (``Store.add_decision`` and
    ``Store.ratify`` own that rule).
    ``session_id``/``author`` are stamped onto the successor's ``Provenance`` the way
    ``propose`` stamps a captured decision's; ``graph_version`` comes from the reader
    when present, ``commit`` from the best-effort ``git rev-parse HEAD``
    (:func:`sidegraph.capture._capture_commit`).
    ``ratify_policy`` (default ``RatifyPolicy.MANUAL``; the tool passes the resolved
    ``SIDEGRAPH_RATIFY_POLICY``): a successor that landed ``proposed`` goes through the
    policy's own eligibility check after the anchor step and, when eligible, through the
    same ``Store.ratify`` a draft goes through, stamped ``auto:<policy>``. Only
    ``auto-all`` admits a successor, and only with a live Tier-1 or Tier-2 binding;
    otherwise it stays ``proposed``. The deprecated auto-accept switch is not read here.
    see design/superpowers/specs/2026-11-12-ratification-needs-a-human-verdict-design.md (D1-D3)
    """
    preflight_direct(
        old_decision_id,
        title,
        kind,
        context,
        choice,
        rejected,
        consequences,
        anchors,
        session_id,
        author,
        source,
        record_id,
        inherit_from,
        None if layer is ... else layer,
        scope,
    )
    if record_id is not None:
        try:
            record_id = str(ULID.from_str(record_id))
        except (TypeError, ValueError):
            raise SafeWriteError("record_id", "string_pattern_mismatch") from None
    if inherit_from is not None and anchors is not None:
        raise ValueError("anchors and inherit_from are mutually exclusive")
    _validate_anchors(anchors)
    inheritance_source = inherit_from if inherit_from is not None else old_decision_id
    # See _add_decision_impl: title/context/choice are required, redacted directly (stays
    # `str`); only the optional pair goes through `_redact_fields` (returns `str | None`).
    title, n1 = redact(title)
    context, n2 = redact(context)
    choice, n3 = redact(choice)
    (rejected, consequences), n4 = _redact_fields(rejected, consequences)
    redactions = n1 + n2 + n3 + n4
    graph_version = reader.graph_version() if reader is not None else None
    # D7.3, extended post-E9b: the marker fallback lived in _propose_one only, so every
    # supersede-path successor landed session_id=None even mid-session (measured in the
    # E9b run). Same rule as propose: explicit param wins, fallback only fills absence.
    if session_id is None:
        session_id = _session_id_fallback(store)
    replacement = Decision(
        title=title,
        kind=DecisionKind(kind),
        status=DecisionStatus.ACCEPTED if source == "human" else DecisionStatus.PROPOSED,
        context=context,
        choice=choice,
        rejected=rejected,
        consequences=consequences,
        layer=None if layer is ... else cast(Literal["business", "technical"] | None, layer),
        scope=Scope(scope) if scope is not None else Scope.REPO,
        valid_from=datetime.now(UTC),
        supersedes=old_decision_id,
        provenance=Provenance(
            source=source,
            author=author,
            session_id=session_id,
            graph_version=graph_version,
            commit=_capture_commit(store),
        ),
        **({"id": record_id} if record_id is not None else {}),
    )
    with store._mutation():
        if inherit_from is not None and not store.record_types([inherit_from]):
            raise ValueError("inherit_from must name an existing decision or fact")
        if not anchors and store.is_skipped("bindings", inheritance_source):
            # A bindings file the reload left out has no rows to inherit.
            # See design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md (D5).
            raise ValueError(store.skipped_refusal("bindings", inheritance_source))
        inherited = store.bindings_for_record(inheritance_source) if not anchors else []
        for binding in inherited:
            if store.get_entity(binding.entity_id) is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
        if record_id is not None:
            store._require_unused_planned_record_id(record_id)
        if (layer is ... or scope is None) and (
            predecessor := store.get_decision(old_decision_id)
        ) is not None:
            if layer is ...:
                replacement.layer = predecessor.layer
            if scope is None:
                replacement.scope = predecessor.scope
        store.add_decision(replacement)
        if not anchors:
            _copy_bindings(store, inheritance_source, replacement.id)

    if anchors:
        anchors_skipped, anchors_orphaned = _resolve_anchors(replacement.id, anchors, reader, store)
    else:
        # Inheritance resolves nothing against the graph, so neither bucket can speak here
        # -- including when a predecessor binding being copied is ITSELF already orphaned.
        # Surfacing inherited orphans is a real gap (see docs/guides/surviving-refactors.md
        # on omitting `anchors`), but it is a different question from "the anchor you just
        # passed did not resolve", and answering it here would report a state this call
        # neither created nor could fix.
        anchors_skipped, anchors_orphaned = [], []

    # A gated successor follows the configured ratification policy, as a superseding
    # draft does: after the anchor step, through the same gates and the same transition.
    # see design/superpowers/specs/2026-11-12-ratification-needs-a-human-verdict-design.md (D4)
    ratified_by: str | None = None
    auto_ratify_error: str | None = None
    # The flag says the index waits for a sync. After a build every binding row holds the
    # placeholder `live`, and an inherited row is a copy of that: the gate would read an anchor
    # the sync found orphaned as live. After a domain accept the statuses are computed, but the
    # next sync still has work to settle. Either way the successor stays proposed; the policy
    # does not look at it again, a person ratifies it.
    index_is_cold = store.get_meta(VOLATILE_STALE_KEY) == "1"
    if (
        replacement.status == DecisionStatus.PROPOSED
        and ratify_policy.auto_ratifies
        and not index_is_cold
    ):
        live_tier12, ambiguous_or_orphan_only = _anchor_signal(store, replacement.id)
        signal = AutoEligibility(
            kind=replacement.kind.value,
            live_tier12=live_tier12,
            ambiguous_or_orphan_only=ambiguous_or_orphan_only,
            pipeline_clean=True,
            has_provenance=True,
            domain_anchored=False,
            has_supersedes=True,
        )
        if auto_ratify_eligible(signal, ratify_policy):
            outcome = _auto_ratify(store, replacement.id, signal.kind, ratify_policy)
            ratified_by, auto_ratify_error = outcome.ratified_by, outcome.error

    bindings = store.bindings_for_record(replacement.id)
    return _with_commit_hint(
        store,
        {
            "id": replacement.id,
            "status": "accepted" if ratified_by else replacement.status.value,
            "ratified_by": ratified_by,
            "auto_ratify_error": auto_ratify_error,
            "supersedes": old_decision_id,
            "bindings": len(bindings),
            "entities": _entity_summaries(store, bindings),
            "anchors_skipped": anchors_skipped,
            "anchors_orphaned": anchors_orphaned,
            "redactions": redactions,
        },
    )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def supersede_decision(
    old_decision_id: str,
    title: str,
    kind: str,
    context: str,
    choice: str,
    rejected: str | None = None,
    consequences: str | None = None,
    anchors: list[dict] | None = None,
    session_id: str | None = None,
    author: str | None = None,
    source: str = "agent",
) -> dict:
    """Reverse a decision: append a replacement that supersedes it. The old one closes when
    the replacement is accepted.

    Call this when work has made a recorded decision false, too broad, or reversed — the
    situations retrieval renders as ``(id: ...)`` lines and ``propose_decisions`` reports as
    ``neighbors``. Never leave a new record contradicting a live old one.

    The predecessor is not deleted — it stays retrievable as "tried before, abandoned".
    The replacement keeps the predecessor's ``layer`` and ``scope``.
    Every text field is redacted first, exactly like ``add_decision``'s.

    Anchoring: pass ``anchors`` (same shape as ``add_decision``'s — a list of
    ``{"name": ..., "file_path": ...}`` refs) to resolve and bind the successor to ONLY
    those refs. Omit ``anchors`` (the default) to INHERIT the predecessor's bindings
    verbatim instead — the successor concerns the same entities the original decision did,
    so it should be reachable via task-seeded retrieval everywhere the predecessor was.
    Passing ``anchors`` replaces inheritance; it never adds to it.
    Explicit ``anchors`` are validated like ``add_decision``'s before anything is written.

    ``source`` (default ``"agent"``) decides whether the replacement waits for a verdict.
    Leave it out when superseding was your own decision: the replacement lands
    ``proposed``, the old decision stays accepted and current, and the replacement waits
    in ``list_proposed`` for the owner. Pass ``source="human"`` only when the owner
    asked for this reversal in this conversation and dictated or approved the
    replacement's text: it then lands ``accepted`` and the old decision closes at once.
    ``session_id``/``author`` (optional) and ``source`` are stamped onto the
    replacement's provenance, alongside ``graph_version`` and a best-effort capture-time
    ``commit``.

    Under ``SIDEGRAPH_RATIFY_POLICY=auto-all`` a replacement you wrote on your own is
    accepted at write time when it has a live anchor, stamped ``auto:auto-all``, as a
    superseding ``propose_decisions`` draft is; the result's ``status`` and ``ratified_by``
    say so. While the index is waiting for a sync the replacement stays ``proposed`` even
    with a live anchor. Under ``manual`` and ``auto-low-risk`` it always waits.

    A decision takes one pending replacement at a time. If this call is refused with
    "already has a pending successor", a replacement is already waiting for the owner:
    stop, tell the owner its id, and do not drop it to make room for yours.

    Returns ``{"id", "status", "ratified_by", "auto_ratify_error", "supersedes", "bindings",
    "entities", "anchors_skipped", "anchors_orphaned", "redactions"}`` — ``status`` is
    ``"proposed"`` or ``"accepted"``; ``ratified_by`` is the ``auto:<policy>`` stamp when the
    policy accepted the replacement at write time, else null; ``auto_ratify_error`` is null
    unless that attempt failed; ``anchors_skipped`` is ``[{"name", "reason": "ambiguous",
    "candidates"}, ...]``, the same per-anchor feedback ``add_decision`` returns
    (candidates capped at 5): populated
    only on the explicit-``anchors`` path (an anchor whose name matched more than one graph
    node got no precise Tier-2 leaf), always ``[]`` when ``anchors`` is omitted since
    inheritance never resolves against the graph. ``anchors_orphaned`` is
    ``[{"entity_id", "canonical_name", "tier": 2, "reason"}, ...]`` — the anchors that resolved
    to nothing; with no graph present every anchor lands here with reason ``"no-graph"`` and
    heals on the next sync.
    The leaf is still written. Graph-bound retrieval, ``drill_down`` and the PreToolUse
    hook skip that binding. An exact file request can still return eligible memory as
    ``[file-bound]`` when an available graph lacks the declared file; its symbol anchors
    remain unverified. Read ``reason`` first: ``file-not-in-graph`` usually means a
    stale graph (run `graphify update .` with the environment variable
    `GRAPHIFY_NO_AUTO_REFRESH=1` set, then re-anchor), ``name-not-in-file`` means the
    name is wrong (``find_entity`` says what is there), ``no-file-path`` means pass
    ``file_path``. Repair with ``add_anchors`` — no duplicate record, no content-free
    supersession.
    """
    return _supersede_decision_impl(
        _get_store(),
        _load_reader(),
        old_decision_id,
        title,
        kind,
        context,
        choice,
        rejected=rejected,
        consequences=consequences,
        anchors=anchors,
        session_id=session_id,
        author=author,
        source=source,
        ratify_policy=_ratify_policy(),
    )


def _retire_decision_impl(
    store: Store,
    decision_id: str,
    reason: str,
    duplicate_of: str | None = None,
    reader: GraphifyReader | None = None,
) -> dict:
    """Testable core: redact ``reason``, then ``Store.retire`` (which owns every refusal and
    carries a duplicate's anchors over to the kept record and to the facts only it kept
    reachable). With a graph, an orphaned anchor is carried when its entity resolves in that
    graph (the next sync heals it, reason ``"awaiting-sync"``) or names an existing file the
    graph does not index (exact-file retrieval still serves it, reason
    ``"file-not-in-graph"``); a dead one is left behind. With no graph every orphaned anchor
    is carried (reason ``"no-graph"``)."""
    preflight_direct(decision_id, reason, duplicate_of)
    reason, redactions = redact(reason)
    orphan_reason = None
    if reader is not None:
        project = _store_project_root(store.path)

        def orphan_reason(entity: Entity) -> str | None:
            desc = entity.descriptor
            if desc is None:
                return None
            if reader.resolve(desc).status == "resolved":
                return "awaiting-sync"
            if (
                desc.file_path
                and desc.file_path not in reader.source_files()
                and path_is_file(project / desc.file_path)
            ):
                return FILE_BOUND_ORPHAN
            return None

    decision, added = store.retire(
        decision_id, reason, duplicate_of=duplicate_of, orphan_reason=orphan_reason
    )
    assert decision.valid_to is not None  # retire always closes the record
    kept = [b for b in added if b.record_id == duplicate_of]
    facts = list(dict.fromkeys(b.record_id for b in added if b.record_id != duplicate_of))
    return _with_commit_hint(
        store,
        {
            "id": decision.id,
            "status": decision.status.value,
            "valid_to": decision.valid_to.isoformat(),
            "duplicate_of": duplicate_of,
            "anchors_added": _entity_summaries(store, [b for b in kept if b.status != "orphaned"]),
            "anchors_orphaned": [
                {**summary, "reason": _carried_orphan_reason(store, summary, orphan_reason)}
                for summary in _entity_summaries(store, [b for b in kept if b.status == "orphaned"])
            ],
            "facts_anchored": facts,
            "redactions": redactions,
        },
    )


def _carried_orphan_reason(store: Store, summary: dict, orphan_reason) -> str:
    """Why a carried orphaned anchor is still worth having: ``"no-graph"`` with no graph,
    else what ``orphan_reason`` said when it let the anchor through."""
    entity = store.get_entity(summary["entity_id"])
    reason = orphan_reason(entity) if orphan_reason is not None and entity is not None else None
    return reason or "no-graph"


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def retire_decision(id: str, reason: str, duplicate_of: str | None = None) -> dict:
    """Retire an accepted decision that has nothing to be replaced with: it moves to
    ``deprecated``, its ``valid_to`` is set to now unless already set, and it keeps ``reason``
    (redacted) as ``retired.reason``.

    Use it for a duplicate (pass ``duplicate_of``, the id of the accepted record that stays)
    and for a decision whose subject is gone (the code or practice it governed no longer
    exists). When the decision was wrong or changed, call ``supersede_decision`` instead: a
    successor carries the new rule. A proposal is dropped with ``ratify(drop=[...])``.

    For a duplicate, the kept record first gains the duplicate's live and degraded anchors it
    lacks or holds only as orphaned or weaker ones, so the rule keeps surfacing for the
    duplicate's files; ``anchors_added`` lists them
    (``{"entity_id", "canonical_name", "tier"}``). An orphaned anchor of the duplicate's (every
    anchor written without a graph is one) is copied as orphaned where the kept record has no
    anchor to that entity, and heals on the next sync once its entity is in the graph: with no
    graph every such anchor is copied (``reason: "no-graph"``), with a graph one whose entity
    resolves there (``"awaiting-sync"``) or that names an existing file the graph does not index
    (``"file-not-in-graph"``, still served for that exact file), never a dead one.
    ``anchors_orphaned`` lists them (``{"entity_id", "canonical_name", "tier", "reason"}``). An
    accepted fact that supports the duplicate and has no other route into retrieval (no anchor
    of its own to a code entity that is live, degraded with a file, or orphaned on an existing
    file outside the graph; no other accepted, open decision that is global or has one; a
    community, domain or tag binding never counts) gains the same anchors, or the kept
    record's when the duplicate has none to give. ``facts_anchored`` lists those fact ids.

    The record is never deleted. Default retrieval, ``get_task_context`` and the hooks stop
    serving it; ``get_entity_history`` and ``retrieve_decisions(status="deprecated")`` still
    show it, with ``retired: {reason, duplicate_of}``.

    Refused, with nothing written, while the store requires an older Sidegraph than the
    release that added ``retired`` (run ``sidegraph-require`` first), and for an unknown id, a
    record that is not ``accepted``, a blank ``reason``, a ``duplicate_of`` that is not another
    accepted, open decision, a pending successor, a proposed fact supporting the record, or a
    fact that neither record can give an anchor (anchor it with ``add_anchors`` first).
    Returns ``{"id", "status": "deprecated", "valid_to", "duplicate_of", "anchors_added",
    "anchors_orphaned", "facts_anchored", "redactions"}``.
    """
    return _retire_decision_impl(
        _get_store(), id, reason, duplicate_of=duplicate_of, reader=_load_reader()
    )


def _bind_fact_anchors(
    fact_id: str,
    anchors: list[dict] | None,
    reader,
    store,
) -> tuple[list[dict], list[dict]]:
    """Anchor a fact's explicit ``anchors``, returning ``(ambiguous, orphaned)`` — the same
    two buckets ``_resolve_anchors`` gives ``add_decision``.

    This IS ``_resolve_anchors``, which with no reader binds an orphaned Tier-2 leaf per
    anchor (reason ``"no-graph"``) instead of dropping it, for decisions and facts alike.
    Shared by ``_add_fact_impl`` and ``_supersede_fact_impl``'s explicit-anchors path.
    """
    return _resolve_anchors(fact_id, anchors, reader, store)


def _add_fact_impl(
    store,
    reader,
    statement: str,
    source: str,
    supports: list[str] | None = None,
    anchors: list[dict] | None = None,
    author: str | None = None,
    session_id: str | None = None,
    record_id: str | None = None,
    inherit_from: str | None = None,
) -> dict:
    """Testable core: redact, write the fact, then best-effort multi-anchor it.

    Human-asked path: lands ``status=accepted`` directly (the asking human was the gate —
    same rationale as ``add_decision``, no ``proposed``-then-ratify hop) with
    ``provenance.source="human"``.

    This is the PRIMARY fact-writing path (what the ``record-fact`` skill drives) and, before
    design D8, had no reachability gate at all: a bare ``add_fact(statement, source)`` — no
    anchors, no supports — wrote a record no retrieval surface could ever find, and
    ``add_fact(..., supports=[<terminal id>])`` wrote one born flagged by doctor's tightened
    ``dangling-record`` check. ``_require_fact_reachability`` closes both. A binding from
    ``inherit_from`` satisfies the gate and is copied in the fact's mutation (Portal design D8).
    """
    with store._mutation():
        preflight_direct(
            statement, source, supports, anchors, author, session_id, record_id, inherit_from
        )
        if record_id is not None:
            try:
                record_id = str(ULID.from_str(record_id))
            except (TypeError, ValueError):
                raise SafeWriteError("record_id", "string_pattern_mismatch") from None
        if inherit_from is not None and anchors is not None:
            raise ValueError("anchors and inherit_from are mutually exclusive")
        _validate_anchors(anchors)
        if inherit_from is not None and not store.record_types([inherit_from]):
            raise ValueError("inherit_from must name an existing decision or fact")
        if inherit_from is not None and store.is_skipped("bindings", inherit_from):
            raise ValueError(store.skipped_refusal("bindings", inherit_from))
        inherited = store.bindings_for_record(inherit_from) if inherit_from is not None else []
        has_durable_binding = False
        for binding in inherited:
            entity = store.get_entity(binding.entity_id)
            if entity is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
            if not _is_derived_entity(entity):
                has_durable_binding = True
        if not has_durable_binding:
            _require_fact_reachability(store, anchors, supports or [])
        # statement/source are both required (non-Optional) — redact directly, same reasoning
        # as _add_decision_impl (keeps them typed `str`, not `_redact_fields`'s `str | None`).
        statement, n1 = redact(statement)
        source, n2 = redact(source)
        redactions = n1 + n2
        graph_version = reader.graph_version() if reader is not None else None
        # I1 (R1 improvement wave §1): same "add" pair extension as _add_decision_impl's.
        if session_id is None:
            session_id = _session_id_fallback(store)
        fact = Fact(
            statement=statement,
            source=source,
            supports=supports or [],
            status=DecisionStatus.ACCEPTED,
            valid_from=datetime.now(UTC),
            provenance=Provenance(
                source="human",
                author=author,
                session_id=session_id,
                graph_version=graph_version,
                # П0 (git-bindings design, Blocker 1): same "add" pair extension as
                # _add_decision_impl's.
                commit=_capture_commit(store),
            ),
            **({"id": record_id} if record_id is not None else {}),
        )
        if record_id is not None:
            store._require_unused_planned_record_id(record_id)
        store.add_fact(fact)

        if inherit_from is not None:
            _copy_bindings(store, inherit_from, fact.id)
        anchors_skipped, anchors_orphaned = _bind_fact_anchors(fact.id, anchors, reader, store)
        bindings = store.bindings_for_record(fact.id)
        return _with_commit_hint(
            store,
            {
                "id": fact.id,
                "statement": fact.statement,
                "status": fact.status.value,
                "redactions": redactions,
                "entities": _entity_summaries(store, bindings),
                "anchors_skipped": anchors_skipped,
                "anchors_orphaned": anchors_orphaned,
            },
        )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def add_fact(
    statement: str,
    source: str,
    supports: list[str] | None = None,
    anchors: list[dict] | None = None,
    author: str | None = None,
    session_id: str | None = None,
) -> dict:
    """Append a hard-won fact — human-asked, lands ``accepted`` immediately (no ratify hop).

    Only facts the code graph cannot derive belong here: empirics (benchmarks, observed
    behavior), external constraints (API limits, library capabilities), trial-learned
    knowledge — never 'the code does X'.

    ``statement`` is the fact itself (1-2 sentences, hard-compact); ``source`` is the
    epistemics — how we know ("benchmark run 2026-07-09", "httpx docs"). ``supports`` is a
    list of decision ids this fact informed (each must already exist; missing references
    refuse the write with controlled MCP diagnostics). ``anchors`` uses the same
    ``{"name", "file_path", "relation"?}`` ref shape ``add_decision`` takes; resolved against
    the current Graphify graph and bound
    when a graph is present. With no graph, an anchor still gets an ORPHANED Tier-2 leaf
    (as ``add_decision`` does) — a record must never write unreachable, so the binding
    heals once a graph exists.

    Every text field (statement/source) is redacted first, same secret patterns as
    ``add_decision``'s.

    Returns ``{"id", "statement", "status", "redactions", "entities", "anchors_skipped",
    "anchors_orphaned"}`` — ``entities`` is ``[{"entity_id", "canonical_name", "tier"}, ...]``,
    one per binding created; ``anchors_skipped`` is
    ``[{"name", "reason": "ambiguous", "candidates"}, ...]``
    (candidates capped at 5) — populated only when a graph is present and an anchor's name
    matched more than one node, since there is nothing to be ambiguous against otherwise.
    ``anchors_orphaned`` is
    ``[{"entity_id", "canonical_name", "tier": 2, "reason"}, ...]`` — the anchors that resolved
    to nothing against a graph. With no graph present every anchor lands here instead, with
    reason ``"no-graph"``; it heals on the next sync once a graph exists.
    The leaf is still written. Graph-bound retrieval, ``drill_down`` and the PreToolUse
    hook skip that binding. An exact file request can still return eligible memory as
    ``[file-bound]`` when an available graph lacks the declared file; its symbol anchors
    remain unverified. When ``reason`` is present, read it first:
    ``file-not-in-graph`` usually means a stale graph (run `graphify update .` with the
    environment variable `GRAPHIFY_NO_AUTO_REFRESH=1` set, then re-anchor),
    ``name-not-in-file`` means the name is wrong (``find_entity`` says what is
    there), ``no-file-path`` means pass
    ``file_path``. Repair with ``add_anchors`` — no duplicate record, no content-free
    supersession.
    """
    return _add_fact_impl(
        _get_store(),
        _load_reader(),
        statement,
        source,
        supports=supports,
        anchors=anchors,
        author=author,
        session_id=session_id,
    )


def _supersede_fact_impl(
    store,
    reader,
    old_fact_id: str,
    statement: str,
    source: str,
    supports: list[str] | None = None,
    anchors: list[dict] | None = None,
    session_id: str | None = None,
    author: str | None = None,
    record_id: str | None = None,
    inherit_from: str | None = None,
) -> dict:
    """Testable core: write the successor, then anchor it (explicit anchors, or inherit).

    Mirrors ``_supersede_decision_impl``'s owner-asked path (falsification, not deletion): the
    predecessor must already exist; ``supports`` defaults to the PREDECESSOR's ``supports``
    when omitted (a superseding fact informs the same decisions unless told otherwise).
    ``anchors`` given -> resolve fresh via ``_bind_fact_anchors`` (same no-graph-orphans
    guarantee ``add_fact`` gives). ``anchors`` omitted -> copy bindings verbatim in the
    successor's mutation. Inheritance defaults to the predecessor. ``inherit_from`` selects
    the draft's bindings in a portal edit (Portal design D8). Nothing is "skipped" on this
    path since inheritance never resolves against the graph.

    ``session_id``/``author`` (I1, R1 improvement wave §1 — design D6 shape, same fields
    ``_supersede_decision_impl`` takes): stamped onto the successor's ``Provenance``, plus
    the same D7.3 fallback when the caller passes no ``session_id``. Unlike
    ``_supersede_decision_impl``, there is no ``source`` override param here — ``source``
    already names the FACT's own epistemics text (this function's positional ``source``
    argument, e.g. "benchmark run"); provenance ``source`` stays hardcoded ``"human"``,
    the same choice ``_add_fact_impl``/``add_fact`` already make for the identical reason.

    Reachability gate (design D8), no-anchors path only: this path used to inherit the
    predecessor's ``supports`` verbatim with no re-check, so a predecessor whose sole
    supporting decision has since gone terminal produced a successor born flagged by
    doctor's tightened ``dangling-record`` check. At least one binding to inherit from the
    selected source also satisfies the gate, regardless of ``supports``. It is an existing
    route, so the gate needs no anchor-resolution request.
    """
    with store._mutation():
        preflight_direct(
            old_fact_id,
            statement,
            source,
            supports,
            anchors,
            session_id,
            author,
            record_id,
            inherit_from,
        )
        if record_id is not None:
            try:
                record_id = str(ULID.from_str(record_id))
            except (TypeError, ValueError):
                raise SafeWriteError("record_id", "string_pattern_mismatch") from None
        if inherit_from is not None and anchors is not None:
            raise ValueError("anchors and inherit_from are mutually exclusive")
        predecessor = store.get_fact(old_fact_id)
        if predecessor is None:
            raise ValueError(f"unknown fact {old_fact_id!r}")
        _validate_anchors(anchors)
        inheritance_source = inherit_from if inherit_from is not None else old_fact_id
        if inherit_from is not None and not store.record_types([inherit_from]):
            raise ValueError("inherit_from must name an existing decision or fact")
        if not anchors and store.is_skipped("bindings", inheritance_source):
            # As in _supersede_decision_impl, skipped bindings cannot be inherited.
            raise ValueError(store.skipped_refusal("bindings", inheritance_source))
        inherited = store.bindings_for_record(inheritance_source) if not anchors else []
        has_reachable_binding = False
        for binding in inherited:
            entity = store.get_entity(binding.entity_id)
            if entity is None:
                raise ValueError(f"binding references unknown entity {binding.entity_id!r}")
            # Explicit inheritance must still have a route after a rebuild.
            if inherit_from is None or not _is_derived_entity(entity):
                has_reachable_binding = True
        effective_supports = supports if supports is not None else predecessor.supports
        if not anchors and not has_reachable_binding:
            _require_fact_reachability(store, anchors, effective_supports)
        # statement/source are both required (non-Optional) — redact directly, same reasoning
        # as _add_decision_impl (keeps them typed `str`, not `_redact_fields`'s `str | None`).
        statement, n1 = redact(statement)
        source, n2 = redact(source)
        redactions = n1 + n2
        graph_version = reader.graph_version() if reader is not None else None
        if session_id is None:
            session_id = _session_id_fallback(store)
        replacement = Fact(
            statement=statement,
            source=source,
            supports=effective_supports,
            status=DecisionStatus.ACCEPTED,
            valid_from=datetime.now(UTC),
            supersedes=old_fact_id,
            provenance=Provenance(
                source="human",
                author=author,
                session_id=session_id,
                graph_version=graph_version,
                # П0 (git-bindings design, Blocker 1): same best-effort HEAD stamp every
                # other write path in the mirror now applies.
                commit=_capture_commit(store),
            ),
            **({"id": record_id} if record_id is not None else {}),
        )
        if record_id is not None:
            store._require_unused_planned_record_id(record_id)
        store.add_fact(replacement)

        if anchors:
            anchors_skipped, anchors_orphaned = _bind_fact_anchors(
                replacement.id, anchors, reader, store
            )
        else:
            # Inheritance resolves nothing — same reasoning as _supersede_decision_impl's.
            anchors_skipped, anchors_orphaned = [], []
            _copy_bindings(store, inheritance_source, replacement.id)

        bindings = store.bindings_for_record(replacement.id)
        return _with_commit_hint(
            store,
            {
                "id": replacement.id,
                "statement": replacement.statement,
                "status": replacement.status.value,
                "redactions": redactions,
                "entities": _entity_summaries(store, bindings),
                "anchors_skipped": anchors_skipped,
                "anchors_orphaned": anchors_orphaned,
                "supersedes": old_fact_id,
            },
        )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def supersede_fact(
    old_fact_id: str,
    statement: str,
    source: str,
    supports: list[str] | None = None,
    anchors: list[dict] | None = None,
    session_id: str | None = None,
    author: str | None = None,
) -> dict:
    """Falsify a fact: close the old one and append a replacement that supersedes it.

    The predecessor is not deleted — it stays retrievable as "believed before, corrected
    because…". Every text field is redacted first, exactly like ``add_fact``'s.
    ``supports`` defaults to the predecessor's ``supports`` when omitted.

    Anchoring: pass ``anchors`` (same shape as ``add_fact``'s) to resolve and bind the
    successor to ONLY those refs (best-effort with a graph, orphaned-leaf fallback without
    one — same as ``add_fact``). Omit ``anchors`` (the default) to INHERIT the
    predecessor's bindings VERBATIM instead — same entity_id/tier/weight/relation/status,
    including any ``orphaned`` ones carried as-is. Passing ``anchors`` replaces
    inheritance; it never adds to it.

    ``session_id``/``author`` (optional, I1 — R1 improvement wave §1) are stamped onto the
    successor's provenance, same as ``add_decision``'s/``supersede_decision``'s; an
    unpassed ``session_id`` falls back to the fresh Stop-channel marker when one exists
    (design D7.3). Provenance ``source`` always stamps ``"human"`` here — same as
    ``add_fact``'s.

    Returns ``{"id", "statement", "status", "redactions", "entities", "anchors_skipped",
    "anchors_orphaned", "supersedes"}`` — same shape as ``add_fact``'s plus ``supersedes`` (the
    predecessor's id); ``anchors_orphaned`` entries follow ``add_fact``'s rule (reason
    ``"no-graph"`` for every anchor when no graph is present) and the same ``add_anchors`` repair.
    """
    return _supersede_fact_impl(
        _get_store(),
        _load_reader(),
        old_fact_id,
        statement,
        source,
        supports=supports,
        anchors=anchors,
        session_id=session_id,
        author=author,
    )


def _retrieve_decisions_impl(
    store: Store, include_superseded: bool = False, *, all_proposals: bool = False
) -> list[dict]:
    """Build the decision pool, with all proposals available to the Portal.

    See design/superpowers/specs/2026-11-17-portal-design.md (D4).
    """
    decisions = list(store.iter_decisions())
    if not include_superseded:
        decisions = [
            d
            for d in decisions
            if d.status
            not in (DecisionStatus.SUPERSEDED, DecisionStatus.REJECTED, DecisionStatus.DEPRECATED)
        ]
    # The proposal-surfacing policy applies HERE too (practitioner re-review round 2). This
    # raw listing is deliberately unranked — but "unranked" is a ranking exemption, not a
    # policy exemption: regulated mode and the surfacing window exist to keep unreviewed
    # text away from an agent, and an MCP tool that hands it over anyway is a documented
    # bypass of a security control. Accepted records are untouched.
    if not all_proposals:
        decisions = [
            d for d in decisions if d.status != DecisionStatus.PROPOSED or proposal_surfaces(d)
        ]
    # Mistakes first: gotchas and lessons before ADRs/constraints.
    rank = {DecisionKind.GOTCHA: 0, DecisionKind.LESSON: 1}
    decisions.sort(key=lambda d: rank.get(d.kind, 2))
    return _with_expired_marker([d.model_dump(mode="json") for d in decisions])


# -- the bounded decision listing -----------------------------------------------------------
# see design/superpowers/specs/2026-10-04-bounded-decision-listing-design.md (D1-D5)

_LISTING_LIMIT_MAX = 100
_LISTING_BUDGET_MIN = 4000
_LISTING_BUDGET_MAX = 40000
# The last bound: no tool that renders text from accumulated memory returns more than this.
# 20% under Claude Code's 50,000-character save-to-file threshold.
# see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D1)
_HARD_CAP = 40000
# The statuses a listing hides unless it is asked for them (``include_superseded``, ``status``).
_HISTORY = frozenset(
    {
        DecisionStatus.SUPERSEDED.value,
        DecisionStatus.REJECTED.value,
        DecisionStatus.DEPRECATED.value,
    }
)
_ROW_KEYS = ("id", "kind", "status", "title", "valid_from")
_SEARCHED_FIELDS = ("title", "context", "choice", "rejected", "consequences")
# One definition of a mistake with ``get_task_context`` and the hooks: the kinds of
# ``store_layout.MISTAKE_KINDS``. Gotchas first, then lessons and constraints together.
_MISTAKE_RANK = {
    DecisionKind.GOTCHA.value: 0,
    DecisionKind.LESSON.value: 1,
    DecisionKind.CONSTRAINT.value: 1,
}
_FACT_SEARCHED_FIELDS = ("statement", "source")
# A fact's statement in a row of a partial answer, as serialized (design D7).
_PARTIAL_FACT_CHARS = 240


def _is_fact_row(row: dict) -> bool:
    """A fact in a decision listing: it has no ``kind`` (a sent-earlier decision row keeps
    one)."""
    return "kind" not in row


def _searched_text(row: dict) -> str:
    """The lower-cased text a query word is looked for in: a decision's five prose fields, a
    fact's statement and source (what ``list_facts`` searches)."""
    fields = _FACT_SEARCHED_FIELDS if _is_fact_row(row) else _SEARCHED_FIELDS
    return "\n".join(str(row.get(f) or "") for f in fields).lower()


def _anchors_holding(names: tuple[str, ...], missing: list[str]) -> list[str]:
    """The anchors of a record, as stored, that hold one of ``missing``, the query words the
    record's own text lacks. Empty unless some anchor holds each of those words: then the
    record is an anchor match, and this list is what the answer shows as ``matched_anchors``.
    see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D5)
    """
    lowered = [(name, name.lower()) for name in names]
    if not all(any(word in low for _, low in lowered) for word in missing):
        return []
    return [name for name, low in lowered if any(word in low for word in missing)]


def _query_miss(words: list[str], seen: set[str], need: int, filtered: bool) -> str:
    """Why a query matched nothing, for the hint. ``seen`` holds the words some searched
    record holds, in its text or through an anchor; ``need`` is the number of words a partial
    match must hold. The text speaks of the records the call searched: under a narrowing
    filter, of the records the filters admit.
    see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D8)
    """
    record = "record these filters admit" if filtered else "searched record"
    other = ", or drop a filter" if filtered else ""
    if len(words) == 1:
        return (
            f" No {record} holds that word, in its text or in the name or path of the code it "
            f"is anchored to. Try another word, a symbol or a file name{other}."
        )
    absent = [w for w in words if w not in seen]
    if len(absent) == len(words):
        return (
            f" None of its words occurs in any {record}. Try other words, a symbol or a file "
            f"name{other}."
        )
    if len(words) == 2:
        text = f" No {record} holds both words."
    else:
        text = (
            f" No {record} holds every word, and none holds {need} of the {len(words)} in its text."
        )
    if absent:
        text += f" In no {record}: {_clip(', '.join(absent))}."
    return text + f" Try fewer or other words{other}."


def _history_miss(count: int) -> str:
    """The reason for an empty answer when the records that hold every word are history the
    call hides. The sentence that names ``include_superseded`` follows it (``_listing_hint``).
    see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D7)
    """
    verbs = ("holds", "is") if count == 1 else ("hold", "are")
    return f" {_counted(count, 'record')} that {verbs[0]} every word {verbs[1]} history."


def _replacements(store, matches: list[dict], live: dict[str, dict]) -> dict[str, list[str]]:
    """Live head id -> the ids of the history records among ``matches`` it replaced, for the
    heads that are in ``live``: the records of this call that its filters admit. ``matches``
    are the records of the hidden history that hold every word; each is followed through its
    ``supersedes`` links to the live end of its chain (``Store.live_heads_after``, one read of
    each chain member for the whole call). A match with no live head, or whose head a filter
    excludes, adds nothing.
    see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D8)
    """
    now = datetime.now(UTC)
    head_of: dict[str, str | None] = {}
    for is_fact in (False, True):
        ids = [row["id"] for row in matches if _is_fact_row(row) == is_fact]
        head_of |= store.live_heads_after(ids, fact=is_fact, at=now) if ids else {}
    heads: dict[str, list[str]] = {}
    for row in matches:
        head = head_of[row["id"]]
        if head is not None and head in live:
            heads.setdefault(head, []).append(row["id"])
    return heads


def _rank_listing(rows: list[dict]) -> None:
    """Sort decisions in place as a filtered listing does: mistakes first, then newest."""
    rows.sort(key=_newest_first, reverse=True)
    rows.sort(key=lambda r: _MISTAKE_RANK.get(r["kind"], 2))


def _expired(row: dict, now: datetime) -> bool:
    """A record whose ``valid_to`` has passed: the store's own rule for "no longer valid"
    (``store_layout.is_expired``). ``row`` is a dumped record."""
    return is_expired(row.get("valid_to"), now)


def _with_expired_marker(dumps: list[dict]) -> list[dict]:
    """The dumped records, each one whose ``valid_to`` has passed gaining ``"expired": true``,
    so ``accepted`` beside it is not read as current. The key is absent on a live record, and
    the stored status is not touched (see ``store_layout.is_expired``)."""
    now = datetime.now(UTC)
    for dump in dumps:
        if _expired(dump, now):
            dump["expired"] = True
    return dumps


def _in_history(row: dict) -> bool:
    """A dumped record a default read hides: superseded, rejected, retired or expired.
    ``row`` comes from a ``_with_expired_marker`` list."""
    return row["status"] in _HISTORY or bool(row.get("expired"))


def _compact(row: dict) -> dict:
    """``row`` cut to ``_ROW_KEYS``, keeping its ``expired`` marker."""
    out = {key: row[key] for key in _ROW_KEYS}
    if row.get("expired"):
        out["expired"] = True
    return out


def _accepted_first(groups: list[list[dict]]) -> list[list[dict]]:
    """The groups of a filtered answer in the order they are placed: the records of every group
    that are not proposals, then the proposals of every group. Unratified memory never
    outranks accepted memory, whichever group it matched in
    (``docs/reference/stability.md``); within each half the groups and their own order stand.
    see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D1)
    """
    proposed = DecisionStatus.PROPOSED.value
    settled = [[r for r in group if r["status"] != proposed] for group in groups]
    drafts = [[r for r in group if r["status"] == proposed] for group in groups]
    return settled + drafts


def _counted(count: int, noun: str) -> str:
    """``1 fact``, ``2 facts``."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


# What an answer echoes of the caller's own text, counted as JSON writes it, so an echo cannot
# break the budget.
_ECHO_CHARS = 80
_UNRESOLVED_LISTED = 10
_CANDIDATES_LISTED = 3
_OVERVIEW_HINT = (
    "Full records come back only for a narrowed call: status=..., kind=..., files=[...], "
    "query=..., ids=[...]."
)


def _dump(value) -> str:
    """The wire form of an answer: compact JSON, and the unit ``budget_chars`` counts in."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _listing_values(value, enum, name: str) -> set[str] | None:
    """``status`` or ``kind`` as a set of lowercase enum values; ``None`` when absent or empty.
    An unknown value is an error that names the valid ones."""
    items = [value] if isinstance(value, str) else list(value or [])
    wanted = {text.lower() for item in items if (text := str(item).strip())}
    if not wanted:
        return None
    valid = [member.value for member in enum]
    unknown = sorted(wanted - set(valid))
    if unknown:
        raise ValueError(
            f"unknown {name} {', '.join(repr(u) for u in unknown)}; "
            f"valid values: {', '.join(valid)}"
        )
    return wanted


def _listing_texts(values: list[str] | None) -> list[str]:
    """``files`` or ``ids`` without blank entries; an empty list is an absent filter."""
    return [text for item in values or [] if (text := str(item).strip())]


# A shortened id: at least this many characters, so that a stray word never starts an id.
_ID_PREFIX_MIN = 8
# At most this many candidate ids, and this many notes, are listed for one call.
_ID_CANDIDATES_LISTED = 10
_ID_NOTES_LISTED = 10
# At most this many candidates across all the notes of one call, and the share of the
# ``budget_chars`` the notes and their hint may take (a quarter): the rest is for the records.
_ID_CANDIDATES_TOTAL = 20
_ID_ROOM_SHARE = 4
# A whole id is this long: an entry of 8 or more characters and fewer than this is a prefix, even
# when no record of the kind exists (and so there is no id to compare the length with).
_ULID_LENGTH = 26


def _resolve_id_prefixes(wanted: list[str], known: Iterable[str]) -> tuple[set[str], list[dict]]:
    """The ids to look up for ``wanted`` (every entry, and the id each prefix resolved to) and a
    note for each one that was not a whole id.

    An entry that is a record's id is looked up as it always was. Any other entry is read as
    the start of an id, in either letter case: it resolves to the one record it starts
    (``resolved``), reads nothing when it starts several (``ambiguous``: the first
    ``_ID_CANDIDATES_LISTED`` candidates, sorted, and how many more there were), when it is
    shorter than ``_ID_PREFIX_MIN`` (``too_short``) or when it starts none (``unknown``, said
    only for an entry shorter than a whole id: a longer one is not a prefix of anything).
    Pure: reads no store. # see design/reviews/2026-11-07-mcp-tool-surface/README.md
    """
    ids = sorted(known)
    present = set(ids)
    longest = max((len(i) for i in ids), default=_ULID_LENGTH)
    lowered = [(i.lower(), i) for i in ids]
    # Every entry stays as it was written: whatever is not a whole id matches no record, as
    # before, and a resolved prefix adds the id it names.
    found: set[str] = set(wanted)
    notes: list[dict] = []
    for given in dict.fromkeys(wanted):
        if given in present:
            continue
        shown = _clip(given)
        if len(given) < _ID_PREFIX_MIN:
            notes.append({"given": shown, "status": "too_short", "min_length": _ID_PREFIX_MIN})
            continue
        low = given.lower()
        starts = [original for lower, original in lowered if lower.startswith(low)]
        if len(starts) == 1:
            found.add(starts[0])
            notes.append({"given": shown, "status": "resolved", "id": starts[0]})
        elif starts:
            note: dict = {
                "given": shown,
                "status": "ambiguous",
                "candidates": starts[:_ID_CANDIDATES_LISTED],
            }
            if len(starts) > _ID_CANDIDATES_LISTED:
                note["candidates_omitted"] = len(starts) - _ID_CANDIDATES_LISTED
            notes.append(note)
        elif len(given) < max(longest, _ULID_LENGTH):
            notes.append({"given": shown, "status": "unknown"})
    return found, notes


def _id_lookup_fields(notes: list[dict], omitted: int) -> dict:
    """The envelope keys that carry the notes of :func:`_resolve_id_prefixes`: none when every
    id was a whole one."""
    if not notes:
        return {}
    return {"id_lookup": notes} | ({"id_lookup_omitted": omitted} if omitted else {})


def _id_lookup(
    wanted: list[str],
    known: Iterable[str],
    noun: str,
    budget: int,
    *,
    on_cut: Callable[[str], None] | None = None,
) -> tuple[set[str], dict, str | None]:
    """What a listing does with the ``ids`` it was given: the ids to look up, the envelope keys
    that report the shortened ones, and the sentence for ``hint``.

    The report is bounded so that it never takes more than a quarter of ``budget`` (the rest is
    for the records): at most ``_ID_NOTES_LISTED`` notes and ``_ID_CANDIDATES_TOTAL`` candidates
    across them, then candidates from the last note and notes from the end are left out, until
    the keys and the hint fit. A note left out is counted in ``id_lookup_omitted``, a candidate
    in the note's ``candidates_omitted``.
    """
    found, notes = _resolve_id_prefixes(wanted, known)
    omitted = max(0, len(notes) - _ID_NOTES_LISTED)
    notes = notes[:_ID_NOTES_LISTED]
    left = _ID_CANDIDATES_TOTAL
    for note in notes:
        if "candidates" in note:
            total = len(note["candidates"]) + note.get("candidates_omitted", 0)
            note["candidates"] = note["candidates"][: max(0, left)]
            left -= len(note["candidates"])
            if total > len(note["candidates"]):
                note["candidates_omitted"] = total - len(note["candidates"])

    def cost() -> int:
        return len(_dump(_id_lookup_fields(notes, omitted))) + len(
            _id_lookup_hint(notes, omitted, noun) or ""
        )

    cut = False
    while notes and cost() > budget // _ID_ROOM_SHARE:
        cut = True
        shown = next((n for n in reversed(notes) if n.get("candidates")), None)
        if shown is not None:
            shown["candidates"].pop()
            shown["candidates_omitted"] = shown.get("candidates_omitted", 0) + 1
        else:
            notes.pop()
            omitted += 1
    if cut and on_cut is not None:
        on_cut("Some ID lookup candidates or notes did not fit the budget.")
    return found, _id_lookup_fields(notes, omitted), _id_lookup_hint(notes, omitted, noun)


def _id_lookup_hint(notes: list[dict], omitted: int, noun: str) -> str | None:
    """The sentences that say what became of each shortened id (``noun``: what the listing
    reads: ``record``, ``fact`` or ``domain``), ``None`` when every id was a whole one."""
    said: list[str] = []
    for note in notes:
        given = note["given"]
        if note["status"] == "resolved":
            said.append(f'Id prefix "{given}" → {note["id"]}: pass full ids.')
        elif note["status"] == "ambiguous":
            count = len(note["candidates"]) + note.get("candidates_omitted", 0)
            where = "candidates are in id_lookup; " if note["candidates"] else ""
            said.append(
                f'Id prefix "{given}" matches {count} {noun}s and none was read: '
                f"{where}pass a full id."
            )
        elif note["status"] == "too_short":
            said.append(
                f'"{given}" is too short to resolve: pass the full id, or at least '
                f"{_ID_PREFIX_MIN} characters of it."
            )
        else:
            said.append(f'No {noun} id starts with "{given}": check the id.')
    if omitted:
        said.append(f"{omitted} more ids are not listed in id_lookup.")
    return " ".join(said) or None


def _listing_entities(
    store, reader, files: list[str], borrowed_from: Path | None
) -> tuple[set[str], list[dict]]:
    """The entities each ``files`` entry names, and the entries nothing could read.

    Read the way ``get_task_context`` reads file seeds. With a graph, a path it does not hold
    goes through the seed ladder (a basename, a suffix, a case slip, a directory), the resulting
    seeds through ``resolve_seeds`` (the node mapping and the descriptor), and every entity whose
    descriptor ``file_path`` equals one of the paths read is added: that reaches a file that is
    no longer in the graph. Without a graph only that last step runs, on the spelling
    ``_normalized_seeds`` gives. An entry is judged alone, so each can be reported alone.

    An entry that matched no entity is reported with the reason the ladder gave (``ambiguous``,
    ``directory-too-large``, ``not-in-graph``) or ``no-graph``, and the candidates it offered.
    A file the graph holds with nothing anchored to it is not reported: it was read, and
    ``matched`` says it has no memory.
    see design/superpowers/specs/2026-10-04-bounded-decision-listing-design.md (D3, A2)
    """
    descriptor_lookup = store.descriptor_lookup()
    entities = list(descriptor_lookup.concrete_entities)
    by_path: dict[str, list[str]] = {}
    for entity in entities:
        if entity.descriptor is not None and entity.descriptor.file_path:
            by_path.setdefault(entity.descriptor.file_path, []).append(entity.entity_id)
    # One pass over the entities per call, not one per entry.
    by_node = _entities_by_node(store, entities) if reader is not None else None
    root_of = _once(
        lambda: (
            (repository_root(store.path) if borrowed_from is not None else None)
            or (reader.repo_root() if reader is not None else None)
        )
    )
    worktrees_of = _worktrees_provider(root_of)
    found: set[str] = set()
    unresolved: list[dict] = []
    for entry in files:
        entry_ids: set[str] = set()
        spelled: list[str] = []
        note: seed_ladder.SeedNote | None = None
        if reader is not None:
            read = [Seed(file_path=entry)]
            # Own try/except, as in get_task_context: a ladder that fails leaves the seed as given.
            try:
                if seed_ladder.needs_tolerance(read, reader):
                    ladder = seed_ladder.tolerate(read, reader, root_of, worktrees_of)
                    read, spelled = ladder.exact + ladder.guessed, ladder.unresolved
                    note = next(
                        (
                            n
                            for n in ladder.notes
                            if n.outcome in ("ambiguous", "directory-too-large")
                        ),
                        None,
                    )
            except Exception:
                read, spelled, note = [Seed(file_path=entry)], [], None
            resolved = resolve_seeds(
                read,
                reader,
                store,
                entities_by_node=by_node,
                descriptor_lookup=descriptor_lookup,
            )
            entry_ids = {e.entity_id for e in resolved.seed_entities}
            paths = {s.file_path for s in read if s.file_path} | set(spelled)
        else:
            paths = set(_normalized_seeds(store, [entry]))
        for path in paths:
            entry_ids.update(by_path.get(path, ()))
        if entry_ids:
            found |= entry_ids
            continue
        reason: str
        if note is not None:
            reason, shown, candidates = note.outcome, entry, list(note.read_as[:_CANDIDATES_LISTED])
        elif spelled:
            reason, shown, candidates = "not-in-graph", spelled[0], []
        elif reader is None:
            reason, shown, candidates = (
                "no-graph",
                next(iter(paths)) if len(paths) == 1 else entry,
                [],
            )
        else:
            continue
        unresolved.append(
            {
                "path": _clip(shown),
                "reason": reason,
                "candidates": [_clip(c) for c in candidates],
            }
        )
    return found, unresolved


def _newest_first(record: dict) -> tuple[datetime, str]:
    """Sort key, newest ``valid_from`` first when reversed, ``id`` descending as the tie-break.
    The stamp is parsed: ``...51Z`` and ``...51.5Z`` do not sort as text."""
    return datetime.fromisoformat(record["valid_from"]), record["id"]


def _take(
    count: int, budget: int, size_of: Callable[[int], int], envelope: Callable[[int], int]
) -> int:
    """How many of ``count`` items fit: ``size_of(i)`` is the serialized length of item ``i``
    and ``envelope(k)`` the length of the answer around ``k`` of them, empty list included. An
    item is never cut; the first one that does not fit ends the list."""
    used = 0
    taken = 0
    while taken < count:
        item = size_of(taken) + (1 if taken else 0)  # the comma before every item but the first
        if envelope(taken + 1) + used + item > budget:
            break
        used += item
        taken += 1
    return taken


def _clip(text: str) -> str:
    """``text`` cut, with a ``…``, so that it takes at most ``_ECHO_CHARS`` once JSON-escaped:
    a quote or a backslash costs two characters and a control character six."""
    if len(text) <= _ECHO_CHARS and len(_dump(text)) - 2 <= _ECHO_CHARS:
        return text
    used = kept = 0
    for char in text:
        width = len(_dump(char)) - 2
        if used + width > _ECHO_CHARS - 1:
            break
        used += width
        kept += 1
    return text[:kept] + "…"


# The sections of a rendered context, cheapest to lose first, with the name the cut note gives.
# The nearest-anchored records (a second retrieval, up to the caller's memory budget) go first.
_NEAREST_HEAD = "## Nearest anchored records"
_CUT_ORDER = (
    (_NEAREST_HEAD, "nearest records"),
    ("## Structural map", "structure"),
    ("## Related", "related decisions"),
    ("## Unratified proposals", "unratified proposals"),
    ("## Known facts", "known facts"),
    ("## Decisions", "decisions"),
    ("## ⚠ Known mistakes", "records"),
)
_DRIFT_MARK = " [drifted]"


def _cut_note(lost_chars: int, lost_lines: int, sections: list[str], how: str) -> str:
    names = f", from: {', '.join(sections)}" if sections else ""
    return (
        f"[output cut at {_HARD_CAP} characters: {lost_chars} characters ({lost_lines} lines) "
        f"not shown{names}. {how}]"
    )


def _units(text: str, atoms: list[str]) -> list[str]:
    """``text`` as lines, except that each occurrence of a multi-line ``atom`` (alone on its
    lines) is one unit with its newlines inside."""
    spans: list[tuple[int, int]] = []
    for atom in atoms:
        at = text.find(atom)
        while at != -1:
            end = at + len(atom)
            alone = (at == 0 or text[at - 1] == "\n") and (end == len(text) or text[end] == "\n")
            if alone and all(end <= a or at >= b for a, b in spans):
                spans.append((at, end))
            at = text.find(atom, end)
    out: list[str] = []
    pos = 0
    for a, b in sorted(spans):
        if a > pos:
            out.extend(text[pos : a - 1].split("\n"))
        out.append(text[a:b])
        pos = b + 1
    if pos <= len(text):
        out.extend(text[pos:].split("\n"))
    return out


@dataclasses.dataclass
class _CapReport:
    """What :func:`_hard_cap` did, for the caller's telemetry: whether it cut, and the content
    lines (body and nearest records) that survive in the returned text."""

    cut: bool = False
    kept: list[str] = dataclasses.field(default_factory=list)


def _hard_cap(
    body: str,
    trailer: list[str],
    how: str,
    *,
    legend: str | None = None,
    near: str = "",
    near_at: int = 0,
    cap: int = _HARD_CAP,
    atoms: Iterable[str] = (),
    report: _CapReport | None = None,
    placed: Iterable[str] = (),
) -> str:
    """``body``, the ``legend``, the ``trailer`` blocks and, at index ``near_at`` of the
    trailer, the ``near`` block, joined by blank lines, never longer than ``cap``. An answer
    that fits is returned as it is.

    Otherwise the body and the ``near`` records are cut at line boundaries, section by section
    in ``_CUT_ORDER`` (the nearest records first, then the structural map, the records last;
    text under no known heading goes after them all), and a note naming the sections cut
    follows the body. Only a heading in ``_CUT_ORDER`` starts a section: any other ``## `` line
    (an H2 inside a record's text) belongs to the section it sits in. The trailer blocks (advice:
    how the seeds were read, what is not in the graph, the supersede hint) are never cut, and the
    legend paragraphs stay whenever a kept line carries their ``[drifted]``,
    ``[file-bound]`` or ``[sent earlier]`` marker. A trailer that alone exceeds ``cap``
    is cut from its front, the last lines kept, and the note says so.

    ``atoms`` are rendered records that span several physical lines (a context with a newline
    in it puts the id on a later line): each is cut whole or not at all, so a record never
    loses its id line alone. ``report`` receives the kept units (a line, or an atom), for
    telemetry on what was delivered.

    ``placed`` are the record lines in the order the budget placed them. With it the decisions
    and the mistakes sections are cut as one group, the last-placed line first, so a record the
    ranking put first is cut last whichever section prints it; without it each section is cut
    from its end.
    # see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D1, D7)
    # see design/superpowers/specs/2026-10-12-batch-panel-fixes.md (G1)
    # see design/superpowers/specs/2026-11-14-task-context-files-only-design.md (D11)
    """
    multi = sorted({a for a in atoms if "\n" in a}, key=len, reverse=True)
    body_lines = _units(body, multi)
    near_lines = _units(near, multi) if near else []
    lines = body_lines + near_lines
    split = len(body_lines)
    owner: list[int | None] = []  # the _CUT_ORDER index of the section each line belongs to
    current: int | None = None
    for i, line in enumerate(lines):
        if i == split:
            current = 0  # the whole near block is one section
        elif i < split and line.startswith("## "):
            known = next(
                (j for j, (head, _) in enumerate(_CUT_ORDER) if j and line.startswith(head)), None
            )
            if known is not None:
                current = known
        owner.append(current)
    alive = [True] * len(lines)

    def assemble(part: range) -> str:
        """The kept lines of ``part``; runs of blank lines collapse, edges are trimmed."""
        out: list[str] = []
        for i in part:
            if not alive[i]:
                continue
            for physical in lines[i].split("\n"):  # a record's own blank runs collapse too
                if not physical.strip() and (not out or not out[-1].strip()):
                    continue
                out.append(physical)
        while out and not out[-1].strip():
            out.pop()
        return "\n".join(out)

    def join(note: str | None) -> str:
        kept = assemble(range(split))
        kept_near = assemble(range(split, len(lines)))
        retained = kept + kept_near
        keep_legend = (
            "\n\n".join(
                part
                for part in (legend or "").split("\n\n")
                if (
                    " [file-bound]" in retained
                    if part.startswith("[file-bound]")
                    else (
                        " [sent earlier] " in retained
                        if part.startswith("[sent earlier]")
                        else _DRIFT_MARK in retained
                    )
                )
            )
            or None
        )
        items = list(trailer)
        if kept_near:
            items.insert(min(near_at, len(items)), kept_near)
        return "\n\n".join(p for p in (kept, note, keep_legend, *items) if p)

    def finish(text: str, *, cut: bool) -> str:
        if report is not None:
            report.cut = cut
            report.kept = [ln for i, ln in enumerate(lines) if alive[i] and ln.strip()]
        return text

    full = join(None)
    if len(full) <= cap:
        return finish(full, cut=False)
    cut_sections: list[str] = []
    lost_chars = lost_lines = 0
    fixed = sum(len(p) + 2 for p in (legend or "", *trailer)) + 4
    kept_len = len(body) + (len(near) + 2 if near else 0)
    done = False
    # The known sections in cut order, then whatever sits under no known heading.
    # With `placed`, the decisions and the mistakes sections are one group of record lines,
    # cut in the reverse of the order the budget placed them: what the ranking put first is
    # cut last, whichever of the two sections prints it. A heading goes after its lines.
    rank = {line: n for n, line in enumerate(placed)}
    records_at = next(j for j, (head, _) in enumerate(_CUT_ORDER) if head == "## Decisions")
    for index in [*range(len(_CUT_ORDER)), None]:
        name = "text under no known heading" if index is None else _CUT_ORDER[index][1]
        members = [i for i, o in enumerate(owner) if o == index]
        # Content lines from the end first; the blank lines between sections stay.
        order = sorted(members, key=lambda m: (not lines[m].strip(), -m))
        if rank and index == records_at:
            name = _CUT_ORDER[records_at + 1][1]
            members = [i for i, o in enumerate(owner) if o in (records_at, records_at + 1)]
            order = sorted(
                members,
                key=lambda m: (
                    not lines[m].strip(),
                    lines[m] not in rank,
                    -rank.get(lines[m], 0),
                    -m,
                ),
            )
        elif rank and index == records_at + 1:
            continue
        for i in order:
            note = _cut_note(lost_chars, lost_lines, cut_sections, how)
            # An upper bound (legend counted, digits may grow): the result is checked below.
            if kept_len + len(note) + fixed + 16 <= cap:
                done = True
                break
            if name not in cut_sections:
                cut_sections.append(name)
            alive[i] = False
            kept_len -= len(lines[i]) + 1
            lost_chars += len(lines[i]) + 1
            lost_lines += lines[i].count("\n") + 1
        if done:
            break
    out = join(_cut_note(lost_chars, lost_lines, cut_sections, how))
    if len(out) <= cap:
        return finish(out, cut=True)
    # Every line of the body is gone and the trailer alone is too long for the cap: keep its
    # last lines (the supersede hint comes last) and say what was cut from its front.
    text = "\n\n".join(trailer)
    sections = [*cut_sections, "the start of the advice"]
    room = cap - len(
        _cut_note(lost_chars + len(text), lost_lines + text.count("\n"), sections, how)
    )
    room -= len("\n\n") + 16
    tail = text[-room:] if room > 0 else ""
    newline = tail.find("\n")
    if newline != -1 and len(tail) < len(text):
        tail = tail[newline + 1 :]  # a line boundary, not a half line
    dropped = text[: len(text) - len(tail)]
    note = _cut_note(lost_chars + len(dropped), lost_lines + dropped.count("\n"), sections, how)
    return finish(f"{note}\n\n{tail}".strip()[:cap], cut=True)


def _collapsed(unit: str) -> str:
    """``unit`` as the hard cap's assembly delivers it: runs of blank lines collapse to the
    first of them."""
    out: list[str] = []
    for physical in unit.split("\n"):
        if not physical.strip() and out and not out[-1].strip():
            continue
        out.append(physical)
    return "\n".join(out)


def _delivered(ctx: TaskContext, report: _CapReport) -> TaskContext:
    """``ctx`` as the answer delivers it. When the hard cap cut, only the records whose line
    survives in the returned text count as shown, and the render counters follow (``emitted``
    loses them, ``dropped_for_budget`` gains them, ``degraded`` drops the degraded ones). In
    every case ``chars_used`` is the length of the record lines as delivered, blank runs
    collapsed. A record with no line in ``ctx.line_ids`` (a hand-built context) is kept.
    # see design/superpowers/specs/2026-10-12-batch-panel-fixes.md (C2, round 4)
    """
    if not ctx.line_ids:
        return ctx
    left = {key: list(ids) for key, ids in ctx.line_ids.items()}
    snapshots = {key: list(values) for key, values in ctx.delivery_atoms.items()}
    placements: list[delivery_ledger.Placement] = []
    kept_ids: set[str] = set()
    for unit in report.kept:
        queue = snapshots.get(unit)
        if queue:
            placements.append(delivery_ledger.Placement(queue.pop(0)))
        ids = left.get(unit)
        if ids:
            kept_ids.add(ids.pop(0))
    placed = {record_id for ids in ctx.line_ids.values() for record_id in ids}
    removed = (
        {i for i in ctx.shown_ids if i in placed and i not in kept_ids} if report.cut else set()
    )
    shown = [i for i in ctx.shown_ids if i not in removed]
    chars = sum(
        len(_collapsed(key)) for key, ids in ctx.line_ids.items() for i in ids if i not in removed
    )
    return dataclasses.replace(
        ctx,
        shown_ids=shown,
        full_body_ids=[i for i in ctx.full_body_ids if i not in removed],
        delivery_placements=placements,
        emitted=max(0, ctx.emitted - len(removed)),
        degraded=max(0, ctx.degraded - len(removed & set(ctx.degraded_ids))),
        dropped_for_budget=ctx.dropped_for_budget + len(removed),
        chars_used=chars,
    )


def _listing_overview(
    everything: list[dict],
    include_superseded: bool,
    limit: int,
    budget: int,
    *,
    on_cut: Callable[[str], None] | None = None,
) -> str:
    """The answer to a call with no narrowing filter: what the store holds, and the newest few
    as compact rows. ``total`` and ``counts`` cover every record the proposal policy lets
    through, history included, whatever ``include_superseded`` says. ``counts`` are by stored
    status; ``counts["expired"]`` is how many of them have expired (absent when none has)."""

    def tally(key: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in everything:
            counts[record[key]] = counts.get(record[key], 0) + 1
        return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))

    admitted = [d for d in everything if include_superseded or not _in_history(d)]
    admitted.sort(key=_newest_first, reverse=True)
    rows = [_compact(d) for d in admitted[:limit]]
    counts: dict = {"status": tally("status"), "kind": tally("kind")}
    if lapsed := sum(1 for d in everything if d.get("expired")):
        counts["expired"] = lapsed
    cut_hint = f"{_OVERVIEW_HINT} The newest list was cut by the character budget."

    def answer(shown: list[dict], hint: str) -> dict:
        return {
            "overview": True,
            "total": len(everything),
            "counts": counts,
            "newest": shown,
            "hint": hint,
        }

    # An envelope is measured as it will read if the list ends there: with the plain hint after
    # the last row, with the one that says the budget cut it otherwise.
    taken = _take(
        len(rows),
        budget,
        lambda i: len(_dump(rows[i])),
        lambda k: len(_dump(answer([], _OVERVIEW_HINT if k == len(rows) else cut_hint))),
    )
    if on_cut is not None:
        if taken < len(rows):
            on_cut(cut_hint)
        elif len(rows) < len(admitted):
            on_cut("The newest list reached its record limit.")
    return _dump(answer(rows[:taken], _OVERVIEW_HINT if taken == len(rows) else cut_hint))


def _listing_hint(
    *,
    key: str,
    matched: int,
    returned: int,
    cut: str | None,
    limit: int,
    budget: int,
    unresolved: int,
    unlisted: int,
    echo: str | None,
    has_query: bool,
    history_hint: bool,
    sentences: int = 3,
    main_omitted: int | None = None,
    facts_omitted: int = 0,
    facts_matched: int = 0,
    miss: str | None = None,
    partial: str | None = None,
    replaced: str | None = None,
    id_hint: str | None = None,
) -> str | None:
    """Why a filtered answer is empty, cut, or short of a file: ``None`` only when something
    matched, nothing was left out and every file was read. ``cut`` is the bound that ended
    the list, ``"limit"`` or ``"budget"``; ``unresolved`` counts the files nothing could read
    and ``unlisted`` those ``unresolved_files`` leaves out. No file is named here: the list is
    the one place that says which and why. ``echo`` is the caller's filters, ``None`` when the
    answer had no room for them. ``matched`` and ``returned`` count every record of the answer;
    when it holds facts, ``facts_matched`` and ``facts_omitted`` say how many of those are
    facts and ``main_omitted`` how many records under ``key`` were left out, so the text can
    count the two apart, as the answer's own keys do. A cut hint has three sentences: the
    count and the bound, how to read the omitted records, the advice. ``sentences`` is how
    many of them are kept: an answer that had no room for a whole group keeps the first,
    and the others only beside every omitted id (``_bounded_records``)."""
    parts: list[str] = []
    tool = "retrieve_decisions" if key == "decisions" else "list_facts"
    read = f"Read them with {tool}(ids=[...]) (ids in omitted_ids)."
    more = f"{matched - returned} more matched"
    if facts_omitted:
        # Facts are read with ``list_facts``: ``retrieve_decisions(ids=...)`` returns decisions.
        facts_read = "list_facts(ids=[...]) (ids in omitted_fact_ids)"
        read = (
            f"Read them with {tool}(ids=[...]) (ids in omitted_ids) and {facts_read}."
            if main_omitted
            else f"Read them with {facts_read}."
        )
        # ``omitted`` counts decisions only, so the sentence counts the facts apart.
        more = f"{_counted(facts_omitted, 'more fact')} matched"
        if main_omitted:
            more = f"{_counted(main_omitted, 'more decision')} and {more}"
    if id_hint:
        # What became of a shortened id explains the rest of the hint, so it comes first.
        parts.append(id_hint)
    if partial is not None and matched:
        # The answer holds partial matches: say so before anything about a cut.
        parts.append(partial)
    if replaced is not None and matched:
        # The answer holds the live records that replaced history that held every word.
        parts.append(replaced)
    if matched == 0:
        text = f"Nothing matched {echo or 'the filters'}."
        if has_query:
            # ``miss`` is the caller's own reason; ``list_facts`` keeps the every-word sentence.
            text += miss or (
                " Every word of query must occur in a record: try one or two distinctive words."
            )
        if history_hint:
            text += " History records (superseded, rejected, retired or expired) need"
            text += " status=[...] or include_superseded=True."
        parts.append(text)
    elif cut is not None and returned == 0:
        found = f"{matched} matched"
        if facts_matched:
            found = f"{_counted(facts_matched, 'fact')} matched"
            if matched > facts_matched:
                found = f"{_counted(matched - facts_matched, 'decision')} and {found}"
        text = f"{found}, but the first one does not fit in budget_chars={budget}."
        if budget < _LISTING_BUDGET_MAX:
            text += f" Raise budget_chars (max {_LISTING_BUDGET_MAX})."
        else:
            text += " It is larger than the biggest budget_chars allowed."
        parts.append(text)
    elif cut == "limit":
        raise_it = (
            f", or raise limit (max {_LISTING_LIMIT_MAX})" if limit < _LISTING_LIMIT_MAX else ""
        )
        said = [
            f"{more}; limit={limit} cut the list.",
            read,
            f"Narrow with files=[...] or query=...{raise_it}.",
        ]
        parts.append(" ".join(said[:sentences]))
    elif cut == "budget":
        raise_it = (
            f", or raise budget_chars (max {_LISTING_BUDGET_MAX})"
            if budget < _LISTING_BUDGET_MAX
            else ""
        )
        said = [
            f"{more}; the character budget cut the list.",
            read,
            f"Narrow with files=[...] or query=...{raise_it}.",
        ]
        parts.append(" ".join(said[:sentences]))
    if unresolved:
        text = "Some files could not be read: unresolved_files says which, why, and what to try."
        if unlisted:
            text += f" {unlisted} more are not listed."
        parts.append(text)
    return " ".join(parts) or None


def _decision_listing(
    store,
    reader,
    *,
    include_superseded: bool = False,
    status: str | list[str] | None = None,
    kind: str | list[str] | None = None,
    files: list[str] | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
    borrowed_from: Path | None = None,
    sent: frozenset[str] = frozenset(),
    include_provenance: bool = False,
) -> str:
    """The listing text without the internal full-body delivery evidence."""
    return _decision_listing_result(
        store,
        reader,
        include_superseded=include_superseded,
        status=status,
        kind=kind,
        files=files,
        query=query,
        ids=ids,
        limit=limit,
        budget_chars=budget_chars,
        borrowed_from=borrowed_from,
        sent=sent,
        include_provenance=include_provenance,
    )[0]


@dataclasses.dataclass
class QueryMatch:
    """Ordered full or partial matches and the anchors or history that explain them.

    A live replacement appears in ``full``, with its predecessors in ``history_replacements``.
    The private fields preserve the MCP listing's budget groups and empty-answer hints.
    See design/superpowers/specs/2026-11-17-portal-design.md (D4).
    """

    words: list[str]
    full: list[str]
    partial: list[tuple[str, list[str]]]
    via_anchor: dict[str, list[str]]
    history_replacements: dict[str, list[str]]

    def __post_init__(self) -> None:
        self._groups: list[list[dict]] = []
        self._seen: set[str] = set()
        self._history_count = 0


def match_query(
    store: Store, candidates: list[dict], history: list[dict], query: str
) -> QueryMatch:
    """Match record text and anchors after the caller has applied visibility filters.

    Search hidden history only when there is no full match in the candidate pool, and offer
    partial matches only when neither holds every word. The caller supplies facts in the
    newest-first order of the listing pool. See design/superpowers/specs/
    2026-11-17-portal-design.md (D4).
    """
    words = list(dict.fromkeys(query.lower().split()))
    match = QueryMatch(words, [], [], {}, {})
    if not words:
        return match

    # Anchor names come from the store in one read, only when some record's text misses
    # a word. The code graph is never opened for a query.
    names_of: dict[str, tuple[str, ...]] | None = None

    def anchors_of(record_id: str) -> tuple[str, ...]:
        nonlocal names_of
        if names_of is None:
            names_of = store.anchor_names()
        return names_of.get(record_id, ())

    in_text: list[dict] = []
    anchor_decisions: list[dict] = []
    anchor_facts: list[dict] = []
    held_by: dict[str, list[str]] = {}
    for row in candidates:
        record_id = row["id"]
        body = _searched_text(row)
        held_by[record_id] = [w for w in words if w in body]
        match._seen.update(held_by[record_id])
        missing = [w for w in words if w not in body]
        if not missing:
            in_text.append(row)
            continue
        names = anchors_of(record_id)
        lowered = [name.lower() for name in names]
        match._seen.update(w for w in missing if any(w in low for low in lowered))
        holding = _anchors_holding(names, missing)
        if holding:
            match.via_anchor[record_id] = holding
            (anchor_facts if _is_fact_row(row) else anchor_decisions).append(row)

    # Records with full matches in their text get the first group, followed by those
    # holding a word through an anchor. Proposals in every group follow settled records.
    pool = [r for r in in_text if not _is_fact_row(r)]
    facts = [r for r in in_text if _is_fact_row(r)]
    pool.sort(key=_newest_first, reverse=True)
    # The L0 listing-reorder mutation targets this sort.
    pool.sort(key=lambda d: _MISTAKE_RANK.get(d["kind"], 2))
    _rank_listing(anchor_decisions)
    groups = _accepted_first([pool, facts, anchor_decisions, anchor_facts])
    if any(groups):
        match._groups = groups
        match.full = [row["id"] for group in groups for row in group]
        return match

    in_history: list[dict] = []
    for row in history:
        body = _searched_text(row)
        missing = [w for w in words if w not in body]
        if not missing or _anchors_holding(anchors_of(row["id"]), missing):
            in_history.append(row)
    if in_history:
        match._history_count = len(in_history)
        live = {row["id"]: row for row in candidates}
        match.history_replacements = _replacements(store, in_history, live)
        heads = [live[head] for head in match.history_replacements]
        head_decisions = [d for d in heads if not _is_fact_row(d)]
        head_facts = [d for d in heads if _is_fact_row(d)]
        _rank_listing(head_decisions)
        head_facts.sort(key=_newest_first, reverse=True)
        groups = _accepted_first([head_decisions, head_facts])
        match._groups = groups
        match.full = [row["id"] for group in groups for row in group]
        return match

    # Partial matches need at least half of the words in the record's own text, with
    # a minimum of two. This rules out an any-word match for queries of two words.
    need = max(2, (len(words) + 1) // 2)
    leads = [r for r in candidates if not _is_fact_row(r) and len(held_by[r["id"]]) >= need]
    _rank_listing(leads)
    leads += [r for r in candidates if _is_fact_row(r) and len(held_by[r["id"]]) >= need]
    leads.sort(key=lambda r: -len(held_by[r["id"]]))
    match._groups = _accepted_first([leads])
    match.partial = [(row["id"], held_by[row["id"]]) for group in match._groups for row in group]
    return match


_RANKED_BODY_RATIO = 0.85
_RANKED_ROW_CAP = 6
_lexical_caches: weakref.WeakKeyDictionary[
    Store, dict[bool, tuple[LexicalCacheKey, LexicalIndex]]
] = weakref.WeakKeyDictionary()
_lexical_caches_lock = threading.Lock()


def _lexical_inputs(
    store: Store, *, include_facts: bool, stamp: LexicalCacheKey | None
) -> LexicalIndex | tuple[SearchDocument, ...]:
    """Collect immutable scoring inputs from the caller's verified read snapshot."""
    if stamp is not None:
        with _lexical_caches_lock:
            cache = _lexical_caches.get(store)
            entry = cache.get(include_facts) if cache is not None else None
        if entry and entry[0] == stamp:
            return entry[1]
    decisions = _retrieve_decisions_impl(store, include_superseded=True, all_proposals=True)
    facts = (
        _list_facts_impl(store, include_superseded=True, all_proposals=True)
        if include_facts
        else []
    )
    anchors = store.anchor_names()
    return tuple(
        SearchDocument(
            _record_key(row),
            MappingProxyType(
                {
                    field: row[field]
                    for field in (_FACT_SEARCHED_FIELDS if _is_fact_row(row) else _SEARCHED_FIELDS)
                    if isinstance(row.get(field), str)
                }
            ),
            anchors.get(row["id"], ()),
        )
        for row in itertools.chain(decisions, facts)
    )


def _record_key(row: dict) -> RecordKey:
    return ("fact" if _is_fact_row(row) else "decision", row["id"])


def _rank_bands(rows: list[dict], evidence: dict[RecordKey, Evidence]) -> Iterable[dict]:
    ordered = sorted(rows, key=lambda row: evidence[_record_key(row)].score, reverse=True)
    start = 0
    while start < len(ordered):
        floor = 0.9 * evidence[_record_key(ordered[start])].score
        end = start + 1
        while end < len(ordered) and evidence[_record_key(ordered[end])].score >= floor:
            end += 1
        band = sorted(ordered[start:end], key=_newest_first, reverse=True)
        band.sort(
            key=lambda row: _MISTAKE_RANK.get(row.get("kind", ""), 3 if _is_fact_row(row) else 2)
        )
        yield from band
        start = end


def _ranked_query(
    query: Query,
    candidates: list[dict],
    index: LexicalIndex,
    *,
    include_provenance: bool,
    sent: frozenset[str],
) -> Iterable[dict]:
    evidence = index.evidence(query)
    need = min(2, len(query.terms))
    literal = query.route == "literal" and any(
        hit.literal for row in candidates if (hit := evidence.get(_record_key(row))) is not None
    )

    # A single-segment path needs a path hit, even after its basename is split.
    single_path = "/" in query.literal_key and "/" not in query.literal_key.strip("./")
    component_words = (
        literal_component_words(query.text) if query.route == "literal" and not single_path else ()
    )
    component_phrase = f" {' '.join(component_words)} "

    def holds(value: object) -> bool:
        return isinstance(value, str) and (
            component_phrase in f" {' '.join(literal_component_words(value))} "
        )

    def exact_hit(row: dict) -> bool:
        hit = evidence.get(_record_key(row))
        return bool(hit and hit.exact and (query.route != "literal" or hit.literal))

    def qualifies(row: dict) -> bool:
        key = _record_key(row)
        hit = evidence.get(key)
        if hit is None:
            return False
        if literal:
            return hit.literal
        if exact_hit(row):
            return True
        if not need or len(hit.terms) < need:
            return False
        if query.route != "literal":
            return True
        # A split identifier can match the same phrase in prose or an anchor. Its words
        # scattered across unrelated text do not establish that the identifier exists.
        if len(component_words) < 2:
            return False
        fields = _FACT_SEARCHED_FIELDS if _is_fact_row(row) else _SEARCHED_FIELDS
        own = any(holds(row.get(field)) for field in fields)
        anchors = () if own else tuple(alias for alias in index.anchor_aliases(key) if holds(alias))
        if not (own or anchors):
            return False
        evidence[key] = dataclasses.replace(hit, anchors=anchors)
        return True

    current = [row for row in candidates if qualifies(row)]
    exact = [row for row in current if exact_hit(row)]
    settled_exact = any(row["status"] != "proposed" for row in exact)

    def score(row: dict) -> float:
        return evidence[_record_key(row)].score

    def matched_anchors(row: dict) -> tuple[str, ...]:
        return evidence[_record_key(row)].anchors

    exact_only = bool(exact) and (
        settled_exact or not any(row["status"] != "proposed" for row in current)
    )
    if exact_only:
        current = exact
    ordered: list[dict] = []
    reference = 0.0
    for proposed in (False, True):
        group = [row for row in current if (row["status"] == "proposed") == proposed]
        if not group:
            continue
        if not ordered:
            reference = max(map(score, group))
        for exact_section in (True, False):
            section = [row for row in group if exact_hit(row) == exact_section]

            def tier(row: dict) -> tuple[bool, bool]:
                return bool(matched_anchors(row)), _is_fact_row(row)

            tiers: dict[tuple[bool, bool], list[dict]] = {}
            for row in section:
                tiers.setdefault(tier(row), []).append(row)
            for kind in sorted(tiers):
                ordered.extend(_rank_bands(tiers[kind], evidence))
    if not exact_only and not literal:
        ordered = [row for row in ordered if score(row) >= 0.55 * reference]
    body_count = (
        2 if len(ordered) > 1 and score(ordered[1]) >= _RANKED_BODY_RATIO * reference else 1
    )
    for position, row in enumerate(ordered):
        anchors = matched_anchors(row)
        sent_earlier = not _is_fact_row(row) and row["status"] != "proposed" and row["id"] in sent
        compact = sent_earlier or (not exact_only and position >= body_count)
        body = _compact_ranked_row(row) if compact else row
        if sent_earlier:
            body["sent_earlier"] = True
        if not include_provenance:
            body = {k: v for k, v in body.items() if k != "provenance"}
        if anchors:
            body = {"matched_anchors": list(anchors)} | body
        yield body


def _compact_ranked_row(row: dict) -> dict:
    if not _is_fact_row(row):
        return {"compact": True} | _compact(row)
    compact = {
        "compact": True,
        "id": row["id"],
        "status": row["status"],
        "statement": _clipped(row["statement"], _PARTIAL_FACT_CHARS),
    }
    if row.get("expired"):
        compact["expired"] = True
    return compact


def _listing_array_ends(text: str) -> dict[str, tuple[int, bool]]:
    """Find the closing bracket and occupancy of each existing top-level listing array."""
    decode = json.JSONDecoder().raw_decode

    def skip_space(position: int) -> int:
        return len(text) - len(text[position:].lstrip())

    ends: dict[str, tuple[int, bool]] = {}
    at = skip_space(skip_space(0) + 1)
    while text[at] != "}":
        field, at = decode(text, at)
        value, at = decode(text, skip_space(skip_space(at) + 1))
        if field in ("decisions", "facts"):
            ends[field] = at - 1, bool(value)
        at = skip_space(at)
        if text[at] == ",":
            at = skip_space(at + 1)
    return ends


def _append_ranked_rows(
    text: str,
    store: Store,
    query: str,
    candidates: list[dict],
    main: QueryMatch,
    *,
    candidate_version: tuple[int, int],
    slots: int,
    budget: int,
    include_facts: bool,
    include_provenance: bool,
    sent: frozenset[str],
) -> str:
    """Publish a complete ranked addition or keep the original legacy wire."""
    for use_cache in (True, False):
        retry = use_cache
        try:
            parsed = analyse_query(query)
            if not parsed.primary_key:
                return text
            with store.lexical_read_snapshot(candidate_version, use_cache=use_cache) as snapshot:
                stamp, candidate_version = snapshot
                retry = stamp is not None
                inputs = _lexical_inputs(store, include_facts=include_facts, stamp=stamp)
            if isinstance(inputs, LexicalIndex):
                index = inputs
            else:
                index = LexicalIndex.build(inputs)
                if stamp is not None:
                    with _lexical_caches_lock:
                        _lexical_caches.setdefault(store, {})[include_facts] = (stamp, index)
            rows = _ranked_query(
                parsed, candidates, index, include_provenance=include_provenance, sent=sent
            )
            reply = _place_ranked_rows(text, main, rows, slots=slots, budget=budget)
        except Exception:
            if retry:
                continue
            break
        # Scoring and JSON placement may have overlapped a writer after the snapshot closed.
        return reply if store.lexical_read_version() == candidate_version else text
    return text


def _place_ranked_rows(
    text: str, main: QueryMatch, rows: Iterable[dict], *, slots: int, budget: int
) -> str:
    arrays = _listing_array_ends(text)
    accounted = {_record_key(row) for group in main._groups for row in group}
    tails: dict[str, list[str]] = {field: [] for field in arrays}
    room = budget - len(text)
    placed = 0
    for row in rows:
        kind, record_id = _record_key(row)
        field = "facts" if kind == "fact" else "decisions"
        if field not in arrays or (kind, record_id) in accounted:
            continue
        _, occupied = arrays[field]
        separator = "," if occupied or tails[field] else ""
        addition = separator + _dump(row | {"match": "ranked"})
        if len(addition) > room:
            break
        tails[field].append(addition)
        room -= len(addition)
        placed += 1
        if placed == min(slots, _RANKED_ROW_CAP):
            break
    for field, (at, _) in sorted(arrays.items(), key=lambda item: item[1][0], reverse=True):
        if tails[field]:
            text = text[:at] + "".join(tails[field]) + text[at:]
    return text


def _decision_listing_result(
    store,
    reader,
    *,
    include_superseded: bool = False,
    status: str | list[str] | None = None,
    kind: str | list[str] | None = None,
    files: list[str] | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
    borrowed_from: Path | None = None,
    sent: frozenset[str] = frozenset(),
    include_provenance: bool = False,
    on_cut: Callable[[str], None] | None = None,
    ranked: bool = False,
    capture_legacy: Callable[[str], None] | None = None,
) -> tuple[str, list[str]]:
    """The text ``retrieve_decisions`` sends: an overview, or, with a narrowing filter, full
    records. The length of the text never exceeds the clamped ``budget_chars``.

    Built from ``_retrieve_decisions_impl(store, include_superseded=True)``, so the proposal
    policy lives in one place. The filters (``status``, ``kind``, ``files``, ``query``, ``ids``)
    combine with AND; an empty value is an absent one. ``reader`` is the code graph, ``None``
    without one; ``borrowed_from`` is the main checkout a linked worktree borrowed it from.
    Raises ``ValueError`` naming the valid values for an unknown ``status`` or ``kind``.
    see design/superpowers/specs/2026-10-04-bounded-decision-listing-design.md (D2-D5)
    """
    limit = max(1, min(_LISTING_LIMIT_MAX, limit))
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    statuses = _listing_values(status, DecisionStatus, "status")
    kinds = _listing_values(kind, DecisionKind, "kind")
    wanted_files = _listing_texts(files)
    wanted_ids = _listing_texts(ids)
    terms = (query or "").lower().split()
    candidate_version = None
    if ranked and terms:
        with contextlib.suppress(Exception):
            candidate_version = store.lexical_read_version()
    everything = _retrieve_decisions_impl(store, include_superseded=True)
    if not (statuses or kinds or wanted_files or wanted_ids or terms):
        return _listing_overview(everything, include_superseded, limit, budget, on_cut=on_cut), []

    pool = everything
    # A query also searches the facts, under the filters that mean something for a fact. A fact
    # has no kind, so a ``kind`` filter keeps them out. ``_list_facts_impl`` applies the
    # proposal policy and returns newest first.
    # see design/superpowers/specs/2026-11-14-retrieve-decisions-main-read-tool-design.md (D2)
    searched_facts = _list_facts_impl(store, include_superseded=True) if terms and not kinds else []
    id_fields: dict = {}
    id_hint: str | None = None
    if wanted_ids:
        id_set, id_fields, id_hint = _id_lookup(
            wanted_ids, (r["id"] for r in (*pool, *searched_facts)), "record", budget, on_cut=on_cut
        )
        pool = [d for d in pool if d["id"] in id_set]
    # `status` replaces the default exclusion, and so does asking for a record by id.
    history_hidden = not (statuses or wanted_ids or include_superseded)
    # ``history`` holds the records the default hides, under the call's other filters: a
    # query that finds nothing looks there before it offers a partial match (design D7).
    history: list[dict] = []
    if statuses:
        pool = [d for d in pool if d["status"] in statuses]
    elif history_hidden:
        history = [d for d in pool if _in_history(d)]
        pool = [d for d in pool if not _in_history(d)]
    if kinds:
        pool = [d for d in pool if d["kind"] in kinds]
        history = [d for d in history if d["kind"] in kinds]
    unresolved: list[dict] = []
    anchored: set[str] | None = None
    if wanted_files:
        entity_ids, unresolved = _listing_entities(store, reader, wanted_files, borrowed_from)
        # Any binding counts, an orphaned one too: the question is where the record was
        # anchored, not whether it is still delivered there.
        anchored = {b.record_id for e in entity_ids for b in store.bindings_for_entity_group(e)}
        pool = [d for d in pool if d["id"] in anchored]
        history = [d for d in history if d["id"] in anchored]
    facts: list[dict] = []
    if terms and not kinds:
        facts = searched_facts
        if wanted_ids:
            facts = [f for f in facts if f["id"] in id_set]
        if statuses:
            facts = [f for f in facts if f["status"] in statuses]
        elif history_hidden:
            # A fact whose validity window has closed is history, as a superseded one is: it
            # comes back only when history is asked for (design D2).
            history += [
                f for f in facts if _in_history(f) and (anchored is None or f["id"] in anchored)
            ]
            facts = [f for f in facts if not _in_history(f)]
        if anchored is not None:
            facts = [f for f in facts if f["id"] in anchored]
    partial: str | None = None
    miss: str | None = None
    replacement: str | None = None
    held_by: dict[str, list[str]] = {}
    via: dict[str, list[str]] = {}
    replaced: dict[str, list[str]] = {}
    match = None
    if terms:
        candidates = [*pool, *facts]
        match = match_query(store, candidates, history, query or "")
        groups = match._groups
        via = match.via_anchor
        replaced = match.history_replacements
        if replaced:
            replacement = (
                "No live record holds every word of the query. These are the live records that "
                "replaced the history records named in matched_history, which held every word. "
                "Read a history record with retrieve_decisions(ids=[...]) or list_facts(ids=[...])."
            )
        elif not match.full:
            filtered = bool(statuses or kinds or wanted_files or wanted_ids)
            need = max(2, (len(match.words) + 1) // 2)
            if match._history_count:
                miss = _history_miss(match._history_count)
            elif match.partial:
                held_by = dict(match.partial)
                record = "record these filters admit" if filtered else "record"
                partial = (
                    f"No {record} holds every word of the query. These hold at least {need} of "
                    f"its {len(match.words)} words; matched_words on each says which. "
                    "Read the ones that are about your question with "
                    "retrieve_decisions(ids=[...]) or list_facts(ids=[...])."
                )
            else:
                miss = _query_miss(match.words, match._seen, need, filtered)
    else:
        _rank_listing(pool)
        groups = _accepted_first([pool])

    def shaped(rows: list[dict]) -> list[dict]:
        """Rows as the answer shows them. A fact is never a sent-earlier row (design D2)."""
        if partial is not None:
            # A partial match is a lead, not a record sent in full: a compact row that starts
            # with the words the record's text holds. ``ids=[...]`` returns the body.
            return [
                {
                    "matched_words": held_by[d["id"]],
                    "id": d["id"],
                    "status": d["status"],
                    "statement": _clipped(d["statement"], _PARTIAL_FACT_CHARS),
                }
                | ({"expired": True} if d.get("expired") else {})
                if _is_fact_row(d)
                else {"matched_words": held_by[d["id"]]} | _compact(d)
                for d in rows
            ]
        if not include_provenance:
            rows = [{k: v for k, v in d.items() if k != "provenance"} for d in rows]
        # A record that is in the answer through an anchor says which anchor, and one that
        # replaced a history match says which record held every word (design D8).
        rows = [{"matched_anchors": via[d["id"]]} | d if d["id"] in via else d for d in rows]
        return [
            {"matched_history": replaced[d["id"]]} | d if d["id"] in replaced else d for d in rows
        ]

    groups = [shaped(group) for group in groups]
    echo = ", ".join(
        f"{name}={_clip(value)}"
        for name, value in (
            ("status", ",".join(sorted(statuses)) if statuses else ""),
            ("kind", ",".join(sorted(kinds)) if kinds else ""),
            ("files", f"[{', '.join(wanted_files)}]" if wanted_files else ""),
            ("query", f'"{" ".join(terms)}"' if terms else ""),
            ("ids", f"[{', '.join(wanted_ids)}]" if wanted_ids else ""),
        )
        if value
    )
    # Unreadable files are the whole story of an empty answer only when no file could be read.
    history_hint = history_hidden and not (wanted_files and len(unresolved) == len(wanted_files))
    returned: list[dict] = []
    text = _bounded_records(
        groups[0],
        key="decisions",
        lead={"overview": False} | ({"match": "partial"} if partial is not None else {}),
        middle=id_fields,
        limit=limit,
        budget=budget,
        echo=echo,
        unresolved=unresolved,
        files_given=bool(wanted_files),
        has_query=bool(terms),
        history_hint=history_hint,
        returned=returned,
        extra=groups[1:],
        is_fact=_is_fact_row,
        miss=miss,
        partial=partial,
        replaced=replacement,
        id_hint=id_hint,
    )
    # Only decisions are claimed as sent: no surface back-references a fact. The rows of a
    # partial answer are not records sent in full, so none of them is claimed.
    if partial is None and sent and not wanted_ids:
        answer, compact = json.loads(text), 0
        for i, row in enumerate(answer["decisions"]):
            if row["id"] in sent and row["status"] != "proposed":
                details = {k: row[k] for k in ("matched_history", "matched_anchors") if k in row}
                answer["decisions"][i] = details | _compact(row) | {"sent_earlier": True}
                compact += 1
        if compact:
            hint = (answer["hint"] or "") + (
                f" {compact} records were sent to you earlier in this session and are shown "
                "as rows with sent_earlier; read one again with retrieve_decisions(ids=[...])."
            )
            expanded = _dump(answer | {"hint": hint.lstrip()})
            text = expanded if len(expanded) <= len(text) else _dump(answer)
    if (
        candidate_version is not None
        and match is not None
        and not match.full
        and len(returned) < limit
        and len(text) < budget
    ):
        with contextlib.suppress(Exception):
            if capture_legacy is not None:
                capture_legacy(text)
            text = _append_ranked_rows(
                text,
                store,
                query or "",
                candidates,
                match,
                candidate_version=candidate_version,
                slots=limit - len(returned),
                budget=budget,
                include_facts=not kinds,
                include_provenance=include_provenance,
                sent=frozenset() if wanted_ids else sent,
            )
    if partial is not None:
        return text, []
    return text, [
        d["id"]
        for d in returned
        if not _is_fact_row(d) and d["status"] != "proposed" and d["id"] not in sent
    ]


def _bounded_records(
    pool: list[dict],
    *,
    key: str,
    lead: dict,
    middle: dict,
    limit: int,
    budget: int,
    echo: str,
    unresolved: list[dict],
    files_given: bool,
    has_query: bool,
    history_hint: bool,
    returned: list[dict] | None = None,
    extra: list[list[dict]] | None = None,
    is_fact: Callable[[dict], bool] | None = None,
    miss: str | None = None,
    partial: str | None = None,
    replaced: str | None = None,
    id_hint: str | None = None,
) -> str:
    """The filtered answer both record listings share: ``pool`` (already sorted) cut at ``limit``
    or ``budget``, never mid-record, with the counts, the hint and the unresolved files. The
    length never exceeds ``budget``: when the caller's own text leaves no room, the echo of the
    filters goes first, then the unresolved entries, last one first. ``lead`` and ``middle`` are
    extra envelope fields placed before ``matched`` and before the records.
    ``extra`` holds further groups of records, in order, placed after ``pool`` in the room it
    leaves; ``is_fact`` says which rows are facts and go under ``facts``.
    see design/superpowers/specs/2026-10-04-bounded-decision-listing-design.md (D2-D5)
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D2)
    """
    later = [group for group in extra or [] if group]
    wide = pool + [row for group in later for row in group]
    sizes: dict[int, int] = {}

    def size_of(i: int) -> int:
        # Every list placed below is a head of ``wide``, so one index serves them all.
        if i not in sizes:
            sizes[i] = len(_dump(wide[i]))
        return sizes[i]

    def render(*, echoed: bool, listed: int) -> str:
        """The answer with ``listed`` unresolved entries and, or not, the echo of the filters."""
        shown = unresolved[:listed]

        def answer(over: list[dict], k: int, filled: bool, sentences: int = 3) -> dict:
            """The answer that returns the first ``k`` records of ``over``; without ``filled``
            the record lists are empty, which measures the envelope. Facts go under their own
            key and are counted apart: ``matched``, ``returned``, ``omitted`` and
            ``omitted_ids`` keep meaning the records under ``key``. ``sentences`` is how many
            sentences a cut hint keeps."""
            fact_at = [is_fact is not None and is_fact(r) for r in over]
            fact_total = sum(fact_at)
            matched = len(over) - fact_total
            k_fact = sum(fact_at[:k])
            k_main = k - k_fact
            rows = over[:k] if filled else []
            out: dict = {
                **lead,
                "matched": matched,
                "returned": k_main,
                "omitted": matched - k_main,
                **middle,
            }
            if fact_total:
                out["facts_matched"] = fact_total
                out[key] = [r for r, f in zip(rows, fact_at, strict=False) if not f]
                out["facts"] = [r for r, f in zip(rows, fact_at, strict=False) if f]
            else:
                out[key] = rows
            if k_main < matched:
                out["omitted_ids"] = []
                out["omitted_ids_unlisted"] = matched - k_main
            if k_fact < fact_total:
                out["omitted_fact_ids"] = []
                out["omitted_fact_ids_unlisted"] = fact_total - k_fact
            if files_given:
                out["unresolved_files"] = shown
                out["unresolved_omitted"] = len(unresolved) - len(shown)
            cut = None if k >= len(over) else ("limit" if k >= limit else "budget")
            out["hint"] = _listing_hint(
                key=key,
                matched=len(over),
                returned=k,
                cut=cut,
                limit=limit,
                budget=budget,
                unresolved=len(unresolved),
                unlisted=len(unresolved) - len(shown),
                echo=echo if echoed else None,
                has_query=has_query,
                history_hint=history_hint,
                sentences=sentences,
                main_omitted=matched - k_main,
                facts_omitted=fact_total - k_fact,
                facts_matched=fact_total,
                miss=miss,
                partial=partial,
                replaced=replaced,
                id_hint=id_hint,
            )
            return out

        def place(over: list[dict]) -> int:
            """How many of ``over`` the answer returns: all of them when the whole answer fits,
            else the longest run from the start that fits."""
            if len(over) <= limit and len(_dump(answer(over, len(over), True))) <= budget:
                return len(over)
            return _take(
                min(len(over), limit), budget, size_of, lambda k: len(_dump(answer(over, k, False)))
            )

        # ``pool`` is placed first, as if nothing else had matched. Then the groups of
        # ``extra`` join one at a time, each only when the answer that names it still returns
        # every record the answer without it returns: a group places its records in the room
        # the earlier ones leave (design D4). A group that is refused places no record; the
        # next one is tried on top of it.
        over, taken = pool, place(pool)
        end = len(pool)
        for group in later:
            end += len(group)
            widened = place(wide[:end])
            if widened >= taken:
                over, taken = wide[:end], widened
        refused = len(over) < len(wide)
        if refused:
            # Some group was refused. Its records are still counted and their ids listed as
            # omitted: an answer never reads as complete when a match was left out. That
            # account takes the room the placed records leave, so its hint is cut to its
            # first sentence, and only when the counts and that sentence do not fit does the
            # last placed record give way, one at a time (design D4).
            over = wide
            while taken and len(_dump(answer(over, taken, True, 1))) > budget:
                taken -= 1
        if returned is not None:
            returned[:] = over[:taken]

        def with_ids(sentences: int) -> dict:
            """The answer with the omitted ids, decisions before facts, as many as fit."""
            out = answer(over, taken, True, sentences)
            if taken < len(over):
                room = budget - len(_dump(out))
                for name, facts in (("omitted_ids", False), ("omitted_fact_ids", True)):
                    if name not in out:
                        continue
                    rest = [
                        r["id"]
                        for r in over[taken:]
                        if (is_fact is not None and is_fact(r)) == facts
                    ]
                    for record_id in rest:
                        cost = len(_dump(record_id)) + 1
                        if cost > room:
                            break
                        out[name].append(record_id)
                        room -= cost
                    unlisted = len(rest) - len(out[name])
                    if unlisted:
                        out[f"{name}_unlisted"] = unlisted
                    else:
                        del out[f"{name}_unlisted"]
            return out

        out = with_ids(1 if refused else 3)
        if refused:
            # The ids come before the rest of the hint: it says more only when every omitted
            # id is listed and the longer text still fits.
            for sentences in (3, 2):
                longer = with_ids(sentences)
                if len(_dump(longer)) <= budget and not any(
                    name.endswith("_unlisted") for name in longer
                ):
                    out = longer
                    break
        return _dump(out)

    # The ceiling is the contract: when the caller's own text leaves no room, drop the echo of
    # the filters first, then the unresolved entries, last one first.
    listed = min(len(unresolved), _UNRESOLVED_LISTED)
    text = render(echoed=True, listed=listed)
    if len(text) > budget:
        text = render(echoed=False, listed=listed)
    while len(text) > budget and listed:
        listed -= 1
        text = render(echoed=False, listed=listed)
    return text


@mcp.tool(annotations=_LOCAL_WRITE)
def retrieve_decisions(
    include_superseded: bool = False,
    status: str | list[str] | None = None,
    kind: str | list[str] | None = None,
    files: list[str] | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
    include_provenance: bool = False,
) -> ToolResult:
    """List decisions from the store, bounded. The answer is one JSON object in one text block.

    With no narrowing filter you get an overview: the total, counts by status and kind, and the
    newest records as compact rows. Pass a filter to get full records. Without a query, each
    status group starts with gotchas, then lessons and constraints, then other kinds, newest
    first per rank. On Codex and Claude Code, an existing claim for a full decision in this
    session and for the calling agent makes it a pointer with ``sent_earlier: true``.
    An ID lookup with ``ids=[...]`` and no ``query`` returns full bodies, even after an earlier
    delivery. With a ``query``, ranked rows can be pointers. Proposed records never become
    sent-earlier rows. Answers are cut at ``limit`` (default 25, max 100) or ``budget_chars``
    (default 24000, max 40000), whichever comes first; ``hint`` says what cut the list or why
    it is empty.
    Full records leave out ``provenance`` (capture source, session, commit); pass
    ``include_provenance=True`` for it on full records. Already-sent rows stay compact;
    use ``ids=[...]`` without ``query`` and with that flag for the full record.

    Filters combine with AND, and an empty one is ignored. ``status`` and ``kind`` take one
    value or a list (status: proposed, accepted, superseded, rejected, deprecated; kind: adr,
    lesson, constraint, gotcha) and ``status`` replaces the default, which hides superseded,
    rejected, retired (deprecated) and expired records. A record is expired when its ``valid_to``
    has passed, whatever its ``status``: it is history, and a row or record of one says
    ``"expired": true`` beside its ``status``; ``counts["expired"]`` counts them. ``files`` are
    repo-relative paths, read the way ``get_task_context`` reads them (a basename or a
    directory works); records anchored to them match, and ``unresolved_files`` says, for each
    path nothing could read, why and what to try instead (``reason``, ``candidates``).
    ``query`` is your question in a few words. For a full match the
    ``query`` words must all occur in a record: in its text, or in the name or path of the code
    it is anchored to through a live or degraded anchor, so a symbol or file name finds its
    records. Within each status group, decisions whose own text holds every word come before
    decisions found through an anchor. Each of those two match groups follows the kind and
    recency order above. A record found through an anchor starts with ``matched_anchors``,
    the anchors that held the word. When only history holds every word and
    a live record replaced it, that record is the answer and ``matched_history`` names the
    history record. When no record holds every word, the legacy result can be a partial answer
    (``"match": "partial"``). Legacy partial rows are compact pointers to records whose text
    holds at least half of the words and at least two, each with ``matched_words``. Read the
    ones that are about your question with ``ids=[...]`` and no ``query``. A query of one or
    two words has no partial form. Without a full or partial match the legacy result
    stays empty and says why. A query also returns the facts whose ``statement`` or
    ``source`` hold every word, or hold it through an anchor, under ``facts``
    (``facts_matched`` counts them). Within each status group they come after the decisions
    that hold every word in their own text and take the room the records before them leave.
    ``kind`` keeps them out. A fact whose ``valid_to`` has passed is expired and history too,
    shown with ``include_superseded=True``. Read an omitted fact with ``list_facts(ids=[...])``
    (ids in ``omitted_fact_ids``). Every legacy match is counted. Omission IDs are listed as
    far as the budget allows.

    When legacy matching finds no full match, ``retrieve_decisions`` can append up to six leads
    marked ``"match": "ranked"`` in the existing ``decisions`` and ``facts`` arrays, within
    ``limit`` and ``budget_chars``. An omitted full match still blocks ranking. Each ranked
    suffix follows its legacy rows and puts proposals after other ranked rows. When the
    legacy reply omits ``facts``, ranked facts are skipped. Counts, omission IDs, the hint and
    top-level ``match`` describe the legacy answer. Read both arrays, if present, even when
    ``returned`` is zero. Use each ranked row's ``compact`` flag to tell a pointer (``true``)
    from a full body. Read a pointer in full by ID without ``query``, with
    ``retrieve_decisions`` for a decision or ``list_facts`` for a fact. Ranked decisions honor
    existing ``sent_earlier`` claims and become pointers when the rule applies. Receiving a
    ranked body creates no claim, so a later ordinary query can deliver that record in full.

    Accepted records have selection priority. Each array keeps proposals after other rows
    within its legacy portion and within its ranked portion. The arrays have no shared wire
    order.

    ``ids`` returns those records, superseded ones too. An id may be shortened to its first 8
    or more characters, in either letter case: it then reads the one record it starts, and
    ``id_lookup`` and ``hint`` say which full id it resolved to. A prefix that starts several
    records reads none and lists up to 10 candidate ids; one that is shorter than 8 characters
    or starts no id is reported the same way (``id_lookup``). History of one topic:
    ``query="<words>", include_superseded=True``.
    """
    # A `ToolResult` return is what keeps FastMCP from declaring an output schema and sending the
    # JSON a second time as `structuredContent` (design D1; the smoke test reads the wire).
    # The code graph is read only when a path has to be matched against it.
    reader, borrowed_from = _synced_reader() if _listing_texts(files) else (None, None)
    store = _get_store()
    prefix = _sent_prefix(store)
    sent, claims = _sent_ids(store, prefix) if prefix is not None else (frozenset(), False)
    legacy_text = None

    def capture_legacy(value: str) -> None:
        nonlocal legacy_text
        legacy_text = value

    for _attempt in range(2):
        legacy_text = None
        text, full_ids = _decision_listing_result(
            store,
            reader,
            include_superseded=include_superseded,
            status=status,
            kind=kind,
            files=files,
            query=query,
            ids=ids,
            limit=limit,
            budget_chars=budget_chars,
            borrowed_from=borrowed_from,
            sent=sent,
            include_provenance=include_provenance,
            ranked=True,
            capture_legacy=capture_legacy,
        )
        if claims and full_ids:
            supported = store.decisions_with_live_support(full_ids)
            full_ids = [rid for rid in full_ids if rid not in supported]
        if not claims or _claim_sent(store, prefix, full_ids):
            break
        sent, claims = frozenset(), False
    # An overview (no narrowing filter) is a glance at the store, not a question: no row.
    _journal_listing(store, "retrieve_decisions", legacy_text or text, "decisions")
    return ToolResult(content=text)


def _list_facts_impl(
    store: Store, include_superseded: bool = False, *, all_proposals: bool = False
) -> list[dict]:
    """Testable core for list_facts (Gap 1, design/superpowers/specs/
    2026-07-10-ratification-ux-and-mcp-gaps-design.md) -- mirrors
    ``_retrieve_decisions_impl``'s default filtering (excludes SUPERSEDED/REJECTED) and
    full model-dump contract. Sort differs: facts carry no ``kind``, so there is no
    mistakes-first ranking analogue -- sorted purely newest-first (``valid_from`` desc,
    ``id`` desc as a deterministic tiebreak).

    The Portal can request all proposals (2026-11-17-portal-design.md, D4).
    """
    facts = list(store.iter_facts())
    if not include_superseded:
        facts = [
            f for f in facts if f.status not in (DecisionStatus.SUPERSEDED, DecisionStatus.REJECTED)
        ]
    # Same policy application as `_retrieve_decisions_impl` — see its comment.
    if not all_proposals:
        facts = [f for f in facts if f.status != DecisionStatus.PROPOSED or proposal_surfaces(f)]
    facts.sort(key=lambda f: (f.valid_from, f.id), reverse=True)
    return _with_expired_marker([f.model_dump(mode="json") for f in facts])


def _fact_listing(
    store,
    reader,
    *,
    include_superseded: bool = False,
    status: str | list[str] | None = None,
    files: list[str] | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    supports: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
    borrowed_from: Path | None = None,
    on_cut: Callable[[str], None] | None = None,
) -> str:
    """The text ``list_facts`` sends: the newest facts in full, cut at ``limit`` or
    ``budget_chars`` (the length never exceeds the clamped budget), with the counts of every
    fact the proposal policy lets through. Filters combine with AND; an empty value is an absent
    one. ``reader`` is the code graph, ``None`` without one (``files`` then match by path alone).
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D2)
    """
    limit = max(1, min(_LISTING_LIMIT_MAX, limit))
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    statuses = _listing_values(status, DecisionStatus, "status")
    wanted_files = _listing_texts(files)
    wanted_ids = _listing_texts(ids)
    wanted_supports = _listing_texts(supports)
    terms = (query or "").lower().split()
    everything = _list_facts_impl(store, include_superseded=True)
    counts: dict[str, int] = {}
    for fact in everything:
        counts[fact["status"]] = counts.get(fact["status"], 0) + 1
    counts = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    # ``counts["expired"]`` says how many of those facts have expired; it is absent when none has.
    count_fields: dict = {"status": counts}
    if lapsed := sum(1 for fact in everything if fact.get("expired")):
        count_fields["expired"] = lapsed

    pool = everything
    id_fields: dict = {}
    id_hint: str | None = None
    if wanted_ids:
        id_set, id_fields, id_hint = _id_lookup(
            wanted_ids, (f["id"] for f in pool), "fact", budget, on_cut=on_cut
        )
        pool = [f for f in pool if f["id"] in id_set]
    history_hidden = not (statuses or wanted_ids or include_superseded)
    if statuses:
        pool = [f for f in pool if f["status"] in statuses]
    elif history_hidden:
        pool = [f for f in pool if not _in_history(f)]
    if wanted_supports:
        supported = set(wanted_supports)
        pool = [f for f in pool if supported.intersection(f["supports"])]
    unresolved: list[dict] = []
    if wanted_files:
        entity_ids, unresolved = _listing_entities(store, reader, wanted_files, borrowed_from)
        anchored = {b.record_id for e in entity_ids for b in store.bindings_for_entity_group(e)}
        pool = [f for f in pool if f["id"] in anchored]
    if terms:
        pool = [
            f
            for f in pool
            if all(term in f"{f['statement']}\n{f['source']}".lower() for term in terms)
        ]
    # `_list_facts_impl` returns newest first already (valid_from, id descending).
    echo = ", ".join(
        f"{name}={_clip(value)}"
        for name, value in (
            ("status", ",".join(sorted(statuses)) if statuses else ""),
            ("files", f"[{', '.join(wanted_files)}]" if wanted_files else ""),
            ("query", f'"{" ".join(terms)}"' if terms else ""),
            ("ids", f"[{', '.join(wanted_ids)}]" if wanted_ids else ""),
            ("supports", f"[{', '.join(wanted_supports)}]" if wanted_supports else ""),
        )
        if value
    )
    history_hint = history_hidden and not (wanted_files and len(unresolved) == len(wanted_files))
    return _bounded_records(
        pool,
        key="facts",
        lead={},
        middle={"counts": count_fields, **id_fields},
        limit=limit,
        budget=budget,
        echo=echo,
        unresolved=unresolved,
        files_given=bool(wanted_files),
        has_query=bool(terms),
        history_hint=history_hint,
        id_hint=id_hint,
    )


@mcp.tool(annotations=_READ_ONLY)
def list_facts(
    include_superseded: bool = False,
    status: str | list[str] | None = None,
    files: list[str] | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    supports: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
) -> ToolResult:
    """List facts from the store, bounded. The answer is one JSON object in one text block:
    ``{"matched", "returned", "omitted", "counts": {"status": {...}}, "facts": [...], "hint"}``,
    the newest facts in full (``valid_from`` descending), cut at ``limit`` (default 25, max 100)
    or ``budget_chars`` (default 24000, max 40000), whichever comes first. ``hint`` says what
    cut the list or why it is empty; ``counts`` covers every fact visible to the store's proposal
    policy, history included.

    The default hides superseded, rejected, retired and expired facts (a fact is expired when its
    ``valid_to`` has passed, whatever its ``status``; it then carries ``"expired": true`` and
    ``counts["expired"]`` counts them); ``include_superseded=True`` shows them, and so does
    ``status`` (one value or a list: proposed, accepted, superseded, rejected, deprecated).
    Filters combine with AND, and an empty one is ignored. ``files`` are repo-relative paths,
    read the way ``get_task_context`` reads them; facts anchored to them match, and
    ``unresolved_files`` says, for each path nothing could read, why. ``query`` words
    must all occur in ``statement`` or ``source``. ``ids`` returns those facts; an id may be
    shortened to its first 8 or more characters (see ``retrieve_decisions``: ``id_lookup`` and
    ``hint`` report what each shortened id became).
    ``supports`` is a list of decision ids: only facts attached to (supporting) any of them
    match; an unknown id matches nothing.
    """
    # Read-only: the graph is read without the lazy sync that `retrieve_decisions` runs.
    reader = _load_reader() if _listing_texts(files) else None
    store = _get_store()
    text = _fact_listing(
        store,
        reader,
        include_superseded=include_superseded,
        status=status,
        files=files,
        query=query,
        ids=ids,
        supports=supports,
        limit=limit,
        budget_chars=budget_chars,
        borrowed_from=None,
    )
    # No overview mode here: a call counts as asking only when it names a filter.
    named = False
    with contextlib.suppress(Exception):
        named = bool(
            _listing_values(status, DecisionStatus, "status")
            or _listing_texts(files)
            or _listing_texts(ids)
            or _listing_texts(supports)
            or (query or "").split()
        )
    _journal_listing(store, "list_facts", text, "facts", counted=named)
    return ToolResult(content=text)


_FIND_ENTITY_NO_RECORD = (
    "The code graph holds this name, but this lookup found no memory entity for it. An entity "
    "stored under another spelling of the name is not ruled out."
)
_FIND_ENTITY_UNKNOWN_NAME = (
    "Neither memory nor the code graph matches this name as given. find_entity takes a code "
    "name: a symbol, Type.member with its file_path (a member is not found without its file), "
    "or a file path. To search records by topic, use retrieve_decisions(query=...)."
)
_FIND_ENTITY_NO_GRAPH = (
    "Memory has no entity for this name as given, and no code graph was available to check "
    "other spellings (Graphify names a method .member(), not Type.member). find_entity takes a "
    "code name: a symbol, Type.member with its file_path, or a file path. To search records by "
    "topic, use retrieve_decisions(query=...)."
)
_FIND_ENTITY_OTHER_FILE = (
    "The exact lookup found nothing in the file_path you gave; this is the only entity of this "
    "name, in the file its descriptor names."
)


def _find_entity_impl(
    store: Store,
    name: str,
    file_path: str | None = None,
    *,
    load_reader: Callable[[], GraphifyReader | None] | None = None,
) -> dict:
    """Match the exact descriptor, then the name, then consult the graph on a full miss.

    Never guesses: a name reused across files with no ``file_path`` to disambiguate comes
    back as ``candidates`` rather than an arbitrary pick. Spelling twins of one file
    (``src/sidegraph/store.py`` and ``store.py`` there) are one identity and answer as the
    basename entity; two files stay ``candidates``.
    """
    entity = store.find_entity(name, file_path)
    hint = None
    if entity is None:
        candidates = store.find_identities_by_name(name)
        if len(candidates) == 1:
            entity = candidates[0]
            other_file = entity.descriptor.file_path if entity.descriptor else None
            if file_path and other_file and file_path != other_file:
                hint = _FIND_ENTITY_OTHER_FILE
        elif not candidates:
            if not name.strip():
                return {"found": False, "hint": _FIND_ENTITY_UNKNOWN_NAME}
            res = None
            with contextlib.suppress(Exception):
                if load_reader is not None and (reader := load_reader()) is not None:
                    res = resolve_seeds([Seed(name=name, file_path=file_path)], reader, store)
            if res is None:
                return {"found": False, "hint": _FIND_ENTITY_NO_GRAPH}
            if not (pool := sorted(res.seed_entities, key=lambda e: e.entity_id)):
                hint = _FIND_ENTITY_NO_RECORD if res.seed_node_ids else _FIND_ENTITY_UNKNOWN_NAME
                return {"found": False, "hint": hint}
            named = [e for e in pool if e.entity_id in res.named_entity_ids]
            entity = named[0] if len(named) == 1 else None
            candidates = named or pool
        if entity is None:
            return {
                "found": False,
                "candidates": [
                    {
                        "entity_id": c.entity_id,
                        "canonical_name": c.canonical_name,
                        "file_path": c.descriptor.file_path if c.descriptor else None,
                    }
                    for c in candidates
                ],
            }

    bindings = store.bindings_for_entity(entity.entity_id)
    types = store.record_types(b.record_id for b in bindings)
    return {
        "found": True,
        "entity_id": entity.entity_id,
        "canonical_name": entity.canonical_name,
        "descriptor": entity.descriptor.model_dump() if entity.descriptor else None,
        "last_seen_node_id": entity.last_seen_node_id,
        "bindings": [
            {
                "record_id": b.record_id,
                "record_type": types.get(b.record_id, "unknown"),
                "tier": b.tier,
                "status": b.status,
            }
            for b in bindings
        ],
        **({"hint": hint} if hint else {}),
    }


def _find_entity_listing(
    store: Store,
    name: str,
    file_path: str | None = None,
    budget_chars: int = 24000,
    *,
    load_reader: Callable[[], GraphifyReader | None] | None = None,
) -> str:
    """Bound the wire lookup, preserving identities and whole binding/candidate rows."""
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    full = _find_entity_impl(store, name, file_path, load_reader=load_reader)
    same_file = file_path and all(c["file_path"] == file_path for c in full.get("candidates", []))
    clipped: list[str] = []
    fields = [(full, "canonical_name"), (full, "last_seen_node_id")]
    if full.get("descriptor"):
        fields += [(full["descriptor"], "name"), (full["descriptor"], "file_path")]
    for candidate in full.get("candidates", []):
        fields += [(candidate, "canonical_name"), (candidate, "file_path")]
    for target, field in fields:
        value = target.get(field)
        if isinstance(value, str) and _width(value) > _IDENTITY_WIDTH:
            target[field] = _clipped(value, _IDENTITY_WIDTH)
            if field not in clipped:
                clipped.append(field)
    key = "bindings" if full.get("found") else "candidates"
    if key not in full:
        return _dump(full)
    rows = full[key]
    total = len(rows)
    omitted_key = "omitted" if key == "bindings" else "candidates_omitted"

    def answer(k: int, shown: list[dict]) -> dict:
        out = {**full, key: shown}
        hints = [full["hint"]] if "hint" in full else []
        if k < total:
            out[omitted_key] = total - k
            out["omitted_ids"] = []
            out["omitted_ids_unlisted"] = total - k
            if key == "bindings":
                hints.append(
                    f"{total - k} more bindings not shown. get_entity_history(entity_id=...) "
                    "lists every record anchored here; read one with retrieve_decisions(ids=[...]) "
                    "or list_facts(ids=[...]) (ids in omitted_ids)."
                )
            else:
                step = ". Use entity_id." if same_file else "; pass file_path to choose one."
                hints.append(f"{total - k} more candidates not shown{step}")
            if budget < _LISTING_BUDGET_MAX:
                hints.append(f"Raise budget_chars (max {_LISTING_BUDGET_MAX}).")
        hints += [f"Bounded: the entity {field} was clipped." for field in clipped]
        if hints:
            out["hint"] = " ".join(hints)
        return out

    # A partial answer's hint can be larger than the complete envelope.
    complete = _dump(answer(total, rows))
    if len(complete) <= budget:
        return complete

    taken = _take(total, budget, lambda i: len(_dump(rows[i])), lambda k: len(_dump(answer(k, []))))
    out = answer(taken, rows[:taken])
    if taken < total:
        remaining = [row["record_id" if key == "bindings" else "entity_id"] for row in rows[taken:]]
        room = budget - len(_dump(out))
        for record_id in remaining:
            cost = len(_dump(record_id)) + 1
            if cost > room:
                break
            out["omitted_ids"].append(record_id)
            room -= cost
        out["omitted_ids_unlisted"] = len(remaining) - len(out["omitted_ids"])
        if not out["omitted_ids_unlisted"]:
            del out["omitted_ids_unlisted"]
        while len(_dump(out)) > budget and out["omitted_ids"]:
            out["omitted_ids"].pop()
            out["omitted_ids_unlisted"] = len(remaining) - len(out["omitted_ids"])
    return _dump(out)


@mcp.tool(annotations=_READ_ONLY, output_schema=None)
def find_entity(name: str, file_path: str | None = None, budget_chars: int = 24000) -> ToolResult:
    """Look up an entity_id by name (+ optional file_path) — the missing link that lets an
    agent chain ``add_decision``/``propose_decisions`` output into ``get_entity_history``
    without reading the store directly.

    Tries an exact descriptor match (canonicalized name + file_path) first; if that misses,
    falls back to a name-only scan across all entities. A single name-only match is
    returned as found; multiple matches are ambiguous and returned as ``candidates``
    (never guessed at) — pass ``file_path`` to disambiguate; candidates that share one file
    are told apart only by their ``entity_id``.
    On a full miss the code graph is asked, so ``Type.member`` with its
    ``file_path`` reaches a method Graphify names ``.member()``. A unique name-only match in another
    file than ``file_path`` carries a hint that says so.

    Returns ``{"found": True, "entity_id", "canonical_name", "descriptor", ...
    "last_seen_node_id", "bindings": [{"record_id", "record_type", "tier", "status"}, ...]}``
    (``record_type`` is ``"decision"`` or ``"fact"``, or ``"unknown"`` for a binding whose record
    exists in neither table) when resolved to exactly one entity;
    ``{"found": False, "hint": ...}`` when nothing matches, the hint saying whether the
    code graph holds the name; or
    ``{"found": False, "candidates": [{"entity_id", "canonical_name", "file_path"}, ...]}``
    when the name alone is ambiguous. One text block, bounded by ``budget_chars``
    (default 24000, maximum 40000); ``omitted_ids`` names the remainder, and
    ``omitted_ids_unlisted`` counts ids that did not fit. Oversized entity text is clipped
    with an explicit hint; identity and record ids are preserved.
    """
    store = _get_store()

    def _borrowed() -> GraphifyReader | None:
        borrowed = open_borrowed_reader(store.path, opener=_READERS.get)
        return borrowed[0] if borrowed else None

    answer = _find_entity_listing(
        store, name, file_path, budget_chars, load_reader=lambda: _load_reader(store) or _borrowed()
    )
    # It names a thing, so it is asking; it returns no record bodies, so nothing was delivered.
    _record_listing(store, "find_entity", [])
    return ToolResult(content=answer)


def _get_entity_history_impl(store: Store, entity_id: str) -> list[dict]:
    """Testable core for get_entity_history (Gap 2, design/superpowers/specs/
    2026-07-10-ratification-ux-and-mcp-gaps-design.md): every decision AND fact anchored
    to ``entity_id``, newest first.

    The record types of all the entity's bindings come from one ``store.record_types`` read;
    each record is then loaded with the getter its type names. A binding whose record exists
    in neither table (an unknown record kind) stays skipped, same as before this wave.
    Previously this only ever tried ``get_decision`` -- a fact-only binding vanished from
    history with no trace. Every returned dict gains ``"record_type": "decision" | "fact"``
    (additive -- existing consumers keyed on the pre-existing fields are unaffected); the
    merged list stays sorted ``valid_from`` desc, exactly as before.
    """
    entity = store.get_entity(entity_id)
    ids = [m.entity_id for m in store.identity_members(entity)] if entity else [entity_id]
    # A record bound to a spelling twin of the entity is part of its history (D2): union the
    # members' bindings, one per record.
    bindings = list(
        {b.record_id: b for eid in ids for b in store.bindings_for_entity(eid)}.values()
    )
    types = store.record_types(b.record_id for b in bindings)
    records: list[tuple[str, Decision | Fact]] = []
    for b in bindings:
        kind = types.get(b.record_id)
        if kind == "decision":
            decision = store.get_decision(b.record_id)
            if decision is not None:
                records.append(("decision", decision))
        elif kind == "fact":
            fact = store.get_fact(b.record_id)
            if fact is not None:
                records.append(("fact", fact))
    # History keeps superseded, rejected and retired records (the "tried before" chain), but a
    # proposal obeys the surfacing policy here as in every other raw listing: regulated mode and
    # the window exist to keep unreviewed text away from the agent.
    records = [
        pair
        for pair in records
        if pair[1].status != DecisionStatus.PROPOSED or proposal_surfaces(pair[1])
    ]
    records.sort(key=lambda pair: pair[1].valid_from, reverse=True)
    out = []
    for record_type, record in records:
        dump = record.model_dump(mode="json")
        dump["record_type"] = record_type
        out.append(dump)
    return _with_expired_marker(out)


def _history_row(record: dict) -> dict:
    """A record in short form: enough to recognise it and to ask for it by id."""
    return {
        "id": record["id"],
        "record_type": record["record_type"],
        "kind": record.get("kind"),
        "status": record["status"],
        "valid_from": record["valid_from"],
        "title": _clip(str(record.get("title") or record.get("statement") or "")),
    } | ({"expired": True} if record.get("expired") else {})


def _entity_history_listing(
    store: Store,
    entity_id: str,
    *,
    status: str | list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
) -> str:
    """The text ``get_entity_history`` sends: every record anchored to the entity, newest first.

    Fill rule: full records up to half the budget (at least one, at most ``limit``), then a
    short row for each other record, and the ids of those that do not fit as rows; the length
    never exceeds the clamped budget. A record is never dropped, only shortened or named,
    except a proposal the surfacing policy withholds (see ``_get_entity_history_impl``).
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D3)
    """
    limit = max(1, min(_LISTING_LIMIT_MAX, limit))
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    statuses = _listing_values(status, DecisionStatus, "status")
    records = _get_entity_history_impl(store, entity_id)
    if statuses:
        records = [r for r in records if r["status"] in statuses]
    matched = len(records)
    shown_id = _clip(entity_id)

    def build(k: int, rows: int, ids: int | None) -> dict:
        rest = records[k:]
        out: dict = {
            "entity_id": shown_id,
            "matched": matched,
            "returned": k,
            "omitted": matched - k,
            "records": records[:k],
        }
        if rest:
            out["omitted_records"] = [_history_row(r) for r in rest[:rows]]
            tail = [r["id"] for r in rest[rows:]]
            if tail:
                listed = tail if ids is None else tail[:ids]
                out["omitted_ids"] = listed
                if len(listed) < len(tail):
                    out["omitted_ids_unlisted"] = len(tail) - len(listed)
            if not out["omitted_records"]:
                del out["omitted_records"]
            where = []
            if "omitted_records" in out:
                where.append("short rows in omitted_records")
            if "omitted_ids" in out:
                where.append("bare ids in omitted_ids")
            hint = (
                f"{len(rest)} more records are anchored to this entity: {', '.join(where)}. "
                "Explicit-id reads obey the surfacing policy. For complete local records use "
                "Store.get_decision(id) or Store.get_fact(id) on the configured store, "
                "or narrow with status=[...]."
            )
            if "omitted_ids_unlisted" in out:
                hint += (
                    f" {out['omitted_ids_unlisted']} ids are not listed "
                    "(omitted_ids_unlisted): narrow with status=[...] to reach them."
                )
            out["hint"] = hint
        elif matched == 0:
            out["hint"] = (
                "Nothing visible is anchored to this entity: the status filter matched nothing, "
                "or the only records are proposals the surfacing policy withholds "
                "(list_proposed shows the review queue). find_entity(name) looks an "
                "entity_id up."
            )
        else:
            out["hint"] = None
        return out

    # (1) Full records: up to half the budget, at least one, at most `limit`.
    k = 0
    used = 0
    for record in records[:limit]:
        size = len(_dump(record)) + (1 if k else 0)
        if k and used + size > budget // 2:
            break
        used += size
        k += 1
    while k >= 0:
        # (2) Rows for all the rest if they fit; else the most rows that fit, ids for the others.
        rest_count = matched - k
        if len(_dump(build(k, rest_count, None))) <= budget:
            return _dump(build(k, rest_count, None))
        lo, hi = 0, rest_count - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(_dump(build(k, mid, None))) <= budget:
                lo = mid
            else:
                hi = mid - 1
        if len(_dump(build(k, lo, None))) <= budget:
            return _dump(build(k, lo, None))
        # (3) Not even the ids fit: list as many as do, count the rest.
        lo2, hi2 = 0, rest_count
        while lo2 < hi2:
            mid = (lo2 + hi2 + 1) // 2
            if len(_dump(build(k, 0, mid))) <= budget:
                lo2 = mid
            else:
                hi2 = mid - 1
        if len(_dump(build(k, 0, lo2))) <= budget:
            return _dump(build(k, 0, lo2))
        k -= 1  # the full records leave no room for the envelope: shorten the list
    return _dump(build(0, 0, 0))


@mcp.tool(annotations=_READ_ONLY)
def get_entity_history(
    entity_id: str,
    status: str | list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
) -> ToolResult:
    """Every decision AND fact anchored to an entity, newest first, bounded. The answer is one
    JSON object in one text block: ``{"entity_id", "matched", "returned", "omitted", "records",
    "omitted_records", "omitted_ids", "hint"}``. Every record carries ``"record_type":
    "decision" | "fact"``; superseded records are included (the "tried before" chain), and a
    record whose ``valid_to`` has passed says ``"expired": true`` beside its ``status``. A
    proposed record obeys the proposal-surfacing policy (regulated mode, the window).

    ``records`` holds the newest records in full, up to half of ``budget_chars`` (default 24000,
    max 40000) and ``limit`` (default 25, max 100), at least one. Each other record is a short
    row in ``omitted_records`` (``id``, ``record_type``, ``kind``, ``status``, ``valid_from``,
    ``title``), and when even the rows overflow the budget, the rest are bare ids in
    ``omitted_ids`` (``omitted_ids_unlisted`` counts ids cut as well). Read an omitted decision
    locally with ``Store.get_decision(id)`` and an omitted fact with ``Store.get_fact(id)``.
    Explicit-id MCP reads obey the proposal-surfacing policy; ``status`` narrows history.
    """
    store = _get_store()
    text = _entity_history_listing(
        store, entity_id, status=status, limit=limit, budget_chars=budget_chars
    )
    _journal_listing(store, "get_entity_history", text, "records")
    return ToolResult(content=text)


def _seeds_from_args(files: list[str] | None, entities: list[dict] | None) -> list[Seed]:
    """Shared seed-building for get_task_context/query_structure/query_decisions (§5 FR8.2:
    the thin tools reuse this instead of re-deriving seeds from files/entities each time)."""
    seeds: list[Seed] = [Seed(file_path=f) for f in (files or [])]
    seeds += [Seed(name=e.get("name"), file_path=e.get("file_path")) for e in (entities or [])]
    return seeds


# `_not_in_graph_block`: at most this many seed paths are named per sentence.
_NOT_IN_GRAPH_LISTED = 10


_PATH_ECHO_CHARS = 200


def _echo_path(path: str) -> str:
    """``path`` as the advice blocks echo it: a path longer than :data:`_PATH_ECHO_CHARS` keeps
    its head and its tail (the file name) around a ``…``, so one absurd seed cannot fill the
    cap that the advice itself must fit in."""
    if len(path) <= _PATH_ECHO_CHARS:
        return path
    return f"{path[:120]}…{path[-70:]}"


def _listed(paths: list[str]) -> str:
    """``a, b`` up to :data:`_NOT_IN_GRAPH_LISTED` paths, then ``…, and N more``."""
    shown = ", ".join(_echo_path(p) for p in paths[:_NOT_IN_GRAPH_LISTED])
    extra = len(paths) - _NOT_IN_GRAPH_LISTED
    return f"{shown}, and {extra} more" if extra > 0 else shown


def _is_repo_relative(p: str) -> bool:
    """Whether ``p`` is written the way the graph writes ``source_file``: relative, already
    normalized, and inside the repository. ``PurePosixPath("/abs/x")`` and
    ``posixpath.normpath("./x") != "./x"`` are what ``root / p`` would silently accept, and
    ``normpath`` leaves a leading ``..`` alone, so ``../x`` needs its own check."""
    pure = PurePosixPath(p)
    return (
        not pure.is_absolute()
        and not worktree_seeds.has_drive(p)
        and ".." not in pure.parts
        and posixpath.normpath(p) == p
    )


def _not_in_graph_block(
    reader,
    files: list[str] | None,
    entities: list[dict] | None,
    borrowed_from: Path | None = None,
    worktree_root: Path | None = None,
    *,
    ladder: seed_ladder.Ladder | None = None,
    root_of: Callable[[], Path | None] | None = None,
    worktrees_of: Callable[[], list[worktree_seeds.Worktree]] | None = None,
) -> str:
    """The "## Not in the code graph" block: what happened to each seed path the graph does
    not hold, or ``""`` when the graph holds every one (then neither ``freshness()`` nor
    ``repo_root()`` is called: no git cost on the common path).

    The cause differs by seed. A repo-relative path that exists as a file but is not in the
    graph gets the graph-state advice (rebuild a stale graph; a current one may simply not
    cover that file); a directory, a path that does not exist, any path when graph.json is
    outside a git repository, and a path that is not written as a normalized repo-relative
    one (absolute, ``./x``, ``a/../b``, a trailing slash: ``root / p`` would accept them, but
    the graph never holds them) gets "check the path". A well-formed path that is not a file
    in this checkout is "only in another checkout" when ``worktrees_of`` finds it in one, else
    "not here". ``freshness()`` runs only when some seed is an existing file.

    ``borrowed_from`` is the main checkout whose graph a linked worktree reads, and
    ``worktree_root`` that worktree: "exists" is then checked in the worktree, and a file there
    that the main checkout lacks gets the borrowed sentence instead of a verdict on the graph
    (the graph was never built from it, so its freshness says nothing).

    ``ladder`` is the seed ladder's verdict (:func:`seed_ladder.tolerate`): the paths named are
    then its ``unresolved`` ones, in their normalised spelling, so ``./pkg/n.py`` gets the advice
    for ``pkg/n.py``; a seed the ladder read, or reported in its own block, is not named. The
    ``N`` of "N of M" stays the number of distinct paths as given. ``root_of`` is the one lookup
    of the repository root the call shares with the ladder, ``worktrees_of`` the one listing of
    the other checkouts.
    # see design/superpowers/specs/2026-10-11-worktree-only-seeds-design.md (D1, D7)
    # see design/superpowers/specs/2026-10-01-stale-graph-visible-design.md (D5)
    # see design/superpowers/specs/2026-10-01-worktree-borrowed-graph-design.md (D3)
    # see design/superpowers/specs/2026-10-02-tolerant-seeds-design.md (D5)
    """
    paths = [*(files or []), *(e.get("file_path") for e in (entities or []))]
    seeds = list(dict.fromkeys(p for p in paths if isinstance(p, str) and p.strip()))
    if ladder is not None:
        missing = list(ladder.unresolved)
    else:
        held = reader.source_files()
        missing = [p for p in seeds if p not in held]
    if not missing:
        return ""
    borrowed = borrowed_from is not None and worktree_root is not None
    candidates = [p for p in missing if _is_repo_relative(p) and p != "."]
    lookup = root_of if root_of is not None else reader.repo_root
    root = worktree_root if borrowed else (lookup() if candidates else None)
    # Malformed is the ladder's own verdict (or no repository root): see the design, D1.
    wellformed = candidates if root is not None else []
    # A path the filesystem itself refuses as too long (`ENAMETOOLONG`) is asked of the
    # filesystem, one path at a time, and named on its own line below.
    too_long = (
        [p for p in wellformed if seed_ladder.refused_as_too_long(root, p)]
        if root is not None
        else []
    )
    wellformed = [p for p in wellformed if p not in too_long]
    present = (
        [p for p in wellformed if seed_ladder.is_file_exact(root, p)] if root is not None else []
    )
    only_here = (
        [
            p
            for p in present
            if borrowed_from is not None and not seed_ladder.is_file_exact(borrowed_from, p)
        ]
        if borrowed
        else []
    )
    # The graph's own checkout comes first: a file that is only there is newer than the build.
    on_main = (
        [
            p
            for p in wellformed
            if p not in set(present) and seed_ladder.is_file_exact(borrowed_from, p)
        ]
        if borrowed and borrowed_from is not None
        else []
    )
    existing = [
        p
        for p in wellformed
        if (p in set(present) or p in set(on_main)) and p not in set(only_here)
    ]
    left = [p for p in wellformed if p not in set(present) and p not in set(on_main)]
    others: list[worktree_seeds.Worktree] = []
    if left and worktrees_of is not None:
        others = worktrees_of()
    elsewhere: dict[str, list[worktree_seeds.Worktree]] = {}
    for p in left:
        found = worktree_seeds.locate(p, others, seed_ladder.is_file_exact)
        if found:
            elsewhere[p] = found
    not_here = [p for p in left if p not in elsewhere]
    other = [p for p in missing if p not in set(wellformed) and p not in set(too_long)]
    noun = "seed path" if len(seeds) == 1 else "seed paths"
    into = f" in {borrowed_from}" if borrowed else ""
    lines = ["## Not in the code graph"]
    if existing:
        n = len(existing)
        verb = "exists but is" if n == 1 else "exist but are"
        sentence = f"{n} of {len(seeds)} {noun} {verb} not in the code graph: {_listed(existing)}. "
        state = reader.freshness(root=None if borrowed else root)
        if state.state == "stale":
            sentence += (
                f"The graph is stale ({staleness_phrase(state)}): rebuild it"
                f"{into or ' from the repository root'} by running {GRAPH_REBUILD}, "
                "then call again."
            )
        elif state.state == "fresh":
            sentence += (
                "No committed change since the build explains it: the file may be newer than "
                f"the build and not committed yet (rebuild{' it' + into if borrowed else ''} "
                f"by running {GRAPH_REBUILD}), sit under an excluded path, or be a file type "
                "Graphify skips."
            )
        else:
            sentence += (
                f"Could not tell whether the graph is current ({state.reason}): rebuild it"
                f"{into} by running {GRAPH_REBUILD} if these files are new."
            )
        lines.append(sentence)
    if only_here:
        n = len(only_here)
        verb = "exists but is" if n == 1 else "exist but are"
        lines.append(
            f"{n} of {len(seeds)} {noun} {verb} not in the code graph: {_listed(only_here)}. "
            f"{_BORROWED_SENTENCE}"
            " Rebuilding the main checkout's graph cannot add them: build a graph in this "
            f"worktree by running {GRAPH_REBUILD} from its root, and later calls read it."
        )
    if elsewhere and root is not None:
        n = len(elsewhere)
        verb = "exists" if n == 1 else "exist"
        graph_root = borrowed_from if borrowed and borrowed_from is not None else root
        named = ", ".join(
            f"{_echo_path(p)} ({_checkout_phrase(found, root)})"
            for p, found in list(elsewhere.items())[:_NOT_IN_GRAPH_LISTED]
        )
        extra = n - _NOT_IN_GRAPH_LISTED
        named += f", and {extra} more" if extra > 0 else ""
        pron = "it" if n == 1 else "them"
        lines.append(
            f"{n} of {len(seeds)} {noun} {verb} only in another checkout of this repository, "
            f"not in the one this server reads ({root}): {named}. The code graph this server "
            f"reads (built from {graph_root}) does not hold {pron}. "
            "Rebuilding that graph cannot add the missing files: start the session in that "
            "checkout to read its graph and records."
        )
    if not_here and root is not None:
        n = len(not_here)
        verb = "is" if n == 1 else "are"
        also = " or in any other checkout of this repository" if others else ""
        lines.append(
            f"{n} of {len(seeds)} {noun} {verb} not a file in this checkout ({root}){also}: "
            f"{_listed(not_here)}. The path is well-formed as read, so it may be on a branch "
            "that is not checked out anywhere, be misspelled, or be a directory: check the "
            "branch and the spelling."
        )
    if too_long:
        n = len(too_long)
        verb = "is" if n == 1 else "are"
        lines.append(
            f"{n} of {len(seeds)} {noun} {verb} refused by the filesystem as too long: "
            f"{_listed(too_long)}. Check the path."
        )
    if other:
        n = len(other)
        verb = (
            "is not a repo-relative path to a file"
            if n == 1
            else "are not repo-relative paths to files"
        )
        lines.append(
            f"{n} of {len(seeds)} {noun} {verb} in this repository: {_listed(other)}. "
            "Check the path: it must be repo-relative, from the repository root, written "
            "without `./`, `..` or a trailing slash, and name a file, not a directory."
        )
    return "\n".join(lines)


def _checkout_phrase(found: list[worktree_seeds.Worktree], root: Path) -> str:
    """``worktree W, branch B`` for the first checkout holding a file, then how many others do.
    ``W`` is relative to ``root`` when under it (compared on realpath), else absolute."""
    first = found[0]
    try:
        rel = Path(os.path.realpath(first.path)).relative_to(os.path.realpath(root)).as_posix()
    except ValueError:
        rel = first.path.as_posix()
    text = f"worktree {rel}, branch {first.branch or 'detached'}"
    more = len(found) - 1
    if more:
        text += f", and {more} other checkout{'s' if more > 1 else ''}"
    return text


# What a linked worktree is told about a file that exists only on its branch: the main
# checkout's graph was built without it.
_BORROWED_SENTENCE = (
    "This worktree reads the main checkout's graph, which does not hold files that exist "
    "only on this branch."
)


def _no_graph_block(store) -> str:
    """The "## No code graph" block: no reader could be opened, and the call named a seed.

    Names the graph looked at: the store's own (:func:`_graph_path`), or, for a linked
    worktree with none of its own, the main checkout's (:func:`borrowed_graph_candidate`)
    with the advice to build it there. A path that is there but could not be read (permissions,
    a corrupt file) is "not readable", never "missing".
    # see design/superpowers/specs/2026-10-01-worktree-borrowed-graph-design.md (D4)
    """
    candidate = borrowed_graph_candidate(store.path)
    main = main_checkout_root(store.path) if candidate is not None else None
    graph = candidate if candidate is not None and main is not None else None
    path = graph if graph is not None else Path(_graph_path(store))
    if path_state(path) == "missing":
        lead = f"No code graph at {path}"
        build = (
            f"Build it in the main checkout {main} by running {GRAPH_REBUILD}."
            if graph is not None
            else f"Build it from the repository root by running {GRAPH_REBUILD}."
        )
    else:
        lead = f"The code graph at {path} is not readable"
        build = (
            f"Make it readable, or rebuild it in the main checkout {main} by running "
            f"{GRAPH_REBUILD}."
            if graph is not None
            else "Make it readable, or rebuild it from the repository root by running "
            f"{GRAPH_REBUILD}."
        )
    return f"## No code graph\n{lead}: memory anchored to code cannot be looked up. {build}"


# `TaskContext.render()` when nothing was found. The "Why this is empty" block is for exactly
# this text; `test_retrieval_seeds.py` pins the literal on the render side.
_NO_CONTEXT = "No context found."
_NEAREST_ONLY_LEAD = (
    "No record is anchored to the files you named; "
    "the records of the nearest anchored files follow."
)
_NEAREST_FOLLOW = "The records of the nearest anchored files follow."


def _budget_missed(dropped: int, knob: str, budget: int) -> str:
    """The sentence for an answer whose records were found for the named seeds and then refused
    by the memory budget: how many, which argument to raise. It replaces "No context found."
    (and "No record is anchored to the files you named") so that a real miss and a starved budget
    read differently. ``budget`` is the value the call really had (clamped): at the largest one
    there is nothing to raise, so the sentence says how to read the records instead.
    """
    count = "1 record" if dropped == 1 else f"{dropped} records"
    they = "it" if dropped == 1 else "them"
    if budget >= _LISTING_BUDGET_MAX:
        return (
            f"{count} found for what you named did not fit {knob}={budget}, the largest "
            f"allowed: name fewer or narrower seeds, or read {they} with "
            "retrieve_decisions(files=[...])."
        )
    return (
        f"{count} found for what you named did not fit {knob}={budget}: "
        f"call again with a larger {knob} to get {they}."
    )


_EMPTY_HEADING = "## Why this is empty"


def _once(fn: Callable[[], Path | None]) -> Callable[[], Path | None]:
    """``fn`` called at most once, on first use; later calls return its first answer."""
    box: list[Path | None] = []

    def call() -> Path | None:
        if not box:
            box.append(fn())
        return box[0]

    return call


def _worktrees_provider(
    root_of: Callable[[], Path | None],
) -> Callable[[], list[worktree_seeds.Worktree]]:
    """The other checkouts of the root's repository, listed on first use and once per call.
    Looked up as ``worktree_seeds.linked_worktrees`` at call time, so a test can patch it."""
    box: list[list[worktree_seeds.Worktree]] = []

    def call() -> list[worktree_seeds.Worktree]:
        if not box:
            root = root_of()
            box.append(worktree_seeds.linked_worktrees(root) if root is not None else [])
        return box[0]

    return call


def _empty_block(*, graph_missing: bool = False) -> str:
    """Give seed guidance for an empty call. With no
    code graph to match against it also says to build one first.
    # see design/superpowers/specs/2026-10-02-tolerant-seeds-design.md (D6)
    """
    text = "No files or entities were given, so nothing could be matched."
    if graph_missing:
        text += (
            " There is no code graph to match against either: build it from the repository "
            f"root by running {GRAPH_REBUILD} first."
        )
    text += (
        " Pass files=[…] with the repo-relative paths you are working on, or "
        'entities=[{"name": "…"}] when you know a symbol\'s name and not its file'
    )
    return f"{_EMPTY_HEADING}\n{text}."


def _delivery_data(
    surface: str,
    ctx: TaskContext,
    *,
    structure: bool | None = False,
    reason: str | None = None,
    ranker: bool = True,
    unresolved_extra: bool = False,
) -> delivery_ledger.Delivery:
    """Only in-memory render evidence; no new current-store or attribution reads."""
    return delivery_ledger.Delivery(
        surface,
        ctx.delivery_placements,
        structure=structure,
        unresolved=True if unresolved_extra else ctx.delivery_unresolved,
        reason=reason,
        considered=frozenset(ctx.delivery_considered) if ranker else None,
        placed=frozenset(ctx.delivery_placed) if ranker else None,
        degraded=frozenset(ctx.delivery_degraded) if ranker else None,
    )


def _observe_delivery_errors(surface: str):
    """Observe only exceptions inside cores that already have a usable Store."""

    def decorate(function):
        @wraps(function)
        def observed(store, *args, **kwargs):
            try:
                return function(store, *args, **kwargs)
            except Exception:
                with contextlib.suppress(Exception):
                    if _telemetry_enabled():
                        store.record_delivery(
                            delivery_ledger.Delivery(
                                surface,
                                error=True,
                                reason="core_error",
                                structure=None,
                                unresolved=None,
                            )
                        )
                raise

        return observed

    return decorate


def _build_task_context(
    store: Store,
    reader: GraphifyReader | None,
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    structure_budget: int = 4000,
    memory_budget: int = 6000,
    borrowed_from: Path | None = None,
) -> tuple[Callable[[frozenset[str]], tuple[str, TaskContext, _CapReport]], list[str], bool]:
    """Prepare seeds once and return a renderer reusable on a sent-claim retry.

    A seed the graph does not hold is first read through the seed ladder
    (:func:`seed_ladder.tolerate`): a path with a stray ``./``, a wrong prefix or a bare name, a
    directory, a ``Type.member`` with no file. Each rewrite is a guess and is said so in a
    "How your seeds were read" block after the rendered text; an ambiguous seed is reported and
    never read. What the ladder cannot read gets a trailing "Not in the code graph" block saying
    why (stale graph, a file the engine skips, a bad path), instead of a bare "No context
    found."; with no reader and a seed, a trailing "No code graph" block says the graph is
    missing; with no seed at all, a "Why this is empty" block names where to start.
    ``TaskContext.render()`` itself is untouched. ``borrowed_from`` is the main checkout whose
    graph ``reader`` was opened on, for a linked worktree with none of its own
    (:func:`_synced_reader`); it changes only the wording of the not-in-graph block and the
    root the ladder reads paths against.
    see design/superpowers/specs/2026-10-01-worktree-borrowed-graph-design.md (D3, D4)
    see design/superpowers/specs/2026-10-02-tolerant-seeds-design.md (D1, D4-D7)
    """
    # A seed with neither a name nor a path (`files=[""]`, `entities=[{}]`, blanks) names
    # nothing: the call is one with no seeds.
    seeds = [
        s
        for s in _seeds_from_args(files, entities)
        if (s.name or "").strip() or (s.file_path or "").strip()
    ]
    worktree_of = _once(lambda: repository_root(store.path) if borrowed_from is not None else None)

    def root_of() -> Path | None:
        # Where "does this file exist?" is asked: the worktree for a borrowed graph, else the
        # git root of the graph. One lookup per call, shared by the ladder and the block.
        return worktree_of() or (reader.repo_root() if reader is not None else None)

    root_once = _once(root_of)
    worktrees_once = _worktrees_provider(root_once)
    ladder: seed_ladder.Ladder | None = None
    exact: list[Seed] = seeds
    guessed: list[Seed] = []
    if reader is not None and seeds:
        # Own try/except: a ladder that fails must leave the seeds exactly as they were.
        try:
            if seed_ladder.needs_tolerance(seeds, reader):
                ladder = seed_ladder.tolerate(seeds, reader, root_once, worktrees_once)
                exact, guessed = ladder.exact, ladder.guessed
        except Exception:
            ladder, exact, guessed = None, seeds, []
    budget = RetrievalBudget(
        min(structure_budget, _LISTING_BUDGET_MAX), min(memory_budget, _LISTING_BUDGET_MAX)
    )
    if ladder is not None:
        # FileSeed preserves original unnamed-file authority; Ladder.unresolved also
        # contains failed named queries. A trailing slash must never become a file read.
        exact = [
            *exact,
            *(
                Seed(file_path=f.path)
                for f in ladder.file_seeds
                if f.outcome == "unresolved"
                and not f.directory_intent
                and nearest_anchored._is_repo_relative(f.path)
            ),
        ]
    descriptor_lookup = store.descriptor_lookup()

    def render(sent: frozenset[str]) -> tuple[str, TaskContext, _CapReport]:
        ctx = _retrieve(
            exact,
            store,
            reader,
            budget,
            guessed=guessed,
            descriptor_lookup=descriptor_lookup,
            already_sent=sent,
        )
        body, legend, hint = ctx.render_parts(include_structure=False)
        text = "\n\n".join(part for part in (body, legend, hint) if part)
        # The nearest anchored files (spec D10-D12): a sentence per file seed that has no record of
        # its own, and, when the main answer has no memory at all, the records of those files. Each
        # step has its own try/except: advice must never cost the answer, nor each other.
        near = nearest_anchored.Plan()
        with contextlib.suppress(Exception):
            if reader is not None and seeds:
                near = nearest_anchored.plan(seeds, ladder, store, reader, shown_ids=ctx.shown_ids)
        near_ctx: TaskContext | None = None
        recorded = ctx
        with contextlib.suppress(Exception):
            if near.files and not nearest_anchored.has_memory(ctx):
                second = _retrieve(
                    [Seed(file_path=f) for f in near.files],
                    store,
                    reader,
                    budget,
                    descriptor_lookup=descriptor_lookup,
                    already_sent=sent,
                )
                merged = nearest_anchored.combine(ctx, second)
                near_ctx, recorded = second, merged
        ids_shown = False
        near_records = ""
        near_legend = None
        with contextlib.suppress(Exception):
            if near_ctx is not None:
                near_records, ids_shown, near_legend = nearest_anchored.records_block(
                    near_ctx, guarded=MEMORY_GUARD_LINE in text
                )
        nearest_only = text == _NO_CONTEXT and near_ctx is not None and bool(near_records)
        # Records the memory budget refused for the seeds are not "no record": the empty answer
        # says they exist, and how to get them.
        starved = (
            _budget_missed(ctx.dropped_seed, "memory_budget", budget.memory_chars)
            if seeds and text == _NO_CONTEXT and ctx.dropped_seed > 0
            else None
        )
        empty_lead = starved or _NO_CONTEXT
        if nearest_only:
            lead = f"{starved} {_NEAREST_FOLLOW}" if starved else _NEAREST_ONLY_LEAD
            body = lead + body[len(_NO_CONTEXT) :]
        elif starved:
            body = starved + body[len(_NO_CONTEXT) :]
        # Each block has its own try/except: advice about the seeds must never cost the answer it
        # follows, nor each other.
        blocks: list[str] = []
        with contextlib.suppress(Exception):
            if ladder is not None:
                blocks.append(seed_ladder.read_block(ladder.notes))
        with contextlib.suppress(Exception):
            if reader is not None:
                worktree = worktree_of()
                blocks.append(
                    _not_in_graph_block(
                        reader,
                        files,
                        entities,
                        borrowed_from,
                        worktree,
                        ladder=ladder,
                        root_of=root_once,
                        worktrees_of=worktrees_once,
                    )
                )
            elif seeds:
                blocks.append(_no_graph_block(store))
        with contextlib.suppress(Exception):
            if not seeds and text == _NO_CONTEXT:
                blocks.append(_empty_block(graph_missing=reader is None))
        near_block = empty_near_block = ""
        with contextlib.suppress(Exception):
            # The records of the second retrieval are known only now: a bound record it shows is
            # not "more".
            shown_below = near_ctx.shown_ids if near_ctx is not None else ()
            # With the second retrieval's records taken off the count, the hard cap may still cut
            # some of them from the text, so the count is then a floor ("at least").
            floor = near_ctx is not None
            if near.lines_for(shown_below, at_least=floor):
                heading = (
                    _EMPTY_HEADING
                    if text == _NO_CONTEXT and not nearest_only
                    else nearest_anchored.NEAREST_HEADING
                )
                lines = near.lines(shown_below, at_least=floor)
                near_block = "\n".join([heading, *lines])
                empty_near_block = "\n".join([_EMPTY_HEADING, *lines])
                blocks.append(near_block)
        # The records carried ids, so the reply ends with the line that says what to do about one
        # that is wrong: once, at the very end, as the render puts it. The hard cap on the whole
        # text cuts the body and keeps all of this advice.
        # The nearest records are records, not advice: they are cut first, in place.
        trailer = [*([hint] if hint else []), *(b for b in blocks if b)]
        near_at = len(trailer)
        if ids_shown:
            trailer.append(_STANDING_SUPERSEDE_HINT)
        empty_trailer = [
            empty_near_block if nearest_only and b == near_block else b
            for b in (trailer[:-1] if ids_shown else trailer)
        ]
        report = _CapReport()
        answer = _hard_cap(
            body,
            trailer,
            _CONTEXT_CUT_ADVICE,
            legend="\n\n".join(dict.fromkeys(p for p in (legend or "", near_legend or "") if p))
            or None,
            near=near_records,
            near_at=near_at,
            atoms=recorded.line_ids,
            report=report,
            placed=ctx.line_ids,
        )
        if (
            near_records
            and near_ctx is not None
            and not any(unit in near_ctx.line_ids for unit in report.kept)
        ):
            # Do not retry the near block: the shorter empty lead could make a record fit.
            recorded = ctx
            answer = _hard_cap(
                empty_lead if nearest_only else body,
                empty_trailer,
                _CONTEXT_CUT_ADVICE,
                legend=legend,
                atoms=ctx.line_ids,
                report=report,
                placed=ctx.line_ids,
            )
        return answer, recorded, report

    seed_paths = (
        ladder.seed_paths if ladder is not None else [s.file_path for s in seeds if s.file_path]
    )
    unresolved = ladder is not None and (
        bool(ladder.unresolved)
        or any(
            note.outcome in ("ambiguous", "directory-too-large", "unresolved-name")
            for note in ladder.notes
        )
    )
    return render, seed_paths, unresolved


@_observe_delivery_errors("get_task_context")
def _get_task_context_impl(
    store,
    reader,
    files: list[str] | None,
    entities: list[dict] | None,
    structure_budget: int,
    memory_budget: int,
    intent: str | None = None,
    borrowed_from: Path | None = None,
) -> str:
    """Render task context and record only the answer the caller receives."""
    render, seed_paths, unresolved = _build_task_context(
        store, reader, files, entities, structure_budget, memory_budget, borrowed_from
    )
    prefix = _sent_prefix(store)
    sent, claims = _sent_ids(store, prefix) if prefix is not None else (frozenset(), False)
    for _attempt in range(2):
        answer, recorded, report = render(sent)
        # Telemetry follows the text: a record the hard cap removed was never shown.
        delivered = _delivered(recorded, report)
        if not claims or _claim_sent(
            store, prefix, [i for i in delivered.full_body_ids if i not in sent]
        ):
            break
        sent, claims = frozenset(), False
    _record(
        store,
        delivered.shown_ids,
        seed_paths,
        ctx=delivered,
        intent=_caller_intent(intent),
        delivery=_delivery_data(
            "get_task_context",
            delivered,
            unresolved_extra=unresolved,
            structure=False,
            reason="graph_unavailable" if reader is None else None,
        ),
    )
    return answer


def prepare_reader(
    store: Store,
    reader: GraphifyReader | None,
    *,
    borrowed_from: Path | None,
    sync: bool,
) -> tuple[GraphifyReader | None, Preparation]:
    """Run the same best-effort lazy sync as the MCP read tools.
    See design/superpowers/specs/2026-11-17-portal-design.md (D10).
    """
    if not sync:
        return reader, Preparation(False, 0, "The CLI graph differs from the agent's graph.")
    if reader is None:
        return None, Preparation(False, 0, None)
    try:
        if borrowed_from is None:
            report = maybe_sync(store, reader)
        else:
            report = maybe_sync(store, reader, canonical_writes=False)
    except Exception:
        return reader, Preparation(False, 0, "The code graph could not be synced.")
    if report is None:
        return reader, Preparation(False, 0, None)
    # A Tier-1 community reconcile retry also reports "moved", but has no adopted node.
    adopted = sum(
        outcome.status == "moved" and outcome.node_id is not None for outcome in report.outcomes
    )
    return reader, Preparation(not report.skipped, adopted, None)


def _synced_reader() -> tuple[GraphifyReader | None, Path | None]:
    """Best-effort reader with a lazy sync attempt — shared by every retrieval-facing tool
    (get_task_context/query_structure/query_decisions/drill_down). Sync failure degrades
    to un-synced retrieval, never an error.

    Returns ``(reader, borrowed_from)``. A linked worktree has the tracked store and no graph:
    when the store's own graph is missing, the reader is opened on the main checkout's and
    ``borrowed_from`` is that checkout's root. The borrowed graph is synced index-only
    (``canonical_writes=False``): the worktree's index starts cold, and without the derived
    state (domain communities, Tier-1 community bindings, ``last_seen_*``) retrieval loses its
    domain members and its Related bucket. That sync never rewrites a tracked file, and its moved
    rung abstains. Otherwise ``borrowed_from`` is ``None``.
    see design/superpowers/specs/2026-10-01-worktree-borrowed-graph-design.md (D2)"""
    reader = _load_reader()
    store = _get_store()
    borrowed_from = None
    if reader is None:
        borrowed = open_borrowed_reader(store.path, opener=_READERS.get)
        if borrowed is None:
            return None, None
        reader, borrowed_from = borrowed
    reader, _ = prepare_reader(store, reader, borrowed_from=borrowed_from, sync=True)
    return reader, borrowed_from


def _get_task_context_with_sync(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    structure_budget: int = 4000,
    memory_budget: int = 6000,
    intent: str | None = None,
) -> str:
    """Tool-shell core: lazy sync (best-effort), then retrieval."""
    reader, borrowed_from = _synced_reader()
    return _get_task_context_impl(
        _get_store(),
        reader,
        files,
        entities,
        structure_budget,
        memory_budget,
        intent,
        borrowed_from=borrowed_from,
    )


_CONTEXT_CUT_ADVICE = "Narrow with files=[...]; lower structure_budget/memory_budget."
_BUDGET_CUT_ADVICE = "Narrow with files=[...]; lower budget_chars."


def _query_structure_impl(
    store,
    reader,
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    budget_chars: int = 4000,
    *,
    report: _CapReport | None = None,
    on_budget_cut: Callable[[], None] | None = None,
) -> str:
    """Testable core for the query_structure thin tool (§5 FR8.2).

    Records nothing at all: the never-surfaced denominator counts opportunities for a
    decision to surface, and this tool returns no decision memory, so it never offers one.
    Counting its seeds would inflate that denominator with non-opportunities — an area
    explored only structurally could then get flagged "never surfaced" when no decision
    could possibly have fired there (fix-wave review, spec correction over the original
    design's "record seeds to prove an area was visited").
    """
    text = _query_structure(
        _seeds_from_args(files, entities),
        store,
        reader,
        min(budget_chars, _LISTING_BUDGET_MAX),
        on_budget_cut=on_budget_cut,
    )
    return _hard_cap(text, [], _BUDGET_CUT_ADVICE, report=report)


def _build_query_decisions(
    store: Store,
    reader: GraphifyReader | None,
    seeds: list[Seed],
    budget_chars: int,
    sent: frozenset[str],
) -> tuple[str, TaskContext, _CapReport]:
    """Render the memory half of task context, keeping the full TaskContext.

    _retrieve keeps the shown IDs and rendered lines so the wrapper can claim and record the
    records that survive the final cap. The memory budget limits records, and the default
    structure budget still gathers graph neighbors that can contribute related records.
    """
    ctx = _retrieve(
        seeds,
        store,
        reader,
        RetrievalBudget(memory_chars=min(budget_chars, _LISTING_BUDGET_MAX)),
        already_sent=sent,
    )
    body, legend, hint = ctx.render_parts(include_structure=False)
    if seeds and body == _NO_CONTEXT and ctx.dropped_seed > 0:
        # Records were found for the seeds and the budget refused them all: not a miss.
        body = _budget_missed(
            ctx.dropped_seed, "budget_chars", min(budget_chars, _LISTING_BUDGET_MAX)
        )
    report = _CapReport()
    answer = _hard_cap(
        body,
        [hint] if hint else [],
        _BUDGET_CUT_ADVICE,
        legend=legend,
        atoms=ctx.line_ids,
        report=report,
        placed=ctx.line_ids,
    )
    return answer, ctx, report


@_observe_delivery_errors("query_decisions")
def _query_decisions_impl(
    store,
    reader,
    files: list[str] | None,
    entities: list[dict] | None,
    budget_chars: int,
    intent: str | None = None,
) -> str:
    """Render decisions and record only the answer the caller receives."""
    seeds = _seeds_from_args(files, entities)
    prefix = _sent_prefix(store)
    sent, claims = _sent_ids(store, prefix) if prefix is not None else (frozenset(), False)
    for _attempt in range(2):
        answer, ctx, report = _build_query_decisions(store, reader, seeds, budget_chars, sent)
        delivered = _delivered(ctx, report)  # telemetry follows the text, not the render
        if not claims or _claim_sent(
            store, prefix, [i for i in delivered.full_body_ids if i not in sent]
        ):
            break
        sent, claims = frozenset(), False
    _record(
        store,
        delivered.shown_ids,
        [s.file_path for s in seeds if s.file_path],
        ctx=delivered,
        intent=_caller_intent(intent),
        delivery=_delivery_data(
            "query_decisions",
            delivered,
            reason="graph_unavailable" if reader is None else None,
        ),
    )
    return answer


@mcp.tool(annotations=_LOCAL_WRITE, output_schema=None)
def get_task_context(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    structure_budget: int = 4000,
    memory_budget: int = 6000,
    intent: str | None = None,
) -> str:
    """Task-aware context for the files/entities you're working on, what you named ranked first.

    ``files`` are repo-relative paths; ``entities`` are ``{"name": ..., "file_path": ...}``
    refs. ``file_path`` is optional: when you know a symbol's name and not its file, pass the
    name alone instead of searching for the path first.
    Returns a compact slice: known mistakes/gotchas, then decisions, facts, related
    decisions and unratified proposals. Records of a symbol named in ``entities`` take the
    budget before the records of the other symbols in the named files; among each, mistakes
    come before decisions. When you name only files, the records bound to a file the graph
    holds come first. The structural map is not included: call ``query_structure`` with
    the same seeds for it. ``structure_budget`` sets how far the graph walk that finds
    related records reaches. Best-effort — degrades if the graph or store is absent.

    Also accepted: ``paths`` (the same as ``files``) and ``seeds``, a list or one string. A seed
    with a ``/``, or ending in a known file extension (``.py``, ``.toml``), is read as a file;
    every other seed (a symbol such as ``Store.close``, an issue id) as an entity ``name``.
    There is no free-text query argument.

    ``intent``: optional label for what asked (e.g. a skill name). Recorded for local
    statistics only; never affects what is returned.

    Each budget is capped at 40000 (no floor) and the whole text never exceeds 40000 characters:
    over it, the nearest-anchored records, related and then the records are
    cut, the records placed last first, a closing note names what was cut, and the advice
    blocks are kept.
    """
    return _get_task_context_with_sync(files, entities, structure_budget, memory_budget, intent)


@mcp.tool(annotations=_LOCAL_WRITE, output_schema=None)
def query_structure(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    budget_chars: int = 4000,
) -> str:
    """The code map around the given seeds — a cheap follow-up once you already have
    decision memory and just need the code map.

    Same ``files``/``entities`` shape as ``get_task_context``, and the same ``paths`` and
    ``seeds`` aliases. Never crashes: with no Graphify graph present, returns an explanatory
    note instead of a map. ``budget_chars`` is capped at 40000, and so is the whole text (a cut
    says so in a closing note).
    """
    reader, _ = _synced_reader()
    return _query_structure_impl(_get_store(), reader, files, entities, budget_chars)


@mcp.tool(annotations=_LOCAL_WRITE, output_schema=None)
def query_decisions(
    files: list[str] | None = None,
    entities: list[dict] | None = None,
    budget_chars: int = 6000,
    intent: str | None = None,
) -> str:
    """Task-scoped memory with exact seeds: mistakes, decisions, facts and related records.

    Same ``files``/``entities`` shape as ``get_task_context``, and the same ``paths`` and
    ``seeds`` aliases. Best-effort like every other tool here: degrades gracefully with no
    graph present (global-scope decisions still surface). This tool takes no
    ``structure_budget``: the "related" (peripheral) bucket is gathered from the graph
    neighbours of the seeds, the nodes with the most edges to them, as many as
    ``RetrievalBudget``'s DEFAULT ``structure_chars`` allows (``structure_chars // 120``).

    ``intent``: optional label for what asked (e.g. a skill name). Recorded for local
    statistics only; never affects what is returned.

    ``budget_chars`` is capped at 40000, and so is the whole text (a cut says so in a closing
    note and keeps the supersede hint).
    """
    reader, _ = _synced_reader()
    return _query_decisions_impl(_get_store(), reader, files, entities, budget_chars, intent)


def _auto_accept() -> bool:
    """True iff ``SIDEGRAPH_AUTO_ACCEPT=on`` (point-of-use env read — never cached at
    import, and never read inside ``capture.py``, which stays pure; ``_capture_policy``
    folds it into the policy it passes down). Deprecated: ``SIDEGRAPH_RATIFY_POLICY=auto-all``
    is the replacement (it still requires a live anchor and stamps the ratifier; this switch
    does neither). Any value other than the literal ``"on"`` (including unset)
    is off. When on, agent-proposed decisions and facts (``propose_decisions``) land
    ``status=accepted`` directly instead of ``proposed``, bypassing the human ratification
    queue — provenance still stamps ``source="agent"``, so history never lies about
    authorship, only about whether a human reviewed it. Domains are always exempt
    (``propose_domains``/``_add_domain_impl`` never consult this). Opt-in, off by default:
    it removes the store's only noise filter, so it's recommended for solo use, not team
    stores (see design/superpowers/specs/2026-07-10-ratification-ux-and-mcp-gaps-design.md).
    """
    return os.environ.get("SIDEGRAPH_AUTO_ACCEPT") == "on"


def _ratify_policy() -> RatifyPolicy:
    """Point-of-use resolver for ``SIDEGRAPH_RATIFY_POLICY`` (design D1) — mirrors
    ``_auto_accept``'s shape: a fresh env read at the point of use (never cached at
    import), never performed inside ``capture.py`` (which stays pure and takes the
    resolved ``RatifyPolicy`` as a keyword instead). Unknown/empty/unset values fail safe
    to ``RatifyPolicy.MANUAL`` via the pure ``capture.parse_ratify_policy`` this function
    wraps with the actual env read.

    Called exactly ONCE per MCP request — inside ``propose_decisions``,
    ``propose_domains`` and ``supersede_decision`` — and the returned object is threaded
    through unchanged to every core call the request makes (``propose_decisions`` passes the
    SAME object to both ``capture.propose`` and ``capture.propose_facts`` via
    ``_propose_decisions_impl``), so a single batch samples the policy once, never once per
    core call.
    # see design/superpowers/specs/2026-09-11-auto-ratification-policy-design.md D1
    """
    return parse_ratify_policy(os.environ.get("SIDEGRAPH_RATIFY_POLICY"))


# The note a ``written`` propose result carries while the deprecated switch is on: the MCP
# server's environment is where the variable is usually set, and hooks/doctor may not see it.
_AUTO_ACCEPT_DEPRECATION = (
    "SIDEGRAPH_AUTO_ACCEPT is deprecated: set SIDEGRAPH_RATIFY_POLICY=auto-all instead "
    "(it stamps the ratifier but needs a live anchor on each record) and unset it."
)


def _capture_policy() -> RatifyPolicy:
    """The policy ``propose_decisions`` writes under: ``RatifyPolicy.LEGACY_ACCEPT`` when the
    deprecated ``SIDEGRAPH_AUTO_ACCEPT=on`` is set (it wins over ``SIDEGRAPH_RATIFY_POLICY``,
    as it always has), else ``_ratify_policy()``. Domains never go through here:
    ``propose_domains`` reads the policy variable alone, so the switch never touches them.
    Called once per request, like ``_ratify_policy``.
    """
    return RatifyPolicy.LEGACY_ACCEPT if _auto_accept() else _ratify_policy()


def _telemetry_enabled() -> bool:
    """Opt-out, one definition shared with the PreToolUse hook (see config)."""
    from .config import telemetry_enabled

    return telemetry_enabled()


# The retrieval journal's freshness window for the stamp fallback (capture.resolve_session).
_SESSION_KEY_TTL = timedelta(hours=12)


def _sent_prefix(store: Store) -> str | None:
    """Per-agent delivery key only for an announced, exactly known caller (design D2)."""
    hint = CURRENT_SESSION.get()
    if (
        hint is None
        or not isinstance(hint.session_id, str)
        or not hint.session_id
        or not hint.agent_exact
    ):
        return None
    return f"mcp_sent:{hint.session_id}:{hint.agent or '-'}:"


def _sent_ids(store: Store, prefix: str) -> tuple[frozenset[str], bool]:
    """Read delivery working state; a failed read disables claims for this answer."""
    try:
        return frozenset(key[len(prefix) :] for key in store.meta_with_prefix(prefix)), True
    except Exception:
        return frozenset(), False


def _claim_sent(store: Store, prefix: str | None, ids: Iterable[str]) -> bool:
    """Claim full bodies after the cap, independently of telemetry (design D3)."""
    ids = tuple(ids)
    if not ids:
        return True
    try:
        store.claim_meta_many(
            (f"{prefix}{record_id}" for record_id in ids), datetime.now(UTC).isoformat()
        )
        return True
    except Exception:
        return False


def _session_key(store: Store) -> str | None:
    """The current host session id, or None when there is no trustworthy one.

    The host entry's middleware names the caller's own session (``config.CURRENT_SESSION``);
    without an id the only fresh same-family stamp is used, else None. `_record` journals a
    None under ``UNATTRIBUTED_SESSION`` rather than dropping the call.
    see design/superpowers/specs/2026-10-11-session-attribution-design.md (D6, D11)
    """
    return resolve_session(store, _SESSION_KEY_TTL)


def _anchor_paths(store: Store, record_id: str) -> list[str]:
    """File paths a record is anchored to, resolved through the INDEX.

    Doctor resolves the same relation by walking canonical JSON (`doctor.py:482-485`), which
    is right for a one-shot check and wrong here, where this runs on every retrieval.
    **All bindings count regardless of status**: doctor's canonical read has no status to
    filter on, so dropping degraded/orphaned ones here would make the two resolutions
    disagree about what a record is anchored to.
    """
    paths: list[str] = []
    for binding in store.bindings_for_record(record_id):
        entity = store.get_entity(binding.entity_id)
        file_path = entity.descriptor.file_path if entity and entity.descriptor else None
        if file_path:
            paths.append(file_path)
    return paths


def _normalized_seeds(store: Store, seeds: list[str]) -> list[str]:
    """Seed keys must join anchors, so they get the same realpath+relpath treatment touches
    get — seeds arrive verbatim from agent arguments (`_seeds_from_args`), and an agent that
    passes absolute paths would otherwise write absolute keys that match no anchor.

    The consequence is not a missed join but a WRONG NUMBER: the redirect metric is
    `(shown anchors - seeds) & touched`, so a seed set that fails to match inflates the
    deliverable in the flattering direction. For the same reason this normalizes rather than
    drops — a dropped seed shrinks the set and over-counts too. Only an out-of-root seed is
    discarded, and only because no anchor can equal it in any form.

    Shared by BOTH of `_record`'s writes (fix-wave finding): the aggregate `retrieval_seeds`
    counter and the `retrieval_events` journal used to see different shapes of the same call
    — an absolute-path retrieval landed relative in the journal but absolute in the
    aggregate, which permanently zeroed doctor's `never-surfaced` "people asked there"
    signal for that file (the counter is cumulative and never resets). A `domain:<slug>`
    seed (drill_down's, with no file to normalize against) passes through unchanged here —
    it is filtered out only where `_record` builds the journal-bound list, never here.
    """
    root = os.path.realpath(Path(store.path).parent)
    out: list[str] = []
    for seed in seeds:
        try:
            target = os.path.realpath(seed if os.path.isabs(seed) else os.path.join(root, seed))
            rel = os.path.relpath(target, root)
        except (OSError, ValueError):
            continue
        if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
            continue
        out.append(Path(rel).as_posix())  # anchors key on POSIX spelling, Windows included
    return out


# The `intent` a `drill_down` render row is written under (usage-stats design D5/D11). A
# drill-down delivers records and applies no relevance budget (its output is capped by
# budget_chars), so its row carries `emitted` and zeros for every budget field, and the report
# reads this label to keep those zeros out of the budget figures. `stats/model.py` mirrors the
# literal (it imports nothing from here) and a test pins the two together.
DRILL_DOWN_INTENT = "drill_down"

# Every label a server-written render row carries when its lookup applied no relevance budget:
# `drill_down` and the listing tools that name what they want (stats-cited-back-and-asked
# design, D2). `stats/model.py` mirrors the set and a test pins the two together.
UNBUDGETED_INTENTS: frozenset[str] = frozenset(
    {DRILL_DOWN_INTENT, "retrieve_decisions", "list_facts", "find_entity", "get_entity_history"}
)


def _caller_intent(intent: str | None) -> str | None:
    """The label a budgeted lookup's caller passed, with the reserved ones removed.

    Each label in ``UNBUDGETED_INTENTS`` tells the report a row applied no relevance budget. A
    caller that passed one to ``get_task_context`` would have that lookup's real budget counts
    read as no budget at all, so the label is not recorded for a caller; every other label
    passes through unchanged.
    """
    if intent is not None and intent.strip() in UNBUDGETED_INTENTS:
        return None
    return intent


def _record(
    store: Store,
    record_ids: list[str],
    seeds: list[str],
    *,
    ctx: TaskContext | None = None,
    intent: str | None = None,
    delivery: delivery_ledger.Delivery | None = None,
    counters: bool = True,
) -> None:
    """Best-effort telemetry. Swallows everything: a retrieval that failed because a
    counter could not be written would be strictly worse than no counters (D9).

    ``counters=False`` skips the cumulative counters and the show/seed journal and writes only
    the render row, for the listing lookups that must not mark records as surfaced.

    Seeds are normalized ONCE, up front, so the aggregate `retrieval_seeds` counter and the
    `retrieval_events` journal agree on the same key shape for the SAME call (fix-wave
    finding: they used to disagree — raw seeds into the counter, normalized into the
    journal — which left an absolute-path retrieval's aggregate entry permanently unable to
    join `descriptor.file_path` and silently zeroed doctor's `never-surfaced` signal for that
    file). The normalization itself is wrapped in its own suppress: a failure there must
    degrade to the pre-fix (raw) seeds rather than losing telemetry entirely, per D9.

    Two independent writes after that. The aggregate counters answer "which memory is dead"
    and need no session; the journal answers "did memory arrive when it was for" and is
    useless without one, so a call no session can be attributed to is journaled under
    ``UNATTRIBUTED_SESSION`` and the counters never depend on a session at all.
    The journal write additionally drops `domain:<slug>` seeds (drill_down's,
    spec §4: "a seed with no file writes no event") — the aggregate keeps them, since
    `retrieval_seeds` has always counted that key (see `retrieval_seed_queries`'s pinned
    `{"domain:payments": 1}`) and only the journal's storage contract excludes pathless keys.

    A third write, the render journal, runs only when the caller passes the `TaskContext`
    it rendered from; see the last block. `drill_down` passes one of its own.
    """
    if not _telemetry_enabled():
        return
    normalized_seeds = seeds
    with contextlib.suppress(Exception):
        normalized_seeds = _normalized_seeds(store, seeds)
    if counters:
        with contextlib.suppress(Exception):
            store.record_retrieval(record_ids, normalized_seeds)
    # Sampled ONCE for this call and passed to both journal writes. The key is a shared `meta`
    # row that a `SessionStart` overwrites, so reading it once per write let a start landing
    # between them stamp one call's show rows and render row with two different sessions, which
    # the report counted as two sessions and two showings. The writes keep their own suppress
    # blocks below: sharing the value must not couple their failures.
    session_id: str | None = None
    with contextlib.suppress(Exception):
        session_id = _session_key(store)
    if session_id is None:
        # Not a reason to drop the call: a row under the sentinel keeps "memory was asked" true
        # and lets stats say how many calls could not be attributed instead of calling the
        # session that made them silent.
        session_id = UNATTRIBUTED_SESSION
    # One timestamp for the whole call, shared by its show rows and its render row, so stats
    # counts an unattributed call once however many rows it wrote.
    at = datetime.now(UTC).isoformat()
    if counters:
        with contextlib.suppress(Exception):
            shows = [
                (record_id, path)
                for record_id in dict.fromkeys(record_ids)
                for path in _anchor_paths(store, record_id)
            ]
            journal_seeds = [s for s in normalized_seeds if not s.startswith("domain:")]
            store.record_retrieval_events(session_id, journal_seeds, shows, at=at)
    # Render accounting (2026-09-18-usage-stats-design.md, D5). Its own suppress, after the
    # two writes above, so a failure here costs only this journal — and only when a
    # TaskContext was in hand, so a caller with no render to account for writes no row.
    if ctx is None:
        return
    with contextlib.suppress(Exception):
        had_rejected = had_superseded = False
        for record_id in dict.fromkeys(ctx.shown_ids):
            decision = store.get_decision(record_id)
            if decision is None:
                continue
            if (decision.rejected or "").strip():
                had_rejected = True
            if decision.status == DecisionStatus.SUPERSEDED:
                had_superseded = True
        store.record_render_event(
            session_id,
            at=at,
            intent=intent,
            selected=ctx.selected,
            emitted=ctx.emitted,
            degraded=ctx.degraded,
            dropped_for_budget=ctx.dropped_for_budget,
            chars_used=ctx.chars_used,
            had_rejected=had_rejected,
            had_superseded=had_superseded,
        )
    if delivery is not None:
        with contextlib.suppress(Exception):
            store.record_delivery(
                delivery._replace(
                    session_id=None if session_id == UNATTRIBUTED_SESSION else session_id
                )
            )


def _record_listing(store: Store, tool: str, ids: list[str]) -> None:
    """Journal one counted listing call as a render row under the tool's reserved intent.

    ``ids`` are the records the call returned in full; the row feeds neither cumulative counter
    nor the show/seed journal (stats-cited-back-and-asked design, D2/D3). Never raises, and does
    nothing at all when telemetry is off.
    """
    if not _telemetry_enabled():
        return
    with contextlib.suppress(Exception):
        ctx = TaskContext(shown_ids=ids, selected=len(ids), emitted=len(ids))
        _record(store, ids, [], ctx=ctx, intent=tool, counters=False)


def _journal_listing(
    store: Store, tool: str, text: str, field: str, *, counted: bool = True
) -> None:
    """``_record_listing`` for a listing tool's answer text: the full records under ``field``.

    An overview answer and a pointer row (``sent_earlier``) are not records delivered in full.
    The parse happens inside the suppress, so a surprise in the answer can never fail the tool.
    """
    if not counted or not _telemetry_enabled():
        return
    with contextlib.suppress(Exception):
        parsed = json.loads(text)
        if parsed.get("overview"):
            return
        rows = list(parsed.get(field, []))
        if field == "decisions":
            # A fact returned in full counts as a record, as it does for ``list_facts``.
            rows += parsed.get("facts", [])
        ids = [row["id"] for row in rows if not row.get("sent_earlier")]
        if parsed.get("match") == "partial":
            # Rows that point at records: none was delivered in full.
            ids = []
        _record_listing(store, tool, ids)


def _propose_decisions_impl(
    store,
    reader,
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
    facts: list[dict] | None = None,
    ratify_policy: RatifyPolicy = RatifyPolicy.MANUAL,
) -> list[dict]:
    """Testable core for propose_decisions (see capture.propose/propose_facts).

    ``facts`` are STANDALONE fact drafts (as opposed to a ``DraftDecision.facts`` entry,
    which rides its own decision draft and is handled inside ``capture.propose`` already) —
    run through ``capture.propose_facts`` after every decision draft has been processed, and
    their result dicts appended after the decision results, never interleaved.

    ``ratify_policy`` (default ``RatifyPolicy.MANUAL``) is the resolved policy (design D1,
    ``server._capture_policy()``: ``SIDEGRAPH_RATIFY_POLICY``, or ``LEGACY_ACCEPT`` for the
    deprecated ``SIDEGRAPH_AUTO_ACCEPT=on``, see design/superpowers/specs/
    2026-07-10-ratification-ux-and-mcp-gaps-design.md, under which decision drafts, their
    attached facts, and standalone facts all land ``accepted`` together) — the SAME
    object is passed through to both ``propose`` and ``propose_facts`` unchanged, the whole
    point being that one MCP ``propose_decisions`` request samples the policy exactly once,
    not once per core call.
    # see design/superpowers/specs/2026-09-11-auto-ratification-policy-design.md D1
    """
    if not isinstance(drafts, (list, tuple)) or (
        facts is not None and not isinstance(facts, (list, tuple))
    ):
        raise InputLimitError()
    if len(drafts) + len(facts or []) > MAX_DRAFTS:
        raise InputLimitError()
    preflight_drafts(
        [*drafts, *(facts or [])],
        decision_indices=range(len(drafts)),
        # The core decision path also visits its default ref=None, even for no drafts.
        metadata=(session_id, author, None),
    )
    results = [
        r.model_dump(mode="json")
        for r in propose(
            drafts,
            store,
            reader,
            session_id=session_id,
            author=author,
            ratify_policy=ratify_policy,
        )
    ]
    if facts:
        results.extend(
            r.model_dump(mode="json")
            for r in propose_facts(
                facts,
                store,
                reader,
                session_id=session_id,
                author=author,
                ratify_policy=ratify_policy,
            )
        )
    return _hint_elements(store, results, "written")


def _format_domain_proposal_line(d: Domain) -> str:
    """One-line domain-draft render for ``_list_proposed_impl`` (id, slug, title, summary,
    membership rule) — deliberately more compact than ``capture.format_domain_proposal``'s
    multi-line CLI render, since ``list_proposed`` packs everything pending into one
    MCP-tool response. Always renders the membership rule — ``path_prefixes``/
    ``communities`` (via the shared ``format_path_prefixes``/``format_communities_sample``
    helpers, Gate-5 finding) and ``seed_anchors`` (via ``format_seed_anchors_sample``,
    Gate-6 finding) — so the human gate has the same rule visibility here as on the CLI.
    The ``anchors:`` segment is the one exception: omitted entirely when ``seed_anchors``
    is empty, rather than printing a third empty segment."""
    summary = d.summary.strip().splitlines()[0] if d.summary.strip() else ""
    paths = format_path_prefixes(d.path_prefixes)
    communities = format_communities_sample(d.communities)
    line = (
        f"{d.domain_id}  [domain] {d.slug} — {d.title}: {summary} "
        f"(paths: {paths}; communities: {communities}"
    )
    anchors = format_seed_anchors_sample(d.seed_anchors)
    if anchors:
        line += f"; anchors: {anchors}"
    return line + ")"


def _nested_fact_ids(store: Store, proposals: list[Decision]) -> set[str]:
    """Ids of still-``PROPOSED`` facts that support one of ``proposals`` -- these ride
    their decision's ratify verdict (cascade; see ``Store.ratify``/``Store.drop``) and are
    rendered nested under that decision in the queue, never listed again in the standalone
    "Facts:" section. Shared by ``_list_proposed_impl``, ``ratify_main``'s bare-run render,
    and ``--all``'s id collection so none of the three double-count a cascaded fact.
    """
    return {
        f.id
        for d in proposals
        for f in store.facts_for_decision(d.id)
        if f.status == DecisionStatus.PROPOSED
    }


_NOT_SURFACING = "[not surfacing]"


def _format_proposed_decision_block(store: Store, d: Decision) -> str:
    """``format_proposal(d)`` plus one indented ``  evidence: ...`` line per still-
    ``PROPOSED`` fact supporting it (``store.facts_for_decision``) -- a preview of the
    cascade: ratifying this decision also ratifies these facts. Shared by
    ``_list_proposed_impl`` (MCP) and ``ratify_main``'s bare-run print so the two stay in
    lockstep."""
    # Round-2 practitioner review: mark what has already stopped being delivered. The
    # surfacing window is only humane if the queue says which items it has stopped
    # serving — otherwise a reviewer cannot tell an urgent backlog from an inert one, and
    # the window reads as a silent drop. The record stays listed and ratifiable either way.
    head = format_proposal(d, store.get_decision(d.supersedes) if d.supersedes else None)
    if not proposal_surfaces(d):
        # On the TITLE line, where the eye lands — not at the end of a multi-line block.
        first, _, rest = head.partition("\n")
        head = f"{first}  {_NOT_SURFACING}" + (f"\n{rest}" if rest else "")
    lines = [head]
    for f in store.facts_for_decision(d.id):
        if f.status == DecisionStatus.PROPOSED:
            lines.append(format_evidence_line(f))
    return "\n".join(lines)


def _list_proposed_impl(store, budget_chars: int | None = None) -> str:
    """Pending decisions, facts, AND domains (§2/§4 review PINNED I2; facts layer
    2026-07-10), sectioned like ``sidegraph-ratify``'s bare listing (``cli.ratify_main``):
    "Decisions:" (each block carries its still-proposed supporting facts nested as
    ``  evidence: ...`` lines) then "Facts:" (standalone proposed facts -- ones NOT nested
    under any decision above) then "Domains:", each printed only when non-empty.

    ``budget_chars`` (``None`` = no cap) bounds the text. A queue that fits renders as always.
    A longer one starts with a line that counts the whole queue and what is shown, fills the
    sections in order with the blocks that fit (a block is never cut; one that does not fit is
    skipped and the fill goes on), and ends with the ids of the rest, in the order of the
    blocks, so any of them can still be ratified.
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D6)
    """
    proposals = list(store.iter_proposed())
    domains = list(store.iter_domains(status=DomainStatus.PROPOSED))
    nested = _nested_fact_ids(store, proposals)
    standalone_facts = [f for f in store.iter_proposed_facts() if f.id not in nested]
    if not proposals and not domains and not standalone_facts:
        return "No proposed decisions, facts, or domains pending ratification."
    # (section, block text, id, label for the tail)
    entries: list[tuple[str, str, str, str]] = [
        ("Decisions", _format_proposed_decision_block(store, d), d.id, d.title) for d in proposals
    ]
    entries += [("Facts", format_fact_proposal(f), f.id, f.statement) for f in standalone_facts]
    entries += [("Domains", _format_domain_proposal_line(d), d.domain_id, d.title) for d in domains]
    separators = {"Decisions": "\n\n", "Facts": "\n\n", "Domains": "\n"}

    def render(shown: list[tuple[str, str, str, str]]) -> str:
        sections: list[str] = []
        for name in ("Decisions", "Facts", "Domains"):
            blocks = [e[1] for e in shown if e[0] == name]
            if blocks:
                sections.append(f"{name}:\n" + separators[name].join(blocks))
        return "\n\n".join(sections)

    whole = render(entries)
    if budget_chars is None or len(whole) <= budget_chars:
        return whole

    totals = {n: sum(1 for e in entries if e[0] == n) for n in ("Decisions", "Facts", "Domains")}

    def counts(of: dict[str, int]) -> str:
        return f"{of['Decisions']} decisions, {of['Facts']} facts, {of['Domains']} domains"

    # Reserve room for the head line and the tail; fill the blocks into the rest.
    reserve = max(900, budget_chars // 8)
    head_cap = len(f"Pending: {counts(totals)}. Showing {counts(totals)}.") + 2
    room = budget_chars - reserve - head_cap
    shown: list[tuple[str, str, str, str]] = []
    left: list[tuple[str, str, str, str]] = []
    used = 0
    for entry in entries:
        # Today's join cost: a blank line between blocks, a newline between domain lines.
        cost = len(entry[1]) + 2 + len(entry[0]) + 3
        if used + cost <= room:
            shown.append(entry)
            used += cost
        else:
            left.append(entry)
    shown_counts = {n: sum(1 for e in shown if e[0] == n) for n in totals}
    left_counts = {n: totals[n] - shown_counts[n] for n in totals}
    head = f"Pending: {counts(totals)}. Showing {counts(shown_counts)}."
    body = render(shown)
    raise_it = (
        f", or raise budget_chars (max {_LISTING_BUDGET_MAX})"
        if budget_chars < _LISTING_BUDGET_MAX
        else ""
    )
    ending = (
        "Decision/fact proposals may be hidden from retrieve_decisions/list_facts by the "
        "surfacing policy; inspect them locally with Store.get_decision(id) or "
        "Store.get_fact(id) on the configured store. "
        'Read domains with list_domains(status="proposed"). '
        "Ratify what is shown, then call list_proposed "
        f"again{raise_it}."
    )
    prefix = f"Not shown ({counts(left_counts)}): "
    available = budget_chars - len(head) - len(body) - len(prefix) - len(ending) - 8
    names: list[str] = []
    for i, (_, _, id_, label) in enumerate(left):
        item = f"{id_} {_clip(label)[:40]}"
        more = len(left) - i - 1
        tail_cost = len(item) + 2 + (len(f", and {more} more ids") if more else 0)
        if tail_cost > available:
            break
        names.append(item)
        available -= len(item) + 2
    rest = len(left) - len(names)
    if rest:
        names.append(f"and {rest} more ids")
    tail = prefix + ", ".join(names) + ".\n" + ending
    out = "\n\n".join(part for part in (head, body, tail) if part)
    return out if len(out) <= budget_chars else out[:budget_chars]


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def propose_decisions(
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
    facts: list[dict] | None = None,
) -> list[dict]:
    """Propose distilled decisions from this session (What/Why/Where/Learned drafts).

    Each draft: {"title", "kind": adr|lesson|constraint|gotcha, "context", "choice",
    "rejected"?, "consequences"?, "anchors": [{"name", "file_path", "relation"?}],
    "initiative"?, "supersedes"?, "tags"? ([str], free text; slugified and redacted),
    "layer"? ("business"|"technical"), "facts"? ([DraftFact], attached — see below)}.
    Each anchor's ``relation`` (optional): creates|modifies|affects|deprecates|considered,
    defaults to "affects" — same five literals ``add_decision`` enumerates.
    The pipeline redacts secrets (including tag and initiative text), validates, dedups, writes as
    status=proposed (ratified later by a human — or at write time by an opt-in
    SIDEGRAPH_RATIFY_POLICY when the draft is eligible), and anchors best-effort —
    tags/layer/per-anchor relation carry through unchanged to ratification.

    Each result carries ``"anchors_skipped": [{"name", "reason": "ambiguous", "candidates"}]``
    — anchors whose name matched more than one graph node, so no precise Tier-2 leaf was
    created for them (capped at 5); empty when every anchor resolved cleanly. Each decision
    result also carries ``"anchors_orphaned": [{"entity_id", "canonical_name", "tier": 2,
    "reason"}, ...]`` — anchors that resolved to nothing (the leaf is written but dead on
    arrival for retrieval; ``reason`` is ``"no-graph"`` when no graph is present). Repair
    with ``add_anchors`` once the record is written — never by superseding it.

    Each result also carries ``neighbors`` — up to 3 live records anchored to the same code
    (deduplicated; on a ``deduped`` result, the existing record itself). If your new record
    CHANGES, NARROWS or INVALIDATES one of them, do not leave both alive: call
    ``supersede_decision(old_decision_id=...)`` with the successor content.

    ``facts`` (optional, top-level) proposes STANDALONE facts — non-derivable knowledge
    that doesn't attach to any decision drafted in this same call. Each is a DraftFact:
    {"statement", "source", "anchors"? ([{"name", "file_path", "relation"?}]), "supports"?
    ([decision id, ...])}. A standalone fact needs at least one anchor or one ``supports``
    id — otherwise it would be unreachable and is rejected with a reason. Compare: a
    draft's OWN ``"facts"`` list (inside a decision draft, not this top-level param) is
    ATTACHED — it always supports that decision and, absent its own anchors, inherits the
    decision's anchors; that path already runs inside each decision draft, unchanged by
    this parameter.

    Standalone-fact results (``ProposeFactResult``-shaped: "status", "fact_id", "reason",
    "redactions", "anchors_skipped", "anchors_orphaned", "ratified_by", "auto_ratify_error")
    are appended to the returned list AFTER every decision draft's result, in ``facts``
    order — never interleaved with the decision results.

    Each result also carries ``ratified_by`` (the ``auto:<policy>`` stamp when an
    auto-ratification policy accepted the record at write time, else null — including
    nested attached facts accepted through the cascade) and ``auto_ratify_error`` (null
    unless an attempt failed); ``status`` keeps its write-action meaning.

    A ``written`` result may carry a ``reason``: the record is on disk, but a step after
    the write (anchors, initiative, tags, attached facts, auto-ratify) failed and the later
    steps did not run. The text names the step and the remedy. A ``rejected`` result whose
    reason starts with "internal error" may have left the record on disk; do not re-propose
    it in the same session.

    Auto-accept (deprecated; use ``SIDEGRAPH_RATIFY_POLICY=auto-all``, which still needs a live
    anchor): when the ``SIDEGRAPH_AUTO_ACCEPT`` environment variable is set to ``"on"``
    (off by default), every decision draft, its attached facts, and every standalone fact
    land ``status=accepted`` directly instead of ``proposed`` — the pending-ratification
    queue is bypassed for this call. Provenance still stamps ``source="agent"`` regardless,
    so history never lies about authorship. Domain drafts (``propose_domains``) are NEVER
    affected by this flag. When both it and SIDEGRAPH_RATIFY_POLICY are set, this flag
    wins; each written result then carries a ``deprecation`` note. See design/superpowers/specs/
    2026-07-10-ratification-ux-and-mcp-gaps-design.md for the trade-off (auto-accept removes
    the store's only noise filter; recommended for solo use, not team stores).
    """
    policy = _capture_policy()
    results = _propose_decisions_impl(
        _get_store(),
        _load_reader(),
        drafts,
        session_id=session_id,
        author=author,
        facts=facts,
        ratify_policy=policy,
    )
    if policy is RatifyPolicy.LEGACY_ACCEPT:
        for element in results:
            if element.get("status") == "written":
                element["deprecation"] = _AUTO_ACCEPT_DEPRECATION
    return results


def _build_list_proposed(store: Store, budget_chars: int = 24000) -> str:
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    return _hard_cap(_list_proposed_impl(store, budget), [], "Raise budget_chars.")


@mcp.tool(annotations=_READ_ONLY, output_schema=None)
def list_proposed(budget_chars: int = 24000) -> str:
    """List decisions, facts, AND domains awaiting ratification, human-readably.

    Sectioned like ``sidegraph-ratify``'s bare listing: a "Decisions:" section (each
    decision's still-proposed supporting facts nested under it as ``  evidence: ...``
    lines), a "Facts:" section for standalone proposed facts, then a "Domains:" section --
    each printed only when non-empty (see ``_list_proposed_impl``).

    The text is at most ``budget_chars`` long (default 24000, max 40000). A longer queue is
    shown in part: the first line counts the whole queue and what is shown, and the end lists
    the rest by id with local-read guidance. Read each item before deciding; ratify it, then
    call again, or raise ``budget_chars``. A proposal whose ``valid_to`` has passed is tagged
    ``[expired]`` and stays in the queue: it still needs a verdict.
    """
    return _build_list_proposed(_get_store(), budget_chars)


_RATIFY_FAILED = "error: ratification failed; reopen the store and inspect status before retrying"


def _ratify_one(
    store: Store,
    id_: str,
    action: str,
    *,
    relayed: bool = False,
    drop_needs_verdict: bool = False,
) -> tuple[str, list[Fact]]:
    """Route one id to a decision, a fact, or a domain by lookup (decision first, then
    fact, then domain) and apply ``action`` ("accept" | "drop"). Unknown ids get a generic
    error entry — never guess which kind an id belongs to. A known record that is not
    pending gets ``settled_ratify_result``'s answer ("already accepted" for a repeat, a specific
    refusal otherwise). Unexpected mutation failures retain the conservative recovery
    message rather than exposing raw causes; a failure that a re-read shows to be a lost
    race against another ratification is reported by that new status instead.

    Returns ``(result, cascaded)`` — ``cascaded`` is the list of :class:`Fact` records that
    rode a DECISION's verdict in this call (``Store.ratify``/``Store.drop``'s own cascade;
    facts layer 2026-07-10), always empty for a fact or domain id since neither has
    anything of its own to cascade. The caller (``_ratify_impl``) turns this into per-fact
    result-dict entries. ``relayed`` is forwarded to the three accept transitions, which
    then stamp the record as relayed by an agent. ``drop_needs_verdict`` (the call carried no
    verdict) is forwarded to a domain drop, which then refuses an accepted domain at the
    moment of the write.
    """
    decision = store.get_decision(id_)
    if decision is not None:
        if decision.status != DecisionStatus.PROPOSED:
            return settled_ratify_result("decision", decision.status.value, action), []
        try:
            if action == "accept":
                _decision, cascaded = store.ratify(id_, relayed=relayed)
                return "accepted", cascaded
            _decision, cascaded = store.drop(id_)
            return "dropped", cascaded
        except SupersessionConflictError as e:
            return f"error: {e}", []
        except ValueError:
            raced = settled_after_failure(store, "decision", id_, action, decision.status.value)
            return raced or _RATIFY_FAILED, []
    fact = store.get_fact(id_)
    if fact is not None:
        if fact.status != DecisionStatus.PROPOSED:
            return settled_ratify_result("fact", fact.status.value, action), []
        try:
            if action == "accept":
                store.ratify_fact(id_, relayed=relayed)
            else:
                store.drop_fact(id_)
            return ("accepted" if action == "accept" else "dropped"), []
        except SupersessionConflictError as e:
            return f"error: {e}", []
        except ValueError:
            raced = settled_after_failure(store, "fact", id_, action, fact.status.value)
            return raced or _RATIFY_FAILED, []
    domain = store.get_domain(id_)
    if domain is not None:
        # A domain drop also works on an accepted one; every other non-proposed state is settled.
        # Keep `_drop_changes_a_settled_record` in step with this branch.
        if domain.status != DomainStatus.PROPOSED and not (
            action == "drop" and domain.status == DomainStatus.ACCEPTED
        ):
            return settled_ratify_result("domain", domain.status.value, action), []
        result = (
            store.ratify_domains(accept=[id_], relayed=relayed)
            if action == "accept"
            else store.ratify_domains(drop=[id_], drop_needs_verdict=drop_needs_verdict)
        )
        if result[id_].startswith("error"):
            now = store.get_domain(id_)
            if (
                drop_needs_verdict
                and action == "drop"
                and now is not None
                and now.status == DomainStatus.ACCEPTED
            ):
                return (
                    "error: domain was accepted in the meantime; dropping it needs the "
                    "owner's verdict",
                    [],
                )
            raced = settled_after_failure(store, "domain", id_, action, domain.status.value)
            return raced or _RATIFY_FAILED, []
        return result[id_], []
    return "error: unknown id (not a pending decision, fact, or domain)", []


def _ratified_domain(store: Store, id_: str, result: str) -> bool:
    """True iff ``id_`` was routed to (and actually landed on) a domain, not a decision or
    an unknown id — used to gate the TOC cache refresh below to real domain changes only."""
    if result.startswith(("error", "already")):
        return False
    return store.get_decision(id_) is None and store.get_domain(id_) is not None


def _ratify_impl(
    store: Store,
    accept: list[str] | None = None,
    drop: list[str] | None = None,
    reader: GraphifyReader | None = None,
    *,
    relayed: bool = False,
    drop_needs_verdict: bool = False,
) -> dict[str, str]:
    """Testable core for the unified ``ratify`` tool: one gate covering decisions, facts,
    AND domains (§4, "one gate, no exceptions"; facts layer 2026-07-10). Accept-before-drop,
    same id in both -> drop is ignored.

    Cascade reporting: when an accepted/dropped id routes to a decision, every fact that
    rode its verdict (``_ratify_one``'s ``cascaded`` return) gets its OWN entry in the
    result dict too — ``f"accepted (evidence of {decision_id})"`` /
    ``f"dropped (evidence of {decision_id})"`` — so a caller sees every record this call
    actually touched, not just the ids it was explicitly given.

    Accept order-independence (Task 7 fix pass, Important-1): the accept loop below runs
    in TWO passes — every decision id in ``accept`` first, regardless of its position in
    the caller's list, then everything else. A fact nested under one of these decisions
    must always be swept by ITS cascade, never independently re-ratified first just
    because it happened to be listed earlier — without this, ``accept=[d.id, f.id]`` and
    ``accept=[f.id, d.id]`` disagreed: the first order re-processed ``f.id`` after the
    cascade had already flipped it, raising a spurious ``"fact ... is not proposed"``
    error; the second silently produced a plain ``"accepted"`` instead of the
    cascade-attributed string, for the exact same final state. Both orders now produce
    identical output. A second-pass id already present in ``out`` (because a decision
    processed in pass one cascaded it) is skipped outright — same guard the drop loop
    below already relies on for its own cross-list (accept vs drop) dedup.

    Fix: lazy sync alone keeps ``last_synced_graph_version`` current without ever
    recomputing the TOC cache, so "bootstrap -> ratify -> SessionStart TOC comes alive"
    did nothing until the next real graph rebuild. Rebuild the cache here, immediately,
    whenever >= 1 domain id was actually accepted or dropped in this call — a
    decisions-only ratify leaves the cache untouched (it wouldn't change the TOC anyway).

    ``reader`` (the ``ratify`` tool's normal call, via
    ``_load_reader()``): when a domain is actually ACCEPTED in this call and a reader is
    present, its ``communities`` are resolved immediately from ``seed_anchors``/
    ``path_prefixes`` (``sync.refresh_domain_communities_now`` — §2a amendment) so
    ``drill_down`` shows membership the instant the human accepts a set, instead of
    waiting for the next graph-rebuild-gated ``sync`` pass. Best-effort: a resolution
    failure here must never fail the ratify call itself (mirrors every other best-effort
    engine touch in this module).

    ``relayed`` (default ``False``) is set by ``_ratify_with_verdict``; the accepts of this
    call are then stamped ``agent-relayed:<name>`` (``Store.ratify``). ``drop_needs_verdict`` is
    set by ``_ratify_with_verdict`` when the call carried no verdict: the drops of this call
    then refuse a domain that was accepted after the gate read it.
    """
    out: dict[str, str] = {}
    domain_changed = False
    accept_ids = accept or []
    # Pass 1: every decision id first (see docstring's "Accept order-independence"). No
    # domain-refresh check here -- a decision id can never satisfy `_ratified_domain`
    # (it requires `store.get_decision(id_) is None`, and this pass only ever routes ids
    # that ARE decisions), so that check lives solely in pass 2 below.
    for id_ in accept_ids:
        if id_ in out or store.get_decision(id_) is None:
            continue
        result, cascaded = _ratify_one(store, id_, "accept", relayed=relayed)
        out[id_] = result
        for f in cascaded:
            out[f.id] = f"accepted (evidence of {id_})"
    # Pass 2: everything else (facts, domains, unknown ids) -- an id already reported by a
    # pass-1 cascade is skipped, never re-processed against a record that no longer exists.
    for id_ in accept_ids:
        if id_ in out:
            continue
        result, cascaded = _ratify_one(store, id_, "accept", relayed=relayed)
        out[id_] = result
        for f in cascaded:
            out[f.id] = f"accepted (evidence of {id_})"
        if _ratified_domain(store, id_, out[id_]):
            domain_changed = True
            domain = store.get_domain(id_)
            if domain is not None:
                # sync.activate_accepted_domain (design D2 shared helper): resolves
                # membership now, or schedules the VOLATILE_STALE_KEY heal itself when
                # there is no reader or the refresh raises -- never fails this ratify
                # either way. Rendering the "path rule too broad" sentence stays HERE
                # (a literal trigger phrase for the heal-anchors skill), not in the helper.
                activation = activate_accepted_domain(domain, store, reader)
                if activation.overbroad is not None:
                    out[id_] += (
                        " (path rule too broad: path_prefixes match "
                        f"{activation.overbroad['matched']}/{activation.overbroad['total']} "
                        "communities — not applied; seed_anchors, if any, still applied)"
                    )
                if activation.note:
                    out[id_] += f" ({activation.note})"
            else:
                # The domain vanished between _ratified_domain's check and here (can only
                # happen under concurrent mutation) -- same unresolved-membership fallback
                # as a failed/absent-reader activation.
                store.set_meta(VOLATILE_STALE_KEY, "1")
    for id_ in drop or []:
        if id_ in out:
            out[id_] = f"{out[id_]} (drop ignored)"
            continue
        result, cascaded = _ratify_one(store, id_, "drop", drop_needs_verdict=drop_needs_verdict)
        out[id_] = result
        for f in cascaded:
            out[f.id] = f"dropped (evidence of {id_})"
        domain_changed = domain_changed or _ratified_domain(store, id_, out[id_])
    if domain_changed:
        if reader is not None:
            # A status change uncertified the membership index (it can split a covered domain
            # or end a split): rebuild it before the TOC reads it. Best-effort, like the
            # activation above; capture and drill-down rebuild it too.
            with contextlib.suppress(Exception):
                ensure_domain_membership(store, reader)
        store.set_meta(TOC_CACHE_KEY, json.dumps(build_toc(store, reader)))
    return out


def _drop_changes_a_settled_record(store: Store, id_: str) -> bool:
    """True when dropping ``id_`` would change a record that is not ``proposed``.

    Routed as ``_ratify_one`` routes (decision, then fact, then domain). A decision or fact
    drop only ever rejects a proposal; a domain drop also works on an accepted domain, and
    that one retires what the owner accepted.
    """
    if store.get_decision(id_) is not None or store.get_fact(id_) is not None:
        return False
    domain = store.get_domain(id_)
    return domain is not None and domain.status == DomainStatus.ACCEPTED


def _ratify_with_verdict(
    store: Store,
    accept: list[str] | None,
    drop: list[str] | None,
    verdict: str | None,
    reader: GraphifyReader | None = None,
) -> dict[str, str]:
    """The ``ratify`` tool's gate: an accept, and a drop of a record that is not
    ``proposed``, need the owner's verdict.

    Without one such a call is refused whole, before anything is written. A drop of
    proposed records needs none: anyone may withdraw a draft. The server cannot verify
    who is speaking, so ``verdict`` is the caller's statement; its text is not stored.
    What the call accepts is stamped as relayed by an agent.
    see design/superpowers/specs/2026-11-12-ratification-needs-a-human-verdict-design.md (D6, D7)
    """
    preflight_direct(verdict)
    needs_verdict = bool(accept) or any(
        _drop_changes_a_settled_record(store, id_) for id_ in drop or []
    )
    has_verdict = isinstance(verdict, str) and bool(verdict.strip())
    if needs_verdict and not has_verdict:
        raise SafeWriteError("verdict", "owner_verdict_required")
    # The gate above read the domain; a second writer may accept it before the drop runs, so the
    # drop checks again where it writes.
    return _ratify_impl(
        store,
        accept=accept,
        drop=drop,
        reader=reader,
        relayed=True,
        drop_needs_verdict=not has_verdict,
    )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def ratify(
    accept: list[str] | None = None,
    drop: list[str] | None = None,
    verdict: str | None = None,
) -> dict[str, str]:
    """Ratify pending proposals of ANY kind — decisions, facts, and domains share one gate.

    Each id in ``accept``/``drop`` is routed by lookup: a pending decision flips
    proposed->accepted (or rejected on drop, append-only); a pending fact flips the same
    way directly; a pending domain flips proposed->accepted and mints its paired
    ``domain:<slug>`` entity (or ->dropped, no entity minted). An id present in both lists
    is accepted; the drop is ignored (not a conflict — reported as ``"accepted (drop
    ignored)"``/etc). Unknown ids get an ``"error: ..."`` entry; one bad id never aborts the
    rest of the batch. A record that already has the verdict answers ``"already accepted"`` /
    ``"already rejected"`` (``"already dropped"`` for a domain) — a harmless no-op, not a
    failure; the opposite verdict is ``"error: already rejected; it cannot be accepted"`` /
    ``"error: already accepted; it cannot be dropped"``.

    ``verdict`` is required to accept a record, and to drop one that is not ``proposed``
    (an accepted domain): the owner's own words that named these records in this
    conversation (for example ``"accept the first two"``). Without it such a call is
    refused whole and writes nothing. If the owner has not given a verdict, change
    nothing: show ``list_proposed`` and ask. An instruction given before the owner could
    see what would be accepted is not a verdict. A proposed record can be dropped without a verdict;
    do not drop a pending successor you did not write in this session. The text of
    ``verdict`` is not stored; every record this call accepts is stamped
    ``ratified_by="agent-relayed:<git user name>"`` (``"agent-relayed"`` when git gives
    no name), which tells it apart from ``sidegraph-ratify`` run by a person (the bare
    name) and from a ratification policy (``auto:<policy>``). A drop stamps nothing.

    Cascade: accepting/dropping a decision id also flips every still-proposed fact that
    supports it (facts layer 2026-07-10) — each cascaded fact id gets its OWN entry in the
    returned dict too, ``f"accepted (evidence of {decision_id})"`` /
    ``f"dropped (evidence of {decision_id})"``, so nothing this call touched goes
    unreported.
    """
    return _ratify_with_verdict(_get_store(), accept, drop, verdict, reader=_load_reader())


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def advise_ratification(items: list[dict]) -> ToolResult:
    """Save recommendations for pending proposals in the Sidegraph Portal queue.

    Each item has the full proposal ``id``, a ``verdict`` of accept, reject or edit, and a
    one-line ``reason``. New advice replaces any previous advice for that id. The JSON
    result maps each id to ``recorded`` or a refusal. A person applies their own verdict
    in the Portal. Advice leaves the proposal's status unchanged.

    See design/superpowers/specs/2026-11-17-portal-design.md (D9).
    """
    preflight_direct(items)
    advice: list[tuple[str, str, str]] = []
    for item in items:
        record_id = item.get("id")
        verdict = item.get("verdict")
        reason = item.get("reason")
        if not isinstance(record_id, str) or not is_safe_record_id(record_id):
            raise SafeWriteError("id")
        if not isinstance(verdict, str) or verdict not in ("accept", "reject", "edit"):
            raise SafeWriteError("verdict", "literal_error")
        if not isinstance(reason, str):
            raise SafeWriteError("reason", "string_type")
        advice.append((record_id, verdict, redact(reason)[0]))
    try:
        store = _get_store(existing_only=True)
    except FileNotFoundError as exc:
        if exc.filename is None or exc.strerror != _STORE_MOVED_OR_MISSING:
            raise
        return ToolResult(content=missing_store_message(exc.filename), is_error=True)
    except StoreLinkRefused as exc:
        return ToolResult(content=f"Sidegraph: the store path {exc}", is_error=True)
    except LegacyStoreError as exc:
        return ToolResult(content=redact(str(exc))[0], is_error=True)
    except StoreRequirementError as exc:
        if exc.kind not in ("layout", "missing"):
            raise
        return ToolResult(content=redact(str(exc))[0], is_error=True)
    try:
        return ToolResult(content=_dump(store.write_advice(advice, _session_key(store))))
    finally:
        if store is not _store:
            store.close()


def _open_portal_impl(*, open_browser: bool, session_host: str) -> dict:
    """Start or reuse this server's Portal. See the Portal design (D1–D2)."""
    global _portal_child
    deadline = time.monotonic() + 15
    terminal_hint = "\nRun sidegraph-portal from a terminal to see startup diagnostics."
    timeout = {"error": f"Sidegraph: Portal did not start within 15 seconds.{terminal_hint}"}
    if not _portal_lock.acquire(timeout=15):
        return timeout
    try:
        if _portal_child is not None:
            running_child, write_fd, url = _portal_child
            if running_child.poll() is None:
                return {"url": url}
            os.close(write_fd)
            _portal_child = None

        try:
            store = _store
            if store is None:
                path = Path(
                    resolve_store_location(search_ancestors=True, warn_on_create=False).path
                )
                refuse_outside_store_link(path)
            else:
                path = store.path
            if path.is_file():
                return {"error": "Sidegraph: set the store path to its directory."}
            if not _has_existing_store(path):
                destination = (
                    path.parent.resolve(strict=True) / path.name if ".." in path.parts else path
                )
                return {"error": missing_store_message(destination)}
        except StoreLinkRefused as error:
            return {"error": f"Sidegraph: the store path {error}"}
        except (OSError, ValueError) as error:
            return {
                "error": f"Sidegraph: could not inspect the Portal store: {error}.\n"
                "Check the configured store path."
            }

        if time.monotonic() >= deadline:
            return timeout

        child: subprocess.Popen[bytes] | None = None
        try:
            read_fd, write_fd = os.pipe()
        except OSError as exc:
            return {"error": f"Sidegraph: could not create the Portal lifetime pipe: {exc}"}
        try:
            try:
                args = [sys.executable, "-m", _PORTAL_MODULE, "--db", os.fspath(path.absolute())]
                if session_host:
                    args.extend(("--host-family", session_host))
                options: dict = {"pass_fds": (read_fd,)}
                lifetime = read_fd
                if sys.platform == "win32":
                    import msvcrt

                    lifetime = msvcrt.get_osfhandle(read_fd)
                    startup = subprocess.STARTUPINFO()
                    startup.lpAttributeList = {"handle_list": [lifetime]}
                    os.set_handle_inheritable(lifetime, True)
                    options = {"startupinfo": startup, "close_fds": True}
                args.extend(("--lifetime-fd", str(lifetime)))
                if not open_browser:
                    args.append("--no-browser")
                child = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                    **options,
                )
            finally:
                os.close(read_fd)

            pipe = child.stdout
            assert pipe is not None
            response: queue.Queue[bytes] = queue.Queue()
            line_limit = 4096

            def read_response() -> None:
                try:
                    response.put(pipe.readline(line_limit))
                except (OSError, ValueError):
                    response.put(b"")

            threading.Thread(target=read_response, daemon=True).start()
            try:
                line = response.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                return timeout
            complete = line.endswith(b"\n")
            reply = line.decode("utf-8", errors="replace").rstrip("\r\n")
            if reply.startswith("error ") and reply[6:].strip():
                if complete:
                    return {"error": reply[6:]}
                if len(line) == line_limit:
                    return {"error": f"{reply[6:]} (truncated)"}
            if complete:
                match = re.fullmatch(
                    r"url (http://127\.0\.0\.1:(\d{1,5})/#t=[\w-]{43})", reply, re.ASCII
                )
                if match and 0 < int(match[2]) <= 65535:
                    url = match[1]
                    _portal_child = (child, write_fd, url)
                    return {"url": url}
            return {
                "error": f"Sidegraph: Portal returned an invalid startup response.{terminal_hint}"
            }
        except OSError as exc:
            return {"error": f"Sidegraph: could not start Portal: {exc}{terminal_hint}"}
        finally:
            if _portal_child is None:
                os.close(write_fd)
                if child is not None:
                    child.kill()
                    child.wait()
            if child is not None and child.stdout is not None:
                child.stdout.close()
    finally:
        _portal_lock.release()


@mcp.tool(annotations=_LOCAL_WRITE)
def open_portal(open_browser: bool = True) -> ToolResult:
    """Open the Sidegraph Portal for an existing store, or reuse this session's Portal.

    Always show the returned URL as a clickable link, even if a browser opens. If the
    ratification queue has pending proposals, review them and call ``advise_ratification``
    with your recommendations. Set ``open_browser=False`` to launch a new Portal without
    opening a browser. A running Portal returns its existing link.

    See design/superpowers/specs/2026-11-17-portal-design.md (D1, D9).
    """
    session = CURRENT_SESSION.get()
    result = _open_portal_impl(
        open_browser=open_browser, session_host=(session.family or "") if session else ""
    )
    if "error" in result:
        return ToolResult(content=result["error"], is_error=True)
    return ToolResult(content=f"Show this URL as a clickable link: {result['url']}")


def _add_domain_impl(
    store: Store,
    reader,
    slug: str,
    title: str,
    summary: str,
    parent_slug: str | None = None,
    path_prefixes: list[str] | None = None,
    communities: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    author: str | None = "agent",
) -> dict:
    """Testable core for add_domain (§4.3, manual path). Always lands `status=proposed` —
    manual authoring is not an exception to the ratification gate (§4: "one gate, no
    exceptions")."""
    with store._mutation():
        preflight_direct(
            slug, title, summary, parent_slug, path_prefixes, communities, seed_anchors, author
        )
        parent_id = None
        if parent_slug is not None:
            parent = store.find_domain_by_slug(parent_slug)
            if parent is None:
                raise SafeWriteError("parent_slug")
            parent_id = parent.domain_id

        # Title and summary are prose in a repo-committed store: same gate as propose_domains.
        # The slug is an identifier and stays as given (redacting it would break lookup).
        title, n1 = redact(title)
        summary, n2 = redact(summary)
        graph_version = reader.graph_version() if reader is not None else None
        domain = Domain(
            slug=slug,
            title=title,
            summary=summary,
            parent_id=parent_id,
            communities=communities or [],
            path_prefixes=path_prefixes or [],
            # raw MCP JSON dicts -> Descriptor; pydantic validates/coerces each on construction.
            seed_anchors=file_anchor_descriptors(Descriptor(**d) for d in seed_anchors)
            if seed_anchors
            else [],
            provenance=Provenance(source="manual", author=author, graph_version=graph_version),
        )
        store.add_domain(domain)
        return _with_commit_hint(
            store,
            {"domain_id": domain.domain_id, "status": domain.status.value, "redactions": n1 + n2},
        )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def add_domain(
    slug: str,
    title: str,
    summary: str,
    parent_slug: str | None = None,
    path_prefixes: list[str] | None = None,
    communities: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    author: str | None = "agent",
) -> dict:
    """Manually author a Domain — a named area of the system with WHY-IT-EXISTS prose
    (§4.3, manual path). Always lands ``status=proposed``: manual authoring is not an
    exception to the ratification gate — ``ratify``/``sidegraph-ratify`` accepts it like any
    other draft.

    ``parent_slug``, when given, must resolve to an existing (non-superseded) domain via
    ``find_domain_by_slug``; anything else is a hard error (never guess a parent).
    ``path_prefixes`` is a static stabilizer rule, set here and never touched again;
    ``seed_anchors`` (``[{"name", "file_path"?}, ...]``) is the durable, entity-anchored
    counterpart (§2a amendment) — both are resolved into ``communities`` by
    ratify/sync, never the other way around. ``communities`` remains as a separate,
    optional immediate seed for a direct-write caller that already knows current
    (volatile) community ids and wants them visible before the next resolve pass.

    ``title`` and ``summary`` are redacted first, like every other prose field; the slug is
    an identifier and is not.

    Returns ``{"domain_id", "status", "redactions"}`` (``redactions`` = secret replacements
    made across title and summary).
    """
    return _add_domain_impl(
        _get_store(),
        _load_reader(),
        slug,
        title,
        summary,
        parent_slug=parent_slug,
        path_prefixes=path_prefixes,
        communities=communities,
        seed_anchors=seed_anchors,
        author=author,
    )


def _resolve_domain_ref(store: Store, slug_or_id: str) -> Domain | None:
    """``old_slug_or_id`` may be either a ``domain_id`` (ULID) or a ``slug`` — try the id
    lookup first (exact, cheap), then fall back to ``find_domain_by_slug`` (which already
    prefers accepted > proposed > dropped, newest first) so a caller of
    ``supersede_domain`` doesn't need to know or track which shape it's holding."""
    domain = store.get_domain(slug_or_id)
    if domain is not None:
        return domain
    return store.find_domain_by_slug(slug_or_id)


def _supersede_domain_impl(
    store: Store,
    reader,
    old_slug_or_id: str,
    new_slug: str,
    new_title: str,
    new_summary: str,
    path_prefixes: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    parent_slug: str | None = None,
    author: str | None = "agent",
) -> dict:
    """Testable core for supersede_domain: the lineage-correct rename/re-scope path.

    Wraps the existing ``Store.supersede_domain`` primitive (append-only reversal: close
    the old domain, write a new one with ``supersedes`` set, in one transaction) with the
    same manual-authoring shape ``_add_domain_impl`` uses — ``parent_slug`` resolution,
    ``path_prefixes``/``seed_anchors`` as the successor's membership-rule seed, manual
    provenance. Like every other domain-authoring path, the successor lands
    ``status=proposed`` -- domains have no exception to the one ratification gate (see
    ``_add_domain_impl``'s own docstring): the accepted predecessor stays live and closes
    only when a human `ratify`s the successor, which is also what makes the new name/scope
    TOC-visible. Only a live head can be superseded, with one pending successor at a time
    (``Store.supersede_domain``); a DROPPED domain may still be superseded and is flipped at
    once (the mass-drop recovery).
    """
    with store._mutation():
        preflight_direct(
            old_slug_or_id,
            new_slug,
            new_title,
            new_summary,
            path_prefixes,
            seed_anchors,
            parent_slug,
            author,
        )
        old = _resolve_domain_ref(store, old_slug_or_id)
        if old is None:
            raise SafeWriteError("old_slug_or_id")

        parent_id = None
        if parent_slug is not None:
            parent = store.find_domain_by_slug(parent_slug)
            if parent is None:
                raise SafeWriteError("parent_slug")
            parent_id = parent.domain_id

        new_title, n1 = redact(new_title)
        new_summary, n2 = redact(new_summary)
        graph_version = reader.graph_version() if reader is not None else None
        new_domain = Domain(
            slug=new_slug,
            title=new_title,
            summary=new_summary,
            parent_id=parent_id,
            path_prefixes=path_prefixes or [],
            # raw MCP JSON dicts -> Descriptor; pydantic validates/coerces each on construction.
            seed_anchors=file_anchor_descriptors(Descriptor(**d) for d in seed_anchors)
            if seed_anchors
            else [],
            supersedes=old.domain_id,
            provenance=Provenance(source="manual", author=author, graph_version=graph_version),
        )
        note = domain_snapshot.supersede_note(store.path, old, new_slug, store.get_domain)
        result = store.supersede_domain(old.domain_id, new_domain)
        answer = {
            "domain_id": result.domain_id,
            "status": result.status.value,
            "supersedes": old.domain_id,
            "redactions": n1 + n2,
        }
        if note:
            answer["snapshot_note"] = note
        return _with_commit_hint(store, answer)


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def supersede_domain(
    old_slug_or_id: str,
    new_slug: str,
    new_title: str,
    new_summary: str,
    path_prefixes: list[str] | None = None,
    seed_anchors: list[dict] | None = None,
    parent_slug: str | None = None,
    author: str | None = "agent",
) -> dict:
    """Close an old Domain and write its replacement — the lineage-correct rename/re-scope
    path (mirrors ``supersede_decision`` for the domain side; wraps the existing
    ``Store.supersede_domain`` primitive, which previously had no MCP surface).

    ``old_slug_or_id`` resolves either a ``domain_id`` or a ``slug`` (tries the id lookup
    first, then ``find_domain_by_slug``) — never a guess: an id/slug that resolves to
    nothing is a hard error. ``parent_slug``, when given, must resolve to an existing
    (non-superseded) domain, same as ``add_domain``'s. ``path_prefixes``/``seed_anchors``
    seed the SUCCESSOR's membership rule from scratch (no rule is inherited from the
    predecessor — pass the old domain's own values back if you want them carried over).
    A snapshot's frozen membership carries over to the sole accepted successor; new rules
    apply to covered files only after ``sidegraph-domains snapshot --refresh --domain <slug>``.

    The successor always lands ``status=proposed`` — same "one gate, no exceptions" rule
    every other domain-authoring tool follows (``add_domain``, ``propose_domains``) — and an
    accepted predecessor stays live until the owner's verdict reaches
    ``ratify(accept=[...], verdict=...)`` for it, which flips the predecessor to
    ``superseded`` (append-only: the record stays, fully retrievable, never deleted). Only a
    live head can be superseded (a pending or closed domain is
    refused) and it takes one pending successor at a time; a DROPPED domain is the one
    exception, flipped to ``superseded`` at once (the mass-drop recovery).

    Raises (before anything is written) if: ``old_slug_or_id`` doesn't resolve to any
    domain; ``parent_slug`` is given but doesn't resolve to any domain; or ``new_slug``
    collides with some OTHER still-live (proposed/accepted) domain (the predecessor itself
    is excluded from that check, so reusing the same slug is fine).

    ``new_title`` and ``new_summary`` are redacted first, like every other prose field.

    Returns ``{"domain_id": str, "status": str, "supersedes": str, "redactions": int}`` —
    ``status`` is always ``"proposed"``, ``domain_id`` is the successor's, ``supersedes`` is
    the predecessor's resolved ``domain_id``, ``redactions`` counts the secret replacements
    made in the new title and summary. ``snapshot_note`` (str) is present when the predecessor
    has frozen membership in the domain snapshot.
    """
    return _supersede_domain_impl(
        _get_store(),
        _load_reader(),
        old_slug_or_id,
        new_slug,
        new_title,
        new_summary,
        path_prefixes=path_prefixes,
        seed_anchors=seed_anchors,
        parent_slug=parent_slug,
        author=author,
    )


def _propose_domains_impl(
    store,
    reader,
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
    ratify_policy: RatifyPolicy = RatifyPolicy.MANUAL,
) -> list[dict]:
    """Testable core for propose_domains (see capture.propose_domains).

    ``ratify_policy`` (default ``RatifyPolicy.MANUAL``) is the resolved
    ``SIDEGRAPH_RATIFY_POLICY`` value (design D1, ``server._ratify_policy()``), forwarded
    unchanged to ``capture.propose_domains``.
    # see design/superpowers/specs/2026-09-11-auto-ratification-policy-design.md D1
    """
    results = _propose_domain_drafts(
        drafts, store, reader, session_id=session_id, author=author, ratify_policy=ratify_policy
    )
    return _hint_elements(store, [r.model_dump(mode="json") for r in results], "proposed")


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def propose_domains(
    drafts: list[dict],
    session_id: str | None = None,
    author: str | None = None,
) -> list[dict]:
    """Propose Domain drafts recognized during this session (§4.2, agent in-session path) —
    mirrors ``propose_decisions`` for the domain side.

    Each draft: {"slug", "title", "summary", "parent_slug"?, "path_prefixes"?,
    "seed_anchors"?}. ``seed_anchors`` (``[{"name", "file_path"?}, ...]``) is a durable
    entity-anchor seed (§2a amendment; mirrors ``add_domain``'s own param) for an
    agent-curated merge that has no single clean shared path prefix to rely on — resolves
    into ``communities`` on ratify (immediately) and on every later ``sync`` pass, so
    membership survives a fresh clone or a graph rebuild instead of evaporating like a raw
    community id would. May be given alongside ``path_prefixes``, in place of it, or
    omitted. The pipeline redacts secrets from title/summary, skips (never overwrites) when
    a non-superseded domain already claims the slug, resolves ``parent_slug`` (error if it
    doesn't resolve), and writes as status=proposed — a human ratifies later via
    ``ratify``/``sidegraph-ratify``, unless SIDEGRAPH_RATIFY_POLICY=auto-all ratifies an
    eligible draft at write time (``ratified_by`` carries the ``auto:<policy>`` stamp) and
    resolves its membership immediately. When that membership step hits a problem, the domain
    stays accepted anyway, and ``auto_ratify_error`` opens with ``activation:`` followed by
    one of two things: the error that stopped membership from resolving, or a ``path rule
    too broad`` notice, which means the ``path_prefixes`` claim was rejected and only the
    ``seed_anchors`` that resolve, if any, are still applied.

    Each result also carries ``warnings`` (design D7.4, deterministic domain lint) — a
    ``path_prefix`` matching no file in the current graph ("dead prefix"), or one that
    would subsume another ACCEPTED domain's own ``seed_anchors`` file. Advisory only,
    never blocks the write; under ``auto-all`` any warning keeps the draft proposed; empty
    when ``path_prefixes`` is empty or every prefix passes both checks.
    """
    return _propose_domains_impl(
        _get_store(),
        _load_reader(),
        drafts,
        session_id=session_id,
        author=author,
        ratify_policy=_ratify_policy(),
    )


def _compact_candidate(candidate) -> dict:
    """One ``DomainCandidate`` rendered as ``list_domain_candidates``'s per-candidate
    output shape (§1 design) — deliberately field-renamed/thinned from the internal model
    (``community_id`` -> ``community``, ``member_count`` -> ``members``) to match the
    tool's public contract, not the collector's internal one."""
    return {
        "community": candidate.community_id,
        "suggested_slug": candidate.suggested_slug,
        "suggested_title": candidate.suggested_title,
        "members": candidate.member_count,
        "top_members": candidate.top_members,
        "top_file": candidate.top_file,
        "has_label": candidate.has_label,
        # Durable anchor (§2a amendment): the community's god-node as a name+file_path
        # Descriptor -- feed this back as a Domain.seed_anchors entry instead of the
        # volatile `community` id above, which does not survive a fresh clone/rebuild.
        "anchor": candidate.anchor.model_dump() if candidate.anchor else None,
    }


def _list_domain_candidates_impl(
    store: Store,
    reader,
    min_members: int = 5,
    paths: list[str] | None = None,
    limit: int | None = None,
    budget_chars: int | None = None,
) -> dict:
    """Testable core for list_domain_candidates (§1 design). Pure read: builds on
    ``collect_domain_candidates`` (the exact selection ``bootstrap_domains`` would write)
    and only reads ``reader.communities()`` again to derive each candidate's presentational
    grouping path — never touches the store's write path.

    ``limit`` here is already resolved to ``collect_domain_candidates``'s own convention
    (``None`` = unlimited) — the public ``0``-means-unlimited sentinel and the scale-aware
    default (``DEFAULT_CANDIDATE_LIMIT``, finding B) are the outer ``list_domain_candidates``
    tool's job to apply/translate, so this "testable core" stays a thin, default-agnostic
    pass-through, same division of labor as ``collect_domain_candidates`` itself.

    ``budget_chars`` (``None`` = no cap; the tool shell passes the clamped value) bounds the
    serialized result: the candidates are kept in output order (groups by path, then
    ``ungrouped``), the largest prefix that fits, never cutting one, and the totals are
    recomputed over what is kept.
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D5)

    Best-effort like every other MCP tool here: with no graph present, returns an
    all-empty shape (a ``"note"`` explains why) instead of erroring.
    """
    if reader is None:
        return {
            "graph_version": None,
            "total_candidates": 0,
            "total_significant": 0,
            "truncated": False,
            "already_claimed": 0,
            "skipped": {"below_threshold": 0, "filtered": 0},
            "groups": [],
            "ungrouped": [],
            "note": "no graphify graph present",
        }

    candidates, stats = collect_domain_candidates(
        store, reader, min_members=min_members, paths=paths, limit=limit
    )
    # Built once, reused per candidate — community_group_path's own per-call fallback
    # would otherwise re-walk reader.communities() for every candidate needing a fallback.
    communities_by_id = {c.community_id: c for c in reader.communities()}

    groups: dict[str, list[dict]] = {}
    ungrouped: list[dict] = []
    for c in candidates:
        compact = _compact_candidate(c)
        path = c.path_prefixes[0] if c.path_prefixes else None
        if path is None:
            path = community_group_path(c.community_id, reader, communities_by_id)
        if path is None:
            ungrouped.append(compact)
        else:
            groups.setdefault(path, []).append(compact)

    groups_out = [
        {
            "path": path,
            "member_total": sum(c["members"] for c in members),
            "candidates": members,
        }
        for path, members in sorted(groups.items())
    ]

    # finding B: `limit` truncates when it's set AND there were more significant
    # candidates than it let through -- independent of `already_claimed`, which only ever
    # narrows the (possibly already-limited) survivor set further, never the reverse.
    limit_cut = limit is not None and stats.total_before_limit > limit
    result = {
        "graph_version": reader.graph_version(),
        "total_candidates": stats.total,
        "total_significant": stats.total_before_limit,
        "already_claimed": stats.already_claimed,
        "skipped": {"below_threshold": stats.below_threshold, "filtered": stats.filtered},
        "groups": groups_out,
        "ungrouped": ungrouped,
        "truncated": limit_cut,
    }

    def finish(out: dict, budget_cut: bool) -> dict:
        """``out`` with the flags and the note that say which bound cut what."""
        out["truncated"] = limit_cut or budget_cut
        if budget_cut:
            out["omitted_by_budget"] = stats.total - out["total_candidates"]
        if limit_cut or budget_cut:
            out["note"] = _candidates_note(
                limit=limit,
                limit_cut=limit_cut,
                budget_cut=budget_cut,
                significant=stats.total_before_limit,
                after_limit=stats.total,
                kept=out["total_candidates"],
                at_max=budget_chars is not None and budget_chars >= _LISTING_BUDGET_MAX,
            )
        return out

    if budget_chars is None:
        return finish(result, False)
    return _fit_candidates(result, budget_chars, finish)


def _fit_candidates(result: dict, budget: int, finish) -> dict:
    """``result`` cut to the largest prefix of its candidates (groups in order, then
    ``ungrouped``) whose whole serialization, flags and note included (``finish`` adds them),
    fits ``budget``. A candidate is never cut. ``total_candidates`` and each ``member_total``
    are recomputed and empty groups dropped."""
    groups = result["groups"]
    flat = [("g", gi, c) for gi, g in enumerate(groups) for c in g["candidates"]]
    flat += [("u", 0, c) for c in result["ungrouped"]]

    def build(k: int) -> dict:
        kept = flat[:k]
        new_groups = []
        for gi, g in enumerate(groups):
            mine = [c for kind, i, c in kept if kind == "g" and i == gi]
            if mine:
                new_groups.append(
                    {
                        "path": g["path"],
                        "member_total": sum(c["members"] for c in mine),
                        "candidates": mine,
                    }
                )
        out = dict(result)
        out["groups"] = new_groups
        out["ungrouped"] = [c for kind, _, c in kept if kind == "u"]
        out["total_candidates"] = k
        return finish(out, k < len(flat))

    whole = build(len(flat))
    if len(_dump(whole)) <= budget:
        return whole
    lo, hi = 0, len(flat) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(_dump(build(mid))) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return build(lo)


def _candidates_note(
    *,
    limit: int | None,
    limit_cut: bool,
    budget_cut: bool,
    significant: int,
    after_limit: int,
    kept: int,
    at_max: bool,
) -> str:
    """The sentence that says which bound cut the candidates and how to narrow.
    ``after_limit`` is what the limit left once the already-claimed communities are out."""
    if limit_cut and budget_cut:
        why = (
            f"limit={limit} left {after_limit} unclaimed, the character budget kept {kept} of "
            "those (they run by path, so later paths are the ones left out)"
        )
    elif budget_cut:
        why = (
            f"the character budget kept {kept} (they run by path, so later paths are the ones "
            "left out)"
        )
    else:
        why = f"limit={limit} cut the list (community-id order)"
    text = (
        f"showing {kept} of {significant} significant candidates: {why}. "
        "Narrow with paths=[...] or min_members=..."
    )
    if budget_cut:
        text += ", or raise budget_chars" if not at_max else ""
        text += f" (max {_LISTING_BUDGET_MAX})" if not at_max else ""
        text += ". limit=0 lifts the count limit, not the budget."
    else:
        text += ", or raise limit (limit=0 means all, still bounded by budget_chars)."
    return text


def _build_domain_candidates(
    store: Store,
    reader: GraphifyReader | None,
    min_members: int = 5,
    paths: list[str] | None = None,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
    budget_chars: int = 24000,
) -> str:
    resolved_limit = None if limit == 0 else limit
    result = _list_domain_candidates_impl(
        store,
        reader,
        min_members=min_members,
        paths=paths,
        limit=resolved_limit,
        budget_chars=max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars)),
    )
    return _dump(result)


@mcp.tool(annotations=_READ_ONLY)
def list_domain_candidates(
    min_members: int = 5,
    paths: list[str] | None = None,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
    budget_chars: int = 24000,
) -> ToolResult:
    """Read-only projection of the bootstrap candidate machinery (§1 domain-onboarding
    design) — the machine half of the ``name-domains`` skill. WRITES NOTHING, EVER; safe to
    call repeatedly.

    Presents every significant, not-yet-claimed community as a naming candidate,
    pre-grouped by shared top-level path (a structure hint the agent is free to regroup,
    merge, or rename). Built on ``collect_domain_candidates`` — the exact same selection
    ``sidegraph-domains bootstrap`` would write — so this tool always shows exactly what
    the CLI would propose, with every one of bootstrap's guards already applied (label-
    mismatch rejection, well-known-shared-dir/breadth veto on ``path_prefixes``, claim
    skip, within-run slug dedup, redact-before-slugify).

    ``min_members``/``paths`` mirror ``sidegraph-domains bootstrap``'s own knobs to
    pre-narrow when wanted; the ``name-domains`` skill's default call omits both and lets
    the agent narrow in conversation instead.

    The answer is one JSON object in one text block, bounded by ``budget_chars`` (default
    24000, max 40000) as well as ``limit``: the candidates run by path, the largest prefix that
    fits is kept, ``truncated`` is true and ``note`` says what cut and how to narrow
    (``paths=[...]``, ``min_members``), ``omitted_by_budget`` counts what the budget left out.

    ``limit`` (finding B, scale-robustness hardening) defaults to 100 — the top 100
    significant communities, in deterministic community-id order, same ordering
    ``sidegraph-domains bootstrap`` applies its own ``--limit`` in. On a monorepo-scale
    corpus the unbounded list is a ~276K-token dump (Airflow: 2,578 candidates). Pass an
    explicit ``limit=N`` for another count, or ``limit=0`` to lift the count limit (the "all"
    convention — mirrors ``sidegraph-domains bootstrap --limit 0``); the budget still applies.
    When the limit or the budget actually cuts candidates, the response's ``truncated`` is
    ``True`` and ``total_significant`` names the FULL count so it's never mistaken for the
    whole graph — narrow with ``min_members``/``paths`` rather than assume this is everything.

    Returns ``{"graph_version", "total_candidates", "total_significant", "truncated",
    "already_claimed", "skipped": {"below_threshold", "filtered"}, "groups": [{"path",
    "member_total", "candidates": [{"community", "suggested_slug", "suggested_title",
    "members", "top_members" (<=3), "top_file", "has_label", "anchor"}, ...]}],
    "ungrouped": [...same candidate shape...]}``. ``total_candidates`` is how many
    candidates THIS response actually includes (post-limit, post-already_claimed);
    ``total_significant`` is how many significant communities exist in total, before
    ``limit`` truncated them AND before the separate ``already_claimed`` skip — the two can
    differ even when ``truncated`` is ``False`` (some of what ``limit`` let through was
    already claimed); ``truncated`` specifically means "the limit itself cut candidates you
    never even got to see."

    ``anchor`` (``{"name", "file_path"}`` or ``null``, §2a amendment) is the community's
    god-node resolved to a durable Descriptor — feed it back as a ``Domain.seed_anchors``
    entry (via ``propose_domains``/``add_domain``) instead of the volatile ``community`` id
    alone, which does NOT survive a fresh clone or a graph rebuild.

    A candidate groups under its own derived ``path_prefixes`` when it has one; else under
    a clear (>=80%) majority top-level directory among its members — the same majority
    calc ``path_prefixes`` derivation uses, minus its two stabilizer-only vetoes (this is a
    display hint, never a membership rule). A candidate with neither lands in
    ``ungrouped``, never silently dropped. ``already_claimed`` counts communities excluded
    because a non-superseded domain (or a slug collision) already claims them — never
    listed in ``groups``/``ungrouped``.
    """
    return ToolResult(
        content=_build_domain_candidates(
            _get_store(), _load_reader(), min_members, paths, limit, budget_chars
        )
    )


def _list_domains_impl(store: Store, status: str | None = None) -> list[dict]:
    """Testable core for list_domains: every domain in the store (optionally filtered by
    status), sorted by slug. Pure read -- no reader/graph needed, writes nothing.

    Parent/child relationships are computed from the FULL, unfiltered domain set (never
    just the filtered slice being returned) so e.g. ``status="accepted"`` still reports an
    accepted child's proposed parent correctly, instead of silently losing the link.
    """
    status_enum = DomainStatus(status) if status is not None else None
    all_domains = list(store.iter_domains())
    by_id = {d.domain_id: d for d in all_domains}
    children_by_parent: dict[str, list[str]] = {}
    for d in all_domains:
        if d.parent_id:
            children_by_parent.setdefault(d.parent_id, []).append(d.slug)

    selected = (
        all_domains if status_enum is None else [d for d in all_domains if d.status == status_enum]
    )

    out = []
    for d in sorted(selected, key=lambda d: d.slug):
        parent = by_id.get(d.parent_id) if d.parent_id else None
        out.append(
            {
                "id": d.domain_id,
                "slug": d.slug,
                "title": d.title,
                "summary": d.summary,
                "status": d.status.value,
                "member_count": len(d.communities),
                "path_prefixes": d.path_prefixes,
                "seed_anchor_count": len(d.seed_anchors),
                "parent_slug": parent.slug if parent else None,
                "child_slugs": sorted(children_by_parent.get(d.domain_id, [])),
            }
        )
    return out


def _domain_listing(
    store: Store,
    *,
    status: str | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
    on_cut: Callable[[str], None] | None = None,
) -> str:
    """Return whole domain rows in a compact, character-bounded JSON envelope."""
    rows = _list_domains_impl(store, status=status)
    wanted_ids = _listing_texts(ids)
    terms = (query or "").lower().split()
    limit = max(1, min(_LISTING_LIMIT_MAX, limit))
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    id_fields: dict = {}
    id_hint: str | None = None
    if wanted_ids:
        # A prefix is read against every domain, then ``status`` applies, as it does to decisions.
        every = rows if status is None else _list_domains_impl(store)
        wanted, id_fields, id_hint = _id_lookup(
            wanted_ids, (r["id"] for r in every), "domain", budget, on_cut=on_cut
        )
        rows = [row for row in rows if row["id"] in wanted]
    if terms:
        rows = [
            row
            for row in rows
            if all(
                term in "\n".join((row["slug"], row["title"], row["summary"])).lower()
                for term in terms
            )
        ]

    matched = len(rows)
    filters = []
    if status is not None:
        filters.append("status")
    if terms:
        filters.append("query")
    if wanted_ids:
        filters.append("ids")

    def hint_for(returned: int) -> str | None:
        return " ".join(part for part in (id_hint, cut_hint(returned)) if part) or None

    def cut_hint(returned: int) -> str | None:
        omitted = matched - returned
        if not matched:
            if not filters:
                return "No domains in the store."
            return f"No domains matched filters: {', '.join(filters)}."
        if not omitted:
            return None
        read = "Read them with list_domains(ids=[...]) (ids in omitted_ids)."
        if returned < min(matched, limit):
            fallback = ""
            if returned == 0:
                next_id = rows[returned]["id"]
                fallback = (
                    f"Use local Python Store.get_domain({_dump(next_id)}) on the configured store "
                    "for the full domain, including seed_anchors, in either store layout."
                    if len(_dump(next_id)) <= 128
                    else "Use local Python Store.iter_domains() on the configured store "
                    "for full domains."
                )
            first = (
                "The first matching domain does not fit"
                if returned == 0
                else "The character budget cut the list"
            )
            return (
                f"{first} at budget_chars={budget}. {read} Use status, query or ids to narrow."
                + (f" {fallback}" if returned == 0 else "")
            )
        advice = "Use status, query or ids to narrow"
        if limit < _LISTING_LIMIT_MAX:
            advice += f" or raise limit (max {_LISTING_LIMIT_MAX})"
        return f"limit={limit} cut the list. {read} {advice}."

    def envelope(returned: int, domains: list[dict]) -> dict:
        out = {
            "matched": matched,
            "returned": returned,
            "omitted": matched - returned,
            **id_fields,
            "domains": domains,
        }
        if returned < matched:
            out["omitted_ids"] = []
            out["omitted_ids_unlisted"] = matched - returned
        out["hint"] = hint_for(returned)
        return out

    # Serialize each eligible row once. Evaluate every eligible prefix against its own
    # envelope and hint while adding known row payload widths to the exact empty-envelope size.
    cap = min(matched, limit)
    serialized_rows = [_dump(row) for row in rows[:cap]]
    selected = 0
    rows_size = 0
    for count in range(cap + 1):
        if count:
            rows_size += len(serialized_rows[count - 1]) + (1 if count > 1 else 0)
        if len(_dump(envelope(count, []))) + rows_size <= budget:
            selected = count
    out = envelope(selected, rows[:selected])
    if selected < matched:
        room = budget - len(_dump(out))
        for row in rows[selected:]:
            cost = len(_dump(row["id"])) + 1
            if cost > room:
                break
            out["omitted_ids"].append(row["id"])
            room -= cost
        unlisted = matched - selected - len(out["omitted_ids"])
        if unlisted:
            out["omitted_ids_unlisted"] = unlisted
        else:
            del out["omitted_ids_unlisted"]
        while len(_dump(out)) > budget and out["omitted_ids"]:
            out["omitted_ids"].pop()
            out["omitted_ids_unlisted"] = matched - selected - len(out["omitted_ids"])
    return _dump(out)


@mcp.tool(annotations=_READ_ONLY)
def list_domains(
    status: str | None = None,
    query: str | None = None,
    ids: list[str] | None = None,
    limit: int = 25,
    budget_chars: int = 24000,
) -> ToolResult:
    """List domains across every status, returning a bounded prefix of whole rows.

    This is the full-listing counterpart to ``list_proposed`` (proposed-only) and
    ``list_domain_candidates`` (unclaimed-only): the tool that actually answers
    "show me all domains". The default response may omit rows due to its limit or budget.

    ``status``, when given, filters to one of ``"proposed"``/``"accepted"``/
    ``"dropped"``/``"superseded"``; omitted (the default) returns every domain regardless
    of status. ``ids`` filters by domain id (a prefix of 8 or more characters resolves as in
    ``retrieve_decisions``), and ``query`` applies case-insensitive
    whitespace-separated AND terms across slug, title and summary. Filters combine with AND;
    blank query and blank-only ids are ignored. ``limit`` defaults to 25 and is clamped to
    1..100. ``budget_chars`` defaults to 24,000 and is clamped to 4,000..40,000. Read-only —
    writes nothing, ever; safe to call repeatedly.

    Returns one text block of compact JSON: ``{"matched", "returned", "omitted",
    "domains", "hint"}``. ``domains`` is an ascending-slug prefix of complete rows with
    the same ten fields as the raw projection. Counts are after filtering and before bounds;
    lineage still reflects the full store. ``member_count`` remains ``len(domain.communities)``.
    A cut lists the remainder in ``omitted_ids`` (and counts ids that do not fit in
    ``omitted_ids_unlisted``), to read with ``list_domains(ids=[...])``. The hint names
    the bound and suggests filters; only a zero-row budget cut gives a local
    Store.get_domain(id) fallback. A limit cut suggests raising ``limit`` only below 100.
    No output schema or structured
    duplicate is sent.
    """
    return ToolResult(
        content=_domain_listing(
            _get_store(),
            status=status,
            query=query,
            ids=ids,
            limit=limit,
            budget_chars=budget_chars,
        )
    )


def _drill_hint(omitted: int, unlisted: int, *, limit: int, budget: int, k: int) -> str:
    """Why a drill-down was cut and how to reach the rest: the bound that cut it is named, and
    a bound already at its maximum is not offered."""
    if k >= limit:
        why = f"limit={limit} cut the list"
        raise_it = (
            f", or raise limit (max {_LISTING_LIMIT_MAX})" if limit < _LISTING_LIMIT_MAX else ""
        )
    else:
        why = "the character budget cut the list"
        raise_it = (
            f", or raise budget_chars (max {_LISTING_BUDGET_MAX})"
            if budget < _LISTING_BUDGET_MAX
            else ""
        )
    text = (
        f"{omitted} more decisions in this domain; {why}. Read them with "
        f"retrieve_decisions(ids=[...]) (ids in omitted_ids), or narrow with "
        f"retrieve_decisions(files=[...]){raise_it}."
    )
    if unlisted:
        text += f" {unlisted} ids did not fit in omitted_ids: narrow with files=[...]."
    return text


_CLIP_MARK = "… [clipped: {n} more characters]"
_IDENTITY_WIDTH = 200  # slug, title, and a subdomain's or member's text, as serialized


def _width(text: str) -> int:
    """The characters ``text`` takes inside a JSON string (quotes not counted)."""
    return len(_dump(text)) - 2


def _clip_to(text: str, width: int) -> tuple[str, int]:
    """:func:`_clipped` and the number of characters of ``text`` it kept."""
    if _width(text) <= width:
        return text, len(text)
    # The marker's own width does not depend on the count by more than its digits.
    room = width - _width(_CLIP_MARK.format(n=len(text)))
    used = kept = 0
    for char in text:
        w = _width(char)
        if used + w > room:
            break
        used += w
        kept += 1
    return text[:kept] + _CLIP_MARK.format(n=len(text) - kept), kept


def _clipped(text: str, width: int) -> str:
    """``text`` cut so that it takes at most ``width`` characters once serialized, marker
    included; the marker counts the characters left out. ``text`` itself when it fits."""
    return _clip_to(text, width)[0]


def _fit_prefix(sizes: list[int], room: int) -> int:
    """How many leading items fit in ``room`` when item ``i`` takes ``sizes[i]`` (its
    serialized size plus the comma): the longest prefix, from cumulative sizes."""
    used = 0
    for count, size in enumerate(sizes):
        if used + size > room:
            return count
        used += size
    return len(sizes)


def _bound_fixed(result: dict, budget: int) -> str:
    """Bound the part of a drill-down that is not decisions (domain, subdomains, members) so
    that, serialized, it takes at most half of ``budget``, leaving the other half for the
    decisions and their ids. Nothing changes when it already does. Otherwise, in order: the
    identity fields (slug, title, subdomain and member text) are clipped to
    :data:`_IDENTITY_WIDTH`, the summary to the room that is left, and what still does not fit
    is listed from the front (the members first, then the subdomains), with
    ``subdomains_omitted`` / ``members_omitted`` counts. Each clip carries a marker that counts
    the characters left out. Returns the sentence for ``hint`` that says what was bounded, or
    ``""``. Item sizes are measured once; no removal re-measures the answer.
    # see design/superpowers/specs/2026-10-12-batch-panel-fixes.md (C1, round 2)
    """
    room = budget // 2

    def size() -> int:
        return len(_dump({k: v for k, v in result.items() if k not in ("decisions", "legend")}))

    if size() <= room:
        return ""
    said: list[str] = []
    domain, subs, members = result["domain"], result["subdomains"], result["members"]
    for key in ("slug", "title", "parent_slug"):
        value = domain.get(key)
        if isinstance(value, str) and _width(value) > _IDENTITY_WIDTH:
            domain[key] = _clipped(value, _IDENTITY_WIDTH)
            said.append(f"the domain {key} was clipped")
    for sub in subs:
        for key in ("slug", "title", "summary"):
            sub[key] = _clipped(sub[key], _IDENTITY_WIDTH)
    members = result["members"] = [_clipped(m, _IDENTITY_WIDTH) for m in members]
    summary = domain.get("summary") or ""
    # What the answer takes without the summary, the subdomains and the members, plus a margin
    # for the omission counts and the hint.
    domain["summary"] = ""
    result["subdomains"], result["members"] = [], []
    base = size() + 700
    result["subdomains"], result["members"] = subs, members
    room_summary = max(300, room - base)
    if _width(summary) > room_summary:
        shown, kept = _clip_to(summary, room_summary)
        said.append(
            f"the domain summary was clipped ({len(summary) - kept} of "
            f"{len(summary)} characters not shown)"
        )
        summary = shown
    domain["summary"] = summary
    left = room - base - _width(summary)
    member_sizes = [len(_dump(m)) + 1 for m in members]
    sub_sizes = [len(_dump(sub)) + 1 for sub in subs]
    keep_members = _fit_prefix(member_sizes, left)
    keep_subs = _fit_prefix(sub_sizes, left - sum(member_sizes[:keep_members]))
    if keep_members < len(members):
        result["members_omitted"] = len(members) - keep_members
        said.append(f"{len(members) - keep_members} of {len(members)} members are not listed")
    if keep_subs < len(subs):
        result["subdomains_omitted"] = len(subs) - keep_subs
        said.append(
            f"{len(subs) - keep_subs} of {len(subs)} subdomains are not listed "
            "(list_domains() names them)"
        )
    result["members"] = members[:keep_members]
    result["subdomains"] = subs[:keep_subs]
    if any(w.startswith("the domain ") and "clipped" in w for w in said):
        said.insert(0, "the domain was shown truncated")
    if not said:
        said.append("long titles, summaries or member lines were clipped")
    return "Bounded: " + "; ".join(said) + "."


def _ensure_fits(result: dict, budget: int) -> None:
    """The last check of a drill-down: when the serialized answer is still over ``budget``,
    drop what is left in order of worth, saying so in ``hint``: the summary, the members, the
    subdomains (the decisions are never dropped here). A no-op for an answer that fits."""
    if len(_dump(result)) <= budget:
        return
    notes: list[str] = []

    def over() -> bool:
        return len(_dump(result)) + 200 > budget

    if over() and result["domain"].get("summary"):
        result["domain"]["summary"] = ""
        notes.append("the domain summary was omitted")
    if over() and result["members"]:
        result["members_omitted"] = result.get("members_omitted", 0) + len(result["members"])
        result["members"] = []
        notes.append("the members were omitted")
    if over() and result["subdomains"]:
        result["subdomains_omitted"] = result.get("subdomains_omitted", 0) + len(
            result["subdomains"]
        )
        result["subdomains"] = []
        notes.append("the subdomains were omitted")
    if notes:
        old = result.get("hint")
        text = "To fit budget_chars: " + "; ".join(notes) + "."
        result["hint"] = f"{old} {text}" if old else text


def _cut_drill_down(result: dict, decision_ids: list[str], limit: int, budget: int) -> list[str]:
    """Cut ``result["decisions"]`` in place to what fits ``limit`` and ``budget`` and return the
    ids of the decisions that stay (in lockstep with the lines). Nothing changes when all of
    them fit. The fixed part (domain, members, subdomains, note) is charged against the budget
    first, and bounded to half of it by :func:`_bound_fixed` when it is larger. A cut adds
    ``decisions_total``, ``decisions_omitted``, ``omitted_ids`` (cut at the budget too, with
    ``omitted_ids_unlisted``) and ``hint``, and keeps ``legend`` only if a shown line is
    ``[drifted]``.
    see design/superpowers/specs/2026-10-11-bounded-listing-tools-design.md (D4)
    see design/superpowers/specs/2026-10-12-batch-panel-fixes.md (C1)
    """
    lines: list[str] = result["decisions"]
    total = len(lines)
    legend = result.get("legend")
    bounded = _bound_fixed(result, budget)

    def answer(k: int, listed: int | None = None) -> dict:
        out = {key: v for key, v in result.items() if key not in ("decisions", "legend")}
        out["decisions"] = []
        if k < total:
            ids = decision_ids[k:]
            shown_ids = ids if listed is None else ids[:listed]
            out["decisions_total"] = total
            out["decisions_omitted"] = total - k
            out["omitted_ids"] = shown_ids
            if len(shown_ids) < len(ids):
                out["omitted_ids_unlisted"] = len(ids) - len(shown_ids)
            out["hint"] = _drill_hint(
                total - k, len(ids) - len(shown_ids), limit=limit, budget=budget, k=k
            )
        if bounded:
            out["hint"] = f"{out['hint']} {bounded}" if "hint" in out else bounded
        if legend and any(_DRIFT_MARK in line for line in lines[:k]):
            out["legend"] = legend
        return out

    taken = _take(
        min(total, limit),
        budget,
        lambda i: len(_dump(lines[i])),
        lambda k: len(_dump(answer(k))),
    )
    if taken >= total:
        if bounded:
            kept = answer(total)
            kept["decisions"] = list(lines)
            if legend and "legend" in kept:
                kept["legend"] = legend
            result.clear()
            result.update(kept)
            _ensure_fits(result, budget)
        return list(decision_ids)
    listed: int | None = None
    if len(_dump(answer(taken))) > budget:
        # Even with none of the decisions the ids do not fit: list as many as do.
        lo, hi = 0, total - taken
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(_dump(answer(taken, mid))) <= budget:
                lo = mid
            else:
                hi = mid - 1
        listed = lo
    cut = answer(taken, listed)
    cut["decisions"] = lines[:taken]
    result.clear()
    result.update(cut)
    _ensure_fits(result, budget)
    return list(decision_ids[:taken])


def _prepare_drill_down(store: Store, reader: GraphifyReader | None) -> None:
    if reader is not None:
        # Direct impl callers can reach this after an index reload. Rebuild membership
        # best-effort like every lazy sync in this module.
        with contextlib.suppress(Exception):
            ensure_domain_membership(store, reader)


def _build_drill_down(
    store: Store,
    reader: GraphifyReader | None,
    domain_slug: str,
    limit: int | None,
    budget_chars: int | None,
) -> tuple[dict, list[str], list[delivery_ledger.Snapshot]]:
    result = _drill_down(domain_slug, store, reader)
    decision_ids = result.pop("decision_ids", [])
    # Remove private snapshots BEFORE any public result sizing/cut.
    snapshots = result.pop("_delivery_snapshots", [])
    if result.get("found") and limit is not None and budget_chars is not None:
        decision_ids = _cut_drill_down(result, decision_ids, limit, budget_chars)
    return result, decision_ids, snapshots


@_observe_delivery_errors("drill_down")
def _drill_down_impl(
    store: Store,
    reader,
    domain_slug: str,
    limit: int | None = None,
    budget_chars: int | None = None,
) -> dict:
    """Testable core for drill_down (§5 Axis-1 operation).

    Records telemetry only on a found domain — an unknown slug renders no decision memory,
    so there is nothing to call a "show" and nothing delivered. ``decision_ids`` is popped
    before returning: it exists on the ``retrieval.drill_down`` result purely so this wrapper
    can record it, and is not part of the documented MCP tool contract (see the ``drill_down``
    tool docstring).
    The seed recorded is the domain itself (``domain:<slug>``, the same key convention
    ``domain:<slug>`` abstract entities already use elsewhere in this store) — a drill-down
    has no file/entity seeds the way get_task_context/query_decisions do.

    With ``limit`` and ``budget_chars`` (the tool shell passes both) the decisions are cut
    before anything is recorded, so the telemetry counts what was shown; without them the
    answer is whole.
    """
    _prepare_drill_down(store, reader)
    result, decision_ids, snapshots = _build_drill_down(
        store, reader, domain_slug, limit, budget_chars
    )
    if result.get("found"):
        # A drill-down delivers records, so it writes a render row like any other lookup: the
        # report counts a session's showings from that journal, and a drill-down absent from
        # it would drop out of the count as soon as the session made an ordinary lookup too.
        # It applies no relevance budget, so the row carries the records shown and zeros
        # elsewhere, under the reserved intent that keeps those zeros out of the budget figures.
        delivered = TaskContext(
            shown_ids=list(decision_ids),
            selected=len(decision_ids),
            emitted=len(decision_ids),
            delivery_placements=[
                delivery_ledger.Placement(x) for x in snapshots[: len(decision_ids)]
            ],
            delivery_unresolved=False,
        )
        _record(
            store,
            decision_ids,
            [f"domain:{domain_slug}"],
            ctx=delivered,
            intent=DRILL_DOWN_INTENT,
            delivery=_delivery_data(
                "drill_down",
                delivered,
                structure=bool(
                    result.get("domain") or result.get("subdomains") or result.get("members")
                ),
                reason="graph_unavailable" if reader is None else None,
                ranker=False,
            ),
        )
    elif _telemetry_enabled():
        # Unknown slugs had no legacy rows. Do not add a legacy render or count references.
        with contextlib.suppress(Exception):
            store.record_delivery(delivery_ledger.Delivery("drill_down", unresolved=True))
    return result


@mcp.tool(annotations=_LOCAL_WRITE)
def drill_down(domain_slug: str, limit: int = 25, budget_chars: int = 24000) -> ToolResult:
    """Walk one domain: its WHY-IT-EXISTS summary, its accepted subdomains (title +
    one-liner), a capped member sample (the domain's published membership), and its
    decisions (mistakes first) — the union, deduped, of decisions tagged to the
    ``domain:<slug>`` entity, decisions anchored to an entity whose node is a member or lies
    in one of its communities, AND decisions anchored to a document whose file the domain
    covers (so an imported ADR surfaces under the domain covering that doc's headings, even on a doc
    corpus where the file node hubs into a different community). Get the slug from ``list_domains``.

    The answer is one JSON object in one text block. ``decisions`` is cut at ``limit`` (default
    25, max 100) or ``budget_chars`` (default 24000, max 40000), whichever comes first; the
    rest of the domain (summary, subdomains, members) is kept whole while it takes up to half of
    ``budget_chars``; a larger one is bounded: long text is clipped with a marker, then the
    subdomains and members are listed from the front, with ``subdomains_omitted`` /
    ``members_omitted`` counts and a ``hint``. When decisions are left out the result carries
    ``decisions_total``, ``decisions_omitted``, ``omitted_ids`` (read them with
    ``retrieve_decisions(ids=[...])``; ``omitted_ids_unlisted`` counts the ids that did not fit
    even there) and a ``hint``.

    Returns ``{"found": True, "domain": {"slug", "title", "summary", "parent_slug",
    "status"}, "subdomains": [{"slug", "title", "summary"}, ...], "members": [rendered
    node lines], "decisions": [rendered decision lines, mistakes first]}``. ``status`` is
    the resolved domain's own status (proposed|accepted|dropped — ``find_domain_by_slug``
    never resolves to a superseded row) since a caller may drill into a not-yet-ratified
    domain.

    Unknown ``domain_slug`` -> ``{"found": False, "candidates": [...], "hint": ...}`` with up to
    10 currently-accepted slugs to retry with (never a guess), the ones close to the slug you
    gave first (``closest`` lists them). ``members`` is empty (with a
    ``"note"`` key) when no Graphify graph is present — everything else still returns.

    A decision line may carry a ``[drifted]`` tag (the code it is anchored to changed
    after it was captured); when at least one does, the result also carries a ``"legend"``
    key explaining the tag — verify such records against the current code and
    ``supersede_decision`` any that no longer hold. (Deliberate contract addition,
    drift→supersede wave N3.)
    """
    reader, _ = _synced_reader()
    result = _drill_down_impl(
        _get_store(),
        reader,
        domain_slug,
        limit=max(1, min(_LISTING_LIMIT_MAX, limit)),
        budget_chars=max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars)),
    )
    return ToolResult(content=_dump(result))


def _sync_anchors_impl(store: Store, reader: GraphifyReader | None, force: bool = False) -> dict:
    """Testable core for sync_anchors (Gap 3, design/superpowers/specs/
    2026-07-10-ratification-ux-and-mcp-gaps-design.md) -- the diagnostic/heal path.

    Unlike ``_synced_reader`` (the silent lazy path every retrieval tool -- get_task_context/
    query_structure/query_decisions/drill_down -- shares: exceptions suppressed, no
    report), this never swallows a sync failure quietly. The caller builds ``reader`` via
    its own ``_load_reader()`` and hands it in explicitly; ``None`` means the graph
    couldn't be read at all, reported as an explanatory error rather than degrading.

    Runs the SAME ``sync(store, reader, force=force)`` ``sidegraph-sync`` runs (see
    ``cli.sync_main``) and hands its ``SyncReport`` to ``sync.report_as_dict`` -- the
    shared shape ``sidegraph-sync --json`` also prints (design/superpowers/specs/
    2026-07-11-ci-integrity-design.md ruling 1) -- instead of building it inline.
    """
    if reader is None:
        return {"synced": False, "error": _unreadable_graph_error(store)}

    report = sync(store, reader, force=force)
    return report_as_dict(report)


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def sync_anchors(force: bool = False) -> dict:
    """Re-anchor the decision store against the current graph and report exactly what
    happened -- the diagnostic/heal MCP counterpart to ``sidegraph-sync`` (Gap 3).

    WRITES: this is not read-only. It runs the same rebind pass ``sidegraph-sync``/the
    lazy ``maybe_sync`` run -- every tracked entity's tier-2 leaf bindings transition
    (live/degraded/orphaned) per the deterministic resolve ladder, community (tier-1)
    bindings get re-pointed when Leiden renumbered, and every ACCEPTED domain's
    membership (``communities`` and member nodes) is refreshed from its
    ``path_prefixes``/``seed_anchors``, or its committed domain snapshot. The
    entity's own canonical DESCRIPTOR is rewritten ONLY on a "moved" rung (a unique
    name-only match after the exact match missed, AND the move independently confirmed by
    COMMITTED git history -- an unconfirmed dirty-tree hit reports "moved_uncommitted"
    instead and touches nothing; see ``SIDEGRAPH_TRUST_DIRTY_TREE`` in
    docs/guides/surviving-refactors.md for the off-by-default escape hatch); the node-id
    mapping
    (``last_seen_node_id``/``last_seen_community``/``last_seen_graph_version``, via
    ``sync.py``'s ``_adopt``) updates on that same "moved" rung AND on an exact-match
    "rebound" rung (same ``name``+``file_path`` descriptor match as last sync, but the
    resolved node id CHANGED since -- see the rebind ladder in
    docs/guides/surviving-refactors.md) -- never guessed on "ambiguous" or "orphaned".
    These are the SAME writes ``sidegraph-sync`` makes; this tool just surfaces the
    report as data instead of printing it to stdout.

    This is the diagnostic path -- unlike every retrieval tool here (get_task_context/
    query_structure/query_decisions/drill_down), which sync lazily and SILENTLY (a sync
    failure there just degrades to un-synced retrieval; nothing is ever reported), call
    this after a Graphify rebuild when you want to SEE the rebind ladder's outcomes, not
    just quietly benefit from them.

    Gated on ``graph_version`` vs the store's last-synced stamp, same as
    ``sidegraph-sync`` -- but also reruns on its own, even when the version already
    matches, the first time it's called after a canonical reload (``git pull``, merge,
    branch switch) leaves the store's volatile state cold; ``force=True`` still forces an
    unconditional rerun (e.g. after hand-editing a domain's ``path_prefixes``).

    Returns ``{"synced": bool, "from_version": str | None, "to_version": str, "counts":
    str, "repointed": int, "outcomes": [{"status", "canonical_name", "detail"}, ...],
    "stale_decisions": [...], "empty_domains": [...], "overbroad_domains": [...],
    "slug_conflicts": [...], "domains_refreshed": int, "domain_failures": [{"slug",
    "title", "error"}, ...], "snapshot_splits": [{"slug", "domains"}, ...]}``.
    ``synced`` is ``False`` when the pass was skipped outright
    (``graph_version`` unchanged, no ``force``, no cold-reload flag pending, no orphan
    written while no graph was present awaiting its rebind, no remembered
    ``moved_uncommitted`` entity to re-verify after ``HEAD`` moved, and no
    remembered Tier-1 community reconcile whose retry repaired the record or failed again;
    a retry that abstains reports nothing) -- when skipped, every OTHER field is an EMPTY default
    (``outcomes: []``, ``counts: ""``,
    ``repointed: 0``, ``stale_decisions: []``, ``empty_domains: []``, ``overbroad_domains: []``,
    ``slug_conflicts: []``, ``domains_refreshed: 0``, ``domain_failures: []``,
    ``snapshot_splits: []``) from a
    fresh, un-run ``SyncReport(skipped=True)`` -- NOT the prior (possibly stale) report --
    so a caller must never read a skipped pass as "everything's clean"; pass
    ``force=True`` (or wait for a real graph rebuild) to get an actual report. A third,
    NARROW kind: when a prior pass left entities ``moved_uncommitted`` and git HEAD has since
    moved with the graph unchanged, only those entities are re-verified -- ``synced`` is
    ``True``, ``from_version == to_version``, ``outcomes`` covers just them, and the domain
    fields stay empty because domain membership was not recomputed. A remembered Tier-1
    community reconcile that is retried and repairs the record (a ``moved`` outcome,
    ``community rows of record <id>``) or fails again (an ``error`` outcome, kept and
    retried on the next sync) also returns ``synced: true`` with that outcome. ``outcomes``
    carries only entities worth a human's attention -- moved/moved_uncommitted/ambiguous/
    orphaned/error -- never the "unchanged"/"rebound" majority, same filter
    ``sidegraph-sync``'s own printer
    applies. ``counts`` is ``report.counts()`` rendered as a string (e.g.
    ``"{'unchanged': 3}"``), ``""`` when nothing is tracked yet. ``domain_failures`` is the
    domain-refresh analog of an ``error`` outcome -- one entry per accepted domain whose
    refresh itself raised, isolated so one broken domain never costs any other domain its
    heal; it is an attention finding for ``--check``/``report_has_findings``, unlike the
    informational ``empty_domains``/``overbroad_domains``.

    A fourth, MEMBERSHIP kind reports an uncertified index's failed refresh, now or already
    recorded for the same graph, snapshot and domains: ``synced`` is ``True`` with equal
    versions and domain fields. A domain failure retains its last published membership;
    it is reported without recomputing until the identity/status changes or ``force=True``.
    A whole-pass rollback, in a full or skipped sync, returns one ``*`` domain failure with
    ``title: "every accepted domain"`` and ``busy``. ``busy: true`` means another writer
    held the store: nothing changed, the next pass retries, and it is not a finding.
    ``busy: false`` is an attention finding, recorded while the failed reservation survives.
    A pass rolled back during this sync performs no further store reads: ``stale_decisions``
    and ``slug_conflicts`` are empty because they were not read, not because there are none.

    ``snapshot_splits`` lists covered domains with multiple accepted heirs: neither holds
    its frozen entries until ``sidegraph-domains snapshot --refresh`` names each part with
    ``--domain``. Informational, never a finding.

    With no Graphify graph present, returns ``{"synced": False, "error": "graph not
    readable (<resolved path>)"}`` (the path is the store-anchored one; when the same
    relative value exists beside the server's cwd the message adds ``; <cwd path> exists
    beside the server's cwd -- set SIDEGRAPH_GRAPH to an absolute path to use it``)
    instead of crashing -- explanatory, not silent, since
    this IS the diagnostic tool (contrast every other tool's best-effort, no-graph-present
    degrade, which never surfaces an error at all).
    """
    return _sync_anchors_impl(_get_store(), _load_reader(), force=force)


def _verify_store_impl(store: Store) -> dict:
    """Testable core for verify_store (design/superpowers/specs/
    2026-07-11-ci-integrity-design.md ruling 2, snapshot layer). Takes the already-open
    ``store`` and reads its own ``.path`` rather than re-resolving ``SIDEGRAPH_DIR`` or
    constructing a second ``Store`` -- the MCP tool below already went through
    ``_get_store()`` for every other tool in this module, and that Store object already
    knows its own root.

    Delegates straight to ``verify.verify_snapshot`` -- a pure read over the canonical
    JSON files (never ``index.db``, never a write) -- and reshapes its
    ``list[Violation]`` into the tool's public dict contract.
    """
    violations = verify_snapshot(store.path)
    return {
        "clean": not violations,
        "violations": [{"code": v.code, "path": v.path, "detail": v.detail} for v in violations],
    }


def _verify_listing(
    store: Store, budget_chars: int = 24000, *, on_cut: Callable[[str], None] | None = None
) -> str:
    """Count every violation, and fit whole findings in the wire response."""
    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, budget_chars))
    full = _verify_store_impl(store)
    rows = full["violations"]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["code"]] = counts.get(row["code"], 0) + 1
    counts = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    total = len(rows)

    def answer(k: int, violations: list[dict]) -> dict:
        out = {"clean": full["clean"], "total": total, "counts": counts, "violations": violations}
        if k < total:
            out["omitted"] = total - k
            out["hint"] = (
                f"{total - k} more violations not shown; counts lists all of them by code. "
                "Run sidegraph-verify --json for the full list."
            )
        return out

    # A partial answer's hint can be larger than the complete envelope.
    complete = _dump(answer(total, rows))
    if len(complete) <= budget:
        return complete

    clipped_fields = False
    for i, row in enumerate(rows):
        if len(_dump(answer(1, [row]))) > budget:
            clipped = {**row, "detail": _clip(row["detail"]), "path": _clip(row["path"])}
            clipped_fields |= clipped != row
            rows[i] = clipped
    if clipped_fields and on_cut is not None:
        on_cut("Long violation fields were clipped to fit the budget.")
    complete = _dump(answer(total, rows))
    if len(complete) <= budget:
        return complete

    taken = _take(total, budget, lambda i: len(_dump(rows[i])), lambda k: len(_dump(answer(k, []))))
    return _dump(answer(taken, rows[:taken]))


@mcp.tool(annotations=_READ_ONLY, output_schema=None)
def verify_store(budget_chars: int = 24000) -> ToolResult:
    """Lint the decision store's canonical files against its write-path invariants — the
    MCP counterpart to ``sidegraph-verify`` (design/superpowers/specs/
    2026-07-11-ci-integrity-design.md ruling 2).

    The snapshot pass itself is a pure read over canonical files. This MCP wrapper obtains
    the ordinary already-open ``Store`` first, so store opening may create/rebuild
    ``index.db`` before verification begins.

    Checks (snapshot layer, always everything below): every hot record file parses
    against its schema; ``schema_version`` is present and known; ``valid_to >=
    valid_from``; a ``superseded`` record has a successor (its ``supersedes`` chain
    resolves); every ``supersedes`` target exists; every binding references an existing
    entity; every fact ``supports`` references an existing decision; every domain's
    ``parent_id`` names an existing domain and no parent chain loops; ULIDs are unique
    across hot files AND archive segments (byte-IDENTICAL archive-archive duplicates from
    a sanctioned cross-branch ``sidegraph-compact`` merge are exempt); archive segments
    parse as JSONL; every hot record file is named ``<its own internal id>.json``.

    Snapshot-only in v1 — this tool takes no git ref. CI users who also want the
    transition layer (classify every store file that changed vs a git ref against the
    store's OWN write rules -- what's legally mutable per record kind) should run
    ``sidegraph-verify --against <git-ref>`` on the command line instead; that layer
    needs git plumbing this MCP surface deliberately doesn't carry.

    Returns one JSON text block: ``clean``, ``total``, ``counts`` by violation code and
    whole ``violations`` (``code``, ``path``, ``detail``), bounded by ``budget_chars``
    (default 24000, maximum 40000). A cut adds ``omitted`` and a full-list CLI hint;
    oversized detail and path fields are clipped. ``clean`` describes the entire store.
    """
    return ToolResult(content=_verify_listing(_get_store(), budget_chars))


def emulate_tool(
    name: str,
    args: dict,
    *,
    store: Store,
    reader: GraphifyReader | None,
    borrowed_from: Path | None,
    sync: bool = True,
) -> ToolEmulation:
    """Render a read tool for a fresh session while preserving existing session state.
    See design/superpowers/specs/2026-11-17-portal-design.md (D10).
    """
    # open_portal shares the audited lazy class for process startup.
    if name == "open_portal" or (name not in _READ_TOOLS and name not in _LAZY_READ_TOOLS):
        raise ValueError(f"Unknown read tool: {name}")
    if name in _SEED_TOOLS:
        args = _route_seed_aliases(args)
    _, args = _arguments_validator(_REGISTERED_CALLABLES[name], False).validate_python(args)
    _refresh_store(store)

    decision_files = name == "retrieve_decisions" and bool(_listing_texts(args.get("files")))
    prepared = Preparation(False, 0, None)
    if name in _SEED_TOOLS or name == "drill_down" or decision_files or not sync:
        reader, prepared = prepare_reader(store, reader, borrowed_from=borrowed_from, sync=sync)

    if name in _SEED_TOOLS:
        args.pop("intent", None)
        ctx: TaskContext | None = None
        structure_cut = False
        match name:
            case "get_task_context":
                render, _, _ = _build_task_context(
                    store, reader, borrowed_from=borrowed_from, **args
                )
                text, ctx, report = render(frozenset())
                budget = min(args.get("memory_budget", 6000), _LISTING_BUDGET_MAX)
            case "query_decisions":
                seeds = _seeds_from_args(args.get("files"), args.get("entities"))
                budget = min(args.get("budget_chars", 6000), _LISTING_BUDGET_MAX)
                text, ctx, report = _build_query_decisions(
                    store, reader, seeds, budget, frozenset()
                )
            case _:

                def note_structure_cut() -> None:
                    nonlocal structure_cut
                    structure_cut = True

                report = _CapReport()
                text = _query_structure_impl(
                    store, reader, **args, report=report, on_budget_cut=note_structure_cut
                )
                budget = min(args["budget_chars"], _LISTING_BUDGET_MAX)
        cut = None
        if report.cut:
            cut = f"The response exceeded the {_HARD_CAP:,}-character limit."
        elif ctx is not None and ctx.dropped_for_budget:
            cut = "Some records did not fit the memory budget."
        elif ctx is not None and ctx.degraded:
            cut = "Some records were shortened to fit the memory budget."
        elif structure_cut:
            cut = "The structural map reached its budget."
        return ToolEmulation(text, prepared, budget, cut)

    budget = max(_LISTING_BUDGET_MIN, min(_LISTING_BUDGET_MAX, args.get("budget_chars", 24000)))
    local_reader = reader if borrowed_from is None else None
    builder_cut: str | None = None

    def note_listing_cut(reason: str) -> None:
        nonlocal builder_cut
        builder_cut = reason

    match name:
        case "retrieve_decisions":
            text, _ = _decision_listing_result(
                store,
                reader if decision_files else None,
                borrowed_from=borrowed_from if decision_files else None,
                on_cut=note_listing_cut,
                **args,
            )
        case "drill_down":
            if sync:
                _prepare_drill_down(store, reader)
            limit = max(1, min(_LISTING_LIMIT_MAX, args.get("limit", 25)))
            result, _, _ = _build_drill_down(store, reader, args["domain_slug"], limit, budget)
            text = _dump(result)
        case "find_entity":
            text = _find_entity_listing(store, **args, load_reader=lambda: reader)
        case "get_entity_history":
            text = _entity_history_listing(store, **args)
        case "list_domains":
            text = _domain_listing(store, **args, on_cut=note_listing_cut)
        case "list_domain_candidates":
            text = _build_domain_candidates(store, local_reader, **args)
        case "list_facts":
            fact_reader = local_reader if _listing_texts(args.get("files")) else None
            text = _fact_listing(store, fact_reader, **args, on_cut=note_listing_cut)
        case "list_proposed":
            text = _build_list_proposed(store, **args)
            cut = text.partition("\n")[0] if text.startswith("Pending: ") else None
            return ToolEmulation(text, prepared, budget, cut)
        case "verify_store":
            text = _verify_listing(store, **args, on_cut=note_listing_cut)
        case _:
            raise ValueError(f"Unknown read tool: {name}")

    result = json.loads(text)
    hint = result.get("hint") or result.get("note")
    cut = (
        hint
        if (
            result.get("omitted")
            or result.get("omitted_fact_ids")
            or result.get("omitted_fact_ids_unlisted")
            or result.get("unresolved_omitted")
            or result.get("id_lookup_omitted")
            or result.get("truncated")
            or (name == "find_entity" and result.get("candidates_omitted"))
            or (name == "find_entity" and "clipped" in (hint or ""))
            or (name == "drill_down" and result.get("found") and result.get("hint"))
        )
        else None
    )
    return ToolEmulation(text, prepared, budget, cut or builder_cut)


def _anchor_leaf_summary(store: Store, name: str, file_path: str | None) -> dict | None:
    """``{"entity_id", "canonical_name", "tier": 2}`` for the Tier-2 leaf entity an anchor
    was just resolved/orphan-bound to — looked up post-write via ``resolve_descriptor`` (the
    same identity rule both ``resolve_and_bind`` and ``_bind_orphaned`` key their entity
    lookup on, INCLUDING path-less adoption), matching ``_entity_summaries``'s per-binding
    shape (``add_decision``/``add_fact``'s own vocabulary). ``None`` only if the entity
    somehow isn't findable right after being upserted (defensive; not expected in practice).

    Plain ``find_entity`` here would report ``None`` for every path-less anchor the write
    just adopted onto a carrier — the read/write split this whole change exists to close."""
    entity = store.resolve_descriptor(name, file_path)
    if entity is None:
        return None
    return {"entity_id": entity.entity_id, "canonical_name": entity.canonical_name, "tier": 2}


def _add_anchors_impl(
    store: Store,
    reader,
    record_id: str,
    anchors: list[dict],
) -> dict:
    """Testable core for add_anchors (design/superpowers/specs/
    2026-07-11-ci-integrity-design.md ruling 3): append bindings to an EXISTING decision
    or fact — generalizes ``_bind_fact_anchors``'s resolve-or-orphan ladder to either record kind.

    Routing: ``store.get_decision(record_id)``, else ``store.get_fact(record_id)``, else
    an error dict — never a raised exception, never a guess at which kind an id belongs
    to. Anchors are validated up front via ``_validate_anchors``, before any
    binding is written — the same atomic-batch guarantee ``add_decision``/``add_fact``
    give: either every anchor in the call is legal and all of them bind, or nothing does.

    This is a BINDINGS-ONLY write: only ``bindings/<record_id>.json`` (and any newly
    minted ``entities/<id>.json``) changes — the decision/fact's own record file is never
    touched, so this stays legal under verify's transition rules (a record's content
    fields are otherwise immutable outside real status/``valid_to`` transitions).

    Per anchor: resolved against the graph via ``resolve_and_bind`` when ``reader`` is
    present (same ladder every other anchoring tool here uses). An ambiguous name is
    reported and can get a degraded leaf under the shared-community rule. A resolved
    name lands a live Tier-2 leaf (+ Tier-1 domain/community). With no reader, or a name
    that resolves to nothing, the anchor binds an orphaned Tier-2 leaf via
    ``_bind_orphaned``.
    """
    if store.get_decision(record_id) is None and store.get_fact(record_id) is None:
        return {"error": "unknown record"}
    # A bindings file the last reload left out (a merge conflict, say) cannot be written to:
    # ``add_binding`` refuses. Say so BEFORE resolving the anchors, whose entities are minted
    # and committed one mutation at a time and would stay behind as orphans.
    # see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md D5
    if store.is_skipped("bindings", record_id):
        raise ValueError(store.skipped_refusal("bindings", record_id))
    _validate_anchors(anchors)
    anchors = _anchor_dicts(anchors or [], reader, store)

    bound: list[dict] = []
    orphaned: list[dict] = []
    ambiguous: list[dict] = []
    for raw in anchors or []:
        name = raw.get("name")
        if not name:
            continue
        file_path = raw.get("file_path")
        relation = raw.get("relation")
        ref = Descriptor(name=name, file_path=file_path)
        if reader is not None:
            result = resolve_and_bind(record_id, ref, reader, store, relation=relation)
            if result.status == "ambiguous":
                ambiguous.append(
                    {"name": name, "reason": "ambiguous", "candidates": result.candidates[:5]}
                )
                continue
            summary = _anchor_leaf_summary(store, name, file_path)
            if summary is not None:
                (bound if result.status == "resolved" else orphaned).append(summary)
        else:
            _bind_orphaned(record_id, ref, store, relation=relation)
            summary = _anchor_leaf_summary(store, name, file_path)
            if summary is not None:
                orphaned.append(summary)

    return _with_commit_hint(
        store,
        {"record_id": record_id, "bound": bound, "orphaned": orphaned, "ambiguous": ambiguous},
    )


@mcp.tool(annotations=_LOCAL_WRITE)
@safe_write
def add_anchors(record_id: str, anchors: list[dict]) -> dict:
    """Append bindings to an EXISTING decision or fact — in-place re-anchoring for the
    triage flow (design/superpowers/specs/2026-07-11-ci-integrity-design.md ruling 3).

    Use this when triage (after ``sync_anchors``) finds "code moved, decision still
    valid": it heals an orphaned/stale anchor in place instead of forcing a
    content-free ``supersede_decision``/``supersede_fact`` — which would pollute history
    with a successor that says nothing new. Reach for supersede instead when the CONTENT
    actually changed (the choice/rejected/consequences text), not just where the code
    that decision is about now lives.

    ``anchors`` is the same ``{"name", "file_path"?, "relation"?}`` ref shape every other
    anchoring tool here takes. This is BINDINGS-ONLY: the decision/fact's own record file
    is never rewritten — only its bindings (and any newly minted entity) — so append-only
    history and verify's transition rules stay intact.

    Routing tries ``record_id`` as a decision, then as a fact; an id that resolves to
    neither writes nothing and returns ``{"error": "unknown record"}`` (never a
    guess). A record whose bindings file the store could not read (it is left out of the
    index until restored or fixed) is refused before any entity is minted. MCP omits raw
    file names and causes; use ``sidegraph-doctor`` to identify the binding file to repair.
    Anchors are validated before anything is written — an invalid ``relation``, a
    non-string ``name``/``file_path``, or a list with no named anchor raises, same as
    ``add_decision``/``add_fact``.

    Returns ``{"record_id", "bound": [...], "orphaned": [...], "ambiguous": [...]}`` —
    ``bound``/``orphaned`` entries are ``{"entity_id", "canonical_name", "tier": 2}``
    entity summaries (same shape ``add_decision``/``add_fact`` return per binding):
    ``bound`` for anchors that resolved to exactly one live graph node, ``orphaned`` for
    anchors bound with no graph present or that resolved to nothing (never dropped either
    way). ``ambiguous`` is ``{"name", "reason": "ambiguous", "candidates"}`` (capped at 5)
    for anchor names that matched more than one graph node. These anchors create no live
    Tier-2 leaf and get the same feedback as ``add_decision``'s ``anchors_skipped``.
    """
    return _add_anchors_impl(_get_store(), _load_reader(), record_id, anchors)


# Capture registration-time identities: rebinding a familiar name is not a read exemption.
_REGISTERED_CALLABLES = {
    name: globals()[name] for name in _READ_TOOLS | _LAZY_READ_TOOLS | _WRITE_TOOLS
}


def main(*, prepare: Callable[[FastMCP], None] | None = None) -> None:
    """Host-neutral entry point (``python -m sidegraph.server``).

    The ``sidegraph-mcp`` console script is ``sidegraph.host.mcp_entry:main``, which calls this
    with a ``prepare`` that installs the session-binding middleware; run bare, no host
    identity is known (session ids on writes stay null, journal rows say ``unattributed``).
    ``prepare(mcp)`` is the one registration point and names no host.
    see design/superpowers/specs/2026-10-11-session-attribution-design.md (D2)

    ``-h``/``--help`` prints the usage and exits before the server starts; the transport's
    stdin loop would otherwise wait on it. Other arguments are still ignored.
    """
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        sys.stdout.write(
            "usage: sidegraph-mcp [-h] [--repo-root]\n"
            "The Sidegraph decision MCP server, speaking MCP over stdio. An MCP client\n"
            "starts it, not you. Configuration is by environment variable; see\n"
            "docs/reference/configuration.md.\n"
            "--repo-root  start in the project root: on Claude Code, use $CLAUDE_PROJECT_DIR\n"
            "             if it is an absolute path to an existing directory. Otherwise use\n"
            "             the git top-level.\n"
            "             The plugin manifests pass it; other launches keep their directory.\n"
        )
        raise SystemExit(0)
    if prepare is not None:
        prepare(mcp)
    mcp.run()


if __name__ == "__main__":
    main()
