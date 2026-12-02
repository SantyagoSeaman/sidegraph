"""SubagentStart hook entry point: tell a subagent that decision memory exists.

A subagent starts with no SessionStart context, and Explore and Plan agents load no
``CLAUDE.md`` either, so nothing standing tells one that memory exists or how to ask it. This
hook hands each a short search instruction and one sentence on what memory holds. It carries
no records: which ones matter depends on the files the subagent works on, and that is what
``get_task_context`` answers.

It runs once per subagent spawn, so it stays as light as the PreToolUse hook: it reads the
index through ``HotIndex`` and never constructs a ``Store``. Where the index cannot be used, or
holds nothing a ``get_task_context`` call could return, it prints ``{}`` and writes nothing,
apart from the one line of the run log (``hook_log``) a run that used the index appends.
Claude Code and Codex use the same event name and the same ``hookSpecificOutput`` shape.

see design/superpowers/specs/2026-10-03-subagent-start-brief-design.md (D1, D2, D5)
"""

from __future__ import annotations

import json
import os
import sys

from ..hot_index import HotIndex
from ..store_layout import HOOK_BUSY_SECONDS
from . import hook_log
from .diagnostics import HookDiagnostics
from .hooks import _read_payload, refuse_arguments
from .project_anchor import anchor_to_project, claude_project_root, take_repo_root_flag

_EVENT = "SubagentStart"

SUBAGENT_SEARCH_INSTRUCTION = (
    "Before you search or read files to answer a question about this project or to plan a "
    'change, call retrieve_decisions(query="…") with a few words that name the topic — '
    "decisions, gotchas and abandoned approaches are indexed here. For files or symbols you "
    "are about to change, call get_task_context(files=[…]) with repo-relative paths, or "
    'get_task_context(entities=[{"name": "…"}]) when you know a symbol\'s name and not its '
    "file; there is no need to search for the path first. Before a non-trivial change, run "
    "the sidegraph check-plan skill if it is available. If a tool is listed only by name, "
    "load it first."
)


def _noun(count: int, word: str) -> str:
    return word if count == 1 else f"{word}s"


def render_brief(records: int, files: int, mistakes: int) -> str:
    """The brief: the standing call, then what memory holds, in under 800 characters.

    Host-neutral by construction: Codex defers MCP tools too, so the text names no host's
    tool-loading mechanism, only the instruction's own "if a tool is listed only by name,
    load it first".
    see design/superpowers/specs/2026-10-03-subagent-start-brief-design.md (D2)
    """
    return (
        f"{SUBAGENT_SEARCH_INSTRUCTION} This project keeps a decision memory (Sidegraph): "
        f"{records} {_noun(records, 'record')} anchored to code in {files} "
        f"{_noun(files, 'file')}, {mistakes} of them recorded mistakes."
    )


def _brief_text(counts: tuple[int, int, int]) -> str | None:
    return render_brief(*counts) if counts[0] else None


def _answer(diagnostics: HookDiagnostics | None = None, run: hook_log.Run | None = None) -> dict:
    """The hook's output: the brief, or ``{}`` where there is nothing to ask about. ``run``
    is the outcome tally (see ``hook_log``): it learns the store and the failures of the steps
    that deliver, including a missing index.
    see design/superpowers/specs/2026-11-20-pretooluse-coverage-design.md (D7)
    """
    stage = "payload"
    try:
        if os.environ.get("SIDEGRAPH_SUBAGENT_BRIEF") == "off":
            return {}
        payload = _read_payload()
        if not isinstance(payload, dict):
            return {}
        # A payload that names another event means a mis-wired entry; empty stdin is ``{}`` and
        # names none, so it is not refused.
        if payload.get("hook_event_name", _EVENT) != _EVENT:
            return {}

        from ..config import resolve_store_location

        # warn_on_create=False: a spawn never creates a store, so the notice would announce
        # something that is not going to happen.
        stage = "store"
        location = resolve_store_location(
            root=claude_project_root(), warn_on_create=False, search_ancestors=True
        )
        stage = "index"

        errors: list[Exception] = []

        def open_error(error: Exception) -> None:
            errors.append(error)
            if diagnostics is not None:
                diagnostics.report("index", error)

        def missing() -> None:
            if run is not None:
                run.store_dir = location.path
                run.cause = hook_log.NO_INDEX

        index = HotIndex.open(
            location.path,
            on_error=open_error,
            on_missing=missing,
            busy_timeout_seconds=HOOK_BUSY_SECONDS,
        )
        # The run log (see ``_HotOpener.__call__``): errors count only when there is no handle,
        # and a run is tallied when it used the index, lost it to a lock, or found it missing.
        if run is not None:
            if index is None:
                for error in errors:
                    run.note(error)
            if index is not None or run.lock_seen:
                run.store_dir = location.path
        if index is None:
            return {}
        stage = "brief"
        try:
            counts = index.memory_counts()
        except Exception as error:
            if diagnostics is not None:
                diagnostics.report(stage, error)
            raise
        finally:
            stage = "cleanup"
            index.close()
        stage = "brief"
        text = _brief_text(counts)
        if text is None:
            if run is not None:
                if index.cold_withheld is None:  # not read: the index was locked
                    run.cause = hook_log.UNKNOWN
                else:
                    run.cause = hook_log.COLD if index.cold_withheld else hook_log.NO_RECORD
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": _EVENT,
                "additionalContext": text,
            }
        }
    except Exception as error:
        if run is not None:
            run.note(error)
        if diagnostics is not None:
            diagnostics.report(stage, error)
        raise


def subagent_start() -> None:
    """SubagentStart hook: print the memory brief for a starting subagent, or ``{}``.

    Reads the stdin JSON payload (Claude Code's carries the parent's ``session_id``, an
    ``agent_id`` and an ``agent_type``; Codex's adds ``turn_id`` and ``model``; the brief uses
    none of them; empty stdin counts as ``{}``, and a payload whose ``hook_event_name`` is
    another event prints ``{}``), resolves the store like every other hook, and counts what
    ``get_task_context`` could return through ``HotIndex.memory_counts``. Disable with
    ``SIDEGRAPH_SUBAGENT_BRIEF=off``. Never crashes and never blocks the spawn: any failure, an
    index it cannot use, or a store with nothing anchored to code prints ``{}``.
    see design/superpowers/specs/2026-10-03-subagent-start-brief-design.md (D1, D5)
    """
    run = hook_log.Run("SubagentStart")  # first: the run log's elapsed time starts here
    if take_repo_root_flag(sys.argv):
        anchor_to_project()
    if len(sys.argv) > 1:
        refuse_arguments(
            "sidegraph-subagent-start", "Prints the memory brief for a starting subagent."
        )
    diagnostics = HookDiagnostics("SubagentStart")
    try:
        answer = _answer(diagnostics, run)
    except Exception:
        answer = {}
    print(json.dumps(answer), flush=True)
    run.finish(bool(answer))
