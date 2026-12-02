"""CLI entry points: init (Stage 2 bootstrap), ratify (Stage 5), sync (Stage 6),
import (semantic-docs-layer wave, S2), domains (mind-model layer, M3), compact (git-native
store wave, N5), verify (CI-integrity wave, snapshot layer).

``sidegraph-init`` bootstraps ``.sidegraph/`` in a target repo and prints ready-to-paste
wiring. ``sidegraph-ratify`` lists proposed decisions AND facts human-readably (a
decision's still-proposed supporting facts nest under it; standalone facts get their own
section); ``--accept``/``--drop``/``--all`` apply the gestures to decision, fact, or domain
ids alike. Non-interactive flags keep it scriptable; drop is append-only (sets valid_to +
rejected, never deletes). ``sidegraph-sync`` re-anchors the store after a
Graphify rebuild; ``--json`` prints the report as one JSON object (``sync.report_as_dict``
-- the same shape the ``sync_anchors`` MCP tool returns) and ``--check`` exits 2 when
``sync.report_has_findings`` flags an error outcome, a stale decision, a slug conflict, or a
domain-refresh failure -- orphaned/ambiguous outcomes stay informational, a live-experiment
refinement (design/superpowers/specs/2026-07-11-ci-live-findings-design.md ruling 1: a
legitimate rename+heal must not red-flag forever). ``sidegraph-import`` bootstraps decisions
from rationale nodes (code AST + LLM docs) via ``importer.import_rationales``, or (with
``--docs``) from decision-shaped markdown via ``doc_import.import_docs``.
``sidegraph-domains`` authors Domain proposals: ``bootstrap`` (from graph communities, via
``domains.bootstrap_domains``) and ``add`` (manual, mirrors the ``add_domain`` MCP tool).
``sidegraph-compact`` packs terminal-status decisions/
domains into an immutable ``archive/`` segment via ``Store.compact`` — explicit, human-run
maintenance; never called by sync/retrieval/ratify. ``sidegraph-verify`` lints the store's
canonical files against the write-path invariants ``store.py`` enforces at write time
(``verify.verify_snapshot`` — pure read, no ``Store()``; see design/superpowers/specs/
2026-07-11-ci-integrity-design.md ruling 2); ``--json`` prints ``{"clean", "violations"}``,
exit 0 clean / 1 operational error (unreadable store dir) / 2 violations found. ``--against
<git-ref>`` additionally runs the transition layer (``verify.verify_against`` — git plumbing
via subprocess, classifying every store file changed vs ``<git-ref>`` against the store's OWN
write rules; the always-on snapshot layer still runs too, so violations from both layers are
reported together under the same exit contract) — an unresolvable ref or a store dir outside
any git repo is also an operational error (exit 1), never a violation. All return
non-zero on hard failures so CI can script them — see docs/guides/capturing-decisions.md
(ratify), docs/reference/cli.md#sidegraph-import (import),
docs/reference/cli.md#importing-decision-shaped-markdown---docs (--docs),
docs/concepts/mind-model.md (domains),
docs/reference/cli.md#sidegraph-compact (compact), and
docs/reference/cli.md#sidegraph-verify (verify).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import sqlite3
import sys
import tempfile
import webbrowser
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from . import __version__, domain_snapshot, githooks, gitio, maintenance_clock
from .capture import (
    RatifyPolicy,
    format_domain_proposal,
    format_evidence_line,
    format_fact_proposal,
    format_proposal,
    parse_ratify_policy,
    redact,
)
from .config import (
    DEFAULT_GRAPH,
    DEFAULT_STORE_DIR,
    StoreLocation,
    _store_project_root,
    borrowed_graph_candidate,
    default_graph_path,
    graph_path_for_store,
    path_exists,
    path_is_file,
    path_state,
    resolve_store_path,
)
from .doc_import import (
    _MIN_SECTION_LIMIT,
    _SECTION_LIMIT,
    _glob_repo_root_info,
    import_docs,
)
from .doctor import (
    CHECK_EXEMPT_CODES,
    CODE_DRIFT,
    curate,
    drift_first_seen,
    open_curation_index,
    ratification_info_lines,
    spelling_twin_lines,
)
from .domains import DEFAULT_CANDIDATE_LIMIT, bootstrap_domains, collect_domain_candidates
from .engine.reader import GraphBuildError, GraphifyReader, build_graph_at_head
from .host.claude_settings import (
    RATIFY_POLICY_DEFAULT,
    RATIFY_POLICY_ENV_VAR,
    SETTINGS_RELATIVE_PATH,
    RatifyPolicySettingsResult,
    current_ratify_policy,
    ensure_ratify_policy_setting,
    repo_root_for_settings,
)
from .host.hook_log import read_runs as read_hook_runs
from .host.transcripts import cited_back as read_cited_back
from .importer import import_rationales
from .input_limits import InputLimitError
from .integrity import binding_statuses_computed
from .maintenance import MaintenanceReport, render_report
from .okf import build_bundle, write_bundle
from .profiles import PROFILES, get_profile
from .retrieval import TOC_CACHE_KEY, build_toc, proposal_surfaces
from .schema import Decision, DecisionKind, DecisionStatus, Domain, DomainStatus, Fact, Provenance
from .search_ignore import SearchIgnoreResult, ensure_search_ignore, store_pattern
from .stats.model import UnreadableRecordError, build_report
from .stats.render import render_json, render_text
from .store import (
    VOLATILE_STALE_KEY,
    Store,
    StoreBusyError,
    settled_after_failure,
    settled_ratify_result,
)
from .store_format import has_shard_files
from .store_layout import (
    ARCHIVE_SUBDIR,
    CANONICAL_SUBDIRS,
    FORMAT_MARKER_NAME,
    GITIGNORE_NAME,
    LEGACY_SUBDIRS,
    SHARDS_SUBDIR,
    STAMPING_MARKER_NAME,
    StoreLinkRefused,
    StoreRequirementError,
    check_store_requirement,
    index_stamp_note,
    is_release_version,
    open_would_write,
    refuse_outside_store_link,
    require_listable_record_dirs,
    requirement_met,
    snapshot_signature,
    store_has_any_records,
    store_marker,
    store_requirement,
    symlinked_internals,
)
from .sync import (
    SNAPSHOT_CHANGED,
    _current_head,
    activate_accepted_domain,
    ensure_domain_membership,
    report_as_dict,
    report_has_findings,
    sync,
    take_snapshot,
)
from .validation_errors import format_validation_error
from .verify import (
    SYMLINK_STOP_NOTE,
    Violation,
    find_store_project_repo,
    verify_against,
    verify_snapshot,
)
from .viz.model import build_graph
from .viz.render import to_html, to_json

# Above this count, a non-dry `sidegraph-domains bootstrap` run nags on stderr to
# reconsider --min-members/--limit rather than blindly ratifying everything — a big
# unfiltered batch is exactly the case where selective ratification matters most.
_BOOTSTRAP_LARGE_RUN_THRESHOLD = 50

# Shared ``--db`` help text (design §5): every subcommand below resolves the same way —
# through ``config.resolve_store_path`` — so they all document the same precedence.
# ``SIDEGRAPH_DIR`` is the primary knob; ``SIDEGRAPH_DB`` is kept for back-compat (a
# one-line deprecation notice prints to stderr the first time it's actually used).
_DB_HELP = (
    "store directory (default: $SIDEGRAPH_DIR if set, else existing "
    f"'{DEFAULT_STORE_DIR}/' if present, else '{DEFAULT_STORE_DIR}'; $SIDEGRAPH_DB is "
    "honored for back-compat, deprecated)"
)

# ``sidegraph-stats`` cannot use the shared text: it reads ``<dir>/index.db`` and never opens a
# ``Store``. Handed a legacy ``*.db`` file it exits 1 looking for ``<file>/index.db``, so its
# help says what it does instead of what the others do.
_INSPECT_DB_HELP = (
    "store directory (default: $SIDEGRAPH_DIR if set, else existing "
    f"'{DEFAULT_STORE_DIR}/' if present, else '{DEFAULT_STORE_DIR}'; $SIDEGRAPH_DB is "
    "honored for back-compat, deprecated). This command never opens the store, so a legacy "
    "*.db file path is not a store here"
)

_STATS_DB_HELP = (
    "store directory (default: $SIDEGRAPH_DIR if set, else existing "
    f"'{DEFAULT_STORE_DIR}/' if present, else '{DEFAULT_STORE_DIR}'; $SIDEGRAPH_DB is "
    "honored for back-compat, deprecated). This command only reads <directory>/index.db and "
    "never opens the store, so a legacy *.db file path is not a store here"
)


def _looks_already_initialized(path: Path) -> bool:
    """True iff ``path`` already names a real store: an existing legacy single-file store
    (a plain file, which ``Store`` refuses), a directory that already carries the canonical
    layout (its ``format`` marker exists — see ``store.Store._ensure_format_marker``), or a
    directory holding a legacy ``decisions.db`` (which ``Store`` also refuses). That last case
    is real, pre-existing data, so ``init_main`` must not report "created store" for it. A
    bare ``path.exists()`` used to false-positive on any pre-existing-but-empty directory
    too, reporting "already initialized" for a directory ``sidegraph-init`` was about to
    populate for the first time."""
    if path_is_file(path):
        return True
    if path_exists(path / "format"):
        return True
    return path_is_file(path / "decisions.db")


def _is_empty_store_for_init(path: Path) -> bool:
    """A format-valid scaffold has no authored content; classify before opening it.

    Inspect raw entries, never parsed records: malformed or retired data still counts.
    Empty directory trees alone do not count. A listing failure is conservatively not
    empty. Legacy data always remains existing.
    This is init wording only; other commands still recognize a valid empty store.
    """
    if (
        path_is_file(path)
        or path_is_file(path / "decisions.db")
        or not path_exists(path / FORMAT_MARKER_NAME)
    ):
        return False
    pending = [
        path / name for name in (*CANONICAL_SUBDIRS, *LEGACY_SUBDIRS, ARCHIVE_SUBDIR, SHARDS_SUBDIR)
    ]
    while pending:
        directory = pending.pop()
        try:
            if directory.is_symlink():
                return False
            with os.scandir(directory) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        return False
                    pending.append(Path(entry.path))
        except FileNotFoundError:
            continue
        except OSError:
            return False
    return True


def _report_ratify_policy_write(
    rel_settings: str, result: RatifyPolicySettingsResult, value: str
) -> None:
    """Print the outcome of one `ensure_ratify_policy_setting` call for `init_main` --
    shared by the interactive-answer path and the `--ratify-policy` flag path, both of
    which already know `value` (whatever they decided to write) before calling this."""
    if result.outcome == "written":
        print(f"wrote {rel_settings}: env.{RATIFY_POLICY_ENV_VAR}={value}")
        # The MCP server reads the policy once, from the environment it started with; a
        # server already running keeps proposing under the old value.
        print(
            "  restart your Claude Code session so the Sidegraph MCP server picks it up: "
            "a running server keeps the environment it started with"
        )
        if value != "manual":
            # Other hosts do not read `.claude/settings.json` themselves: sidegraph-mcp
            # applies a committed value there only when it tightens the environment's policy.
            print(
                "  Claude Code applies this value; other hosts honour a committed value only "
                f"when it is stricter than their own {RATIFY_POLICY_ENV_VAR}"
            )
    elif result.outcome == "already_set":
        print(
            f"{rel_settings} already sets "
            f"{RATIFY_POLICY_ENV_VAR}={result.existing_value}. Left unchanged."
        )
    else:
        print(_skip_message(result, rel_settings, value))


def _skip_message(result: RatifyPolicySettingsResult, rel_settings: str, value: str) -> str:
    """The line for a `skipped` settings outcome, worded per `skip_reason`, always ending
    with the `env` entry the person adds by hand."""
    manual = f'add this yourself: "env": {{"{RATIFY_POLICY_ENV_VAR}": "{value}"}}'
    if result.skip_reason == "symlink":
        return f"{rel_settings} (or .claude/) is a symlink. Left untouched, {manual}"
    if result.skip_reason == "write_failed":
        return f"{rel_settings} could not be written. Left untouched, {manual}"
    return f"{rel_settings} exists but isn't valid JSON/an object. Left untouched, {manual}"


def _ask_ratify_policy_interactively(rel_settings: str) -> str:
    """Ask once, interactively, whether this project should auto-ratify low-risk records
    -- the owner-specified alternative to a silent write (whitepaper claim C-075: the
    self-certification risk of an automatic policy is unmeasured, so it must not become a
    project's setting without a person answering for it).

    A bare Enter or a recognized "yes" returns ``RATIFY_POLICY_DEFAULT`` ("auto-low-risk");
    a recognized "no" returns "manual" -- both are answers the caller then writes into
    ``rel_settings`` explicitly, so the project's choice is committed either way. An
    unrecognized answer re-asks once with a short reminder; a second unrecognized answer
    (or an EOF, e.g. stdin closing mid-prompt) falls back to the default without asking a
    third time -- a settings prompt must never be able to hang or fail init.
    """
    print(
        "Auto-ratify low-risk records? Lessons, gotchas, and standalone facts are accepted "
        "the moment they're written, as long as they anchor to real code. Architecture "
        "decisions, constraints, and domains still wait for a person either way. The "
        f"answer is stored in {rel_settings}, committed with the project, and changeable "
        "later."
    )
    prompts = ["Enable it? [Y/n] ", "Please answer y or n. Enable it? [Y/n] "]
    for prompt in prompts:
        try:
            raw = input(prompt)
        except EOFError:
            break
        normalized = raw.strip().lower()
        if normalized in ("", "y", "yes"):
            return RATIFY_POLICY_DEFAULT
        if normalized in ("n", "no"):
            return "manual"
    return RATIFY_POLICY_DEFAULT


_GRAPH_REFRESH_QUESTION = (
    "Keep the code graph fresh? A git hook rebuilds graphify-out/graph.json in the\n"
    "background after each commit, merge and branch switch, in the main checkout only\n"
    "(linked worktrees read its graph). It adds a marked block to post-commit, post-merge\n"
    "and post-checkout and never replaces an existing hook; `sidegraph-init --remove-hooks`\n"
    "takes it out."
)
_GRAPH_REFRESH_NON_INTERACTIVE = (
    "non-interactive: no git hook installed. To keep the code graph fresh, run "
    "`sidegraph-init --hooks` (or `--no-hooks` to stop the reminder)."
)
_GRAPHIFY_HOOK_NOTE = (
    "Graphify's own hook is also installed: it rebuilds in linked worktrees too, and in the "
    "main checkout both hooks rebuild on every commit (Graphify's lock serialises them). "
    "Remove it with `graphify hook uninstall` if you use worktrees."
)


def _ask_install_graph_refresh_hook() -> bool:
    """Ask once, interactively, whether to install the graph refresh git hook: the question
    follows ``_ask_ratify_policy_interactively``. An empty answer, ``y`` or ``yes`` is a yes,
    ``n`` or ``no`` a no, and two unrecognised answers (or an EOF) take the default, yes: a hook
    prompt must never be able to hang or fail init.
    see design/superpowers/specs/2026-10-02-graph-refresh-hook-design.md (D1)"""
    print(_GRAPH_REFRESH_QUESTION)
    for prompt in ("Install it? [Y/n] ", "Please answer y or n. Install it? [Y/n] "):
        try:
            raw = input(prompt)
        except EOFError:
            break
        normalized = raw.strip().lower()
        if normalized in ("", "y", "yes"):
            return True
        if normalized in ("n", "no"):
            return False
    return True


def _report_graph_refresh_install(info: githooks.RepoInfo, report: githooks.InstallReport) -> None:
    """Print what ``githooks.install`` did: the hooks that now hold the block, the manual line
    for each hook that was refused, the damaged-markers line, and Graphify's own hook (D6)."""
    if report.hooks_path_set:
        print(
            f"graph refresh hook: core.hooksPath is set ({info.hooks_dir}), so no hook file was "
            f"written there; a hooks manager owns that directory. The helper is installed at "
            f"{info.helper}. Add one line to each hook in {info.hooks_dir}:"
        )
        for hook in githooks.HOOKS:
            print(githooks.manual_line(hook))
    else:
        done = [r.hook for r in report.hooks if r.action not in ("refused", "damaged")]
        if len(done) == len(githooks.HOOKS):
            print(f"graph refresh hook: installed ({', '.join(done)})")
        elif done:
            print(f"graph refresh hook: installed ({', '.join(done)}); see below for the others")
        else:
            print("graph refresh hook: the helper is installed, but no hook file was changed")
        for result in report.hooks:
            if result.action == "refused":
                print(
                    f"{result.hook}: left untouched, {result.reason}. Add this line to it by hand:"
                )
                print(githooks.manual_line(result.hook))
            elif result.action == "damaged":
                print(f"{result.hook}: {result.reason}")
    if report.graphify_hook:
        print(_GRAPHIFY_HOOK_NOTE)


def _install_graph_refresh_hook(info: githooks.RepoInfo) -> None:
    """Install or refresh the helper and the blocks, and say what happened. ``OSError`` is the
    caller's."""
    graphify = shutil.which("graphify")
    report = githooks.install(info, graphify=os.path.abspath(graphify) if graphify else None)
    _report_graph_refresh_install(info, report)


def _declined_message(choice: githooks.Choice) -> str:
    """The line for a recorded decline: where it was read from, and the way back."""
    where = (
        "earlier (git config sidegraph.graphRefresh false)"
        if choice.scope in ("local", "worktree", "command")
        else f"in your {choice.scope} git config"
    )
    return f"graph refresh hook: declined {where}; install it with `sidegraph-init --hooks`"


def _hook_graph_problem(
    info: githooks.RepoInfo, db: str, graph_path: Path, *, graph_typed: bool
) -> str | None:
    """Why the hook could never rebuild this store's graph, or ``None`` when it can: the helper
    rebuilds ``<main checkout>/graphify-out/graph.json`` and nothing else. A linked worktree with
    no graph of its own reads that one (borrowing), which is fine; a typed ``--graph``, a store in
    a subdirectory, a worktree with its own graph and a repository with no main checkout are not.
    see design/superpowers/specs/2026-10-02-graph-refresh-hook-design.md (D5, D7)"""
    target = githooks.rebuild_target(info, db)
    if target is None:
        return (
            "no main checkout: the hook rebuilds the graph only in a main checkout, and this "
            "repository has only linked worktrees"
        )
    candidates = [graph_path]
    if not graph_typed:
        borrowed = borrowed_graph_candidate(db)
        if borrowed is not None:
            candidates.append(borrowed)
    try:
        if any(path.resolve() == target.resolve() for path in candidates):
            return None
    except (OSError, RuntimeError):
        pass
    return f"the hook rebuilds {target}; this store reads {graph_path}"


def _refresh_outdated_helper(info: githooks.RepoInfo) -> bool:
    """Rewrite a helper in use with the old directory lock or a Graphify run without
    ``GRAPHIFY_NO_AUTO_REFRESH=1``; ``True`` when it did. The helper is per repository, so this
    holds whatever graph the store reads; the recorded choice and the hook files are not touched.
    see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D7)"""
    old_lock = githooks.helper_uses_directory_lock(info)
    if (
        githooks.helper_is_current(info) is not False and not old_lock
    ) or not githooks.helper_in_use(info):
        return False
    graphify = shutil.which("graphify")
    try:
        githooks.install_helper(info, graphify=os.path.abspath(graphify) if graphify else None)
    except OSError as e:
        print(f"graph refresh hook: could not refresh the helper ({e})")
        return False
    if old_lock:
        print("graph refresh hook: refreshed the helper, which used directory-based locking")
    else:
        print(
            "graph refresh hook: refreshed the helper, which ran Graphify without "
            f"{githooks.GRAPH_REBUILD_ENV}"
        )
    return True


def _graph_refresh_hook(
    project: Path,
    *,
    db: str,
    graph_path: Path,
    graph_typed: bool,
    install: bool,
    decline: bool,
) -> bool:
    """The graph refresh hook step of ``init_main``: the flags, or the question. The repository
    is the store's project, not the shell's cwd. ``False`` only when an install the person asked
    for (``--hooks``, or a yes) could not be written.
    see design/superpowers/specs/2026-10-02-graph-refresh-hook-design.md (D1)"""
    info = githooks.repo_info(project)
    if info is None:
        print("graph refresh hook: skipped (not a git repository)")
        return True
    refreshed = False if install else _refresh_outdated_helper(info)
    if decline:
        if not githooks.record_choice(project, declined=True):
            print("graph refresh hook: could not record the choice in the git config")
            return True
        status = githooks.status(info)
        if status.installed or status.wired:
            print(
                "graph refresh hook: recorded git config sidegraph.graphRefresh=false, which "
                "stops the session-start reminder. The hook stays installed and keeps "
                "rebuilding the graph; remove it with `sidegraph-init --remove-hooks`."
            )
        else:
            print(
                "graph refresh hook: not installed; recorded git config "
                "sidegraph.graphRefresh=false in this repository. Install it with "
                "`sidegraph-init --hooks`."
            )
        return True
    problem = _hook_graph_problem(info, db, graph_path, graph_typed=graph_typed)
    if problem is not None:
        print(f"graph refresh hook: skipped ({problem})")
        return True
    try:
        if install:
            _install_graph_refresh_hook(info)
            githooks.record_choice(project, declined=False)
            choice = githooks.read_choice(project)
            if choice is not None and choice.declined:
                print(
                    f"note: sidegraph.graphRefresh is still false in your {choice.scope} git "
                    "config, so the session-start reminder stays off; unset it there to bring "
                    "the reminder back."
                )
            return True
        status = githooks.status(info)
        if status.installed:
            _install_graph_refresh_hook(info)
            return True
        if status.wired:  # every hook calls the helper, some by hand: nothing to ask or write
            if refreshed:  # already rewritten, and said so, above
                print(
                    f"graph refresh hook: already wired ({', '.join(githooks.HOOKS)} call the "
                    "helper)"
                )
                return True
            graphify = shutil.which("graphify")
            githooks.install_helper(info, graphify=os.path.abspath(graphify) if graphify else None)
            print(
                f"graph refresh hook: already wired ({', '.join(githooks.HOOKS)} call the "
                "helper); the helper was refreshed"
            )
            return True
        choice = githooks.read_choice(project)
        if choice is not None and choice.declined:
            print(_declined_message(choice))
            return True
        if info.hooks_path_set:
            _install_graph_refresh_hook(info)
            return True
        if sys.stdin.isatty():
            if _ask_install_graph_refresh_hook():
                _install_graph_refresh_hook(info)
                githooks.record_choice(project, declined=False)
            else:
                githooks.record_choice(project, declined=True)
                print(
                    "graph refresh hook: declined; recorded git config "
                    "sidegraph.graphRefresh=false in this repository. Install it later with "
                    "`sidegraph-init --hooks`."
                )
            return True
    except OSError as e:
        print(f"graph refresh hook: could not write ({e})", file=sys.stderr)
        return False
    print(_GRAPH_REFRESH_NON_INTERACTIVE)
    return True


def _remove_graph_refresh_hook(project: Path) -> int:
    """``--remove-hooks``: take Sidegraph's blocks and helper out, clear the recorded choice, say
    what changed, and return the exit code: ``1`` when it cannot write, or when a hook (a symlink,
    damaged markers) was left untouched and may still hold the block. It runs before the store is
    touched: removal must not create ``.sidegraph/`` or ask the settings question.
    see design/superpowers/specs/2026-10-02-graph-refresh-hook-design.md (D3)"""
    info = githooks.repo_info(project)
    if info is None:
        print("graph refresh hook: skipped (not a git repository)")
        return 0
    had_choice = githooks.read_choice(project) is not None
    try:
        report = githooks.remove(info)
    except OSError as e:
        print(f"graph refresh hook: could not remove ({e})", file=sys.stderr)
        return 1
    changed = [r.hook for r in report.hooks if r.action in ("removed", "deleted")]
    if changed:
        print(f"graph refresh hook: removed ({', '.join(changed)})")
    left = [r for r in report.hooks if r.action in ("refused", "damaged")]
    for result in left:
        print(f"{result.hook}: {result.reason}", file=sys.stderr)
    if report.helper_removed:
        print(f"removed the helper {info.helper} and its lock files")
    if had_choice:
        print("cleared git config sidegraph.graphRefresh")
    if not changed and not report.helper_removed and not left:
        print("graph refresh hook: nothing to remove")
    if left:  # a hook was left untouched, so its block may remain: a script must not read success
        names = ", ".join(
            f"{r.hook} ({'damaged markers' if r.action == 'damaged' else 'symlink'})" for r in left
        )
        print(
            "graph refresh hook: removal was partial; Sidegraph's block may remain in "
            f"{names}, left untouched: edit them by hand",
            file=sys.stderr,
        )
        return 1
    return 0


def init_main(argv: list[str] | None = None) -> int:
    """Bootstrap a target repo: create the store, add it to the project-root ``.ignore``
    (unless ``--no-search-ignore``), check for the graph, print wiring.

    Idempotent: safe to re-run on an already-initialized repo (says so, exits 0). The graph
    is optional at init time — a missing ``graph.json`` is reported, not an error, since
    ``sidegraph-init`` typically runs before the first graph build.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-init",
        description="Bootstrap Sidegraph in a repo: create the store and print wiring snippets.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="store directory to create (default: $SIDEGRAPH_DIR if set, else existing "
        f"'{DEFAULT_STORE_DIR}/' if present, else '{DEFAULT_STORE_DIR}' — the recommended "
        "in-repo location; $SIDEGRAPH_DB is honored for back-compat, deprecated)",
    )
    parser.add_argument(
        "--graph",
        default=None,
        help="graphify-out/graph.json path to check for (never created here; read-only input)",
    )
    settings_flags = parser.add_mutually_exclusive_group()
    settings_flags.add_argument(
        "--no-settings",
        action="store_true",
        help=(
            f"skip {SETTINGS_RELATIVE_PATH.as_posix()} entirely: no prompt, no write, "
            "just print the line to add by hand"
        ),
    )
    settings_flags.add_argument(
        "--ratify-policy",
        choices=[p.value for p in RatifyPolicy if p is not RatifyPolicy.LEGACY_ACCEPT],
        default=None,
        help=(
            f"set {RATIFY_POLICY_ENV_VAR} in {SETTINGS_RELATIVE_PATH.as_posix()} to this "
            "value with no prompt (never overwrites an existing value there) -- for a "
            "scripted, non-interactive setup that still wants an explicit answer"
        ),
    )
    hook_flags = parser.add_mutually_exclusive_group()
    hook_flags.add_argument(
        "--hooks",
        action="store_true",
        help=(
            "install or refresh the graph refresh git hook (post-commit, post-merge and "
            "post-checkout, main checkout only) with no question -- for a scripted setup, or "
            "after the person agreed in chat"
        ),
    )
    hook_flags.add_argument(
        "--no-hooks",
        action="store_true",
        help=(
            "install no git hook and record that choice (git config sidegraph.graphRefresh "
            "false), so that the session-start reminder stops"
        ),
    )
    hook_flags.add_argument(
        "--remove-hooks",
        action="store_true",
        help=(
            "remove Sidegraph's blocks from the three hooks and its helper, clear the recorded "
            "choice, print what changed and exit without running the rest of init"
        ),
    )
    parser.add_argument(
        "--no-search-ignore",
        action="store_true",
        help=(
            "do not add the store to the project-root .ignore (recursive rg and editor search "
            "would then return raw store files)"
        ),
    )
    args = parser.parse_args(argv)
    # Resolved AFTER parse_args, and only when --db was actually omitted (review Minor 4):
    # resolve_store_path() can print SIDEGRAPH_DB's one-line deprecation notice as a side
    # effect, which must never fire just from BUILDING the parser -- e.g. on `--help`, or
    # on a run that passes --db explicitly and was never going to consult the env at all.
    if args.db is None:
        args.db = resolve_store_path(warn_on_create=False)

    # The hook goes into the store's own repository, which is not always the shell's.
    project_dir = _store_project_root(args.db)
    if args.remove_hooks:
        # Before the store: removal creates nothing and asks nothing.
        return _remove_graph_refresh_hook(project_dir)

    db_path = Path(args.db)
    try:
        refuse_outside_store_link(db_path)
    except StoreLinkRefused as e:
        print(f"store not writable ({db_path}): {e}", file=sys.stderr)
        return 1
    already_initialized = _looks_already_initialized(db_path)
    empty_store = _is_empty_store_for_init(db_path)
    graph_path = _resolve_cli_graph(args.graph, args.db)
    try:
        # A markerless directory can be a checkout window, even when it has no records.
        creating = not already_initialized and not path_exists(db_path)
        Store(args.db, creating=creating)
    except Exception as e:
        print(f"store not writable ({db_path}): {e}", file=sys.stderr)
        return 1

    if empty_store:
        print(f"empty store: {db_path} exists; complete setup using the guidance below.")
    elif already_initialized:
        print(f"already initialized: {db_path} exists.")
    else:
        print(f"created store: {db_path}")

    if path_exists(graph_path):
        print(f"found graph: {graph_path}")
    else:
        print(
            f"missing graph: {graph_path} — run {githooks.GRAPH_REBUILD}, then `sidegraph-sync`, "
            "to anchor decisions to code (optional; Sidegraph works without it)."
        )
    _graph_hint(args.graph, graph_path)

    _search_ignore_step(args.db, skip=args.no_search_ignore)

    hooks_ok = _graph_refresh_hook(
        project_dir,
        db=args.db,
        graph_path=graph_path,
        graph_typed=args.graph is not None and bool(args.graph.strip()),
        install=args.hooks,
        decline=args.no_hooks,
    )

    rel_settings = SETTINGS_RELATIVE_PATH.as_posix()
    if args.no_settings:
        export_value = RATIFY_POLICY_DEFAULT
        print(
            f"skipped {rel_settings} (--no-settings). Set it yourself: "
            f'"env": {{"{RATIFY_POLICY_ENV_VAR}": "{export_value}"}}'
        )
    elif args.ratify_policy is not None:
        export_value = args.ratify_policy
        _report_ratify_policy_write(
            rel_settings,
            ensure_ratify_policy_setting(repo_root_for_settings(), export_value),
            export_value,
        )
    else:
        state = current_ratify_policy(repo_root_for_settings())
        if state.outcome == "already_set":
            export_value = state.existing_value or RATIFY_POLICY_DEFAULT
            print(
                f"{rel_settings} already sets "
                f"{RATIFY_POLICY_ENV_VAR}={state.existing_value}. Left unchanged."
            )
        elif state.outcome == "skipped":
            export_value = RATIFY_POLICY_DEFAULT
            print(_skip_message(state, rel_settings, export_value))
        elif sys.stdin.isatty():
            export_value = _ask_ratify_policy_interactively(rel_settings)
            _report_ratify_policy_write(
                rel_settings,
                ensure_ratify_policy_setting(repo_root_for_settings(), export_value),
                export_value,
            )
        else:
            # No TTY: CI, a script, an agent-driven session -- nobody is there to answer,
            # so a silent write is exactly the self-certification risk the owner rejected
            # (whitepaper claim C-075). Write nothing, ask nothing, just say how.
            export_value = RATIFY_POLICY_DEFAULT
            print(
                f"non-interactive: leaving {rel_settings} untouched. To auto-ratify "
                f'low-risk records, add "env": {{"{RATIFY_POLICY_ENV_VAR}": '
                f'"{export_value}"}} yourself, or re-run sidegraph-init from a terminal.'
            )
    print(
        f"Codex or another host without {rel_settings}: "
        f"export {RATIFY_POLICY_ENV_VAR}={export_value}"
    )

    print()
    print("Wire up Claude Code — the plugin installs the MCP server and all four hooks")
    print("(SessionStart, Stop, PreToolUse, SubagentStart) automatically:")
    print()
    print("  /plugin marketplace add SantyagoSeaman/sidegraph")
    print("  /plugin install sidegraph@sidegraph")
    print()
    print("Prefer no plugin? Register just the MCP server (writes a repo-committed")
    print(".mcp.json, so teammates get it via git):")
    print()
    print(
        "  claude mcp add sidegraph -s project "
        f"-- uvx --from sidegraph=={__version__} --python 3.13 sidegraph-mcp"
    )
    print()
    print("Hook-by-hook manual setup and Codex CLI wiring: see")
    print("docs/getting-started/claude-code-setup.md and docs/getting-started/codex-setup.md.")
    return 0 if hooks_ok or not args.hooks else 1


def _search_ignore_step(store_path: str, *, skip: bool) -> None:
    """Add the store to the invocation repository's root ``.ignore`` and say what happened.

    The repository root is the shell's (``repo_root_for_settings``, cwd fallback), not the
    store's own project: a store outside it gets no file. A failure here never fails init.
    # see design/superpowers/specs/2026-11-07-root-ignore-for-store-design.md (D1, D2)
    """
    if skip:
        print("skipped .ignore (--no-search-ignore).")
        return
    root = repo_root_for_settings()
    try:
        result = ensure_search_ignore(root, Path(store_path))
    except Exception as e:  # the helper itself never raises; belt and braces for init
        result = SearchIgnoreResult("left_untouched", None, type(e).__name__)
    line = result.line or store_pattern(root, Path(store_path)) or f"{DEFAULT_STORE_DIR}/"
    if result.outcome == "created":
        print(f"wrote .ignore: {line} (recursive search skips the store)")
    elif result.outcome == "appended":
        print(f"added {line} to .ignore")
    elif result.outcome == "already_present":
        print(f".ignore already names {line}. Left unchanged.")
    elif result.outcome == "outside_project":
        print("store is outside the project; no .ignore written.")
    else:
        print(
            f"left .ignore untouched ({result.reason}); to keep recursive search out of the "
            f"store, add the line {line} yourself."
        )


def _route_ratify(store: Store, id_: str, action: str) -> tuple[str, list[Fact]]:
    """Route one id to a decision, a fact, or a domain by lookup (decision first, then
    fact, then domain) and apply ``action`` ("accept" | "drop"); unknown ids get a generic
    error. Mirrors ``server._ratify_one``'s routing — including its ``(result, cascaded)``
    return shape (``cascaded`` is the list of facts that rode a DECISION's verdict in this
    call; always empty for a fact/domain id) — so ``sidegraph-ratify`` covers all three
    kinds without importing ``server.py`` — that used to matter more than it does now:
    server.py's old module-level ``_store = Store(...)`` created a stray store as a side
    effect of merely importing it, but ``server._get_store()`` is a lazy, memoized accessor
    now (see ``config.py``), so that particular hazard is gone. This CLI still avoids the
    import to stay clear of server.py's FastMCP app entirely — a much heavier dependency
    than a script needs — so the seam is kept even though the original hazard no longer
    forces it.
    """
    decision = store.get_decision(id_)
    if decision is not None:
        if decision.status != DecisionStatus.PROPOSED:
            return settled_ratify_result("decision", decision.status.value, action), []
        try:
            if action == "accept":
                _decision, cascaded = store.ratify(id_)
                return "accepted", cascaded
            _decision, cascaded = store.drop(id_)
            return "dropped", cascaded
        except ValueError as e:
            raced = settled_after_failure(store, "decision", id_, action, decision.status.value)
            return raced or f"error: {e}", []
    fact = store.get_fact(id_)
    if fact is not None:
        if fact.status != DecisionStatus.PROPOSED:
            return settled_ratify_result("fact", fact.status.value, action), []
        try:
            if action == "accept":
                store.ratify_fact(id_)
            else:
                store.drop_fact(id_)
            return ("accepted" if action == "accept" else "dropped"), []
        except ValueError as e:
            raced = settled_after_failure(store, "fact", id_, action, fact.status.value)
            return raced or f"error: {e}", []
    domain = store.get_domain(id_)
    if domain is not None:
        if domain.status != DomainStatus.PROPOSED and not (
            action == "drop" and domain.status == DomainStatus.ACCEPTED
        ):
            return settled_ratify_result("domain", domain.status.value, action), []
        result = (
            store.ratify_domains(accept=[id_])
            if action == "accept"
            else store.ratify_domains(drop=[id_])
        )
        if result[id_].startswith("error"):
            raced = settled_after_failure(store, "domain", id_, action, domain.status.value)
            return raced or result[id_], []
        return result[id_], []
    return f"error: unknown id {id_!r} (not a pending decision, fact, or domain)", []


def _nested_fact_ids(store: Store, proposals: list[Decision]) -> set[str]:
    """Ids of still-``PROPOSED`` facts that support one of ``proposals`` -- these ride
    their decision's ratify verdict (cascade) and are rendered nested under that decision
    in the queue, never listed again in the standalone "Facts:" section. Mirrors
    ``server._nested_fact_ids`` (duplicated rather than imported, same rationale as
    ``_route_ratify``'s docstring) — shared here by the bare-run render and ``--all``'s id
    collection so neither double-counts a cascaded fact."""
    return {
        f.id
        for d in proposals
        for f in store.facts_for_decision(d.id)
        if f.status == DecisionStatus.PROPOSED
    }


_NOT_SURFACING = "[not surfacing]"


def _format_proposed_decision_block(store: Store, d: Decision) -> str:
    """``format_proposal(d)`` plus one indented ``  evidence: ...`` line per still-
    ``PROPOSED`` fact supporting it -- mirrors ``server._format_proposed_decision_block``
    (duplicated, same rationale as ``_route_ratify``'s docstring) so the bare-run render
    stays pixel-identical to ``list_proposed``'s."""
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


def _ratified_domain(store: Store, id_: str, result: str) -> bool:
    """True iff ``id_`` was routed to (and actually landed on) a domain — gates the TOC
    cache refresh below to real domain changes only (mirrors ``server._ratified_domain``;
    duplicated rather than imported so this CLI stays clear of ``server.py``'s module-level
    store, same rationale as ``_route_ratify``'s docstring)."""
    if result.startswith(("error", "already")):
        return False
    return store.get_decision(id_) is None and store.get_domain(id_) is not None


def _resolve_cli_graph(args_graph: str | None, store_path: str | Path) -> Path:
    """The graph a command reads, as an absolute path. One rule for every command that takes a
    store and a ``--graph`` (init, ratify, sync, import in both modes, domains bootstrap,
    doctor, stats); see design/superpowers/specs/2026-09-29-cli-graph-and-store-paths-design.md D1.

    - ``--graph`` typed: a relative value is the shell's, resolved against the cwd where the
      user typed it; an absolute value is used as given. An empty or whitespace-only value
      counts as absent, like an empty env.
    - ``--graph`` absent: ``$SIDEGRAPH_GRAPH`` (an empty value counts as unset) or
      ``graphify-out/graph.json``, and a relative value belongs to the STORE's project
      (:func:`sidegraph.config.graph_path_for_store`), so ``--db A/.sidegraph`` run from B
      never pairs A's records with B's graph."""
    if args_graph is not None and args_graph.strip():
        typed = Path(args_graph)
        return typed if typed.is_absolute() else Path(os.path.abspath(typed))
    return default_graph_path(store_path)


def _graph_hint(args_graph: str | None, graph: Path) -> None:
    """Say which graph was used when the default or env value left a choice (D2). Silent when
    ``--graph`` was typed. Called by every command that reads a graph through
    :func:`_resolve_cli_graph`, init included (after its found/missing line). ``graph`` is the
    resolved path.

    - The store-anchored file is missing but the same relative value exists beside the shell:
      the copy-and-sync setup. One stderr hint names the flag that uses it.
    - Both exist and are different files: a note that the store's project won."""
    if args_graph is not None and args_graph.strip():
        return
    env_value = os.environ.get("SIDEGRAPH_GRAPH")
    value = env_value or DEFAULT_GRAPH
    if Path(value).is_absolute():
        return
    try:
        here = Path(os.path.abspath(value))  # getcwd() raises when the cwd is unreadable
        if not here.is_file():
            return
    except OSError:  # an unreadable directory: the hint cannot tell, so it stays silent
        return
    state = path_state(graph)
    if state == "unknown":  # unreadable, not missing: advising another graph would mispair records
        return
    graph_present = state == "present" and path_is_file(graph)
    if not graph_present:
        tail = " (or set SIDEGRAPH_GRAPH to an absolute path)" if env_value else ""
        print(
            f"sidegraph: no graph at {graph}; {here} exists — pass --graph {here} to use it "
            f"with this store{tail}",
            file=sys.stderr,
        )
    else:
        try:
            same = here.samefile(graph)
        except OSError:  # a graph vanished between the checks: the hint is best-effort
            return
        if not same:
            print(
                f"sidegraph: using {graph} (the store's project); {here} also exists",
                file=sys.stderr,
            )


def _ratify_reader(graph_path: str, db_path: str | Path):
    """A best-effort reader for ratify's immediate membership resolve (CLI/MCP parity,
    v0.2-scope). ``None`` when there is no readable graph — ratify must still work in a
    checkout that has never been built, exactly as it did before this existed, so every
    failure here degrades to the pre-existing "schedule the heal" branch rather than
    failing the accept.

    A RELATIVE ``graph_path`` is resolved against the STORE's own project root (see
    :func:`sidegraph.config.graph_path_for_store`); ``ratify_main`` passes it the
    already-resolved path from :func:`_resolve_cli_graph`, so a typed relative ``--graph``
    never reaches this branch. Pinned by
    ``test_cli_ratify_ignores_a_graph_belonging_to_another_project``, which builds its own
    graph in a foreign directory and chdirs there — the pre-existing
    ``test_cli_ratify_of_an_accepted_domain_schedules_a_heal`` also catches it, but only
    when a gitignored ``graphify-out/graph.json`` happens to exist in the checkout, so it
    is not a guard CI can rely on (review finding 5)."""
    path = graph_path_for_store(graph_path, db_path)
    if not path_is_file(path):
        return None
    try:
        return GraphifyReader(str(path))
    except Exception:
        return None


def ratify_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sidegraph-ratify",
        description="Review and ratify Sidegraph decisions, standalone facts, and domains awaiting "
        "acceptance.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    parser.add_argument("--accept", nargs="*", default=[], metavar="ID")
    parser.add_argument("--drop", nargs="*", default=[], metavar="ID")
    parser.add_argument(
        "--all",
        action="store_true",
        help=(
            "accept every pending proposal (decisions, standalone facts, and domains) "
            "except the ids given to --drop"
        ),
    )
    parser.add_argument(
        "--graph",
        default=None,
        help=(
            "graph to resolve an accepted domain's membership against, immediately, the "
            "way the MCP ratify tool does (CLI/MCP parity). Read-only input, same meaning "
            "as every other subcommand's --graph. Default: $SIDEGRAPH_GRAPH or "
            "graphify-out/graph.json, resolved against the STORE's project root; a path you "
            "type resolves against the shell's directory. Missing or unreadable is fine: the "
            "accept still lands and the membership heal is scheduled for the next sync."
        ),
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db)

    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    try:
        return _ratify_with_store(store, args)
    finally:
        store.close()


def _ratify_with_store(store: Store, args: argparse.Namespace) -> int:
    """The batch body of ``sidegraph-ratify``; the caller opened ``store`` and closes it, so
    everything here only borrows the handle."""
    if args.all:
        proposals = list(store.iter_proposed())
        args.accept = [d.id for d in proposals]
        args.accept += [d.domain_id for d in store.iter_domains(status=DomainStatus.PROPOSED)]
        # Standalone proposed facts only -- a fact with a proposed supporter rides that
        # decision's cascade already; adding it here too would double-report it.
        nested = _nested_fact_ids(store, proposals)
        args.accept += [f.id for f in store.iter_proposed_facts() if f.id not in nested]
        # `--all` means "everything pending except what this call drops".
        excluded = set(args.drop)
        args.accept = [i for i in args.accept if i not in excluded]

    if not args.accept and not args.drop:
        proposals = list(store.iter_proposed())
        domains = list(store.iter_domains(status=DomainStatus.PROPOSED))
        nested = _nested_fact_ids(store, proposals)
        standalone_facts = [f for f in store.iter_proposed_facts() if f.id not in nested]
        if not proposals and not domains and not standalone_facts:
            print("No proposed decisions, facts, or domains pending ratification.")
        else:
            printed = False
            if proposals:
                print("Decisions:")
                print("\n\n".join(_format_proposed_decision_block(store, d) for d in proposals))
                printed = True
            if standalone_facts:
                if printed:
                    print()
                print("Facts:")
                print("\n\n".join(format_fact_proposal(f) for f in standalone_facts))
                printed = True
            if domains:
                if printed:
                    print()
                print("Domains:")
                print("\n\n".join(format_domain_proposal(d) for d in domains))
                printed = True
            print(
                f"\n{len(proposals) + len(domains) + len(standalone_facts)} pending. "
                "Use --accept ID... / --drop ID... / --all."
            )
        return 0

    had_error = False
    domain_changed = False
    domain_accepted = False  # accept-side only -- drops need no membership resolution
    accepted_domain_ids: list[str] = []  # the ones whose membership must resolve now
    accepted: dict[str, str] = {}

    def _process_accept(did: str) -> None:
        # Task 7 fix pass, Important-1: shared by both accept passes below so a
        # decision-id's own line and its cascade lines print together, in whichever pass
        # actually routes it.
        nonlocal domain_changed, domain_accepted, had_error
        result, cascaded = _route_ratify(store, did, "accept")
        accepted[did] = result
        if _ratified_domain(store, did, result):
            domain_changed = True
            domain_accepted = True
            accepted_domain_ids.append(did)
        if result.startswith("error"):
            detail = result.split(":", 1)[1].strip() if ":" in result else result
            print(f"error {did}: {detail}", file=sys.stderr)
            had_error = True
        else:
            print(f"{result} {did}")
        for f in cascaded:
            accepted[f.id] = f"accepted (evidence of {did})"
            print(f"accepted (evidence of {did}) {f.id}")

    # Pass 1: every decision id in --accept first, regardless of its position in the list
    # (mirrors server._ratify_impl's order-independence fix) -- a fact nested under one of
    # these decisions must always be swept by ITS cascade, never independently re-ratified
    # first just because it was listed earlier. Pass 2 then skips any id pass 1 already
    # reported via cascade: no error line, no had_error, no re-processing a record that's
    # already been flipped.
    for did in args.accept:
        if did in accepted or store.get_decision(did) is None:
            continue
        _process_accept(did)
    for did in args.accept:
        if did in accepted:
            continue
        _process_accept(did)
    dropped: dict[str, str] = {}
    # Fix pass, Important-2 (CLI-only -- server._ratify_impl's drop loop already had this
    # guard from its accept/drop cross-list dedup): `--drop <d> <nested-f>` (f supports d)
    # used to print the cascade line for f, then hit f's own turn and re-route it --
    # `drop_fact` now raises "fact ... is not proposed" (f is already REJECTED), printing a
    # spurious "error" line and forcing exit 1 despite full success. No two-pass reordering
    # here (unlike the accept loop) -- drop ids are dropped in the caller's own list order;
    # this guard only skips an id ALREADY reported earlier in that same order, via cascade.
    # Second guard (same parity, MCP `_ratify_impl` and `Store.ratify_domains`): an id the accept
    # part already answered -- success, error or cascade alike -- keeps that answer as its only
    # outcome; its drop is reported and ignored. A failed accept is not turned into a drop.
    for did in args.drop:
        if did in dropped:
            continue
        if did in accepted:
            dropped[did] = "drop ignored"
            print(f"drop ignored {did}")
            continue
        result, cascaded = _route_ratify(store, did, "drop")
        dropped[did] = result
        domain_changed = domain_changed or _ratified_domain(store, did, result)
        if result.startswith("error"):
            detail = result.split(":", 1)[1].strip() if ":" in result else result
            print(f"error {did}: {detail}", file=sys.stderr)
            had_error = True
        else:
            print(f"{result} {did}")
        for f in cascaded:
            dropped[f.id] = f"dropped (evidence of {did})"
            print(f"dropped (evidence of {did}) {f.id}")
    reader = None
    if domain_changed:
        graph = _resolve_cli_graph(args.graph, args.db)
        if domain_accepted:
            _graph_hint(args.graph, graph)
        reader = _ratify_reader(str(graph), args.db)
    if domain_accepted:
        # CLI/MCP ratify parity (v0.2-scope): resolve membership NOW, the way the MCP
        # `ratify` tool does, so the same accept through two doors leaves the same state —
        # a domain accepted in the shell used to show `communities: []` until the next
        # sync. sync.activate_accepted_domain (design D2 shared helper) resolves each
        # domain individually and schedules the VOLATILE_STALE_KEY heal itself whenever it
        # cannot (no reader, or the refresh raises) -- never fails this ratify either way.
        # This loop just tracks whether EVERY domain resolved (a redundant but harmless
        # belt-and-suspenders flag set below) and renders the "path rule too broad"
        # sentence, which the helper deliberately leaves to its callers (a literal trigger
        # phrase in the sidegraph:heal-anchors skill).
        all_resolved = bool(accepted_domain_ids)
        for domain_id in accepted_domain_ids:
            domain = store.get_domain(domain_id)
            if domain is None:
                all_resolved = False
                continue
            # One domain failing must not strand the others unresolved (review 6b: a
            # `break` left later domains with communities: [] until the next sync, which
            # is the very asymmetry this parity fix closes) -- the helper isolates each
            # domain's own try/except, so this loop just keeps going regardless.
            activation = activate_accepted_domain(domain, store, reader)
            if not activation.resolved:
                all_resolved = False
            if activation.overbroad is not None:
                # Same sentence the MCP path prints — "path rule too broad" is a literal
                # trigger phrase in the sidegraph:heal-anchors skill, so dropping it costs
                # the CLI user the routed heal (review 6a).
                prefixes = ", ".join(repr(pfx) for pfx in domain.path_prefixes)
                print(
                    f"  path rule too broad: {prefixes} match "
                    f"{activation.overbroad['matched']}/{activation.overbroad['total']} "
                    "communities — not applied; seed_anchors, if any, still applied"
                )
            if activation.note:
                print(f"  {activation.note}")
        if not all_resolved:
            store.set_meta(VOLATILE_STALE_KEY, "1")
    # Fix: lazy sync alone keeps last_synced_graph_version current without ever recomputing
    # the TOC cache, so "bootstrap -> ratify -> SessionStart TOC comes alive" did nothing
    # until the next real graph rebuild. Rebuild immediately whenever >= 1 domain id was
    # actually accepted/dropped by this run; a decisions-only ratify leaves it untouched.
    if domain_changed:
        if reader is not None:
            with contextlib.suppress(Exception):
                ensure_domain_membership(store, reader)
        store.set_meta(TOC_CACHE_KEY, json.dumps(build_toc(store, reader)))
    return 1 if had_error else 0


def sync_main(argv: list[str] | None = None) -> int:
    """Re-anchor the decision store against the current graph (post-commit or on demand).

    ``--json`` prints ``sync.report_as_dict(report)`` as one JSON object to stdout --
    nothing else on stdout -- the same shape the ``sync_anchors`` MCP tool returns.
    ``--check`` exits 2 when ``sync.report_has_findings`` flags an attention finding (an
    error outcome, a stale decision, a slug conflict, or a domain refresh failure); exit 0
    is a clean report (``orphaned``/``ambiguous`` outcomes and ``empty_domains``/
    ``overbroad_domains`` stay informational, never fail the check on their own -- a
    legitimate rename+heal leaves the renamed-away entity's leaf orphaned for good, no
    retirement path in an append-only store, and that residue must not red-flag forever;
    when an orphaned/ambiguous anchor actually costs reachability, the record goes stale
    and ``stale_decisions`` already fires). ``--check`` implies ``force=True`` -- a check
    that could be silently pre-empted by an earlier caller (SessionStart, a retrieval MCP
    call) consuming the one-shot cold-reload heal and discarding its report would be worse
    than one that always pays the rebind ladder's cost, so ``--check`` never reads a
    version-skip as "clean" the way a plain sync legitimately can. The two flags compose
    (``--json --check``); on an operational error (exit 1) ``--json`` prints one
    ``{"error": <message>}`` object, the message also on stderr. See
    design/superpowers/specs/2026-07-11-ci-live-findings-design.md ruling 1.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-sync",
        description="Re-resolve entity anchors after a Graphify rebuild.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    parser.add_argument("--graph", default=None)
    parser.add_argument("--force", action="store_true", help="rerun even if version matches")
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the report as one JSON object to stdout (nothing else) — same shape "
        "as the sync_anchors MCP tool",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 2 when the report has an attention finding (error outcome, stale "
        "decision, slug conflict, or domain-refresh failure — orphaned/ambiguous outcomes "
        "stay informational) — for CI",
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db)
    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        return _operational_error(f"store not readable ({args.db}): {e}", _json_error(args.json))

    graph = _resolve_cli_graph(args.graph, args.db)
    _graph_hint(args.graph, graph)
    try:
        reader = GraphifyReader(str(graph))
    except Exception as e:
        return _operational_error(f"graph not readable ({graph}): {e}", _json_error(args.json))

    try:
        store = Store(args.db)
    except Exception as e:
        return _operational_error(f"store not readable ({args.db}): {e}", _json_error(args.json))

    try:
        # --check implies force=True: a check that can be silently pre-empted by an
        # earlier caller (SessionStart, a retrieval MCP call) consuming the one-shot
        # cold-reload heal and discarding its report is worse than one that always pays
        # the rebind ladder's cost. See docs/reference/cli.md's --check section.
        report = sync(store, reader, force=args.force or args.check)
    except Exception as e:
        return _operational_error(f"sync failed: {e}", _json_error(args.json))

    report_dict = report_as_dict(report)

    if args.json:
        # Pure JSON on stdout — nothing else — so a CI step can pipe this straight into
        # jq/json.load without stripping prose first.
        print(json.dumps(report_dict, indent=2))
    elif report.skipped:
        print(f"up to date (graph {report.to_version})")
    else:
        print(
            f"synced {report.from_version or '<never>'} -> {report.to_version}: "
            f"{report.counts() or 'no tracked entities'}"
        )
        total_repointed = sum(o.repointed for o in report.outcomes)
        if total_repointed:
            print(f"re-pointed {total_repointed} community binding(s)")
        if report.domains_refreshed:
            print(f"refreshed community mapping for {report.domains_refreshed} domain(s)")
        for o in report.outcomes:
            if o.status in ("moved", "moved_uncommitted", "orphaned", "ambiguous", "error"):
                print(f"  {o.status}: {o.canonical_name} ({o.detail or 'no match'})")
        if report.stale_decisions:
            print("possibly stale decisions (all anchors gone — verify):")
            for d in report.stale_decisions:
                print(f"  {d['id']}  {d['title']}")
        if report.empty_domains:
            print("possibly empty domains — re-scope or supersede:")
            for dom in report.empty_domains:
                print(f"  {dom['slug']}  {dom['title']}")
        if report.overbroad_domains:
            print(
                "path rule too broad — path contribution dropped (seed_anchors, if any, "
                "still applied); narrow path_prefixes or re-scope:"
            )
            for dom in report.overbroad_domains:
                print(
                    f"  {dom['slug']}  {dom['title']}  "
                    f"({dom['matched']}/{dom['total']} communities)"
                )
        if report.snapshot_splits:
            print(
                "snapshot domains split between parts — neither part holds the frozen "
                "membership until it is refreshed:"
            )
            for split in report.snapshot_splits:
                flags = " ".join(f"--domain {d}" for d in split["domains"])
                print(
                    f"  {split['slug']} -> {', '.join(split['domains'])}: "
                    f"sidegraph-domains snapshot --refresh {flags}"
                )
        if any(not dom.get("busy") for dom in report.domain_failures):
            print("domains that FAILED to refresh (fix, then re-run with --force):")
            for dom in report.domain_failures:
                if not dom.get("busy"):
                    print(f"  {dom['slug']}  {dom['title']}  ({dom['error']})")
        if any(dom.get("busy") for dom in report.domain_failures):
            print(
                "domain membership not refreshed: the store's writer was busy; "
                "the next sync runs it"
            )
        if report.slug_conflicts:
            print("slug conflicts — drop one (sidegraph-ratify --drop <loser-id>):")
            for c in report.slug_conflicts:
                ids = ", ".join(c["domain_ids"])
                print(
                    f"  slug conflict: {c['slug']!r} held by {len(c['domain_ids'])} live "
                    f"domains ({ids}) — drop one"
                )

    if args.check and report_has_findings(report_dict):
        return 2
    return 0


def _import_docs_mode(args: argparse.Namespace) -> int:
    """``sidegraph-import --docs ...`` — decision-shaped markdown -> anchored decisions
    (importer #2, ``doc_import.import_docs``). Split out from ``import_main`` purely for
    readability; shares every flag except ``--docs``/``--tag``/``--section-limit``
    (docs-only) and ``--path`` (rationale-mode-only, rejected here — see ``import_main``).

    Existence of every ``--docs`` path is checked BEFORE opening the store/graph (same "no
    I/O side effect on a rejected flag" ordering as the negative-``--limit``/
    ``--section-limit`` guards in ``import_main``) — a typo'd path must not create an empty
    store next to the real one.

    ``--profile`` selects the reader dialect and default ingest globs — resolved before any
    store/graph I/O, so an unknown profile name is a clean exit-1; with no explicit PATH, its
    ingest globs are expanded from the repository root (any directory inside the repository
    finds the same files) and handed to ``import_docs``, which keys each document by its
    repository path whatever the current directory.
    """
    profile_name = args.profile or "generic-adr"
    try:
        profile = get_profile(profile_name)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1

    # A bare `--docs` (no PATH, legal now that --profile can drive discovery instead) still
    # appends `None` to the list via nargs="?" — filter those out to find any REAL explicit
    # paths; guards `args.docs is None` too (flag omitted entirely, --profile-only mode).
    explicit_docs = [p for p in args.docs if p is not None] if args.docs is not None else []
    discovery_refused = 0
    if explicit_docs:
        docs_paths: list[str] = explicit_docs
        missing = [p for p in docs_paths if not Path(p).exists()]
        if missing:
            print(f"--docs path(s) not found: {', '.join(missing)}", file=sys.stderr)
            return 1
    else:
        # Profile-only: discover files via the profile's ingest globs, which are repo-root
        # relative, so glob from the repo root (any directory inside the repository finds
        # the same files). Each hit goes to import_docs relative to the cwd, a path that
        # exists from here; import_docs itself keys provenance.ref on the repository path,
        # so the ref is the same wherever the command runs.
        glob_root, _ = _glob_repo_root_info()
        hits = sorted(p for glob in profile.ingest_globs for p in glob_root.glob(glob))
        # `glob` follows a symlinked directory, so a hit can resolve outside the repository
        # (D2): refuse it here, counted with import_docs's own refusals, never passed on.
        real_root = glob_root.resolve()
        inside = [p for p in hits if p.resolve().is_relative_to(real_root)]
        discovery_refused = len(hits) - len(inside)
        docs_paths = [os.path.relpath(p) for p in inside]

    args.db = resolve_store_path(args.db)
    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    graph = _resolve_cli_graph(args.graph, args.db)
    _graph_hint(args.graph, graph)
    try:
        reader = GraphifyReader(str(graph))
    except Exception as e:
        print(f"graph not readable ({graph}): {e}", file=sys.stderr)
        return 1

    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    # Resolved once here, immediately before the batch call (design D1) — one parse per
    # CLI invocation, never re-read mid-import. Hoisted to a local (not inline in the
    # kwargs dict below) so the result-line printer further down can test it too, with no
    # second env read (Ruling O).
    ratify_policy: RatifyPolicy = parse_ratify_policy(os.environ.get("SIDEGRAPH_RATIFY_POLICY"))
    # `kind=None` -> import_docs auto-detects per document (B4); `section_limit` only
    # overridden when the user actually passed --section-limit, else import_docs's own
    # default (_SECTION_LIMIT) applies.
    import_docs_kwargs: dict = dict(
        kind=args.kind,
        propose=args.propose,
        dry_run=args.dry_run,
        limit=args.limit,
        tags=args.tag,
        profile=profile_name,
        any_doc=args.any_doc,
        ratify_policy=ratify_policy,
    )
    if args.section_limit is not None:
        import_docs_kwargs["section_limit"] = args.section_limit
    try:
        report = import_docs(store, reader, docs_paths, **import_docs_kwargs)
    except InputLimitError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    report.skipped_outside_repo += discovery_refused

    # BUG F, reworded (design/superpowers/specs/2026-09-29-import-paths-design.md D5): a
    # document is keyed by its repository path, so from anywhere inside a git work tree the
    # doc-node anchor matches. Only when the repo root came from the cwd FALLBACK (no git
    # work tree) does the cwd decide what "repository path" means; if then (almost) every
    # anchor-attempted doc came back unanchorable, running from somewhere other than the
    # project root is the likeliest cause. Hedged: the user may already be at the root.
    anchor_attempted = report.imported + report.superseded + report.skipped_unanchorable
    if (
        not _glob_repo_root_info()[1]
        and report.skipped_unanchorable > 0
        and anchor_attempted > 0
        and report.skipped_unanchorable / anchor_attempted >= 0.5
    ):
        print(
            f"warning: {report.skipped_unanchorable} doc(s) unanchorable — not inside a git "
            "work tree, so doc paths resolve against the current directory; if this is not "
            "the project root, run sidegraph-import from there.",
            file=sys.stderr,
        )

    if args.dry_run:
        for item in report.dry_run:
            # `ref` is the effective ref (`path` or `path#fragment` for a split child) —
            # the per-record identity; `file_path` stays the real path for by_file()'s
            # per-document rollup (oneshot+granularity spec, review F14/F4).
            # ` [auto]` (after the title, before the indented skip lines): a real run would
            # auto-ratify this record (2026-10-04 spec, D4); never printed under `manual`.
            marker = " [auto]" if item["auto_ratify_eligible"] else ""
            print(f"{item['ref']}: [{item['action']}] {item['title']}{marker}")
            for skip in item["anchors_skipped"]:
                print(f"    anchor skipped: {skip['name']} ({skip['reason']})")
        # The dry run never carries the real run's `auto-ratified K` (nothing happened); under a
        # non-`manual` policy it says how many records WOULD be auto-ratified instead.
        would_segment = (
            f", would auto-ratify {report.would_auto_ratify}"
            if ratify_policy != RatifyPolicy.MANUAL
            else ""
        )
        print(
            f"\nwould import {report.imported} decision(s), supersede {report.superseded}"
            f"{would_segment} "
            f"(skipped: {report.skipped_existing} existing, "
            f"{report.skipped_unanchorable} unanchorable, "
            f"{report.skipped_not_decision} not-decision-shaped, "
            f"{report.skipped_unparseable} unparseable, "
            f"{report.skipped_superseded_frontmatter} superseded-frontmatter, "
            f"{report.skipped_outside_profile} outside-profile)"
        )
        for reason in report.skipped_pending_reasons:
            print(f"skipped: {reason}")
        if report.status_derived_rejected:
            print(f"{report.status_derived_rejected} would land rejected (source status: rejected)")
        if report.status_derived_proposed:
            print(
                f"{report.status_derived_proposed} would land proposed "
                "(source status: draft/proposed/pending/under review)"
            )
        if report.skipped_generated_adr:
            print(
                f"{report.skipped_generated_adr} skipped as generated ADR projection(s) "
                "(not new memory)"
            )
        if report.skipped_template:
            print(f"{report.skipped_template} skipped as template(s) (not decisions)")
        if report.skipped_degenerate_parent:
            print(
                f"{report.skipped_degenerate_parent} split parent(s) skipped as degenerate "
                "(echoed context or empty choice) — children imported on their own"
            )
        if report.skipped_outside_repo:
            print(
                f"{report.skipped_outside_repo} doc(s) refused: a symlink pointing outside "
                "the repository"
            )
        for fp, n in sorted(report.by_file().items()):
            print(f"  {fp}: {n}")
        if report.skipped_oversized:
            print(f"{report.skipped_oversized} file(s) skipped: exceeds 8 MiB input limit:")
            for fp in report.oversized_files:
                print(f"  {fp}")
        if report.tag_redactions:
            print(f"redacted {report.tag_redactions} secret(s) from tag values")
        # D4 (design/superpowers/specs/2026-09-23-doc-import-encoding-design.md): printed
        # LAST, the undecodable block then the unreadable one. The by_file lines share the
        # blocks' two-space indent, so any printed after them would read as more files.
        if report.skipped_undecodable:
            print(
                f"{report.skipped_undecodable} file(s) skipped: not valid UTF-8, re-save as "
                "UTF-8 to import:"
            )
            for fp in report.undecodable_files:
                print(f"  {fp}")
        if report.skipped_unreadable:
            print(f"{report.skipped_unreadable} file(s) skipped: could not be read:")
            for fp in report.unreadable_files:
                print(f"  {fp}")
        return 0

    # Design D6: the `auto-ratified K` count is added to the real run's summary line only, only
    # when the resolved policy is not `manual`; the dry-run line above carries its own
    # `would auto-ratify M` instead (2026-10-04 spec, D4).
    auto_segment = (
        f", auto-ratified {report.auto_ratified}" if ratify_policy != RatifyPolicy.MANUAL else ""
    )
    print(
        f"imported {report.imported} decision(s), superseded {report.superseded}{auto_segment} "
        f"(skipped: {report.skipped_existing} existing, "
        f"{report.skipped_unanchorable} unanchorable, "
        f"{report.skipped_not_decision} not-decision-shaped, "
        f"{report.skipped_unparseable} unparseable, "
        f"{report.skipped_superseded_frontmatter} superseded-frontmatter, "
        f"{report.skipped_outside_profile} outside-profile)"
    )
    for reason in report.skipped_pending_reasons:
        print(f"skipped: {reason}")
    if report.status_derived_rejected:
        print(f"{report.status_derived_rejected} landed rejected (source status: rejected)")
    if report.status_derived_proposed:
        print(
            f"{report.status_derived_proposed} landed proposed "
            "(source status: draft/proposed/pending/under review)"
        )
    if report.skipped_generated_adr:
        print(
            f"{report.skipped_generated_adr} skipped as generated ADR projection(s) "
            "(not new memory)"
        )
    if report.skipped_template:
        print(f"{report.skipped_template} skipped as template(s) (not decisions)")
    if report.skipped_degenerate_parent:
        print(
            f"{report.skipped_degenerate_parent} split parent(s) skipped as degenerate "
            "(echoed context or empty choice) — children imported on their own"
        )
    if report.skipped_outside_repo:
        print(
            f"{report.skipped_outside_repo} doc(s) refused: a symlink pointing outside "
            "the repository"
        )
    if report.anchors_repaired:
        print(f"{report.anchors_repaired} existing record(s) had their anchors repaired")
    if report.skipped_oversized:
        print(f"{report.skipped_oversized} file(s) skipped: exceeds 8 MiB input limit:")
        for fp in report.oversized_files:
            print(f"  {fp}")
    if report.tag_redactions:
        print(f"redacted {report.tag_redactions} secret(s) from tag values")
    # D4 (design/superpowers/specs/2026-09-23-doc-import-encoding-design.md): printed last
    # on stdout (undecodable block, then unreadable block), after the degenerate-parent
    # line — the auto-ratify-failures loop below goes to stderr, so these stay the last
    # stdout lines either way.
    if report.skipped_undecodable:
        print(
            f"{report.skipped_undecodable} file(s) skipped: not valid UTF-8, re-save as "
            "UTF-8 to import:"
        )
        for fp in report.undecodable_files:
            print(f"  {fp}")
    if report.skipped_unreadable:
        print(f"{report.skipped_unreadable} file(s) skipped: could not be read:")
        for fp in report.unreadable_files:
            print(f"  {fp}")
    for entry in report.auto_ratify_failures:
        print(f"auto-ratify failure: {entry}", file=sys.stderr)
    return 0


def import_main(argv: list[str] | None = None) -> int:
    """Bootstrap decisions either from Graphify rationale nodes (default), or — with
    ``--docs`` — from decision-shaped markdown (importer #2, ``doc_import.import_docs``;
    see docs/reference/cli.md#importing-decision-shaped-markdown---docs).

    Default mode reads rationale nodes via the reader, writes through
    ``importer.import_rationales`` (redact -> validate -> anchor -> write). ``--dry-run``
    lists what would be imported and writes nothing; ``--limit``/``--path`` bound the volume
    on large repos (the test corpus yields 492 rationale nodes) — docs recommend
    ``--dry-run`` first. A negative ``--limit`` is a hard usage error (exit 1), same
    convention as the readability checks below. See
    ``docs/reference/cli.md#sidegraph-import``.

    ``--docs PATH`` (repeatable; each a file or a directory recursed for ``*.md``) switches
    to importer #2 instead of adding to importer #1's rationale scan — ``--path`` (the
    rationale-mode graph-prefix filter) is meaningless with ``--docs`` and combining them is
    a hard usage error (exit 1); ``--tag``/``--section-limit`` (docs-only) are simply unused
    in rationale mode. Every other flag (``--db``/``--graph``/``--kind``/``--propose``/
    ``--dry-run``/``--limit``) is shared.

    ``--kind`` (fix-wave B, B4) defaults to auto in ``--docs`` mode: per document, a
    qualifying "Root cause" section suggests ``lesson``, else ``adr`` — pass ``--kind``
    explicitly (any value, including ``adr``) to pin every document in the run to one kind,
    same as before B4. Rationale mode is unaffected: an omitted ``--kind`` there still means
    plain ``adr`` for every rationale, unconditionally.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-import",
        description="Bootstrap decisions from Graphify rationale nodes (code AST + LLM docs), "
        "or decision-shaped markdown (--docs).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    parser.add_argument("--graph", default=None)
    parser.add_argument(
        "--kind",
        choices=[k.value for k in DecisionKind],
        default=None,
        help="Decision kind to assign (default: adr for rationale mode; --docs mode "
        "auto-detects lesson for a doc with a qualifying 'Root cause' section, else adr — "
        "pass explicitly to pin every document to one kind)",
    )
    parser.add_argument(
        "--propose",
        action="store_true",
        help="write as proposed (ratify gate) instead of accepted by default",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list what would be imported; write no records (opening the store may still "
        "initialise it or rebuild index.db)",
    )
    parser.add_argument("--limit", type=int, default=None, metavar="N")
    parser.add_argument(
        "--path",
        action="append",
        default=None,
        metavar="PREFIX",
        help="only import rationales whose file_path is under directory PREFIX, or is that exact "
        "file (repeatable); rationale mode only, incompatible with --docs",
    )
    parser.add_argument(
        "--docs",
        nargs="?",
        action="append",
        default=None,
        metavar="PATH",
        help="import decision-shaped markdown instead of rationale nodes: PATH is a file or "
        "a directory (recursed for *.md); repeatable. Bare (no PATH) imports the active "
        "profile's ingest globs instead of explicit paths — generic-adr's by default, or "
        "the profile named by --profile.",
    )
    parser.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="flow-profile selecting the reader dialect and default ingest globs (--docs mode; "
        f"one of: {', '.join(sorted(PROFILES))}). With no explicit PATH, "
        "the profile's ingest globs (relative to the repository root) are used.",
    )
    parser.add_argument(
        "--tag",
        action="append",
        default=None,
        metavar="TAG",
        help="tag every imported/superseded decision with a durable tag:<slug> entity "
        "(repeatable); --docs mode only",
    )
    parser.add_argument(
        "--section-limit",
        type=int,
        default=None,
        metavar="N",
        help="per-field char cap for context/choice/rejected/consequences, applied after "
        f"redaction at a word boundary (default: {_SECTION_LIMIT}; min {_MIN_SECTION_LIMIT}); "
        "--docs mode only",
    )
    parser.add_argument(
        "--any-doc",
        action="store_true",
        help="import any enumerated *.md file regardless of the active profile's "
        "ingest_globs (default: files outside the profile's declared scope are skipped and "
        "counted as outside-profile — --docs mode only)",
    )
    args = parser.parse_args(argv)

    if args.limit is not None and args.limit < 0:
        print(f"--limit must be >= 0 (got {args.limit})", file=sys.stderr)
        return 1
    if args.section_limit is not None and args.section_limit < _MIN_SECTION_LIMIT:
        print(
            f"--section-limit must be >= {_MIN_SECTION_LIMIT} (got {args.section_limit})",
            file=sys.stderr,
        )
        return 1

    if args.docs is not None or args.profile is not None:
        if args.path is not None:
            print(
                "--docs/--profile and --path are mutually exclusive (--path is the "
                "rationale-mode graph-prefix filter; it has no meaning against markdown files)",
                file=sys.stderr,
            )
            return 1
        return _import_docs_mode(args)

    args.db = resolve_store_path(args.db)
    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    graph = _resolve_cli_graph(args.graph, args.db)
    _graph_hint(args.graph, graph)
    try:
        reader = GraphifyReader(str(graph))
    except Exception as e:
        print(f"graph not readable ({graph}): {e}", file=sys.stderr)
        return 1

    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    # Rationale mode ignores --docs-only flags (--tag/--section-limit) and, unlike --docs
    # mode's auto-kind (B4), keeps its own unconditional "adr when omitted" default.
    # Resolved once here, immediately before the batch call (design D1) — one parse per
    # CLI invocation, never re-read mid-import.
    ratify_policy: RatifyPolicy = parse_ratify_policy(os.environ.get("SIDEGRAPH_RATIFY_POLICY"))
    report = import_rationales(
        store,
        reader,
        kind=args.kind or DecisionKind.ADR.value,
        propose=args.propose,
        dry_run=args.dry_run,
        limit=args.limit,
        path_prefixes=args.path,
        ratify_policy=ratify_policy,
    )

    if args.dry_run:
        for item in report.dry_run:
            marker = " [auto]" if item["auto_ratify_eligible"] else ""
            print(f"{item['file_path'] or item['node_id']}: {item['title']}{marker}")
        would_segment = (
            f", would auto-ratify {report.would_auto_ratify}"
            if ratify_policy != RatifyPolicy.MANUAL
            else ""
        )
        print(
            f"\nwould import {report.imported} decision(s){would_segment} "
            f"(skipped: {report.skipped_existing} existing, "
            f"{report.skipped_unanchorable} unanchorable, {report.filtered} filtered)"
        )
        for fp, n in sorted(report.by_file().items()):
            print(f"  {fp}: {n}")
        return 0

    auto_segment = (
        f", auto-ratified {report.auto_ratified}" if ratify_policy != RatifyPolicy.MANUAL else ""
    )
    print(
        f"imported {report.imported} decision(s){auto_segment} "
        f"(skipped: {report.skipped_existing} existing, "
        f"{report.skipped_unanchorable} unanchorable)"
    )
    for entry in report.auto_ratify_failures:
        print(f"auto-ratify failure: {entry}", file=sys.stderr)
    return 0


def _limit_truncation_note(effective_limit: int | None, total_before_limit: int) -> str | None:
    """The shared stderr line for "``--limit`` (default or explicit) cut off candidates
    this run never even considered" (finding B/C) — used both by the real run's before-
    write pre-check and by ``--dry-run``'s listing, so the wording never drifts between the
    two. ``None`` when nothing was actually truncated (``effective_limit`` unset, i.e. the
    "all" convention, or the full significant count already fit under it)."""
    if effective_limit is None or total_before_limit <= effective_limit:
        return None
    return (
        f"note: {total_before_limit} significant communities found — showing only the top "
        f"{effective_limit} (community-id order); pass --limit 0 for the full list, a "
        "higher --limit N, or narrow with --min-members/--paths"
    )


def _domains_bootstrap(args: argparse.Namespace) -> int:
    """``sidegraph-domains bootstrap`` — propose Domains from graph communities (§4.1).

    Validation happens BEFORE ``resolve_store_path``/``Store(...)`` (same ordering as
    ``import_main``'s ``--limit`` guard) so a rejected flag never creates a store as a
    side effect.

    ``--limit`` defaults to ``DEFAULT_CANDIDATE_LIMIT`` (100, finding B) — the same
    scale-aware default the ``list_domain_candidates`` MCP tool applies, so the two never
    disagree about what "a normal run" writes. ``--limit 0`` is the "all" convention
    (mirrors the tool's ``limit=0``), translated to the collector's own ``None``
    (unlimited) before it reaches ``bootstrap_domains``.

    BUG C: on a non-dry-run, the over-threshold/truncation nags are computed from a
    SEPARATE, read-only ``collect_domain_candidates`` pre-check and printed BEFORE
    ``bootstrap_domains`` writes a single record — never after, which is what let a real
    run flood the store with thousands of proposed-domain records before the old nag
    (computed from the already-finished report) ever printed.
    """
    if args.min_members < 1:
        print(f"--min-members must be >= 1 (got {args.min_members})", file=sys.stderr)
        return 1
    if args.limit is not None and args.limit < 0:
        print(f"--limit must be >= 0 (got {args.limit})", file=sys.stderr)
        return 1

    args.db = resolve_store_path(args.db)
    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    graph = _resolve_cli_graph(args.graph, args.db)
    _graph_hint(args.graph, graph)
    try:
        reader = GraphifyReader(str(graph))
    except Exception as e:
        print(f"graph not readable ({graph}): {e}", file=sys.stderr)
        return 1

    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    effective_limit = None if args.limit == 0 else args.limit

    if not args.dry_run:
        _, precheck_stats = collect_domain_candidates(
            store, reader, min_members=args.min_members, paths=args.paths, limit=effective_limit
        )
        note = _limit_truncation_note(effective_limit, precheck_stats.total_before_limit)
        if note is not None:
            print(note, file=sys.stderr)
        if precheck_stats.total > _BOOTSTRAP_LARGE_RUN_THRESHOLD:
            print(
                f"note: about to propose {precheck_stats.total} domains — consider "
                "--min-members/--limit and ratify selectively",
                file=sys.stderr,
            )

    # Resolved once here, immediately before the batch call (design D1) — one parse per
    # CLI invocation, never re-read mid-bootstrap.
    ratify_policy: RatifyPolicy = parse_ratify_policy(os.environ.get("SIDEGRAPH_RATIFY_POLICY"))
    report = bootstrap_domains(
        store,
        reader,
        min_members=args.min_members,
        paths=args.paths,
        dry_run=args.dry_run,
        limit=effective_limit,
        ratify_policy=ratify_policy,
    )

    if args.dry_run:
        for item in report.dry_run:
            print(f"{item['community_id']}: {item['slug']} — {item['title']}")
            for w in item["warnings"]:
                print(f"    warning: {w}")
        print(
            f"\nwould propose {report.proposed} domain(s) "
            f"(skipped: {report.skipped_existing} existing, "
            f"{report.below_threshold} below threshold, {report.filtered} filtered)"
        )
        note = _limit_truncation_note(effective_limit, report.total_before_limit)
        if note is not None:
            print(note, file=sys.stderr)
        return 0

    auto_segment = (
        f", auto-ratified {report.auto_ratified}" if ratify_policy != RatifyPolicy.MANUAL else ""
    )
    print(
        f"proposed {report.proposed} domain(s){auto_segment} "
        f"(skipped: {report.skipped_existing} existing)"
    )
    for entry in report.warnings:
        for w in entry["warnings"]:
            print(f"  warning ({entry['slug']}): {w}")
    for failure in report.auto_ratify_failures:
        print(f"auto-ratify failure: {failure}", file=sys.stderr)
    return 0


def _domains_add(args: argparse.Namespace) -> int:
    """``sidegraph-domains add`` — manually propose a Domain (§4.3, manual path); mirrors
    ``server._add_domain_impl`` (always lands ``status=proposed`` — manual authoring is not
    an exception to the ratification gate).

    A slug collision against a *live* (proposed|accepted) domain is reported as a skip
    (exit 0), same "expected outcome, not a hard failure" treatment as bootstrap's
    idempotency skip — only an unreadable store, an unresolvable ``--parent``, or an
    invalid draft (e.g. non-kebab-case ``--slug``) is a hard failure (exit 1). Draft shape
    is validated BEFORE any store is opened (same "no I/O side effect on a rejected flag"
    ordering as ``import_main``'s ``--limit`` guard) — a bad ``--slug`` must not create an
    empty store next to the real one.
    """
    # Title and summary are prose in a repo-committed store: same gate as every other
    # domain write path. The slug is an identifier and stays as given.
    title, n_title = redact(args.title)
    summary, n_summary = redact(args.summary)
    redacted = n_title + n_summary

    try:
        Domain(
            slug=args.slug,
            title=title,
            summary=summary,
            path_prefixes=args.path or [],
            provenance=Provenance(source="manual"),
        )
    except ValidationError as e:
        print(f"error: {format_validation_error(e)}", file=sys.stderr)
        return 1

    args.db = resolve_store_path(args.db)

    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1

    parent_id = None
    if args.parent is not None:
        parent = store.find_domain_by_slug(args.parent)
        if parent is None:
            print("error: --parent does not resolve to any domain", file=sys.stderr)
            return 1
        parent_id = parent.domain_id

    domain = Domain(
        slug=args.slug,
        title=title,
        summary=summary,
        parent_id=parent_id,
        path_prefixes=args.path or [],
        provenance=Provenance(source="manual"),
    )
    try:
        store.add_domain(domain)
    except ValueError:
        print("proposed 0 domain(s) (skipped: 1 existing)")
        return 0

    print("proposed 1 domain(s) (skipped: 0 existing)")
    print(f"{domain.domain_id}  {domain.slug}")
    if redacted:
        print(f"redacted {redacted} secret(s) from the title/summary")
    return 0


def _snapshot_engine_refusal(reader: GraphifyReader) -> str | None:
    """Why a FIRST snapshot of this graph is refused, or None (D5.4's guard)."""
    generation = reader.engine_generation()
    if generation == "mention-edges":
        return (
            "error: this graph was built by a Graphify release that links documents to the code "
            f"they mention (engine {reader.engine_version() or 'unstamped'}), which merges "
            "documents into code communities; a snapshot of it would freeze domains that "
            "absorbed foreign files. Rebuild the old graph with --build-with 0.9.6, or pass "
            "--accept-current-engine to snapshot it anyway"
        )
    if generation == "unknown":
        return (
            "error: cannot tell which Graphify release built this graph (its version stamp "
            "does not parse); pass --build-with 0.9.6, or --accept-current-engine to snapshot "
            "it anyway"
        )
    return None


def _snapshot_summary(snap: domain_snapshot.DomainSnapshot, size: int, verb: str) -> list[str]:
    """The lines a snapshot run prints about what it froze (``verb``: "froze", or "would freeze"
    for ``--dry-run``): the totals, then one ``  <slug>: <n> file(s)`` line per covered domain."""
    counts = domain_snapshot.file_counts(snap)
    entries = sum(len(f.nodes) for f in snap.files.values())
    lines = [
        f"{verb} {len(snap.domains)} domain(s) over {len(snap.files)} file(s) "
        f"({entries} node exception(s), {size} bytes)"
    ]
    lines += [f"  {slug}: {counts[slug]} file(s)" for slug in snap.covered_slugs()]
    return lines


def _domains_snapshot(args: argparse.Namespace) -> int:
    """``sidegraph-domains snapshot``: freeze every accepted domain's membership into
    ``.sidegraph/domain-snapshot.json`` and raise the store's minimum-Sidegraph requirement,
    so an engine upgrade cannot move domains and an older Sidegraph refuses the store.
    Lazy refresh never publishes a snapshot or raises its requirement. ``--dry-run`` prints what it
    would freeze and leaves committed files unchanged.
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D5.4)
    """
    if args.domain and not args.refresh:
        print("error: --domain needs --refresh", file=sys.stderr)
        return 1
    if args.build_with and args.refresh:
        print(
            "error: --build-with takes the first snapshot; --refresh reads the current graph",
            file=sys.stderr,
        )
        return 1
    args.db = resolve_store_path(args.db, warn_on_create=not args.dry_run)
    if args.dry_run:
        # Opening a Store creates or backfills committed files; a dry run writes none.
        reason = open_would_write(args.db)
        if reason is not None:
            print(
                f"error: {reason}; --dry-run writes nothing, so it does not open it",
                file=sys.stderr,
            )
            return 1
    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    with store:
        return _take_domain_snapshot(args, store)


def _take_domain_snapshot(args: argparse.Namespace, store: Store) -> int:
    store_dir = Path(args.db)
    path = domain_snapshot.snapshot_path(store_dir)
    try:
        existing, existing_signature = domain_snapshot.read_snapshot(store_dir)
    except domain_snapshot.SnapshotError as e:
        print(
            f"error: {path} is not a readable snapshot ({e}); fix it or restore it from git",
            file=sys.stderr,
        )
        return 1
    if existing is not None and not args.refresh and not args.dry_run:
        print(
            f"error: a domain snapshot already exists (taken {existing.taken_at.isoformat()}); "
            "pass --refresh to re-freeze the current membership, or --refresh --domain SLUG "
            "for one domain",
            file=sys.stderr,
        )
        return 1
    if existing is None and args.refresh:
        print(
            "error: there is no domain snapshot to refresh; run `sidegraph-domains snapshot` first",
            file=sys.stderr,
        )
        return 1
    accepted = {d.slug for d in store.iter_domains(status=DomainStatus.ACCEPTED)}
    unknown = sorted(set(args.domain or ()) - accepted)
    if unknown:
        print(f"error: --domain names no accepted domain: {', '.join(unknown)}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="sidegraph-snapshot-") as tmp:
        if args.build_with:
            repo = find_store_project_repo(store_dir, timeout=10.0)
            if repo is None:
                print(
                    "error: --build-with needs the store inside a git repository", file=sys.stderr
                )
                return 1
            print(
                f"building the graph of HEAD with Graphify {args.build_with}; this can take "
                "minutes",
                file=sys.stderr,
            )
            try:
                graph = build_graph_at_head(
                    _store_project_root(store_dir), args.build_with, Path(tmp)
                )
            except GraphBuildError as e:
                print(f"error: {e}", file=sys.stderr)
                return 1
        else:
            graph = _resolve_cli_graph(args.graph, args.db)
            _graph_hint(args.graph, graph)
        try:
            reader = GraphifyReader(str(graph))
        except Exception as e:
            print(f"graph not readable ({graph}): {e}", file=sys.stderr)
            return 1
        if existing is None and not args.accept_current_engine and not args.dry_run:
            refusal = _snapshot_engine_refusal(reader)
            if refusal is not None:
                print(refusal, file=sys.stderr)
                return 1
        head = _current_head(store_dir)
        minimum = domain_snapshot.SNAPSHOT_MIN_SIDEGRAPH
        raised = False
        try:
            # One writer reservation for read, compute, raise and publish: no status change,
            # pull, concurrent snapshot or requirement change slips between them. The
            # requirement goes first, so a refused raise leaves no snapshot an older Sidegraph
            # would ignore. A dry run takes the same reservation and writes nothing in it.
            with store._mutation():
                # take_snapshot reads the snapshot once, and refuses one that is not the file
                # read above (based_on), or a --domain no longer accepted.
                snap = take_snapshot(
                    store,
                    reader,
                    refresh=args.refresh or existing is not None,
                    rederive=frozenset(args.domain or ()),
                    store_commit=head,
                    based_on=existing_signature,
                )
                if args.dry_run:
                    size = len(domain_snapshot.snapshot_text(snap).encode("utf-8"))
                else:
                    # git takes no lock: a pull may have rewritten the file while the membership
                    # was computed, and writing now would overwrite it.
                    if snapshot_signature(store_dir) != existing_signature:
                        raise ValueError(SNAPSHOT_CHANGED)
                    current = store_requirement(store_dir)
                    # requirement_met(a, b) is "b >= a" by release: the store already requires
                    # enough.
                    if current is None or not requirement_met(minimum, current):
                        store.raise_requirement(minimum)
                        raised = True
                    size = domain_snapshot.write_snapshot(store_dir, snap)
                    store.invalidate_domain_membership()
        except ValueError as e:  # SnapshotError included
            print(f"error: {e}", file=sys.stderr)
            return 1
    if args.dry_run:
        # What --refresh (with a snapshot) or a first run (without one) would freeze; nothing
        # is written, no requirement is raised, and the guards above do not apply.
        print("\n".join(_snapshot_summary(snap, size, "would freeze")))
        return 0
    summary = _snapshot_summary(snap, size, "froze")
    summary[0] += f" in {path}"
    print("\n".join(summary))
    if args.build_with:
        print(
            "files not committed at HEAD are not in the snapshot; they take their domains by vote"
        )
    marker = store_dir / FORMAT_MARKER_NAME
    if raised:
        print(f"the store now requires Sidegraph >= {minimum} ({marker}); older versions refuse it")
    else:
        print(f"the store already requires Sidegraph >= {current}")
    print(
        f"commit both in one change: {marker} and {path}; teammates restart their sessions "
        "after pulling"
    )
    return 0


def domains_main(argv: list[str] | None = None) -> int:
    """``sidegraph-domains`` — author Domain proposals (mind-model layer; see
    docs/concepts/mind-model.md). ``bootstrap`` (from graph communities) and ``add``
    (manual) create proposals; ``sidegraph-ratify`` remains their one gate. ``snapshot``
    freezes existing accepted domains' membership for an engine upgrade.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-domains",
        description="Manage domains: propose from the graph or manually, or freeze membership.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    boot = sub.add_parser("bootstrap", help="Propose domains from graph communities.")
    boot.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    boot.add_argument("--graph", default=None)
    boot.add_argument(
        "--min-members",
        type=int,
        default=5,
        metavar="N",
        help="minimum anchorable member count for a community to be proposed (default: 5)",
    )
    boot.add_argument(
        "--paths",
        action="append",
        default=None,
        metavar="PREFIX",
        help="only consider communities with a member whose file_path is under directory "
        "PREFIX, or is that exact file (repeatable)",
    )
    boot.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_CANDIDATE_LIMIT,
        metavar="N",
        help=f"cap the number of significant communities considered, top-N by community id "
        f"(default: {DEFAULT_CANDIDATE_LIMIT}; 0 = unlimited, the full list); must be >= 0",
    )
    boot.add_argument(
        "--dry-run",
        action="store_true",
        help="list what would be proposed; write no records (opening the store may still "
        "initialise it or rebuild index.db)",
    )

    add = sub.add_parser("add", help="Manually propose a domain.")
    add.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    add.add_argument("--slug", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--summary", required=True)
    add.add_argument("--parent", default=None, metavar="SLUG")
    add.add_argument(
        "--path",
        action="append",
        default=None,
        metavar="PREFIX",
        help="path_prefixes stabilizer/bootstrap membership rule (repeatable)",
    )

    snap = sub.add_parser(
        "snapshot",
        help="Freeze every accepted domain's membership into the store (domain-snapshot.json).",
    )
    snap.add_argument("--db", default=None, help=_DB_HELP)
    source = snap.add_mutually_exclusive_group()
    source.add_argument(
        "--graph",
        default=None,
        help="graph.json to take the membership from (default: the store's own graph)",
    )
    source.add_argument(
        "--build-with",
        default=None,
        metavar="VERSION",
        help="build the graph of HEAD with this Graphify release in a temporary "
        "directory and take the membership from it (e.g. 0.9.6)",
    )
    snap.add_argument(
        "--accept-current-engine",
        action="store_true",
        help="take a first snapshot from a graph whose engine links documents to code",
    )
    snap.add_argument(
        "--refresh",
        action="store_true",
        help="re-freeze the current membership of an existing snapshot",
    )
    snap.add_argument(
        "--domain",
        action="append",
        default=None,
        metavar="SLUG",
        help="with --refresh: re-derive this domain from its full rules (repeatable)",
    )
    snap.add_argument(
        "--dry-run",
        action="store_true",
        help="print the per-domain file counts; leave committed files unchanged",
    )

    args = parser.parse_args(argv)

    if args.command == "bootstrap":
        return _domains_bootstrap(args)
    if args.command == "snapshot":
        return _domains_snapshot(args)
    return _domains_add(args)


def compact_main(argv: list[str] | None = None) -> int:
    """``sidegraph-compact`` — pack terminal-status (superseded/rejected/deprecated
    decisions; superseded/dropped domains) into an immutable
    ``archive/<date>-<seq>-<hash12>.jsonl`` segment via ``Store.compact`` and remove their
    now-redundant hot canonical files (see
    ``docs/reference/store-format.md#archive-segments-sidegraph-compact`` — the ``<hash12>``
    content-hash suffix exists so two branches compacting on the same day never collide on
    filename). Explicit, human-run maintenance: recommended on the default branch; never
    wired into sync/retrieval/ratify.

    ``--older-than N`` additionally requires N days in a terminal state (a decision's
    ``valid_to``; domains have no such field at all and are conservatively excluded —
    reported separately as "terminal age unknown" — whenever this flag is set; see
    ``Store.compact``'s docstring). ``--dry-run`` lists what would be compacted, hot files it
    would keep on mismatch, and leftover hot files from an interrupted prior run it would
    clean up, without writing an archive segment or removing hot files; opening the store may
    still initialise it or rebuild ``index.db``.

    On a format-2 store (marker major 2) the command runs maintenance (``Store.maintain``)
    instead: ``--settled-days`` and ``--any-branch`` apply there, ``--older-than`` is refused;
    on format 1 the reverse holds. # see
    design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.2)
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-compact",
        description="Pack terminal-status decisions and domains into an immutable archive "
        "segment, freeing them from the git-committed record-per-file directories. "
        "Append-only: records MOVE to the archive, never lost or mutated. On a format-2 "
        "(packed) store the command is maintenance instead: it folds settled per-record "
        "files and archive segments into the shard files verbatim (--settled-days), on the "
        "default branch unless --any-branch, and never commits. It also packs committed "
        "drift-check files into verifications/packed.shard and drops dead ones, with no "
        "settled wait; the first such run raises the store's requirement to Sidegraph 0.22.0.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=_DB_HELP,
    )
    parser.add_argument(
        "--older-than",
        type=int,
        default=None,
        metavar="N",
        help="only compact records that have been in a terminal state for at least N days "
        "(uses a decision's valid_to; domains carry no terminal timestamp at all and are "
        "conservatively excluded — kept hot — whenever this flag is set)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list what would be compacted; write no segment and remove no hot file (index.db "
        "may still be rebuilt on open). On a format-2 store "
        "it writes nothing tracked: it lists what maintenance would fold, move, delete and "
        "write. A path holding no store is refused, never created",
    )
    parser.add_argument(
        "--settled-days",
        type=int,
        default=None,
        metavar="DAYS",
        help="format 2 only: fold a per-record file once its current content landed on the "
        "current branch at least DAYS days ago (default 7); 0 folds everything and is the "
        "only value that works outside a git work tree",
    )
    parser.add_argument(
        "--any-branch",
        action="store_true",
        help="format 2 only: run on a branch other than the repository's default branch",
    )
    args = parser.parse_args(argv)

    args.db = resolve_store_path(args.db)

    # The flow follows the marker's major, read without opening the store: opening one writes
    # (a missing marker, .gitignore, stamping marker), which a refusal and a dry run must not.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.2)
    try:
        refuse_outside_store_link(args.db)
        marker = store_marker(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    if marker is not None and marker.major == 2:
        return _compact_format2(args)
    if args.older_than is not None and args.older_than < 0:
        print(f"--older-than must be >= 0 (got {args.older_than})", file=sys.stderr)
        return 1
    if marker is None and _not_a_store(Path(args.db)):
        print(f"no store at {args.db}: sidegraph-compact never creates one", file=sys.stderr)
        return 1
    if args.settled_days is not None or args.any_branch:
        flag = "--settled-days" if args.settled_days is not None else "--any-branch"
        print(
            f"{flag} applies to a format 2 store only; this store uses the pre-0.17 layout "
            "(use --older-than to limit what is archived)",
            file=sys.stderr,
        )
        return 1
    try:
        store = Store(args.db)
    except Exception as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    code = _compact_format1(args, store)
    if code == 0:
        print(
            "This store uses the pre-0.17 layout: run `sidegraph-migrate --dry-run` on the "
            "default branch to pack it into shards."
        )
    return code


def migrate_main(argv: list[str] | None = None) -> int:
    """``sidegraph-migrate`` — switch a store to format 2 (the packed layout), then run
    maintenance with no age limit. The format marker is published first and durably, so every
    later interruption leaves a store ``sidegraph-migrate`` (while ``HEAD``'s marker is below 2)
    or ``sidegraph-compact --settled-days 0`` completes. Run it on the default branch with the
    store committed; it never commits. Exit 0 on a completed run, 1 on a refusal (nothing
    written, a store that does not open included), a stop, a busy store or a failed read or
    write (an I/O error).
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.1)
    """
    from .maintenance import render_report
    from .migrate import MigrationRefused, migrate

    parser = argparse.ArgumentParser(
        prog="sidegraph-migrate",
        description="Switch a store to format 2 (packed shard files), then fold every "
        "per-record file and archive segment into the shards. Publishes the format marker "
        "first, so an interrupted run is finished by running this again or "
        "`sidegraph-compact --settled-days 0`. Run on the default branch with .sidegraph/ "
        "committed; it never commits.",
    )
    parser.add_argument("--db", default=None, help=_DB_HELP)
    parser.add_argument(
        "--shards",
        type=int,
        choices=(16, 64, 256),
        default=64,
        help="number of shard files for a store that has none yet (default 64); a store that "
        "already holds shard files keeps the count they show",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="check the entry conditions and list what the migration would do; write "
        "nothing, the format marker included",
    )
    parser.add_argument(
        "--any-branch",
        action="store_true",
        help="run on a branch other than the repository's default branch",
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db)
    root = Path(args.db)
    try:
        refuse_outside_store_link(root)
    except StoreLinkRefused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    if not (root / "format").exists() and _not_a_store(root) and not has_shard_files(root):
        print(f"no store at {args.db}: sidegraph-migrate never creates one", file=sys.stderr)
        return 1
    try:
        report = migrate(root, shards=args.shards, dry_run=args.dry_run, any_branch=args.any_branch)
    except MigrationRefused as e:
        for reason in e.reasons:
            print(f"refused: {reason}", file=sys.stderr)
        return 1
    except maintenance_clock.ClockError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error) as e:
        if _is_busy(e):
            print(f"cannot migrate ({args.db}): the store is busy, try again", file=sys.stderr)
        else:
            print(f"cannot migrate ({args.db}): {e}", file=sys.stderr)
            if _marker_switched(root):
                print(
                    "The format marker is already switched: run sidegraph-migrate again to finish.",
                    file=sys.stderr,
                )
        return 1
    print(render_report(report), end="")
    _echo_stop_reasons(report)
    return 1 if report.stopped else 0


def _echo_stop_reasons(report: MaintenanceReport) -> None:
    """A stopped run exits 1 with its report on stdout; the reasons also go to stderr, so a
    caller that discards stdout still sees why (the one-stream rule: messages on stderr)."""
    if report.stopped:
        print(f"Stopped: {report.stopped}", file=sys.stderr)
    if report.checks_stopped:
        print(f"Drift checks stopped: {report.checks_stopped}", file=sys.stderr)


def _marker_switched(root: Path) -> bool:
    """Whether the store's marker is major 2 (a run that failed after step 1 left it so)."""
    try:
        marker = store_marker(root)
    except Exception:
        return False
    return marker is not None and marker.major == 2


def _not_a_store(root: Path) -> bool:
    """A path that holds no store and no legacy data: missing, or a directory with no marker
    and no record. ``sidegraph-compact`` refuses it instead of creating a store there."""
    if root.is_file():
        return False  # a legacy single-file store: opening it is refused with a message
    if not root.is_dir():
        return True
    return not (root / "decisions.db").is_file() and not store_has_any_records(root)


def _format2_dry_run_blocker(root: Path) -> str | None:
    """Why a dry run on this format-2 store could not leave tracked content untouched: opening
    a ``Store`` writes a missing ``.gitignore`` or stamping marker. The derived ``index.db*``
    and empty record directories are not tracked content and are not a reason."""
    if not (root / GITIGNORE_NAME).exists():
        return f"{root} lacks {GITIGNORE_NAME}, and opening it would create it"
    if not (root / STAMPING_MARKER_NAME).is_file() and not store_has_any_records(root):
        return f"{root} holds no record yet, and opening it would write {STAMPING_MARKER_NAME}"
    return None


def _is_busy(exc: BaseException) -> bool:
    """Whether ``exc`` says another writer holds the store: ``StoreBusyError`` or SQLite's
    locked/busy ``OperationalError``."""
    return isinstance(exc, StoreBusyError) or (
        isinstance(exc, sqlite3.OperationalError)
        and ("locked" in str(exc).lower() or "busy" in str(exc).lower())
    )


def _compact_format2(args: argparse.Namespace) -> int:
    """The format-2 flow of ``sidegraph-compact``: ``Store.maintain`` plus the default-branch
    condition, which this command owns. Exit 0 on a completed run, 1 on a refusal or a stop
    (the reason is printed) and when the store cannot be opened or written or is busy. Every
    refusal happens before the store is opened.
    # see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.2)
    """
    if args.older_than is not None:
        print(
            "--older-than applies to the pre-0.17 layout only; this store is format 2: "
            "use --settled-days DAYS",
            file=sys.stderr,
        )
        return 1
    settled_days = 7 if args.settled_days is None else args.settled_days
    if settled_days < 0:
        print(f"--settled-days must be >= 0 (got {settled_days})", file=sys.stderr)
        return 1
    try:
        wt = maintenance_clock.resolve_work_tree(args.db)
        if wt is not None and not args.any_branch:
            refusal = maintenance_clock.branch_refusal(wt)
            if refusal is not None:
                print(f"refused: {refusal}", file=sys.stderr)
                return 1
    except maintenance_clock.ClockError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    if args.dry_run:
        blocker = _format2_dry_run_blocker(Path(args.db))
        if blocker is not None:
            print(f"refused: a dry run writes nothing, and {blocker}", file=sys.stderr)
            return 1
    try:
        store = Store(args.db)
    except Exception as e:
        if _is_busy(e):
            print(f"cannot compact ({args.db}): the store is busy, try again", file=sys.stderr)
        else:
            print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    try:
        report = store.maintain(
            settled_days=settled_days,
            dry_run=args.dry_run,
            any_branch=args.any_branch,
            fold_checks=True,
        )
    except maintenance_clock.ClockError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    except sqlite3.Error as e:
        if _is_busy(e):
            print(f"cannot compact ({args.db}): the store is busy, try again", file=sys.stderr)
        else:
            print(f"cannot compact ({args.db}): {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"cannot compact ({args.db}): {e}", file=sys.stderr)
        return 1
    finally:
        store.close()
    print(render_report(report), end="")
    _echo_stop_reasons(report)
    return 1 if report.stopped or report.checks_stopped else 0


def _compact_format1(args: argparse.Namespace, store: Store) -> int:
    """The format-1 flow of ``sidegraph-compact``, unchanged: terminal-only archive segments."""
    # A compaction is a mutation and stays strict about the archive: the store opens over a
    # segment with an unreadable line, so the refusal (naming the segment and the line)
    # arrives here and not from ``Store()``.
    # see design/superpowers/specs/2026-10-03-store-survives-a-bad-file-design.md (D4)
    try:
        report = store.compact(older_than_days=args.older_than, dry_run=args.dry_run)
    except ValueError as e:
        print(f"cannot compact ({args.db}): {e}", file=sys.stderr)
        return 1

    if args.dry_run:
        for item in report.items:
            print(f"{item.ulid}  {item.kind}  {item.status}  {item.title}")
        if (
            not report.items
            and report.skipped_age_filtered == 0
            and report.domains_excluded_age_unknown == 0
            and report.cleaned_up_hot_files == 0
            and report.kept_hot_files == 0
        ):
            print("nothing to compact")
            return 0
        print(
            f"\nwould compact {report.total_compacted} record(s) "
            f"({report.decisions_compacted} decisions, {report.domains_compacted} domains); "
            f"{report.skipped_age_filtered} skipped (not terminal enough)"
        )
        if report.domains_excluded_age_unknown:
            print(f"{report.domains_excluded_age_unknown} domain(s) excluded: terminal age unknown")
        if report.cleaned_up_hot_files:
            print(
                f"would also remove {report.cleaned_up_hot_files} leftover hot file(s) "
                "already durably archived by a prior, interrupted compact run"
            )
        if report.kept_hot_files:
            print(
                f"would keep {report.kept_hot_files} hot file(s): their content is not fully "
                "represented in the archive"
            )
        return 0

    if (
        report.total_compacted == 0
        and report.cleaned_up_hot_files == 0
        and report.kept_hot_files == 0
    ):
        parts = []
        if report.skipped_age_filtered:
            parts.append(f"{report.skipped_age_filtered} skipped (not terminal enough)")
        if report.domains_excluded_age_unknown:
            parts.append(
                f"{report.domains_excluded_age_unknown} domain(s) excluded: terminal age unknown"
            )
        if parts:
            print("nothing to compact; " + "; ".join(parts))
        else:
            print("nothing to compact")
        return 0

    if report.segment_path:
        print(
            f"compacted {report.total_compacted} record(s) into {report.segment_path} "
            f"({report.decisions_compacted} decisions, {report.domains_compacted} domains); "
            f"{report.skipped_age_filtered} skipped (not terminal enough)"
        )
    else:
        print(f"compacted 0 record(s); {report.skipped_age_filtered} skipped (not terminal enough)")
    if report.domains_excluded_age_unknown:
        print(f"{report.domains_excluded_age_unknown} domain(s) excluded: terminal age unknown")
    if report.cleaned_up_hot_files:
        print(
            f"cleaned up {report.cleaned_up_hot_files} leftover hot file(s) from an "
            "interrupted prior compact run"
        )
    if report.kept_hot_files:
        print(
            f"kept {report.kept_hot_files} hot file(s): their content is not fully represented "
            "in the archive"
        )
    return 0


def require_main(argv: list[str] | None = None) -> int:
    """``sidegraph-require`` — make the store refuse Sidegraph versions below ``--sidegraph``.

    Rewrites ``<store>/format`` as ``sidegraph-store 1.0.0`` plus ``requires-sidegraph >=
    <version>`` (``Store.raise_requirement``, under the store's writer reservation) and prints
    the commit command. Refuses a version that is not ``X.Y.Z``, one above this Sidegraph's own
    version, and one below the store's current requirement; asking for the current requirement
    again changes nothing. Never creates a store: one without a ``format`` marker is
    refused. Exit 0 on success (a no-op included), 1 when refused or when there is no store.
    # see design/superpowers/specs/2026-10-14-graphify-upgrade-design.md (D6)
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-require",
        description="Make the store refuse Sidegraph versions older than --sidegraph. "
        "Rewrites .sidegraph/format; commit it. Never lowers a requirement.",
    )
    parser.add_argument(
        "--sidegraph",
        required=True,
        metavar="X.Y.Z",
        help="the lowest Sidegraph release that may use this store (at most this one's version)",
    )
    parser.add_argument("--db", default=None, help=_INSPECT_DB_HELP)
    args = parser.parse_args(argv)
    # Reject before touching any path: a bad flag must not affect anything.
    if not is_release_version(args.sidegraph):
        print(
            f"sidegraph-require: --sidegraph must be a release version X.Y.Z, got "
            f"{args.sidegraph!r}",
            file=sys.stderr,
        )
        return 1
    db_path = Path(resolve_store_path(args.db, warn_on_create=False))
    try:
        refuse_outside_store_link(db_path)
    except StoreLinkRefused as e:
        print(f"sidegraph-require: {e}", file=sys.stderr)
        return 1
    if not path_is_file(db_path / "format"):
        print(
            f"sidegraph-require: no store at {db_path} — run `sidegraph-init` first",
            file=sys.stderr,
        )
        return 1
    try:
        with Store(db_path) as store:
            change = store.raise_requirement(args.sidegraph)
    except (ValueError, OSError, sqlite3.Error) as e:
        print(f"sidegraph-require: {e}", file=sys.stderr)
        return 1
    if change.previous == change.required:
        print(f"{change.marker} already requires Sidegraph >= {change.required}; nothing changed.")
        return 0
    before = change.previous or "no requirement"
    print(f"{change.marker}: Sidegraph >= {change.required} is now required (before: {before}).")
    print("Commit it. Teammates on an older Sidegraph update it, then restart their sessions:")
    print(
        f"  git add {shlex.quote(change.marker.as_posix())} && git commit -m "
        f'"chore(sidegraph): require Sidegraph >= {change.required}"'
    )
    return 0


def _operational_error(message: str, report: dict[str, object] | None) -> int:
    """The exit-1 path of every ``--json`` command: the message on stderr, and under ``--json``
    (``report`` not None) also one JSON object on stdout — ``report``'s keys plus ``error``,
    the same message — so a CI step parsing stdout always gets JSON. ``report`` is ``{}``
    unless the success shape has keys an aborted run can honestly fill (verify, doctor).
    See docs/reference/cli.md, "Exit codes and streams"."""
    print(message, file=sys.stderr)
    if report is not None:
        print(json.dumps({**report, "error": message}, indent=2))
    return 1


def _json_error(as_json: bool) -> dict[str, object] | None:
    """The ``report`` for :func:`_operational_error` of a command whose error object carries
    only ``error``."""
    return {} if as_json else None


def _violation_dicts(violations: list[Violation]) -> list[dict[str, str]]:
    return [{"code": v.code, "path": v.path, "detail": v.detail} for v in violations]


def verify_main(argv: list[str] | None = None) -> int:
    """``sidegraph-verify`` — store integrity lint (design/superpowers/specs/
    2026-07-11-ci-integrity-design.md ruling 2). Two layers, combined into one report:

    - **Snapshot layer** (always runs): reads the store's canonical files directly
      (``verify.verify_snapshot`` — pure read, no ``Store()``, so a lint run can never
      itself write to ``index.db``) and reports every schema/
      referential-integrity violation found.
    - **Transition layer** (``--against <git-ref>``, additive): ``verify.verify_against``
      classifies every store file that changed vs ``<git-ref>`` against the store's OWN
      write rules (git plumbing via subprocess — ``git diff``/``git show``). Its violations
      are appended to the snapshot layer's, under the same report and exit contract.

    Like the other inspection commands (``sidegraph-doctor``, ``sidegraph-stats``), it
    refuses a missing/unreadable store directory instead of auto-creating one:
    ``verify_snapshot`` raises, and that is the operational-error exit path
    (1) — a lint has nothing to lint if there is nothing to open, and silently creating an
    empty store just to report "clean" would be actively misleading in CI. Likewise,
    ``--against`` on a store dir outside any git repository, or against an unresolvable
    ``<git-ref>``, is also an operational error (exit 1) — never a violation (design ruling
    2: "Not-a-git-repo / unknown ref -> operational error").

    ``--json`` prints ``{"clean": bool, "violations": [{"code", "path", "detail"}, ...]}`` as
    one JSON object to stdout — nothing else — same "pure JSON on stdout" convention as
    ``sidegraph-sync --json``; on an operational error it is that object with ``clean`` false,
    the violations found before the error, and an ``error`` key (``_operational_error``). Human
    output (the default) is one line per violation, ``<code>  <path>  <detail>``, then a
    one-line summary.

    Exit contract: 0 clean, 1 operational error (unreadable store dir / bad git ref), 2
    violations found.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-verify",
        description="Lint the decision store's canonical files against its write-path "
        "invariants (schema, validity windows, supersedes chains, referential integrity, "
        "ULID uniqueness across hot files and archive segments); --against additionally "
        "checks that every store file changed vs a git ref was mutated legally.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=_INSPECT_DB_HELP,
    )
    parser.add_argument(
        "--against",
        default=None,
        metavar="GIT_REF",
        help="also run the transition layer: classify every store file changed vs GIT_REF "
        "against the store's own write rules (git diff/git show; CI mode)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print {'clean', 'violations'} as one JSON object to stdout (nothing else)",
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db, warn_on_create=False)

    try:
        violations = verify_snapshot(args.db)
    except Exception as e:
        return _operational_error(
            f"store not readable ({args.db}): {e}",
            {"clean": False, "violations": []} if args.json else None,
        )

    if args.against is not None:
        try:
            violations = violations + verify_against(args.db, args.against)
        except Exception as e:
            return _operational_error(
                f"verify --against {args.against!r} failed: {e}",
                {"clean": False, "violations": _violation_dicts(violations)} if args.json else None,
            )

    if args.json:
        # Pure JSON on stdout — nothing else — mirrors sidegraph-sync --json.
        print(
            json.dumps(
                {
                    "clean": not violations,
                    "violations": [
                        {"code": v.code, "path": v.path, "detail": v.detail} for v in violations
                    ],
                },
                indent=2,
            )
        )
    else:
        for v in violations:
            print(f"{v.code}  {v.path}  {v.detail}")
        if symlinked_internals(Path(args.db)):
            print(SYMLINK_STOP_NOTE)  # the run stopped at the links (verify_snapshot)
        if violations:
            print(f"{len(violations)} violation(s)")
        else:
            print("clean")

    return 2 if violations else 0


# The skipped checks that read binding statuses, hence that a cold (not yet synced) index withholds.
_STATUS_CHECKS = frozenset({"binding-status", "orphaned-records"})


def doctor_main(argv: list[str] | None = None) -> int:
    """``sidegraph-doctor`` — one-stop store health: strict verify + advisory curation.

    See design/superpowers/specs/2026-07-23-sidegraph-doctor-design.md. Composes the two
    halves rather than reimplementing either:

    - **Strict section**: ``verify.verify_snapshot`` (+ ``verify.verify_against`` when
      ``--against`` is given) — exactly what ``sidegraph-verify`` runs, same
      operational-error rules (a missing store is never auto-created; a bad git ref or a
      store outside any git repo is exit 1, never a violation).
    - **Advisory section**: ``doctor.curate`` — curation findings that never gate by
      default; ``--check`` escalates them to exit 2, mirroring ``sidegraph-sync
      --check``. A skipped check (no usable index.db, or binding statuses not yet computed
      for the current graph) affects neither exit code nor
      cleanliness, even under ``--check``.

    ``--json`` prints ``{"clean", "violations", "findings", "skipped"}`` (plus
    ``drift_groups`` when per-record code-drift is grouped) as one JSON
    object to stdout — nothing else (the sidegraph-verify/-sync convention). ``clean``
    is true only when violations AND findings are both empty. On an operational error
    ``--json`` still prints one object: those keys, ``clean`` false, no findings, and an
    ``error`` key (``_operational_error``). Exit contract: 0 healthy
    (advisory findings alone stay 0 without ``--check``), 1 operational error (including
    a negative ``--stale-days`` or one too large to date, rejected before the store is
    touched — same hard-usage
    treatment as ``sidegraph-import --limit``), 2 strict violations or, with ``--check``,
    advisory findings other than :data:`doctor.CHECK_EXEMPT_CODES` (``maintenance-due``,
    ``deprecated-auto-accept``, ``superseded-no-live-successor``, ``domain-split``,
    ``refresh-hook-missing``).
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-doctor",
        description="Store health: sidegraph-verify's strict snapshot (+ optional "
        "--against transition layer) plus advisory curation lint. The lint covers the "
        "records and their anchors (dangling records, degraded or orphaned bindings and "
        "records, unreferenced or duplicate entities, stale proposals, expired-but-open "
        "validity), how current they are (code drift, never-surfaced decisions, stale "
        "agent instructions, unratified accepts) and the integrity checks (stale graph, "
        "graph built from a subdirectory, uncommitted store files, plugin off in "
        "subdirectories). Advisory findings never fail the run unless --check.",
    )
    parser.add_argument("--db", default=None, help=_INSPECT_DB_HELP)
    parser.add_argument(
        "--against",
        default=None,
        metavar="GIT_REF",
        help="also run verify's transition layer vs GIT_REF (same semantics as "
        "sidegraph-verify --against)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="advisory findings also exit 2, except the exempt findings (maintenance-due, "
        "deprecated-auto-accept, superseded-no-live-successor, domain-split, refresh-hook-missing) "
        "(default: report only; skipped checks never fail)",
    )
    parser.add_argument(
        "--stale-days",
        type=int,
        default=30,
        metavar="N",
        help="stale-proposal threshold: flag proposals strictly older than N days (default 30)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print {'clean','violations','findings','skipped'} (plus 'drift_groups' when "
        "per-record code-drift is grouped) as one JSON object to stdout (nothing else)",
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="one code-drift line per record, as before: restores the flat listing and skips "
        "the grouping by file",
    )
    parser.add_argument(
        "--graph",
        default=None,
        help="graph.json path, used for the graph-root-mismatch and graph-stale checks "
        "(read-only; missing or unreadable skips them and says so)",
    )
    args = parser.parse_args(argv)

    def error_report(violations: list[Violation]) -> dict[str, object] | None:
        if not args.json:
            return None
        return {
            "clean": False,
            "violations": _violation_dicts(violations),
            "findings": [],
            "skipped": ["advisory-checks"],  # as the early stop below reports it
        }

    if args.stale_days < 0:
        # Reject before touching the store — a bad flag must not affect anything.
        return _operational_error(
            f"--stale-days must be >= 0, got {args.stale_days}", error_report([])
        )
    try:
        # The subtraction curate's stale-proposal check makes: refuse a threshold it overflows.
        datetime.now(UTC) - timedelta(days=args.stale_days)
    except OverflowError:
        return _operational_error(
            f"--stale-days is too large to date, got {args.stale_days}", error_report([])
        )
    args.db = resolve_store_path(args.db, warn_on_create=False)

    try:
        violations = verify_snapshot(args.db)
    except Exception as e:
        return _operational_error(f"store not readable ({args.db}): {e}", error_report([]))
    if args.against is not None:
        try:
            violations = violations + verify_against(args.db, args.against)
        except Exception as e:
            return _operational_error(
                f"doctor --against {args.against!r} failed: {e}", error_report(violations)
            )

    stop_note: str | None = None
    if symlinked_internals(Path(args.db)):
        # Verify stopped at the links; the advisory checks read records and would read through
        # them too, so report the violations and say what was skipped (never a clean pass).
        stop_note = SYMLINK_STOP_NOTE
    else:
        try:
            check_store_requirement(Path(args.db))
        except StoreRequirementError as e:
            # A store this version may not read (spec D6): verify reported its marker code
            # above, and the advisory checks read its index and records, so they do not run.
            stop_note = f"remaining checks skipped ({e})"
        except OSError:
            pass  # an unreadable marker is verify's unknown-schema-version, listed above
    if stop_note is not None:
        if args.json:
            print(
                json.dumps(
                    {
                        "clean": False,
                        "violations": [
                            {"code": v.code, "path": v.path, "detail": v.detail} for v in violations
                        ],
                        "findings": [],
                        "skipped": ["advisory-checks"],
                    },
                    indent=2,
                )
            )
        else:
            for v in violations:
                print(f"{v.code}  {v.path}  {v.detail}")
            print(stop_note)
            print(f"{len(violations)} violation(s), 0 finding(s)")
        return 2

    graph: Path | None = None
    try:
        graph = _resolve_cli_graph(args.graph, args.db)
        _graph_hint(args.graph, graph)
        reader: GraphifyReader | None = GraphifyReader(str(graph))
    except Exception:
        # Same "missing graph is fine" convention every other command with a --graph
        # default uses — the graph-root-mismatch and graph-stale checks that read it just
        # don't run, and the report says so (a skip, never a finding: --check
        # would otherwise exit 2 in every CI job that runs doctor without a graph).
        reader = None

    # The registry's index checks read a read-only connection that doctor hands over and closes;
    # without a usable index.db they are skipped, with the text the other index checks use.
    # see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D6)
    # A reloaded index reads every binding live until a sync recomputes the statuses: the orphan
    # check has nothing to say then, and the sync is what the skipped text already tells to run.
    index = open_curation_index(args.db)
    try:
        # The host-wiring checks come from the host seam, so doctor.py stays free of it; only
        # the ones listed for the doctor surface run.
        # see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D3)
        from .host.hooks import host_checks

        report = curate(
            args.db,
            stale_days=args.stale_days,
            reader=reader,
            index=index,
            host_checks=host_checks(StoreLocation(str(args.db), None)),
            group_drift=not args.flat,
        )
        try:
            statuses_known = index is not None and binding_statuses_computed(index)
        except sqlite3.Error:  # an unreadable index is a skipped check, never a crash
            statuses_known = False
        index_usable = index is not None
    except OSError as e:
        # The advisory checks read records verify has already walked; one that fails on the
        # file system now is the operational error verify would have reported.
        return _operational_error(f"store not readable ({args.db}): {e}", error_report(violations))
    finally:
        if index is not None:
            index.close()
    skipped = report.skipped + ([] if statuses_known else ["orphaned-records"])

    grouped = report.drift_groups if report.drift_groups and report.drift_groups.groups else None
    if args.json:
        stamps = drift_first_seen(Path(args.db))
        # Pure JSON on stdout — nothing else — mirrors sidegraph-verify --json.
        document: dict[str, object] = {
            "clean": not violations and not report.findings,
            "violations": [
                {"code": v.code, "path": v.path, "detail": v.detail} for v in violations
            ],
            "findings": [
                {
                    "code": f.code,
                    "path": f.path,
                    "detail": f.detail,
                    "record_id": f.record_id,
                    "record_type": f.record_type,
                    "first_seen": stamps.get(f.record_id or "") if f.code == CODE_DRIFT else None,
                }
                for f in report.findings
            ],
            "skipped": skipped + (["graph"] if reader is None else []),
        }
        if grouped is not None:
            document["drift_groups"] = grouped.to_dict()
        print(json.dumps(document, indent=2))
    else:
        for v in violations:
            print(f"{v.code}  {v.path}  {v.detail}")
        block_done = False
        for f in report.findings:
            if grouped is not None and f.code == CODE_DRIFT:
                # Grouped: the record-less notes keep their exact lines, then one block stands
                # in for the per-record lines, at the position of the first code-drift finding.
                if not block_done:
                    block_done = True
                    for note in report.findings:
                        if note.code == CODE_DRIFT and note.record_id is None:
                            print(f"{note.code}  {note.path}  {note.detail}")
                    from .drift_groups import render_groups_text

                    for line in render_groups_text(grouped):
                        print(line)
                continue
            subject = f"  {f.record_type}:{f.record_id}" if f.record_id is not None else ""
            print(f"{f.code}{subject}  {f.path}  {f.detail}")
        stamp_note = None if index_usable else index_stamp_note(args.db)
        if stamp_note is not None:
            print(f"index checks withheld: {stamp_note}")
        for name in skipped:
            if index_usable and name in _STATUS_CHECKS:
                # A status check skipped over a usable index can only be the cold case; the
                # text names no cause (the flag has several setters).
                print(
                    f"{name} check skipped (binding statuses are not computed for the "
                    "current graph — run sidegraph-sync)"
                )
            else:
                print(f"{name} check skipped (no usable index.db — run sidegraph-sync)")
        # Informational lines (never findings, never the exit code, absent from --json):
        # time-to-ratify, the D5 auto-ratification audit, and spelling twins. Computed in
        # doctor.py; an unusable record is skipped there, and any other error is a bug and
        # propagates.
        for line in ratification_info_lines(args.db):
            print(line)
        for line in spelling_twin_lines(args.db):
            print(line)
        if reader is None:
            # Not the text above, which blames the index, and not a finding: see the comment
            # where the reader is opened. Last before the summary line.
            print(
                f"graph checks skipped (no code graph at {graph or 'the default path'} — build "
                f"it from the repository root by running {githooks.GRAPH_REBUILD})"
            )
        if violations or report.findings:
            print(f"{len(violations)} violation(s), {len(report.findings)} finding(s)")
        else:
            print("clean")

    if violations:
        return 2
    if args.check and any(f.code not in CHECK_EXEMPT_CODES for f in report.findings):
        return 2
    return 0


def viz_main(argv: list[str] | None = None) -> int:
    """``sidegraph-viz`` — render a read-only graph of the owned decision/fact store.

    Writes ``<out>.html`` (a self-contained, offline interactive vis-network page) and
    ``<out>.json`` (the same ``{nodes, edges, stats}`` shape). Nodes are decisions, facts, and
    the entities they anchor to; anchor edges are colored by status (live/degraded/orphaned),
    plus supersede chains and fact->decision (supports) links. Diagnostic footer counts
    orphaned/degraded bindings and dangling (unanchored) records.

    ``--json`` prints the graph JSON to stdout and writes no file. ``--only-problems`` keeps
    only the subgraph touching a degraded/orphaned binding or a dangling record.
    ``--no-superseded`` omits terminal-status records (shown dimmed by default). Truncation
    past ``--max-nodes`` is warned on stderr and recorded in ``stats.truncated`` — never
    silent. Exit 0 on success (a store WITH problems still exits 0 — the problems are the
    output), 1 on an operational error (uninitialized store, a store that cannot be opened,
    unwritable output); under ``--json`` it prints one ``{"error": <message>}`` object too.

    # see design/superpowers/specs/2026-07-12-decision-graph-viz-design.md
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-viz",
        description="Render a read-only interactive graph of the decision/fact store.",
    )
    parser.add_argument("--db", default=None, help=_DB_HELP)
    parser.add_argument(
        "--out",
        default="sidegraph-graph",
        help="output base path; writes <out>.html and <out>.json (default: sidegraph-graph)",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="open the written HTML in the default browser",
    )
    parser.add_argument(
        "--only-problems",
        action="store_true",
        help="only the subgraph touching a degraded/orphaned binding or a dangling record",
    )
    parser.add_argument(
        "--no-superseded",
        dest="include_superseded",
        action="store_false",
        help="omit superseded/rejected/deprecated records (default: shown, dimmed)",
    )
    parser.add_argument(
        "--max-nodes",
        type=int,
        default=800,
        help="cap node count; excess is truncated (lowest-priority first) and reported",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the graph JSON to stdout (nothing else) and write no HTML",
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db, warn_on_create=False)

    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        return _operational_error(f"store not readable ({args.db}): {e}", _json_error(args.json))
    if not _looks_already_initialized(Path(args.db)):
        return _operational_error(
            f"no store at {args.db} — run `sidegraph-init` first", _json_error(args.json)
        )

    try:
        store = Store(args.db)
    except Exception as e:
        display_path = " ".join(str(args.db).split())
        message = " ".join(str(e).split())
        return _operational_error(
            f"store not readable ({display_path}): {message}", _json_error(args.json)
        )
    try:
        graph = build_graph(
            store,
            include_superseded=args.include_superseded,
            only_problems=args.only_problems,
            max_nodes=args.max_nodes,
        )
    except (ValidationError, sqlite3.Error, OSError) as e:
        # An index that opens but holds a row that does not read, or a store file the read
        # fails on, is the same unreadable store; any other builder error is a bug and
        # propagates.
        display_path = " ".join(str(args.db).split())
        message = " ".join(str(e).split())
        return _operational_error(
            f"store not readable ({display_path}): {message}", _json_error(args.json)
        )

    if args.json:
        print(json.dumps(to_json(graph), indent=2))
        return 0

    out_html = Path(f"{args.out}.html")
    out_json = Path(f"{args.out}.json")
    try:
        out_html.write_text(to_html(graph), encoding="utf-8")
        out_json.write_text(json.dumps(to_json(graph), indent=2), encoding="utf-8")
    except OSError as e:
        print(f"cannot write output ({args.out}): {e}", file=sys.stderr)
        return 1

    st = graph.stats
    print(
        f"wrote {out_html} ({st.decisions} decisions, {st.facts} facts, "
        f"{st.entities} entities; {st.orphaned_bindings} orphaned, "
        f"{st.degraded_bindings} degraded, {st.dangling_records} dangling)"
    )
    if st.truncated:
        print(
            f"warning: truncated {st.truncated} node(s) past --max-nodes={args.max_nodes}",
            file=sys.stderr,
        )
    if args.open_browser:
        webbrowser.open(out_html.resolve().as_uri())
    return 0


def stats_main(argv: list[str] | None = None) -> int:
    """``sidegraph-stats`` — one screen of local usage statistics.

    Read-only. Reports how often memory was asked for in the window, how much of the code
    being worked in carries memory, what the store holds, and anchor health. It states what
    was shown, asked and touched — never what was improved or prevented (spec D2).

    ``--json`` prints the serialized report and nothing else; a figure the text withholds
    (recording off, no render journal, no readable graph) is ``null`` there, never a zero.
    On an operational error it prints one ``{"error": <message>}`` object instead.
    Exit 0 on success (a silent
    store still exits 0 — the silence is the output), 1 on an operational error: a bad
    ``--window``, no store index (never created here), an index SQLite cannot read, or a
    record row in it that does not parse (named by table and record id). An
    index from before the render journal, and a graph that is missing or unreadable, are
    not errors — they are stated in the report.

    # see design/superpowers/specs/2026-09-18-usage-stats-design.md
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-stats",
        description="One screen of local usage statistics: how often memory was asked for, "
        "how much of the code worked in carries it, and what the store holds.",
    )
    parser.add_argument("--db", default=None, help=_STATS_DB_HELP)
    parser.add_argument(
        "--window",
        type=int,
        default=30,
        metavar="DAYS",
        help="days of journal to report on (default 30, the journal's retention)",
    )
    parser.add_argument(
        "--graph",
        default=None,
        help="graph.json path (read-only; missing or unreadable is reported, not an error). "
        "Default: $SIDEGRAPH_GRAPH or graphify-out/graph.json, resolved against the store's "
        "project root; a path you type resolves against the shell's directory",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the report as one JSON object to stdout (nothing else)",
    )
    args = parser.parse_args(argv)

    # Reject before touching any path — a bad flag must not affect anything. The subtraction
    # is the same one `build_report` makes, so a window it would overflow on is refused here
    # rather than surfacing as a traceback from inside the aggregator.
    try:
        if args.window <= 0:
            raise ValueError
        datetime.now(UTC) - timedelta(days=args.window)
    except (ValueError, OverflowError):
        return _operational_error(
            f"--window must be a positive number of days, got {args.window}", _json_error(args.json)
        )

    store_dir = Path(resolve_store_path(args.db, warn_on_create=False))
    try:
        refuse_outside_store_link(store_dir)
    except StoreLinkRefused as e:
        return _operational_error(
            f"cannot read the store ({store_dir}): {e}", _json_error(args.json)
        )
    index = store_dir / "index.db"
    # os.stat, not path_is_file alone: 3.14 reads an unsearchable directory as "missing".
    try:
        os.stat(index)
    except (FileNotFoundError, NotADirectoryError):
        return _operational_error(
            f"no store index at {index} — run `sidegraph-init` first", _json_error(args.json)
        )
    except OSError as e:
        return _operational_error(
            f"cannot read the store index ({index}): {e}", _json_error(args.json)
        )
    if not path_is_file(index):
        return _operational_error(
            f"no store index at {index} — run `sidegraph-init` first", _json_error(args.json)
        )
    try:
        require_listable_record_dirs(store_dir)
    except OSError as e:
        # The index is fine; a record directory is not: unlistable (chmod it), or a symlink
        # loop or an I/O error that the probe passes on as it is.
        return _operational_error(
            f"cannot read the store ({e.filename or store_dir}): {e.strerror or e}",
            _json_error(args.json),
        )

    graph_path = _resolve_cli_graph(args.graph, store_dir)
    _graph_hint(args.graph, graph_path)
    try:
        report = build_report(
            store_dir,
            graph_path if path_exists(graph_path) else None,
            window_days=args.window,
            cited_back=read_cited_back,
            hook_runs=read_hook_runs,
        )
    except (sqlite3.Error, PermissionError) as e:
        return _operational_error(
            f"cannot read the store index ({index}): {e}", _json_error(args.json)
        )
    except StoreRequirementError as e:
        return _operational_error(
            f"cannot read the store ({store_dir}): {e}", _json_error(args.json)
        )
    except UnreadableRecordError as e:
        # Named by table and record id: the message is all the person has to go on.
        return _operational_error(
            f"cannot read the store index ({index}): {e}", _json_error(args.json)
        )
    except OSError as e:
        # The record walk (listing and stat of canonical files) failed past the probe above.
        return _operational_error(
            f"cannot read the store ({e.filename or store_dir}): {e.strerror or e}",
            _json_error(args.json),
        )

    # Both renderers are newline-terminated; a `print` here would double it.
    sys.stdout.write(render_json(report) if args.json else render_text(report))
    return 0


def export_okf_main(argv: list[str] | None = None) -> int:
    """``sidegraph-export-okf`` — project the store into an OKF v0.1 bundle (one-way).

    Writes ``--out`` (default ``okf-bundle/``) as an exact snapshot: every Decision and
    Fact (full append-only history, superseded included), domains collapsed one-per-slug,
    and the entities decisions anchor to — OKF concept files with YAML frontmatter and
    bundle-absolute cross-links. Deterministic: same store ⇒ byte-identical bundle. The
    out dir is only ever replaced when empty or marked ``generator: sidegraph`` in its
    root ``index.md``, and normally only once the new bundle is complete. A mount point, an
    ``--out`` that is the current directory, an unwritable, missing or non-directory parent,
    or a previous export that cannot be renamed aside is written in place instead, and a
    write failure there can leave a partial export. A symlinked out dir and anything else
    are refused. Exit 0 on success, 1 on an operational error (uninitialized
    store — never auto-created; a store that cannot be opened; refused or unwritable out dir
    or its parent).

    # see design/superpowers/specs/2026-07-23-okf-export-design.md and
    # design/superpowers/specs/2026-09-29-okf-export-safe-write-design.md
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-export-okf",
        description="Export the decision store as an OKF v0.1 markdown bundle (one-way).",
    )
    parser.add_argument("--db", default=None, help=_DB_HELP)
    parser.add_argument(
        "--out", default="okf-bundle", help="bundle output directory (default: okf-bundle)"
    )
    args = parser.parse_args(argv)
    args.db = resolve_store_path(args.db, warn_on_create=False)

    try:
        refuse_outside_store_link(args.db)
    except StoreLinkRefused as e:
        print(f"store not readable ({args.db}): {e}", file=sys.stderr)
        return 1
    if not _looks_already_initialized(Path(args.db)):
        print(f"no store at {args.db} — run `sidegraph-init` first", file=sys.stderr)
        return 1

    try:
        store = Store(args.db)
    except Exception as e:
        display_path = " ".join(str(args.db).split())
        message = " ".join(str(e).split())
        print(f"store not readable ({display_path}): {message}", file=sys.stderr)
        return 1
    bundle = build_bundle(store)
    out_dir = Path(args.out)
    try:
        write_bundle(bundle, out_dir)
    except (OSError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 1

    def _count(section: str) -> int:
        return sum(1 for p in bundle if p.startswith(f"{section}/") and p != f"{section}/index.md")

    print(
        f"wrote {out_dir}/ ({_count('decisions')} decisions, {_count('facts')} facts, "
        f"{_count('domains')} domains, {_count('entities')} entities)"
    )
    return 0


_PREPARE_COMMIT_MSG_USAGE = (
    "usage: sidegraph-prepare-commit-msg [-h] <message-file> [<source> [<sha1>]]\n"
    "git's prepare-commit-msg hook: comments candidate Sidegraph-Decision trailers into the\n"
    "commit message template. git runs it, not you. Documented in docs/reference/cli.md.\n"
)


def prepare_commit_msg_main(argv: list[str] | None = None) -> int:
    """``sidegraph-prepare-commit-msg`` — git's ``prepare-commit-msg`` hook (design/
    superpowers/specs/2026-08-07-git-bindings-design.md §1). Comments candidate
    ``Sidegraph-Decision:`` trailers into the commit message template for the human (or
    agent) to uncomment — never auto-appended (design non-goal: permanent wrong
    attribution in an immutable trailer is the failure mode this gates against).

    Argument contract (review M6, measured): git invokes a prepare-commit-msg hook as
    ``<message-file> [<source> [<sha1>]]`` — a plain ``git commit`` passes exactly ONE
    arg (source absent). This hook acts only when ``source`` is absent or
    ``"template"``; every other source (``message``/``merge``/``squash``/``commit`` —
    amend) leaves the message file untouched, and any malformed invocation (no args at
    all) is also a no-op. Under the ``pre-commit`` framework only the message file is
    passed, so with exactly ONE argument ``source`` is read from
    ``PRE_COMMIT_COMMIT_MSG_SOURCE`` (empty = absent); with two or three arguments the
    positionals win. ``-h``/``--help`` prints the usage and returns 0; an option or
    more than three arguments is a usage error on stderr, the file untouched, and still
    returns 0: a pre-commit config with a stray ``args:`` entry must not fail ``git commit``.

    Never blocks and never stalls (§0): every internal error, and the mechanism's own
    2s wall-clock budget (:data:`sidegraph.gitio.HOOK_WALL_CLOCK_BUDGET_SECONDS`), degrade
    to writing nothing — this function ALWAYS returns 0, a bad argument included. A
    ``git commit`` must never fail or hang because this hook did.
    """
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    if not argv:
        return 0
    flags = [a for a in argv if isinstance(a, str) and a.startswith("-") and a != "-"]
    if any(a in ("-h", "--help") for a in flags):
        sys.stdout.write(_PREPARE_COMMIT_MSG_USAGE)
        return 0
    if flags or len(argv) > 3:
        reason = f"unexpected argument '{flags[0]}'" if flags else "too many arguments"
        sys.stderr.write(
            f"sidegraph-prepare-commit-msg: error: {reason}\n{_PREPARE_COMMIT_MSG_USAGE}"
        )
        return 0
    message_file = argv[0]
    source = argv[1] if len(argv) > 1 else None
    if len(argv) == 1:
        # The pre-commit framework passes only the message file; git's source/sha reach
        # the hook as these env vars. Empty string = absent. Only with ONE positional:
        # two or three are raw git's own and win over whatever env a wrapper left set.
        source = os.environ.get("PRE_COMMIT_COMMIT_MSG_SOURCE") or None
    if source not in (None, "", "template"):
        return 0
    try:
        cwd = Path.cwd()
        store_dir = Path(resolve_store_path(None, warn_on_create=False))
        gitio.apply_prepare_commit_msg(message_file, cwd, store_dir)
    except Exception:
        # Never blocks and never stalls (§0/§1 step 3) — an internal error here must
        # never fail (or even warn during) the surrounding `git commit`.
        pass
    return 0


def _format_blame_record(rec: dict) -> str:
    if not rec["resolved"]:
        return f"{rec['id']} (unresolved)"
    tag = f"superseded by {rec['superseded_by']}" if rec["superseded_by"] else rec["kind"]
    return f"{rec['id']} ({tag}): {rec['label']}"


def blame_main(argv: list[str] | None = None) -> int:
    """``sidegraph-blame`` — derived line-level "why" (design §2). ``git blame`` joined
    to the decisions/facts each hunk's commit carries, via TWO paths (deduped): commit
    trailers (``Sidegraph-Decision:``) and ``provenance.commit`` (post-П0, decisions AND
    facts). A record resolved via an old sha that is now superseded prints its
    ``superseded_by`` pointer; an unresolved ULID is listed as unresolved, never guessed.

    Read-only over records (§0): opens the store's index read-only (never a writable
    ``Store()``); a missing/locked index degrades every hunk to unresolved records
    rather than failing the command — blame without a store is still useful blame.

    Output capped at 50 hunk rows / 6000 chars, whichever comes first (review M8); the
    last line states the cap and what was omitted — never a silent truncation.

    Exit codes: 0 on success (JSON or table printed), 1 on an operational git failure
    (not a git repo, unknown file/range, git not installed — G9's CLI error surface;
    unlike the hook, an explicit user command reports this instead of degrading), or an invalid
    ``--range``; under ``--json`` an exit 1 prints one ``{"error": <message>}`` object too.
    """
    parser = argparse.ArgumentParser(
        prog="sidegraph-blame",
        description="git blame a file, joined to the decisions/facts each hunk's commit "
        "carries (commit trailers + provenance.commit).",
    )
    parser.add_argument("file", help="path to blame, relative to the current directory")
    parser.add_argument("--range", default=None, metavar="A,B", help="line range, e.g. 10,42")
    parser.add_argument("--db", default=None, help=_INSPECT_DB_HELP)
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)

    line_range = None
    if args.range:
        parts = args.range.split(",")
        try:
            # isdigit() admits what int() refuses (a superscript digit; "--1" after lstrip).
            if len(parts) != 2 or not all(p.strip().lstrip("-").isdigit() for p in parts):
                raise ValueError
            line_range = (int(parts[0]), int(parts[1]))
        except ValueError:
            return _operational_error(
                f"sidegraph-blame: invalid --range {args.range!r}, expected A,B",
                _json_error(args.json),
            )

    cwd = Path.cwd()
    db_path = Path(resolve_store_path(args.db, warn_on_create=False))
    try:
        check_store_requirement(db_path)
    except StoreRequirementError as e:
        # Blame still runs; the index is not read (spec D6), and the person learns why no
        # record is joined.
        print(f"sidegraph-blame: {e} No records are joined.", file=sys.stderr)
    except OSError:
        pass  # an unreadable store degrades to unjoined records, as it always has
    else:
        stamp_note = index_stamp_note(db_path)
        if stamp_note is not None:
            print(f"sidegraph-blame: {stamp_note}. No records are joined.", file=sys.stderr)
    hunks = gitio.blame_report(args.file, cwd, db_path, line_range)
    if hunks is None:
        return _operational_error(
            f"sidegraph-blame: git blame failed for {args.file!r} (not a git repo, unknown "
            "file/range, or git not installed)",
            _json_error(args.json),
        )

    rows: list[dict] = [
        {
            "start": h.start,
            "end": h.end,
            "sha": h.sha,
            "date": h.date,
            "records": [
                {
                    "id": r.id,
                    "kind": r.kind,
                    "label": r.label,
                    "resolved": r.resolved,
                    "superseded_by": r.superseded_by,
                }
                for r in h.records
            ],
        }
        for h in hunks
    ]

    # Output cap (review M8): 50 hunk rows / 6000 chars, whichever first — applied
    # identically to both the human table and --json below, so neither surface silently
    # exceeds it.
    capped: list[dict] = []
    total_chars = 0
    omitted = 0
    for row in rows:
        row_chars = len(json.dumps(row))
        if len(capped) >= gitio.BLAME_ROW_CAP or total_chars + row_chars > gitio.BLAME_CHAR_CAP:
            omitted = len(rows) - len(capped)
            break
        capped.append(row)
        total_chars += row_chars

    if args.json:
        cap_info = {"rows": gitio.BLAME_ROW_CAP, "chars": gitio.BLAME_CHAR_CAP} if omitted else None
        print(
            json.dumps(
                {"file": args.file, "hunks": capped, "omitted": omitted, "cap": cap_info},
                indent=2,
            )
        )
    else:
        print(args.file)
        for row in capped:
            records_str = (
                "; ".join(_format_blame_record(r) for r in row["records"])
                if row["records"]
                else "(no decision/fact recorded)"
            )
            line_str = (
                f"{row['start']}" if row["start"] == row["end"] else f"{row['start']}-{row['end']}"
            )
            print(f"  {line_str}\t{row['sha'][:12]}\t{row['date'] or '?'}\t{records_str}")
        if omitted:
            print(
                f"... {omitted} more hunk row(s) omitted "
                f"(cap: {gitio.BLAME_ROW_CAP} rows / {gitio.BLAME_CHAR_CAP} chars)"
            )
    return 0
