"""Claude Code hook entry points (Stages 4–5, M6).

These are invoked by Claude Code, receive the hook payload on stdin as JSON, and emit their
result on stdout (see the Claude Code hooks docs). Kept here — in the host seam — so the
portable core never reaches into host specifics.

- ``session_start`` (Stage 4): inject task-aware context — the phase-1 top-tier map plus the
  budget-bounded merge of engine subgraph + valid decisions, **mistakes ranked first**.
- ``stop`` (Stage 5): guarded block-to-distill — nudge the agent, at most once per session and
  only once the session has produced >= ``_MIN_USER_PROMPTS`` real user prompts, to propose
  durable decisions via ``propose_decisions`` before the session ends. ``SIDEGRAPH_CAPTURE_
  NUDGE=off`` disables it entirely.
- ``pre_tool_use`` (M6, FR8.3): deliver the records anchored to a file when an agent
  reads or edits it (Read, Grep, Edit, Write and supported Bash readers) in a non-blocking
  ``additionalContext`` block. Each agent gets ten claims per scope, up to three per call.
  Exact-path and expanded readers skip files that agent already holds. On an
  ``Agent`` (or ``Task``) call it instead appends the records for the files the brief names to
  the brief itself, through ``updatedInput``.

All three are wired as of M6.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import sysconfig
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

# Defined in config.py, not here: server.py (core) needs this constant too (Task 4), and
# core importing from host/ would invert this project's seam rule (host may depend on the
# core, never the reverse). Re-exported so `hooks.TELEMETRY_SESSION_KEY` still resolves for
# callers and tests that reach it through this module.
from ..config import (
    TELEMETRY_SESSION_GROUP_KEY,
    TELEMETRY_SESSION_KEY,
    TELEMETRY_SESSION_STAMP_PREFIX,
    StoreLocation,
    _store_project_root,
    ancestor_store,
)
from ..store_layout import (
    FILE_BOUND_LEGEND,
    HOOK_BUSY_SECONDS,
    MEMORY_GUARD_LINE,
    MISTAKE_KINDS,
    StoreRequirementError,
    check_store_requirement,
    clip_line,
)
from . import hook_log
from .diagnostics import HookDiagnostics
from .project_anchor import anchor_to_project, claude_project_root, take_repo_root_flag
from .project_anchor import host_family as _host_family
from .session_identity import MCP_CALLER_KEY_PREFIX, SENT_SET_TOOLS, caller_row

if TYPE_CHECKING:
    from ..engine.reader import GraphifyReader
    from ..hot_index import HotIndex, Record
    from ..integrity import Check, Problem, RunResult
    from ..retrieval import MapSection
    from ..store import Store

CAPTURE_NUDGE = (
    "Sidegraph: if this session produced a durable decision, lesson, or gotcha — or a "
    "hard-won fact (a benchmark result, an external limit, something learned by trial; "
    "attach it to its decision draft's `facts` list, or pass standalone ones via the "
    "`facts` parameter), capture it now via propose_decisions (draft fields in the tool "
    "description; propose_domains for a recurring unnamed area). If this session made an "
    "existing recorded decision false or too broad, supersede it via supersede_decision "
    "(ids come from get_task_context or the propose result's neighbors). Otherwise just "
    "finish — silence is fine."
)

# Assemble this copy in SessionStart and the Grok equivalent, outside the map renderers.
# The ordering clause asks for memory before a search to answer a question or plan a
# change, including a search that names no file. It is the first line: given a bare file
# name, an agent asked memory first in 0 of 6 sessions with the clause below the
# introduction, and in 6 of 6 with it first (a private sandbox corpus, 2026-12-03).
# A symbol name works without its path.
# Manual installations can lack the check-plan skill and hosts can defer tool loading.
_INTRODUCTION = (
    "Sidegraph is a plugin that keeps this project's decision graph: decisions, rejected "
    "alternatives and gotchas, anchored to the code and shared by sessions and agents. "
    "Use it to learn why things are the way they are before you change them, and to record "
    "what you learn.\n"
)
_RECORD_AND_LOAD = (
    "Record: call propose_decisions for a choice you made, an approach you abandoned or a "
    "trap you found; call supersede_decision when a record became false.\n"
    "If a tool is listed only by name, load it first."
)
SESSION_START_INSTRUCTION = (
    "Before you search or read files to answer a question about this project or to "
    'plan a change, call retrieve_decisions(query="…") with a few words that name the topic.\n'
    + _INTRODUCTION
    + "Read: For files or symbols you are about to change, call get_task_context(files=[…]) with "
    'repo-relative paths, or get_task_context(entities=[{"name": "…"}]) when you know a '
    "symbol's name and not its file; there is no need to search for the path first. "
    "Before a non-trivial change, run the sidegraph check-plan skill if it is available.\n"
    + _RECORD_AND_LOAD
)
# The same text with $SIDEGRAPH_MEMORY_HELPER=on on Claude Code: the helper agent takes over the
# search before a code change, so the sentences that ask the main agent for it are left out.
# see design/superpowers/specs/2026-12-08-memory-helper-agent-design.md (D4)
MEMORY_HELPER_INSTRUCTION = (
    "Before you search or read files to answer a question about this project when no code will "
    'change, call retrieve_decisions(query="…") with a few words that name the topic.\n'
    "Before you change code, start the sidegraph:memory-helper agent with the Agent tool and "
    "wait for its answer (run_in_background: false). Give it the whole request and the files "
    "you expect to change. It searches Sidegraph for you, so do not search it yourself first. "
    "It returns at most two project rules, or none. Check each rule against the code, then "
    "follow it or say why not, and pass it on to any agent you hand the work to. Once per task "
    "is enough; a comment or formatting fix needs none. If that agent is not available, call "
    "get_task_context(files=[…]) with repo-relative paths instead.\n"
    + _INTRODUCTION
    + _RECORD_AND_LOAD
)


def session_start_instruction(host_family: str | None = None) -> str:
    """The standing SessionStart text: with the memory helper only on Claude Code, opted in."""
    family = _host_family() if host_family is None else host_family
    if os.environ.get("SIDEGRAPH_MEMORY_HELPER") == "on" and family == "claude":
        return MEMORY_HELPER_INSTRUCTION
    return SESSION_START_INSTRUCTION


def version_line() -> str:
    """The SessionStart line that names the running package, ``Sidegraph <version>``: the one
    place a session shows which Sidegraph its hooks and tools run, so a launcher that resolved
    an old install cannot stay unseen. Read at call time, from the package.
    see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D1)
    """
    from .. import __version__

    return f"Sidegraph {__version__}"


# Two host limits hold every SessionStart, and the output is trimmed to whichever binds first.
# Claude Code caps a hook's `additionalContext` and `systemMessage` strings at 10,000 characters
# each and replaces a longer one with a file path and a 2,000-character preview the model is not
# asked to read (https://code.claude.com/docs/en/hooks); 9,500 characters (Python `len`, code
# points) leaves a margin. Claude Code likely counts UTF-16 units, where an astral character
# (an emoji) is two: the byte budget keeps that safe, since such a character costs 12 bytes here.
# Muse discards a hook's output over 16 KiB and its adapter gives up at 15 KiB
# (plugin/sidegraph/muse/hook.py), so the whole printed line (JSON envelope, `systemMessage`,
# trailing newline) is held to 14 KiB of UTF-8. `json.dumps` escapes non-ASCII as `\uXXXX`, so
# a Cyrillic name costs one character but six bytes: ASCII maps hit the character cap first,
# non-ASCII ones the byte cap. Both are measured on what is printed, never estimated.
HOOK_CONTEXT_MAX_CHARS = 9500
SESSION_START_OUTPUT_BUDGET = 14 * 1024
# Older Grok Build runners truncate stdout before parsing the hook JSON at 64 KiB.
_GROK_PRETOOL_OUTPUT_MAX_BYTES = 64 * 1024

# The map sections an over-budget SessionStart trims, lowest priority first: the section's
# heading, the noun for its entries, and the call that lists them all (None: no tool lists that
# exact set). Per section, rank then tail. Proposals (status count), communities, records, global
# mistakes last.
_MAP_TRIM_ORDER: tuple[tuple[str, str, str | None], ...] = (
    ("## Unratified proposals", "unratified proposal", "list_proposed"),
    ("## Communities", "community", None),
    ("## Known facts", "fact", "list_facts"),
    ("## Recorded decisions", "decision", 'retrieve_decisions(status="accepted")'),
    (
        "## Global mistakes & constraints",
        "mistake",
        'retrieve_decisions(kind=["gotcha", "constraint", "lesson"])',
    ),
)
# Room kept for the omission line while entries are dropped by their measured cost.
_OMISSION_RESERVE = 512
# When the protected lines alone break a limit, each status line and notice is clipped to this.
_PROTECTED_LINE_CHARS = 300


def _plural(count: int, noun: str) -> str:
    if count == 1:
        return f"1 {noun}"
    return f"{count} {noun[:-1]}ies" if noun.endswith("y") else f"{count} {noun}s"


def _omission_line(omitted: dict[str, int]) -> str:
    """The closing line naming what a trim left out and where to find it; ``""`` for nothing."""
    total = sum(omitted.values())
    if not total:
        return ""
    parts = []
    for heading, noun, tool in _MAP_TRIM_ORDER:
        count = omitted.get(heading, 0)
        if count:
            parts.append(_plural(count, noun) + (f" ({tool})" if tool else ""))
    return (
        f"Sidegraph: {_plural(total, 'map entry')} omitted to fit the hook output limit: "
        + ", ".join(parts)
        + "."
    )


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _session_line(system: str | None, context: str | None) -> str:
    """A SessionStart JSON line: ``systemMessage`` and ``hookSpecificOutput`` each when given."""
    output: dict = {}
    if system is not None:
        output["systemMessage"] = system
    if context is not None:
        output["hookSpecificOutput"] = {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    return json.dumps(output)


def _session_output_bytes(line: str) -> int:
    """Size the serialized line with room for a CRLF terminator on translated stdout."""
    return len(line.encode("utf-8")) + 2


def _cut(value: str, fits_with: Callable[[str], bool]) -> str:
    """The longest prefix of ``value``, ended by ``…``, that ``fits_with`` accepts. The cut is on
    the string, before any escaping, so it never falls inside a character."""
    low, high = 0, len(value)
    while low < high:
        mid = (low + high + 1) // 2
        if fits_with(value[:mid] + "…"):
            low = mid
        else:
            high = mid - 1
    return value[:low] + "…"


def _bounded_output(
    system: str | None,
    context: str | None,
    budget: int = SESSION_START_OUTPUT_BUDGET,
    max_chars: int = HOOK_CONTEXT_MAX_CHARS,
) -> str:
    """The one way a SessionStart answer is printed (without its newline): :func:`_session_line`
    unchanged when both strings are at most ``max_chars`` characters and the line at most
    ``budget`` bytes, newline counted. Otherwise the last resort: notices over half the bytes
    are cut to half (the other half is the context's), then the context, then the notices are cut
    to the longest prefix that fits. ``{}`` if the result still breaks a limit.
    """

    def fits(system: str | None, context: str | None) -> bool:
        return (
            len(system or "") <= max_chars
            and len(context or "") <= max_chars
            and _session_output_bytes(_session_line(system, context)) <= budget
        )

    if fits(system, context):
        return _session_line(system, context)
    if system is not None and context is not None and not fits(system, ""):
        half = budget // 2
        system = _cut(
            system,
            lambda m: len(m) <= max_chars and _session_output_bytes(_session_line(m, "")) <= half,
        )
    if context is not None:
        context = _cut(context, lambda t: fits(system, t))
    if system is not None and not fits(system, context):
        system = _cut(system, lambda m: fits(m, context))
    return _session_line(system, context) if fits(system, context) else "{}"


def _fit_session_output(
    head: str,
    sections: Sequence[MapSection],
    status: Sequence[str],
    notices: Sequence[str],
    budget: int = SESSION_START_OUTPUT_BUDGET,
    max_chars: int = HOOK_CONTEXT_MAX_CHARS,
) -> str:
    """The SessionStart JSON line (without its newline). ``additionalContext`` is ``head``, the
    map rendered from ``sections`` and the ``status`` lines; ``systemMessage`` the ``notices``.

    Both strings are held to ``max_chars`` characters and the line to ``budget`` bytes with the
    newline counted. Under both limits the line is what the hook printed before the budget
    existed. Over either, in order, until it fits:

    1. whole map entries are dropped in :data:`_MAP_TRIM_ORDER`, then any dropped entry that
       still fits is put back (one long entry does not empty its section);
    2. the whole map goes;
    3. each status line and notice is clipped to :data:`_PROTECTED_LINE_CHARS`;
    4. the context, then the notices, are cut to fit, at a character (never inside a UTF-8
       sequence: the cut is on the string, the escaping after it).

    The context ends with one line naming what was omitted, when anything was. The returned
    line is checked against both limits; ``{}`` if it somehow still breaks one.
    """
    from ..retrieval import MapSection, one_line, render_sections

    def compose(kept: Sequence[MapSection] | None, lines: Sequence[str], note: str) -> str:
        rendered = render_sections(kept) if kept is not None else ""
        text = head + rendered if rendered else head.rstrip("\n")
        text += "".join(f"\n\n{line}" for line in lines)
        return f"{text}\n\n{note}" if note else text

    def serialize(text: str, system: str) -> str:
        return _session_line(system or None, text)

    def fits(text: str, system: str, printed: str) -> bool:
        return (
            len(text) <= max_chars
            and len(system) <= max_chars
            and _session_output_bytes(printed) <= budget
        )

    system = _clip("\n".join(notices), max_chars)
    text = compose(sections, status, "")
    printed = serialize(text, system)
    if fits(text, system, printed):
        return printed

    # 1. Whole entries, by their measured cost: one serialization, not one per entry.
    rank = {heading: n for n, (heading, _, _) in enumerate(_MAP_TRIM_ORDER)}
    order = sorted(
        ((s, e) for s, section in enumerate(sections) for e in range(len(section.entries))),
        key=lambda se: (
            rank.get(sections[se[0]].heading, len(rank)),
            sections[se[0]].entries[se[1]].rank,
            -se[1],
        ),
    )

    def costs(s: int, e: int) -> tuple[int, int]:
        line = one_line(sections[s].entries[e].text) + "\n"
        return len(json.dumps(line).encode("utf-8")) - 2, len(line)

    def heading_costs(s: int) -> tuple[int, int]:
        heading = sections[s].heading + "\n\n"
        return len(json.dumps(heading).encode("utf-8")) - 2, len(heading)

    def kept_sections(dropped: set[tuple[int, int]]) -> list[MapSection]:
        return [
            MapSection(
                section.heading,
                tuple(entry for e, entry in enumerate(section.entries) if (s, e) not in dropped),
            )
            for s, section in enumerate(sections)
        ]

    def omitted_of(dropped: set[tuple[int, int]]) -> dict[str, int]:
        omitted: dict[str, int] = {}
        for s, _ in dropped:
            omitted[sections[s].heading] = omitted.get(sections[s].heading, 0) + 1
        return omitted

    def render(dropped: set[tuple[int, int]]) -> tuple[str, str]:
        text = compose(kept_sections(dropped), status, _omission_line(omitted_of(dropped)))
        return text, serialize(text, system)

    left = [len(section.entries) for section in sections]
    byte_room = budget - _OMISSION_RESERVE - _session_output_bytes(printed)
    char_room = max_chars - _OMISSION_RESERVE - len(text)
    dropped: set[tuple[int, int]] = set()
    for s, e in order:
        if byte_room >= 0 and char_room >= 0:
            break
        b, c = costs(s, e)
        left[s] -= 1
        if not left[s]:
            hb, hc = heading_costs(s)
            b, c = b + hb, c + hc
        dropped.add((s, e))
        byte_room, char_room = byte_room + b, char_room + c
    # Put back, most valuable first, what still fits in the room the trim left.
    for s, e in reversed([se for se in order if se in dropped]):
        b, c = costs(s, e)
        if not left[s]:
            hb, hc = heading_costs(s)
            b, c = b + hb, c + hc
        if b <= byte_room and c <= char_room:
            dropped.discard((s, e))
            left[s] += 1
            byte_room, char_room = byte_room - b, char_room - c
    text, printed = render(dropped)
    for se in order:
        if fits(text, system, printed):
            return printed
        if se not in dropped:
            dropped.add(se)
            text, printed = render(dropped)
    if fits(text, system, printed):
        return printed

    # 2. The whole map. 3. Each protected line clipped.
    note = _omission_line(
        {section.heading: len(section.entries) for section in sections if section.entries}
    )
    text = compose(None, status, note)
    printed = serialize(text, system)
    if not fits(text, system, printed):
        system = "\n".join(_clip(notice, _PROTECTED_LINE_CHARS) for notice in notices)
        text = compose(None, [_clip(line, _PROTECTED_LINE_CHARS) for line in status], note)
        printed = serialize(text, system)

    # 4. The last resort: the strings are cut to fit.
    return _bounded_output(system or None, text, budget, max_chars)


# D7.2 (staleness-machinery wave, E7 observation): a user's own project/personal
# settings.json can register a SECOND SessionStart hook alongside the plugin's, firing
# session_start() twice for one logical session — a double map injection. ONE bounded
# meta key (never a PER-SESSION key: meta rows are not pruned in general, so a per-session
# key grows forever — fact `01KYFYMB0…` in this store is the reason the *value*, never
# key-absence, carries the guard; only the PreToolUse key prefixes are expired, by
# `prune_meta_prefixes` at SessionStart) holding ``<session_id>|<iso-timestamp>``. Precedent for
# hooks writing meta: the pre_tool_use per-file ledger (`_PRETOOL_FILE_KEY_PREFIX` below)
# and `TELEMETRY_SESSION_KEY` (config.py).
_SESSION_START_KEY = "session_start"
_SESSION_START_DEDUPE_SECONDS = 60


# The longest reader TTL (capture's 24 h provenance window) plus a one-hour margin.
_SESSION_STAMP_RETENTION_HOURS = 25


def _session_identity(payload: dict) -> tuple[str | None, str | None]:
    """The session this payload belongs to, and the workspace session above it.

    ``payload["session_id"]`` does not mean the same thing on both hosts, and reading it
    directly attributed a Codex store's whole history to one session. Measured 2026-09-19:

    - Claude Code: per session, and the transcript is named after it — all 74 session ids in
      this repository's own store are exactly transcript stems.
    - Codex: the *umbrella* workspace session. It spans days, survives ``resume``, and covers
      every thread beneath it — 1928 of 1929 events in a second live store landed in one
      bucket across 27 hours. The thread's own identity is its rollout file; Codex's
      ``session-start.command.input`` schema carries no thread id and no ``agent_type``.

    So the transcript path is the one field that identifies a session on both hosts, and its
    stem is the id on the host where the two agree. Grok writes ``<session id>/updates.jsonl``,
    so there the transcript's directory is the id (measured on Grok Build 1.0.70). Returns
    ``(key, group)``: ``group`` is the
    host's own ``session_id`` when it differs from ``key``, else ``None`` — nothing extra to
    record on a host whose session id already IS the key.

    Beyond attribution, this is what unblocks the 60s double-injection dedupe
    (:func:`_session_start_duplicate`): two Codex threads opened within a minute reported the
    same id, so the second one's context map was suppressed as a duplicate. Observed in the
    live rollouts, which start in pairs seconds apart.
    """
    raw_id = payload.get("session_id")
    session_id = raw_id if isinstance(raw_id, str) and raw_id else None
    raw_path = payload.get("transcript_path")
    stem = None
    if isinstance(raw_path, str) and raw_path:
        # PurePosixPath, not Path: the stem of a host-written path, never touched on disk. A
        # Windows host writes backslashes, which PurePosixPath would keep inside the stem.
        transcript = PurePosixPath(raw_path.replace("\\", "/"))
        stem = transcript.stem or None
        # Grok names every transcript `updates.jsonl`, one directory per session id: there the
        # directory, not the stem, names the session. Claude's and Codex's parents never equal
        # the session id, so their keys are untouched.
        if session_id and transcript.parent.name == session_id:
            stem = session_id
    key = stem or session_id
    group = session_id if session_id and session_id != key else None
    return key, group


def _agent_identity(payload: dict) -> str | None:
    """The subagent this payload belongs to, or ``None`` for the session's own agent.

    Claude Code gives a subagent's hook payload its PARENT's ``session_id`` and
    ``transcript_path`` and its own ``agent_id`` (a ``claude -p`` probe on 2.1.287 showed it
    for Explore, Plan and general-purpose subagents). State keyed on the session alone
    therefore covers the whole agent tree: one agent's one-shot nudge spent it for all the
    others.

    Only ``agent_id`` counts, never ``agent_type``: a main session started with
    ``claude --agent reader`` carries ``agent_type`` and no ``agent_id``, and two subagents of
    one type are two agents. Codex wires no PreToolUse hook here, and whether it fills these
    fields is unmeasured; its schema does declare them as optional.
    see design/superpowers/specs/2026-10-01-per-agent-hook-state-design.md (D1)
    """
    raw = payload.get("agent_id")
    return raw if isinstance(raw, str) and raw else None


def _store_holds_records(path: Path) -> bool:
    """True when any file sits under ``decisions/``, ``facts/`` or ``domains/`` of the store
    at ``path``, or a ``*.shard`` file under ``shards/`` (a packed store keeps its records
    there): a few ``listdir`` calls, no ``Store`` opened (opening would create things).
    False for a path that is not a directory or cannot be listed — the caller stays silent
    on what it cannot see.
    see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§7.2)"""
    for sub, suffix in (("decisions", ".json"), ("facts", ".json"), ("domains", ".json")):
        try:
            if any(name.endswith(suffix) for name in os.listdir(path / sub)):
                return True
        except OSError:
            continue
    try:
        names = os.listdir(path / "shards")
    except OSError:
        return False
    for name in names:
        if not name.lower().endswith(".shard"):
            continue
        try:
            # a regular file only, as ``store_format.has_shard_files``: a directory is not one
            if stat.S_ISREG(os.lstat(path / "shards" / name).st_mode):
                return True
        except FileNotFoundError:
            continue  # removed between the listing and the stat
        except OSError:
            return False
    return False


def _stray_store_line(location: StoreLocation) -> str | None:
    """The SessionStart line that names an empty store a subdirectory launch created, when the
    repository's own store with records sits above it; ``None`` otherwise.

    "Existing at the anchor wins" (``config.resolve_store_location``) keeps a store an older
    Sidegraph created at ``<subdir>/.sidegraph`` for good, so the fix has to be reported, not
    chosen: a per-package store that was just initialised is empty too (spec R5). The walk is
    ``config.ancestor_store`` from the store's own anchor, the one the lookup would have made
    had the stray store not been there. It never applies to an absolute store, an explicit
    path or the legacy ``SIDEGRAPH_DB``, which the lookup never touches.
    see design/superpowers/specs/2026-10-01-subdirectory-launch-design.md (D4)
    """
    if location.base is None:
        return None
    if not os.environ.get("SIDEGRAPH_DIR") and os.environ.get("SIDEGRAPH_DB"):
        return None
    value = os.path.relpath(location.path, location.base)
    if value.startswith(os.pardir):
        return None
    if _store_holds_records(Path(location.path)):
        return None
    above = ancestor_store(location.base, value)
    if above is None or not _store_holds_records(Path(above.path)):
        return None
    return (
        f"Sidegraph: this session uses an empty store at {location.path}; {above.path} holds "
        f"this repository's memory. An older Sidegraph may have created {location.path} for a "
        f"session started in a subdirectory: remove {location.path} to use {above.path}."
    )


# `version-skew`: the plugin manifest sits under the plugin root Claude Code sets for its hooks
# (`CLAUDE_PLUGIN_ROOT`) or Codex does (both, in fact; `PLUGIN_ROOT` is a generic name another
# tool could set, which is why the manifest's own name is checked). Claude's cache holds the
# `.claude-plugin` manifest, Codex's both. The hosts that keep one directory per installed
# version (Claude Code, Codex) name that directory as the plugin root, and Claude Code writes
# `.orphaned_at` into a version that no install uses any more.
# see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D2)
# see design/superpowers/specs/2026-11-12-stale-install-advisory-design.md (D1, D2)
_PLUGIN_ROOT_VARS = ("CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT")
_MANIFEST_PATHS = (
    Path(".claude-plugin") / "plugin.json",
    Path(".codex-plugin") / "plugin.json",
)


_ORPHANED_MARKER = ".orphaned_at"


def _manifest_version(root: Path) -> str | None:
    """The ``version`` of the Sidegraph plugin manifest under ``root``, or ``None`` when there
    is no manifest, one that cannot be reached or read, a manifest that is not JSON or not
    named ``sidegraph``, or one without a string version. The first manifest that exists is
    the one read.
    see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D2)
    """
    try:
        manifest = next((m for m in (root / rel for rel in _MANIFEST_PATHS) if m.is_file()), None)
        if manifest is None:
            return None
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("name") != "sidegraph":
        return None
    version = data.get("version")
    return version if isinstance(version, str) else None


def _plugin_root() -> Path | None:
    """The plugin root the host named (the first non-empty of ``_PLUGIN_ROOT_VARS``)."""
    root = next((os.environ[name] for name in _PLUGIN_ROOT_VARS if os.environ.get(name)), None)
    return Path(root) if root is not None else None


def _numeric_version(text: str) -> tuple[int, ...] | None:
    """The dotted numeric release of ``text`` (``0.10.0``), ignoring a local label (``+local``)
    and anything after the numbers, with trailing zeros dropped so ``0.9`` equals ``0.9.0``;
    ``None`` when it does not start with a number. A string comparison would put ``0.10.0``
    below ``0.9.0``.
    see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D2)"""
    match = re.match(r"v?(\d+(?:\.\d+)*)", text.split("+", 1)[0].strip())
    if match is None:
        return None
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _newer_installed_version(root: Path, plugin: str, running: tuple[int, ...]) -> str | None:
    """The newest Sidegraph version above ``running`` (the running package's release) that is
    installed at or beside the plugin root, or ``None``.

    ``plugin`` is the root's own manifest version and always counts. A directory beside the
    root counts only when the root is itself a version directory (its name is its manifest
    version: the host keeps one directory per installed version), the directory's name is the
    version in its own Sidegraph manifest, and it holds no ``.orphaned_at`` marker (a version
    no install uses any more). Only directories named above the best found so far are opened.
    Nothing here raises: what cannot be read does not count.
    see design/superpowers/specs/2026-11-12-stale-install-advisory-design.md (D2, D3)
    """
    best: str | None = None
    best_release = running
    plugin_release = _numeric_version(plugin)
    if plugin_release is not None and plugin_release > best_release:
        best, best_release = plugin, plugin_release
    if root.name != plugin:
        return best
    try:
        names = os.listdir(root.parent)
    except OSError:
        return best
    for name in names:
        release = _numeric_version(name)
        if name == root.name or release is None or release <= best_release:
            continue
        sibling = root.parent / name
        try:
            if _manifest_version(sibling) != name or (sibling / _ORPHANED_MARKER).exists():
                continue
        except OSError:
            continue
        best, best_release = name, release
    return best


_UPDATE_PLUGIN = "Update the plugin from its marketplace, then start a new session."
_UPDATE_PLUGIN_CLAUDE = (
    "Update this project's install: in a terminal, from this project's directory, run "
    "`claude plugin marketplace update sidegraph` and then `claude plugin update "
    "sidegraph@sidegraph` (on Claude Code older than 2.1.281, add `--scope local` or "
    "`--scope project`), then start a new session. If the new session still shows this "
    "line, update Sidegraph on the Installed tab of `/plugin` inside that session."
)
_PACKAGE_NEWER = (
    "Sidegraph: the package is {package} but the plugin is {plugin}: the installed plugin copy "
    "is stale. {update}"
)
_INSTALL_BEHIND = (
    "Sidegraph: this session runs Sidegraph {package}, and {newer} is installed on this "
    "machine. {update}"
)
_VERSION_SKEW_TELL_THE_USER = "Tell the user, and do not update the plugin unasked."

# `path-skew`: a `sidegraph-*` command on PATH that is not the running package's own. A persistent
# `uv tool install` never updates itself, and a released entry point cannot be asked its
# version (none answers `--version`; an exec costs about a second), so the probe reads the install:
# the real binary's venv holds one `sidegraph-<version>.dist-info`. `uvx` and `uv run` put their own
# environment's `bin` first on the child's PATH, so that directory is skipped before the search,
# or the probe would find the running package and go clean in every plugin session.
# see design/superpowers/specs/2026-10-11-stale-path-sidegraph-design.md (D4)
_PROBED_COMMANDS = ("sidegraph-session-start", "sidegraph-mcp", "sidegraph-doctor")


class _PathInstall(NamedTuple):
    """A foreign ``sidegraph-*`` install found on PATH: the probed command, the PATH directory it
    was found in, its version, and whether its environment is a ``uv tool`` one."""

    command: str
    directory: str
    version: str
    uv_tool: bool


def _own_bin_dirs() -> set[str]:
    """The real paths of the running interpreter's scripts directory and ``sys.prefix/bin``: the
    ``bin`` that ``uvx`` or ``uv run`` prepended to PATH."""
    dirs = {os.path.join(sys.prefix, "bin")}
    scripts = sysconfig.get_path("scripts")
    if scripts:
        dirs.add(scripts)
    return {os.path.realpath(d) for d in dirs}


def _path_install() -> _PathInstall | None:
    """The first ``sidegraph-*`` command on PATH outside the running environment, read without
    running it, or ``None`` when there is none or anything about it is unexpected (no dist-info,
    two of them, a Windows layout, a broken link)."""
    own = _own_bin_dirs()
    search = os.pathsep.join(
        d
        for d in os.environ.get("PATH", "").split(os.pathsep)
        if d and os.path.realpath(d) not in own
    )
    for command in _PROBED_COMMANDS:
        found = shutil.which(command, path=search)
        if found is None:
            continue
        venv = Path(os.path.realpath(found)).parent.parent
        infos = sorted((venv / "lib").glob("python*/site-packages/sidegraph-*.dist-info"))
        if len(infos) != 1:
            return None
        version = infos[0].name[len("sidegraph-") : -len(".dist-info")]
        return _PathInstall(
            command=command,
            directory=os.path.dirname(found),
            version=version,
            uv_tool=(venv / "uv-receipt.toml").is_file(),
        )
    return None


_PATH_SKEW = (
    "Sidegraph: `{command}` on PATH ({directory}) is {path_version} but this session runs "
    "{package}. Plugin skills and hooks use the session's version. Your own shell "
    "commands use the {which} one. {fix}"
)
_PATH_SKEW_FIX_UV = (
    "Update it with `uv tool install --reinstall --python 3.13 sidegraph=={__version__}`, or "
    "remove it with `uv tool uninstall sidegraph` if you only use the plugin."
)
_PATH_SKEW_FIX_OTHER = "Upgrade it, or remove it if you only use the plugin."

# `plugin-off-in-subdirectories`: case (a) names the file to move the enabling out of, case (b)
# the first nested directory that leaves the plugin off. The fix changes the person's settings, so
# the model line tells the model to tell the person and leave their settings to them.
# The human's notice is sent only with (b): a nested `enabledPlugins` is evidence that
# someone launches there, whereas (a) alone is what every collaborator of a project-scoped install
# has, and the fix is per person.
_PLUGIN_OFF_TELL_THE_USER = "Tell the user, and do not change their settings unasked."
_PLUGIN_OFF_AT_ROOT_ONLY = (
    "Claude sessions started below the repository root run without Sidegraph: it is enabled only "
    "in `.claude/settings.json`. Enable it in `.claude/settings.local.json` at the root (it "
    "applies to every directory) or in your user settings."
)
_PLUGIN_OFF_NESTED = (
    "Sidegraph is off in {count} {directories} with Claude settings of their own, the first "
    "being `{first}`: sessions started there run without it. Enable it there, or at the "
    "repository root in `.claude/settings.local.json` (it applies to every directory) or in "
    "your user settings."
)


def host_checks(location: StoreLocation, *, host_family: str | None = None) -> tuple[Check, ...]:
    """The integrity checks that need the host: ``stray-store``, a closure over this launch's
    ``StoreLocation`` because the portable registry's ``Inputs`` stays host-free, and the three
    host-wiring checks, ``version-skew``, ``path-skew`` and ``plugin-off-in-subdirectories``.
    The hook passes ``CHECKS[:5] + session_host_checks(location) + CHECKS[5:]`` (line order), and
    ``sidegraph-doctor`` passes them to ``doctor.curate``, so ``doctor.py`` imports nothing
    from this seam.
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D1, D4 check 5)
    see design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D2, D3)
    see design/superpowers/specs/2026-10-11-stale-path-sidegraph-design.md (D4)
    see design/superpowers/specs/2026-11-12-stale-install-advisory-design.md (D3, D4)
    """
    from .. import __version__
    from ..integrity import Check, Inputs, Problem, _NotRun
    from . import claude_settings

    def detect_stray_store(inputs: Inputs) -> Problem | None:
        line = _stray_store_line(location)
        if line is None:
            return None
        return Problem(
            check="stray-store",
            severity="degraded",
            summary="empty store beside the launch directory",
            fix=f"remove {location.path}",
            line=line,
            notice=line,
        )

    def detect_version_skew(inputs: Inputs) -> Problem | None:
        root = _plugin_root()
        if root is None:
            raise _NotRun
        plugin = _manifest_version(root)
        if plugin is None:
            raise _NotRun
        package_release, plugin_release = _numeric_version(__version__), _numeric_version(plugin)
        if package_release is None or plugin_release is None:
            raise _NotRun
        family = _host_family() if host_family is None else host_family
        update = _UPDATE_PLUGIN_CLAUDE if family == "claude" else _UPDATE_PLUGIN
        newer = _newer_installed_version(root, plugin, package_release)
        if newer is not None:
            notice = _INSTALL_BEHIND.format(package=__version__, newer=newer, update=update)
            summary = "a newer Sidegraph is installed than the session runs"
        elif package_release > plugin_release:
            notice = _PACKAGE_NEWER.format(package=__version__, plugin=plugin, update=update)
            summary = "package and plugin versions differ"
        else:
            return None
        return Problem(
            check="version-skew",
            severity="advisory",
            summary=summary,
            fix="update the plugin and start a new session",
            line=f"{notice} {_VERSION_SKEW_TELL_THE_USER}",
            notice=notice,
        )

    def detect_path_skew(inputs: Inputs) -> Problem | None:
        installed = _path_install()
        if installed is None:
            raise _NotRun
        package_release = _numeric_version(__version__)
        path_release = _numeric_version(installed.version)
        if package_release is None or path_release is None:
            raise _NotRun
        if package_release == path_release:
            return None
        line = _PATH_SKEW.format(
            command=installed.command,
            directory=installed.directory,
            path_version=installed.version,
            package=__version__,
            which="old" if path_release < package_release else "newer",
            fix=(
                _PATH_SKEW_FIX_UV.format(__version__=__version__)
                if installed.uv_tool
                else _PATH_SKEW_FIX_OTHER
            ),
        )
        return Problem(
            check="path-skew",
            severity="advisory",
            summary="a sidegraph on PATH is a different version than the session",
            fix="reinstall or remove the sidegraph on PATH",
            line=line,
            notice=line,
        )

    def detect_plugin_off(inputs: Inputs) -> Problem | None:
        reach = claude_settings.plugin_reach(_store_project_root(inputs.store_dir))
        if reach is None:
            raise _NotRun
        findings: list[tuple[str, str]] = []
        if reach.project_only:
            findings.append(
                (
                    str(reach.root / claude_settings.SETTINGS_RELATIVE_PATH),
                    _PLUGIN_OFF_AT_ROOT_ONLY,
                )
            )
        if reach.off:
            count = len(reach.off)
            findings.append(
                (
                    str(reach.off[0]),
                    _PLUGIN_OFF_NESTED.format(
                        count=count,
                        directories="directory" if count == 1 else "directories",
                        first=reach.off[0].relative_to(reach.root).as_posix(),
                    ),
                )
            )
        if not findings:
            return None
        details = " ".join(detail for _path, detail in findings)
        return Problem(
            check="plugin-off-in-subdirectories",
            severity="advisory",
            summary="plugin off in subdirectories",
            fix="enable it in .claude/settings.local.json at the root, or in user settings",
            line=f"{details} {_PLUGIN_OFF_TELL_THE_USER}",
            notice=details if reach.off else None,
            findings=tuple(findings),
        )

    return (
        Check("stray-store", frozenset({"session"}), detect_stray_store),
        Check("version-skew", frozenset({"session"}), detect_version_skew),
        Check("path-skew", frozenset({"session"}), detect_path_skew),
        Check(
            "plugin-off-in-subdirectories",
            frozenset({"session", "doctor"}),
            detect_plugin_off,
        ),
    )


def session_host_checks(
    location: StoreLocation, host_family: str | None = None
) -> tuple[Check, ...]:
    """``host_checks`` for the SessionStart hook. ``plugin-off-in-subdirectories`` reads Claude
    Code's settings files, so a Muse, Grok or Antigravity session leaves it out;
    ``sidegraph-doctor`` keeps it.
    see design/superpowers/specs/2026-10-28-muse-hooks-design.md (Host seam changes)
    """
    if host_family is None:
        checks = host_checks(location)
        host_family = _host_family()
    else:
        checks = host_checks(location, host_family=host_family)
    if host_family in ("muse", "grok", "antigravity"):
        return tuple(check for check in checks if check.id != "plugin-off-in-subdirectories")
    return checks


# A notice reaches the human at most once a day per check, and again at once when the severity
# rises. One meta key per check id (a bounded set, never per session) holds
# ``<severity>|<iso-timestamp>``.
# see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D5)
_NOTICE_KEY_PREFIX = "integrity_notice:"
_NOTICE_REPEAT = timedelta(hours=24)


def _is_transient_lock(error: BaseException) -> bool:
    """``Store()`` failed because another process holds the index's lock: ``SQLITE_BUSY`` or
    ``SQLITE_LOCKED``. ``sqlite_errorcode`` carries the extended result code (BUSY_SNAPSHOT is
    517), whose low byte is the primary one. A lock is not a broken store, so the hook keeps
    printing ``{}`` for it; a read-only or unreadable index is not transient.
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D3)
    """
    return hook_log.is_lock_error(error)


def _render_unreadable_store(location: StoreLocation, error: BaseException, now: datetime) -> str:
    """Render what a store that cannot open says: the registry runs ``store-unreadable`` alone
    (the other checks read the store or the graph this path does not have), and the human gets
    the notice as ``systemMessage`` while the model is told memory tools will fail. No noise
    control and no dedupe here: both live in the store that did not open, and a broken store is
    worth reporting at every start.
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D3)
    """
    from .. import integrity

    inputs = integrity.Inputs(store_dir=Path(location.path), now=now, open_error=error)
    result = integrity.run(inputs, "session", (integrity.STORE_UNREADABLE,))
    if not result.problems:
        return json.dumps({})
    problem = result.problems[0]
    return _bounded_output(problem.notice, problem.line)


def _notice_is_due(stamp: str | None, severity: str, now: datetime) -> bool:
    """A notice is due when its key is absent or unparseable, a day or more has passed since the
    recorded one (either direction: a stamp from the future does not silence a notice for as long
    as it is ahead), or the severity is higher than the recorded one.
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D5)
    """
    if stamp is None:
        return True
    from ..integrity import SEVERITY_RANK

    recorded, _, iso = stamp.partition("|")
    before_rank = SEVERITY_RANK.get(recorded)
    try:
        before = datetime.fromisoformat(iso)
        if before_rank is None or before.tzinfo is None:
            return True
        return abs(now - before) >= _NOTICE_REPEAT or SEVERITY_RANK[severity] > before_rank
    except (ValueError, TypeError):
        return True


def _claim_notice(
    store,
    problem: Problem,
    now: datetime,
    diagnostics: HookDiagnostics | None = None,
) -> bool:
    """True iff this process may send ``problem``'s notice to the human, and the claim is made.

    The decision and the write are one ``Store.update_meta_if`` (an immediate transaction): the
    hook registered twice fires both copies for one session start, with different session ids,
    and only the process that writes the stamp emits. When the claim itself fails the notice is
    sent anyway: a duplicate is better than silence. A failure that is a lock another process
    holds is raised instead, so the caller can stop writing after the refused transaction
    (``_due_notices``).
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D5)
    """

    def decide(current: str | None) -> str | None:
        if not _notice_is_due(current, problem.severity, now):
            return None
        return f"{problem.severity}|{now.isoformat()}"

    try:
        return store.update_meta_if(_NOTICE_KEY_PREFIX + problem.check, decide)
    except Exception as e:
        if diagnostics is not None:
            diagnostics.report("integrity", e)
        if _is_transient_lock(e):
            raise
        return True


def _recorded_notice_keys(
    index,
    diagnostics: HookDiagnostics | None = None,
) -> frozenset[str]:
    """The ``integrity_notice:`` meta keys that exist, read from the hook's read-only index
    connection (before it closes), so that clearing a key is a write only when there is one to
    clear. Empty when the index cannot be read: under a lock, the time to write nothing."""
    if index is None:
        return frozenset()
    try:
        rows = index.execute(
            "SELECT key FROM meta WHERE substr(key, 1, ?) = ?",
            (len(_NOTICE_KEY_PREFIX), _NOTICE_KEY_PREFIX),
        ).fetchall()
    except sqlite3.Error as error:
        if diagnostics is not None:
            diagnostics.report("integrity", error)
        return frozenset()
    return frozenset(row[0] for row in rows)


def _ordered_notices(result: RunResult) -> list[Problem]:
    from ..integrity import SEVERITY_RANK

    # Stable sort: registry order within a severity.
    return sorted(
        (p for p in result.problems if p.notice), key=lambda p: -SEVERITY_RANK[p.severity]
    )


def _due_notices(
    store,
    result: RunResult,
    now: datetime,
    recorded: frozenset[str] | None = None,
    diagnostics: HookDiagnostics | None = None,
) -> list[str]:
    """The notices to send to the human now, highest severity first (registry order within one
    severity), and the housekeeping that goes with them: a check that ran and found nothing
    deletes its key, so a problem that comes back after a fix is reported at once. A check that
    did not run (``_NotRun``, an exception, a switch) leaves its key alone.

    Writes are rationed, because each one can be refused when another process holds the write
    lock. A key is deleted only when it exists:
    ``recorded`` is the set of existing keys the caller already read (``None`` reads each clean
    id's key from the store, which takes no write lock), so a healthy start writes nothing. And
    the first failure that is a lock stops all further claims and deletes: the remaining due
    notices are sent unclaimed, a duplicate being better than silence.
    see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D5)
    """
    writable = True
    notices: list[str] = []
    for problem in _ordered_notices(result):
        claimed = True
        if writable:
            try:
                claimed = _claim_notice(store, problem, now, diagnostics)
            except Exception:  # a lock another process holds: write nothing more
                writable = False
        if claimed and problem.notice:
            notices.append(problem.notice)
    for check_id in sorted(result.clean):
        if not writable:
            break
        key = _NOTICE_KEY_PREFIX + check_id
        try:
            if recorded is None:
                if store.get_meta(key) is None:
                    continue
            elif key not in recorded:
                continue
            store.delete_meta(key)
        except Exception as e:
            if diagnostics is not None:
                diagnostics.report("integrity", e)
            if _is_transient_lock(e):
                break
    return notices


def _session_start_duplicate(
    store,
    session_id: str,
    now: datetime,
    diagnostics: HookDiagnostics | None = None,
    *,
    source: str | None = None,
) -> bool:
    """Return whether a recent same-session notice has matching or absent sources."""
    # see design/superpowers/specs/2026-11-20-pretooluse-coverage-design.md (D8)

    def recent_same_session(raw: str | None) -> bool:
        return raw is not None and _is_recent_stamp(raw, session_id, now, source)

    def decide(current: str | None) -> str | None:
        # A duplicate found inside the transaction leaves the ledger untouched.
        if recent_same_session(current):
            return None
        stamp = f"{session_id}|{now.isoformat()}"
        return f"{stamp}|{source}" if source else stamp

    # A known duplicate needs no writer lock. Recheck under the write transaction so a
    # concurrent copy can see the first copy's stamp.
    # see design/superpowers/specs/2026-10-02-session-start-dedupe-atomic-design.md (D2)
    try:
        if recent_same_session(store.get_meta(_SESSION_START_KEY)):
            return True
        return not store.update_meta_if(_SESSION_START_KEY, decide)
    except Exception as error:
        if diagnostics is not None:
            diagnostics.report("session", error)
        return False


def _reset_file_claims(store, payload: dict, session_id: str, now: datetime) -> None:
    """After a compaction or a clear, delete the PreToolUse file claims of the agent whose
    context it was, so that agent regains its allowances and a file it reads again is
    delivered again. The agent is the one the payload names (``_agent_identity``, the function
    PreToolUse builds its keys with), ``-`` for the session's own agent.

    Once per notice: hosts repeat a SessionStart (a second registration, a retry), and a
    repeat must not delete the claims made since the first. The first reset leaves a stamp
    ``pretool_reset:<session>:<agent>:<source>``; a notice with the same source for the same
    agent within ``_SESSION_START_DEDUPE_SECONDS`` of that stamp changes nothing. A compact
    that follows a startup has no stamp and resets. Called before the duplicate gate.

    The stamp check, the deletion and the stamp write are one store transaction
    (``Store.delete_meta_prefix_stamped``): the repeats of a notice arrive together, and
    with three transactions two of them would both find no stamp.
    """
    agent = _agent_identity(payload) or "-"
    stamp_key = f"{_PRETOOL_RESET_KEY_PREFIX}{session_id}:{agent}:{payload.get('source')}"
    window = timedelta(seconds=_SESSION_START_DEDUPE_SECONDS)

    def repeated(raw: str | None) -> bool:
        stamped = _parse_stamp(raw)
        # A stamp newer than ``now`` is a repeat too: this notice read its clock, then waited
        # for the reservation while a notice that read its clock later reset and stamped.
        return stamped is not None and abs(now - stamped) < window

    identity = f"{session_id}:{agent}:"
    store.delete_meta_prefix_stamped(
        _PRETOOL_FILE_KEY_PREFIX + identity,
        stamp_key,
        now.isoformat(),
        repeated,
        extra_prefixes=(
            _PRETOOL_EXACT_KEY_PREFIX + identity,
            _PRETOOL_EXPANDED_KEY_PREFIX + identity,
        ),
    )


def _is_recent_stamp(raw: str, session_id: str, now: datetime, source: str | None) -> bool:
    """Match session, a recent aware timestamp, and the source when both notices name one."""
    prev_id, _, stamp = raw.partition("|")
    if prev_id != session_id:
        return False
    prev_stamp, _, prev_source = stamp.partition("|")
    if prev_source and source and prev_source != source:
        return False
    try:
        prev_dt = datetime.fromisoformat(prev_stamp)
    except ValueError:
        return False
    # abs(): `now` is taken before the read, so a sibling hook that committed a later stamp
    # first leaves a genuine duplicate a few ms "in the future"; a stamp a whole window or
    # more ahead is not a duplicate.
    # A naive stamp is stale so the transaction can replace it without an invalid subtraction.
    return (
        prev_dt.tzinfo is not None
        and abs((now - prev_dt).total_seconds()) < _SESSION_START_DEDUPE_SECONDS
    )


# Calibration (owner's verdict from live manual testing): Claude Code calls the Stop hook
# after EVERY completed agent turn, and the once-per-session capture ledger let the very
# first one through -- so the nudge fired at the end of turn one of practically every
# session, before there was anything worth distilling. Requiring >= 2 real user prompts is
# the cheapest signal that a session has moved past a single request/response and might
# plausibly contain a durable decision.
_MIN_USER_PROMPTS = 2


# Host-emitted turns persist as `type: "user"` entries with NO distinguishing flag (measured
# on real session files, 2026-07-30; re-measured 2026-10-03 over the 400 most recent
# transcripts) -- content prefix is the only way to tell them from a typed prompt. The
# slash-command wrappers, a finished background agent's `<task-notification>`, an agent-team
# `<teammate-message` (no closing `>`: it carries attributes) and a `!` command's output.
# A typed slash command that starts `<command-message>` and a `!` command's `<bash-input>`
# are a person's own turn and keep counting. A genuine prompt starting with one of these
# literals would merely raise the nudge threshold by one; this is a heuristic gate, not
# provenance.
_HOST_EMITTED_PREFIXES = (
    "<command-name>",
    "<local-command-stdout>",
    "<local-command-caveat>",
    "<task-notification>",
    "<teammate-message",
    "<bash-stdout>",
    # The lead's own session receives a teammate's message as this plain-text line, with the
    # `<teammate-message` tag on the next line.
    "Another Claude session sent a message",
)

# Newer Claude Code writes provenance on some user lines. These values mark a line the host
# wrote, including task notifications in plain prose that no prefix catches. They are only
# ever a "not a person" signal: teammate, slash-command and `!` lines carry no fields at all,
# so an absent field proves nothing (measured over the 400 most recent transcripts,
# 2026-10-03).
# see design/superpowers/specs/2026-10-03-stop-gate-host-messages-design.md
_HOST_ORIGIN_KINDS = frozenset({"task-notification"})
_HOST_PROMPT_SOURCES = frozenset({"system"})


def _is_real_user_prompt(entry: object) -> bool:
    """True for a transcript line that is an actual user-typed prompt.

    Claude Code session transcripts (JSONL) use ``type: "user"`` for ALL of: a real prompt
    (``message.content`` is a string, or a list containing at least one non-``tool_result``
    block -- e.g. text/image), a tool result being fed back to the agent (a list of ONLY
    ``tool_result`` blocks), hook-injected feedback (top-level ``isMeta: true`` -- 4c-findings
    §2: one real prompt + one injection used to read as exactly ``_MIN_USER_PROMPTS``),
    post-compaction continuation summaries (``isCompactSummary: true``), and slash-command
    wrappers (no flag at all -- excluded by :data:`_HOST_EMITTED_PREFIXES`). All shapes
    measured on persisted session files, 2026-07-30.
    """
    if not isinstance(entry, dict) or entry.get("type") != "user":
        return False
    if entry.get("isMeta") or entry.get("isCompactSummary"):
        return False
    origin = entry.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if isinstance(kind, str) and kind in _HOST_ORIGIN_KINDS:
        return False
    source = entry.get("promptSource")
    if isinstance(source, str) and source in _HOST_PROMPT_SOURCES:
        return False
    message = entry.get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return not content.lstrip().startswith(_HOST_EMITTED_PREFIXES)
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                continue
            if (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
                and block["text"].lstrip().startswith(_HOST_EMITTED_PREFIXES)
            ):
                continue
            return True
        return False
    return False


# Codex rollouts (see design/superpowers/specs/2026-10-01-codex-capture-gate-design.md, D1).
# A rollout has no `type: "user"` lines: a user turn is a `response_item` whose payload is a
# `message` with `role: "user"`, and Codex also writes its OWN user-role messages there. A turn
# is classified by the start of its first `input_text` block, and a person's prompt is any turn
# that does not start with one of these. Prefixes, without a closing `>`, because the
# `<hook_prompt …>` and `<codex_internal_context …>` tags carry attributes. As with the Claude
# wrappers above, a genuine prompt that begins with one merely raises the threshold by one; the
# list failing is visible (a new injected tag counts as a prompt), the opposite of an event
# schema changing under a counter that then reads zero. The Claude wrappers are included for
# older Codex builds and for threads that carry them.
_CODEX_INJECTED_PREFIXES = (
    "# AGENTS.md",
    "<environment_context",
    "<recommended_plugins",
    "<skill",
    "<turn_aborted",
    "<user_instructions",
    "<hook_prompt",  # a Stop hook's block reason, fed back: Codex's `isMeta`
    "<codex_internal_context",
    "<send_user_message_question_reply",  # a person's answer to a question, mid-turn
) + _HOST_EMITTED_PREFIXES
# `thread_source` values of a thread no person works in (a subagent, Codex's automatic reviewer).
_CODEX_NON_PERSON_THREADS = frozenset({"subagent", "guardian_review"})
# A headless `codex exec` run: scripts and review panels, where a Stop block would replace the
# run's `-o` output (or an SDK caller's result) with the continuation. Told apart by either
# field: the CLI's `originator`, and the `source` string `exec`, which is also what remains when
# the Codex TypeScript SDK runs `codex exec` under an originator of its own (`codex_sdk_ts`).
# All 149 `codex_exec` rollouts measured carry `source: "exec"`; a person's thread has `cli` or
# `vscode`.
_CODEX_HEADLESS_ORIGINATOR = "codex_exec"
_CODEX_HEADLESS_SOURCE = "exec"


def _is_codex_real_user_prompt(entry: dict) -> bool:
    """True for a rollout line that is a person's prompt: a user-role `message` `response_item`
    whose first `input_text` block does not start with :data:`_CODEX_INJECTED_PREFIXES`.

    The `event_msg` ``item_completed`` lines that mirror each prompt are never counted, so a
    prompt is not counted twice, and a message with no `input_text` block (an image alone)
    does not count. An image prompt (``<image …>``, the image, ``</image>``, then the text)
    counts once, by its first block. see
    design/superpowers/specs/2026-10-01-codex-capture-gate-design.md (D1)
    """
    if entry.get("type") != "response_item":
        return False
    payload = entry.get("payload")
    if (
        not isinstance(payload, dict)
        or payload.get("type") != "message"
        or payload.get("role") != "user"
    ):
        return False
    content = payload.get("content")
    if not isinstance(content, list):
        return False
    for block in content:
        if (
            isinstance(block, dict)
            and block.get("type") == "input_text"
            and isinstance(block.get("text"), str)
        ):
            return not block["text"].lstrip().startswith(_CODEX_INJECTED_PREFIXES)
    return False


# Grok Build transcripts (see design/superpowers/specs/2026-10-30-grok-stop-capture-nudge-design.md,
# D1). `updates.jsonl` holds `{timestamp, method, params}` lines with no top-level `type`, so the
# Claude and Codex predicates never match one, and a Claude or Codex line has no `method`. A
# person's prompt is a `user_message_chunk`; Grok writes its own notices there too, wrapped in
# `<system-reminder>`. A Stop block's reason is a `hook_annotation`, never a user chunk.
_GROK_METHODS = frozenset({"session/update", "_x.ai/session/update"})
_GROK_INJECTED_PREFIXES = ("<system-reminder>",) + _HOST_EMITTED_PREFIXES
# Lines Grok writes between the blocks of one prompt (an image it did not send), which do not end
# the prompt's run of chunks.
_GROK_IN_PROMPT_UPDATES = frozenset({"image_dropped"})
# `summary.json`'s `session_kind` for a `grok -p` run, whose output a Stop block would extend.
_GROK_HEADLESS_KIND = "headless"
# The Stop events that are not a turn a person ended (D3): process exit, and the turns Grok starts
# itself. `subagent-completed-` and `task-completed-` are captured; the others are the synthetic
# prompt-id prefixes in the Grok Build 1.0.70 binary, kept here so a turn Grok starts never
# spends the session's nudge.
_GROK_TURN_END_REASON = "end_turn"
_GROK_COMPLETION_PROMPTS = (
    "subagent-completed-",
    "task-completed-",
    "bash-completed-",
    "monitor-completed-",
    "workflow-completed-",
    "parent-agent-message-",
    "parent-message-",
    "notifications-",
    "goal-summary-",
    "goal-classifier-nudge-",
    "plan-resume-",
)


def _is_grok_line(entry: dict) -> bool:
    """True for a Grok Build ``updates.jsonl`` line: a session-update ``method`` with a dict
    ``params.update``."""
    params = entry.get("params")
    method = entry.get("method")
    return (
        isinstance(method, str)
        and method in _GROK_METHODS
        and isinstance(params, dict)
        and isinstance(params.get("update"), dict)
    )


def _grok_update(entry: dict) -> tuple[str | None, dict]:
    """The ``sessionUpdate`` kind and the update of a Grok line (``None`` for any other line)."""
    if not _is_grok_line(entry):
        return None, {}
    update = entry["params"]["update"]
    kind = update.get("sessionUpdate")
    return (kind if isinstance(kind, str) else None), update


def _is_grok_person_chunk(update: dict) -> bool:
    """True for a ``user_message_chunk`` a person typed: its text does not start with Grok's
    ``<system-reminder>`` or a host-emitted prefix."""
    content = update.get("content")
    if not isinstance(content, dict) or not isinstance(content.get("text"), str):
        return False
    return not content["text"].lstrip().startswith(_GROK_INJECTED_PREFIXES)


def _grok_session_kind(transcript_path: str) -> str | None:
    """``session_kind`` from the ``summary.json`` beside a Grok transcript; None when absent."""
    try:
        summary = json.loads(
            (Path(transcript_path).parent / "summary.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    kind = summary.get("session_kind") if isinstance(summary, dict) else None
    return kind if isinstance(kind, str) and kind else None


def _grok_stop_skipped(payload: dict) -> bool:
    """True for a Grok Stop that must not nudge: a ``reason`` other than ``end_turn``
    (``shutdown`` on every process exit), a ``promptId`` of a turn Grok started itself, or a
    headless session (its ``summary.json``), on the re-arm path too. Only on the ``grok`` host
    family.
    see design/superpowers/specs/2026-10-30-grok-stop-capture-nudge-design.md (D3)
    """
    if _host_family() != "grok":
        return False
    reason = payload.get("reason")
    if reason is not None and reason != _GROK_TURN_END_REASON:
        return True
    prompt_id = payload.get("promptId")
    if isinstance(prompt_id, str) and prompt_id.startswith(_GROK_COMPLETION_PROMPTS):
        return True
    transcript_path = payload.get("transcript_path")
    return (
        isinstance(transcript_path, str)
        and bool(transcript_path)
        and _grok_session_kind(transcript_path) == _GROK_HEADLESS_KIND
    )


class _TranscriptStats(NamedTuple):
    real_prompts: int
    tool_uses: int
    entrypoint: str | None
    # Codex only (the first `session_meta` of a rollout); None / False for a Claude transcript.
    thread_source: str | None = None
    originator: str | None = None
    codex_subagent: bool = False
    source: str | None = None
    # Grok only (``summary.json`` beside the transcript); None for a Claude or Codex transcript.
    session_kind: str | None = None


def _transcript_stats(transcript_path: str) -> _TranscriptStats:
    """One pass over a transcript JSONL file, any host's shape: real user prompts
    (``_is_real_user_prompt``, ``_is_codex_real_user_prompt`` for a Codex rollout's
    ``response_item`` lines, or a run of a person's ``user_message_chunk`` lines in a Grok
    ``updates.jsonl``), assistant ``tool_use`` blocks (Grok: ``tool_call`` lines), the
    first-seen top-level ``entrypoint`` field, and, for a rollout, the thread kind its FIRST
    ``session_meta`` names (a forked subagent carries its own meta first and its parent's
    second).

    A single malformed line is skipped rather than fatal, so one corrupt row doesn't zero
    out an otherwise-substantial session (the skip is shared by all the counts — one
    parse, one policy). A missing/unreadable file (bad path, permissions) propagates to
    the caller -- ``stop``'s outer ``try/except`` turns that into the same "print {} and
    allow" as any other never-crash failure. A transcript with no ``entrypoint`` anywhere
    reports ``None``; the field is informational (the gate counts prompts only). A Grok
    transcript also reports the ``session_kind`` of the ``summary.json`` beside it.
    see design/superpowers/specs/2026-10-01-codex-capture-gate-design.md (D1)
    see design/superpowers/specs/2026-10-30-grok-stop-capture-nudge-design.md (D1)
    """
    real_prompts = 0
    tool_uses = 0
    entrypoint: str | None = None
    meta_seen = False
    thread_source: str | None = None
    originator: str | None = None
    codex_subagent = False
    source_name: str | None = None
    grok_seen = False
    in_grok_prompt = False  # inside a run of user chunks: one prompt however many chunks
    grok_prompt_index: object = None  # the open run's `_meta.promptIndex`, when Grok sends one
    with open(transcript_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            if entrypoint is None:
                ep = entry.get("entrypoint")
                if isinstance(ep, str) and ep:
                    entrypoint = ep
            if not meta_seen and entry.get("type") == "session_meta":
                meta_seen = True
                meta = entry.get("payload")
                if isinstance(meta, dict):
                    ts, orig = meta.get("thread_source"), meta.get("originator")
                    thread_source = ts if isinstance(ts, str) and ts else None
                    originator = orig if isinstance(orig, str) and orig else None
                    source = meta.get("source")
                    codex_subagent = isinstance(source, dict) and "subagent" in source
                    source_name = source if isinstance(source, str) and source else None
            grok_kind, update = _grok_update(entry)
            if grok_kind is not None:
                grok_seen = True
                if grok_kind == "user_message_chunk":
                    # The run opens at its first person chunk: an image block or a Grok notice
                    # before the text does not hide the prompt. A different `promptIndex`
                    # inside a run is a new prompt.
                    meta = update.get("_meta")
                    index = meta.get("promptIndex") if isinstance(meta, dict) else None
                    if _is_grok_person_chunk(update) and (
                        not in_grok_prompt or (index is not None and index != grok_prompt_index)
                    ):
                        real_prompts += 1
                        in_grok_prompt = True
                        grok_prompt_index = index
                    continue
                if grok_kind in _GROK_IN_PROMPT_UPDATES:
                    continue
                in_grok_prompt = False
                if grok_kind == "tool_call":
                    tool_uses += 1
                continue
            if _is_real_user_prompt(entry) or _is_codex_real_user_prompt(entry):
                real_prompts += 1
            elif entry.get("type") == "assistant":
                message = entry.get("message")
                if isinstance(message, dict) and isinstance(message.get("content"), list):
                    tool_uses += sum(
                        1
                        for block in message["content"]
                        if isinstance(block, dict) and block.get("type") == "tool_use"
                    )
    return _TranscriptStats(
        real_prompts,
        tool_uses,
        entrypoint,
        thread_source,
        originator,
        codex_subagent,
        source_name,
        _grok_session_kind(transcript_path) if grok_seen else None,
    )


def _is_substantial(stats: _TranscriptStats) -> bool:
    """True when a transcript's stats say the session is worth a capture nudge.

    Claude Code: >= ``_MIN_USER_PROMPTS`` real prompts, so a headless one-prompt ``claude -p``
    run is never nudged (its answer is the run's ``result``, which the extra turn a Stop block
    forces would replace). Codex: the same prompt count, and never a thread no person works
    in (a subagent or the automatic reviewer, by ``thread_source`` or by a subagent
    ``source``) or a headless ``codex exec`` run (its ``originator`` is ``codex_exec``, or its
    ``source`` is ``exec``, which also catches the TypeScript SDK's own originator), whose
    Stop block would replace its output. A rollout with no ``thread_source`` (an older Codex)
    is a person's thread. Grok: the same prompt count, never a headless ``grok -p`` session,
    whose output a Stop block would extend. A Claude transcript has none of these fields, so
    the thread rules are inert there.
    see design/superpowers/specs/2026-10-01-codex-capture-gate-design.md (D2) and
    design/superpowers/specs/2026-11-07-stop-nudge-yield-and-headless-gate-design.md (D1)
    """
    if (
        stats.codex_subagent
        or stats.thread_source in _CODEX_NON_PERSON_THREADS
        or stats.originator == _CODEX_HEADLESS_ORIGINATOR
        or stats.source == _CODEX_HEADLESS_SOURCE
        or stats.session_kind == _GROK_HEADLESS_KIND
    ):
        return False
    return stats.real_prompts >= _MIN_USER_PROMPTS


def _session_sections(
    store: Store,
    reader: GraphifyReader | None,
    borrowed_from: Path | None,
    diagnostics: HookDiagnostics | None = None,
) -> list[MapSection] | None:
    """Read the cached map sections, deferring unusable caches to the community fallback."""
    from ..retrieval import (
        TOC_CACHE_KEY,
        build_toc,
        live_global_mistakes,
        render_sections,
        toc_sections,
    )

    # A usable, non-empty domains cache selects live globals. Otherwise use top_tier_sections.
    sections = None
    try:
        cache = json.loads(store.get_meta(TOC_CACHE_KEY) or "null")
    except json.JSONDecodeError:
        cache = None
    if borrowed_from is not None:
        # A worktree's cache is only as fresh as its last sync, and the sync is best-effort:
        # build the domain map in memory instead of trusting a cached one. The count walks
        # every domain's decisions (about 0.1 s on a real store), which is the price of a
        # map that is never older than the store. The borrowed reader is open, so the
        # count includes the decisions anchored to a whole document, like the main
        # checkout's.
        try:
            cache = build_toc(store, reader)
        except Exception as error:
            if diagnostics is not None:
                diagnostics.report("cache", error)
            cache = None
    if isinstance(cache, dict) and cache.get("domains"):
        try:
            try:
                cache = {**cache, **live_global_mistakes(store)}
            except Exception as error:
                if diagnostics is not None:
                    diagnostics.report("cache", error)
                raise
            sections = toc_sections(cache)
            render_sections(sections)  # a shape it cannot render falls back here
        except Exception:
            sections = None
    return sections


def _session_drift(
    store: Store, diagnostics: HookDiagnostics | None = None
) -> tuple[int, tuple[int, str] | None] | None:
    """Refresh retrieval's drift markers even when the drift notice is off.

    The switch controls prose, as gating the refresh froze the cache at its pre-off state.
    See design/superpowers/specs/2026-07-30-drift-supersede-affordance-design.md (I5, option b).
    """
    try:
        from ..sync import refresh_code_drift_snapshot

        return refresh_code_drift_snapshot(store, busy_timeout_seconds=0.0)
    except Exception as error:
        if diagnostics is not None:
            diagnostics.report("drift", error)
        return None


def _session_integrity(
    store: Store,
    location: StoreLocation,
    reader: GraphifyReader | None,
    graph_path: Path | None,
    borrowed_from: Path | None,
    drift: tuple[int, tuple[int, str] | None] | None,
    host_family: str | None = None,
    diagnostics: HookDiagnostics | None = None,
) -> tuple[RunResult, frozenset[str], datetime]:
    """Read model lines and candidate notices in registry order before the caller claims them.
    See design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D1, D5).
    """
    from .. import integrity
    from ..gitio import open_index_ro

    def report(stage: str, error: Exception) -> None:
        if diagnostics is not None:
            diagnostics.report(stage, error)

    now = datetime.now(UTC)
    drift_count, drift_recent = drift if drift is not None else (None, None)
    index = open_index_ro(
        Path(store.path),
        on_error=lambda error: report("integrity", error),
        busy_timeout_seconds=0.0,
    )
    try:
        recorded = _recorded_notice_keys(index, diagnostics)
        result = integrity.run(
            integrity.Inputs(
                store_dir=Path(store.path),
                now=now,
                store=store,
                index=index,
                reader=reader,
                graph_path=graph_path,
                borrowed_from=borrowed_from,
                drift_count=drift_count,
                drift_recent=drift_recent,
            ),
            "session",
            integrity.CHECKS[:5]
            + session_host_checks(location, host_family)
            + integrity.CHECKS[5:],
        )
    finally:
        if index is not None:
            try:
                index.close()
            except Exception as error:
                report("cleanup", error)
    return result, recorded, now


def _render_session_start(
    sections: Sequence[MapSection],
    status: Sequence[str],
    notices: Sequence[str],
    host_family: str | None = None,
) -> str:
    """Fit the opening instructions, running version, map, and due notices.
    See design/superpowers/specs/2026-10-03-host-wiring-checks-design.md (D1).
    """
    head = f"{session_start_instruction(host_family)}\n\n{version_line()}\n\n"
    return _fit_session_output(head, sections, status, notices)


def session_start() -> None:
    """SessionStart hook (Stage 4): inject the phase-1 top-tier map as additionalContext.

    An absent store gets setup guidance without being created. Existing stores retain the
    normal map, telemetry and failure behavior below.

    Reads $SIDEGRAPH_DIR (or legacy $SIDEGRAPH_DB) / $SIDEGRAPH_GRAPH (same env, same
    resolution, as the server and CLI — see ``config.resolve_store_location``). A relative
    store that does not exist under the hook root (Claude Code's $CLAUDE_PROJECT_DIR, else
    the cwd) is looked up in the ancestors inside the repository, so a session started in a
    subdirectory uses the repository's store. The graph is the one that store's project holds
    (``config.default_graph_path``). Must never
    crash the session — any failure prints ``{}`` and exits 0, except a store that cannot be
    opened (not a lock another process holds): that prints a ``systemMessage`` naming the cause
    and the fix.

    The status lines (pending ratification, drift, borrowed or stale graph, stray store, missing
    graph, orphaned records, skipped files) come from the integrity registry, which also yields
    the notices sent to the human as ``systemMessage``, at most once a day per check — see
    ``sidegraph.integrity`` and design/superpowers/specs/2026-10-02-integrity-self-check-design.md.

    Double-injection dedupe: a repeated notice within :data:`_SESSION_START_DEDUPE_SECONDS`
    exits silently when the session matches and the sources match or either is absent.
    A change between named sources delivers a fresh map. See :func:`_session_start_duplicate`.

    First of all, before the store opens, it records the commit uv resolved for an ``@main``
    install so the hot-path hooks launch from it, in a ``try`` of its own: whatever happens
    there changes nothing below — see :mod:`sidegraph.host.launch` and
    design/superpowers/specs/2026-10-03-launch-from-session-commit-design.md.
    """
    run = hook_log.Run("SessionStart")  # first: the run log's elapsed time starts here
    if take_repo_root_flag(sys.argv):
        anchor_to_project()
    if len(sys.argv) > 1:
        refuse_arguments(
            "sidegraph-session-start", "Injects the project's decision map at session start."
        )
    diagnostics = HookDiagnostics("SessionStart")
    delivered = False
    try:
        from . import launch

        launch.record_launch_commit(on_error=lambda error: diagnostics.report("launch", error))
    except Exception as error:
        diagnostics.report("launch", error)
    stage = "startup"
    try:
        from ..config import (
            _interrupted,
            _present_by_lstat,
            default_graph_path,
            missing_store_message,
            resolve_store_location,
        )
        from ..engine.reader import GraphifyReader, open_borrowed_reader
        from ..retrieval import top_tier_sections
        from ..store import Store

        stage = "payload"
        payload = _read_payload()
        stage = "store"
        location = resolve_store_location(
            root=claude_project_root(),
            search_ancestors=True,
            warn_on_create=False,
        )
        # An interrupted migration is checked first: a store that was moved aside is "missing"
        # by lstat, but the opening below names the interruption and its remedy.
        if not _present_by_lstat(location.path) and not _interrupted(location.path):
            print(_bounded_output(missing_store_message(location.path), None))
            return
        run.store_dir = location.path
        # A store that cannot open used to print `{}` and switch memory off with no word to
        # anyone. Only a lock another process holds keeps that: it passes by itself.
        # see design/superpowers/specs/2026-10-02-integrity-self-check-design.md (D3)
        try:
            store = Store(
                location.path, busy_timeout_seconds=HOOK_BUSY_SECONDS, stop_waiting_after_busy=True
            )
        except Exception as e:
            if isinstance(e, StoreRequirementError):
                run.store_dir = None  # a store of a newer release is left exactly as it was
            else:
                run.note(e)
                diagnostics.report("store", e)
            if _is_transient_lock(e):
                raise
            print(_render_unreadable_store(location, e, datetime.now(UTC)))
            return
        # Not payload["session_id"] directly: that field is the umbrella workspace session
        # on Codex, not this session — see _session_identity.
        stage = "session"
        session_id, session_group = _session_identity(payload)
        # Compaction can follow startup inside the duplicate window: reset before that gate.
        if session_id and payload.get("source") in ("compact", "clear"):
            try:
                agent = _agent_identity(payload) or "-"
                store.delete_meta_prefix(f"{_MCP_SENT_KEY_PREFIX}{session_id}:{agent}:")
                if _host_family() == "codex":
                    rollout = re.fullmatch(
                        r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-"
                        r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})",
                        session_id,
                    )
                    if rollout is not None:
                        store.delete_meta_prefix(f"{_MCP_SENT_KEY_PREFIX}{rollout[1]}:{agent}:")
            except Exception as error:
                diagnostics.report("mcp-sent-reset", error)
            try:
                _reset_file_claims(store, payload, session_id, datetime.now(UTC))
            except Exception as error:
                diagnostics.report("file-claims-reset", error)

        # D7.2: double-injection dedupe, checked BEFORE any other work (sync/TOC/nudges) —
        # a duplicate SessionStart call for the same session within the window exits
        # silently, same "print {} and return" shape the Stop hook's own one-shot ledger
        # uses. Gated on a real session id (see _session_start_duplicate's docstring).
        source = payload.get("source")
        if session_id and _session_start_duplicate(
            store,
            session_id,
            datetime.now(UTC),
            diagnostics,
            source=source if isinstance(source, str) else None,
        ):
            run.cause = hook_log.DUPLICATE
            print(json.dumps({}))
            return

        # Own try/except, like the ratification nudge below: telemetry must never cost the
        # map, which is this hook's only real deliverable.
        try:
            if session_id:
                # D7.3 (staleness-machinery wave, E8: author=None session=None on
                # Stop-channel captures): this write is now UNCONDITIONAL — no longer
                # gated on telemetry_enabled() — because the MCP server's capture path falls back
                # to it for provenance.session_id when the caller passed none (best-effort
                # attribution, not security; see that fallback's own docstring).
                now_iso = datetime.now(UTC).isoformat()
                # One stamp per session, tagged with the host family this hook belongs to, so
                # an MCP server that cannot learn its own id can still tell hosts apart. The
                # legacy single key stays for one minor (a still-running old server reads it).
                # see design/superpowers/specs/2026-10-11-session-attribution-design.md (D5, D7)
                store.set_meta(
                    f"{TELEMETRY_SESSION_STAMP_PREFIX}{session_id}",
                    f"{now_iso}|{_host_family()}",
                )
                store.set_meta(TELEMETRY_SESSION_KEY, f"{session_id}|{now_iso}")
                if session_group:
                    store.set_meta(TELEMETRY_SESSION_GROUP_KEY, session_group)
            # Pruning is deliberately NOT gated on telemetry_enabled() (practitioner
            # re-review round 2): it used to be, which meant opting out froze the 30-day
            # retention of whatever journal already existed — an opt-out that makes the
            # data live LONGER is the wrong way round for GDPR and for a works council.
            # Recording stays off when the flag is off; expiry keeps running regardless,
            # so opting out strictly reduces what is retained.
            store.prune_telemetry_events()
        except Exception as error:
            diagnostics.report("telemetry", error)
        # Where this session's host transcript lives, for `sidegraph-stats` to read locally.
        # Its own try, after the prune: a failing write costs neither the map nor the expiry.
        # see design/superpowers/specs/2026-11-07-stats-cited-back-and-asked-design.md (D4)
        try:
            transcript = payload.get("transcript_path")
            if session_id and isinstance(transcript, str) and transcript and _journals_showings():
                store.record_session_transcript(session_id, transcript, _host_family())
        except Exception as error:
            diagnostics.report("telemetry", error)
        # Per-session stamps outlive the longest reader TTL (24 h) by an hour and no more:
        # with telemetry off they are retained session ids, so they expire like the journals.
        try:
            store.prune_meta_prefixes(
                (TELEMETRY_SESSION_STAMP_PREFIX,),
                older_than=timedelta(hours=_SESSION_STAMP_RETENTION_HOURS),
            )
        except Exception as error:
            diagnostics.report("telemetry", error)
        # The PreToolUse per-file keys are up to ten per agent (hundreds a day in a session that
        # spawns subagents), so they expire like the journals do; the two one-shot prefixes
        # older versions wrote are cleared too, and so are the Stop hook's per-session re-arm
        # stamps. Its own try: the journal prune above failing must not leave these to pile up,
        # and vice versa.
        # see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D2)
        try:
            store.prune_meta_prefixes(
                (*_PRETOOL_PRUNE_PREFIXES, _CAPTURE_REARM_KEY_PREFIX, _MCP_SENT_KEY_PREFIX),
                older_than=timedelta(days=_PRETOOL_KEY_RETENTION_DAYS),
            )
            store.prune_meta_prefixes((MCP_CALLER_KEY_PREFIX,), older_than=timedelta(days=1))
        except Exception as error:
            diagnostics.report("telemetry", error)

        # A linked worktree has the tracked store and no graph: with none of its own, the
        # main checkout's graph is read (`borrowed_from` is that checkout's root) and synced
        # index-only (`canonical_writes=False`): the worktree's index starts cold, and the sync
        # derives it without rewriting any tracked file (its moved rung abstains).
        # see design/superpowers/specs/2026-10-01-worktree-borrowed-graph-design.md (D2)
        borrowed_from: Path | None = None
        graph_path: Path | None = None
        stage = "graph"
        try:
            graph_path = default_graph_path(store.path)
            reader = GraphifyReader(graph_path)
        except Exception as error:
            if not isinstance(error, FileNotFoundError):
                diagnostics.report("graph", error)
            reader = None
            borrowed = open_borrowed_reader(store.path)
            if borrowed is not None:
                reader, borrowed_from = borrowed
        try:
            from .. import sync as _sync

            if borrowed_from is None:
                _sync.maybe_sync(store, reader)
            else:
                _sync.maybe_sync(store, reader, canonical_writes=False)
        except Exception as error:
            diagnostics.report("sync", error)  # the map still renders un-synced

        stage = "cache"
        sections = _session_sections(store, reader, borrowed_from, diagnostics)
        if sections is None:
            stage = "render"
            sections = top_tier_sections(store, reader)
        drift = _session_drift(store, diagnostics)
        status: list[str] = []
        notices: list[str] = []
        try:
            result, recorded, now = _session_integrity(
                store,
                location,
                reader,
                graph_path,
                borrowed_from,
                drift,
                diagnostics=diagnostics,
            )
            status = [problem.line for problem in result.problems if problem.line]
            notices = _due_notices(store, result, now, recorded, diagnostics)
        except Exception as error:
            diagnostics.report("integrity", error)
        print(_render_session_start(sections, status, notices))
        delivered = True
    except Exception as error:
        run.note(error)
        diagnostics.report(stage, error)
        print(json.dumps({}))
    finally:
        # After the answer is printed and flushed: the tally never delays the map.
        with contextlib.suppress(Exception):
            sys.stdout.flush()
        run.finish(delivered)


# A session that was already nudged is nudged again when at least this long has passed since its
# last nudge AND at least this many commits were authored since then. The last nudge is the meta
# key ``capture_rearm:<session>`` (an ISO timestamp; SessionStart expires it with the other
# per-session keys). A session captured before the key existed falls back to the ``captured_at``
# of its ``capture_sessions`` row, which the schema makes NOT NULL.
# see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D2, D3)
_CAPTURE_REARM_KEY_PREFIX = "capture_rearm:"
_REARM_GAP = timedelta(minutes=30)
_REARM_MIN_COMMITS = 10
_REARM_GIT_TIMEOUT_SECONDS = 2
# ``git log --since`` compares committer dates and stops at the first commit older than the
# bound, while the count is by author date. A commit authored after the nudge whose committer
# date is older (clock skew, an explicit GIT_COMMITTER_DATE) would hide everything behind it, so
# the walk starts this much earlier than the nudge. Dropping the bound costs 0.36 s per call on
# a 55,290-commit repository, and the check runs at every Stop of a nudged session.
_REARM_SKEW_MARGIN = timedelta(days=1)


def _parse_stamp(value: str | None) -> datetime | None:
    """An ISO timestamp from the ledger as an aware datetime, or ``None`` when it is absent or
    not one."""
    try:
        stamp = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    if stamp is not None and stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp


def _read_capture_ledger(
    peek: sqlite3.Connection, session_id: str
) -> tuple[str, str | None] | None:
    """What the read-only peek knows of a session: ``(captured_at, capture_rearm)`` when it was
    already nudged (the second is ``None`` for a session that predates the key), else ``None``.

    One connection reads both, so the in-gap Stop stays one cheap open.
    see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D5)
    """
    row = peek.execute(
        "SELECT captured_at FROM capture_sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    if row is None:
        return None
    stamp = peek.execute(
        "SELECT value FROM meta WHERE key = ?", (_CAPTURE_REARM_KEY_PREFIX + session_id,)
    ).fetchone()
    return row["captured_at"], (stamp["value"] if stamp else None)


def _commits_since(
    store_path: Path,
    since: datetime,
    diagnostics: HookDiagnostics | None = None,
) -> int | None:
    """How many commits authored at or after ``since`` are reachable from a local branch or
    ``HEAD``, or ``None`` when git could not say (a failure or a timeout means no re-arm).

    Author dates, not committer dates: a rebase or cherry-pick of old commits is not new work.
    ``--since`` only bounds the walk, and it compares committer dates: it is set
    ``_REARM_SKEW_MARGIN`` before ``since`` so a commit authored after ``since`` with an older
    committer date is still reached. The author-time filter is the count. Runs in the project
    the store belongs to, with git's repository-local variables dropped. Stdlib and ``gitenv``
    only: ``verify.find_store_project_repo`` would pull in the models on the hook's cheap path.
    see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D3)
    """
    import subprocess

    from .. import gitenv

    since_epoch = int(since.timestamp())
    walk_epoch = int((since - _REARM_SKEW_MARGIN).timestamp())
    try:
        done = gitenv.run_git(
            ["log", "--branches", "HEAD", f"--since={walk_epoch}", "--format=%at", "--"],
            _store_project_root(store_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_REARM_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        if diagnostics is not None:
            diagnostics.report("rearm", error)
        return None
    if done.returncode != 0:
        return None
    return sum(1 for line in done.stdout.split() if line.isdigit() and int(line) >= since_epoch)


def _rearm_commits(
    store_path: Path,
    captured_at: str,
    stamp: str | None,
    diagnostics: HookDiagnostics | None = None,
) -> int | None:
    """The commits that make an already-nudged session due another nudge, or ``None`` when it
    is not due: inside the gap (no git work at all), a git failure, or too few commits.
    see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D2, D5)
    """
    last = _parse_stamp(stamp) or _parse_stamp(captured_at)
    if last is None or datetime.now(UTC) - last < _REARM_GAP:
        return None
    commits = _commits_since(store_path, last, diagnostics)
    return commits if commits is not None and commits >= _REARM_MIN_COMMITS else None


def _stop_drift(store: Store, diagnostics: HookDiagnostics | None = None) -> int | None:
    """Refresh drift at Stop so commits made in this session count in its nudge.
    See design/superpowers/specs/2026-07-30-drift-supersede-affordance-design.md (D5).
    """
    try:
        from ..sync import refresh_code_drift_cache

        return refresh_code_drift_cache(store, busy_timeout_seconds=0.0)
    except Exception as error:
        if diagnostics is not None:
            diagnostics.report("drift", error)
        return None


def _render_stop(drift_count: int | None, rearm_commits: int | None) -> str:
    """Build a nudge with the caller's drift count and optional re-arm commit count."""
    reason = CAPTURE_NUDGE
    if drift_count:
        # Keep this clause within the Stop nudge's 800/850 character bounds.
        reason += (
            f" Also: {drift_count} drifted record(s) — changed code or prior check no longer "
            "applies; inspect before record_drift_check or supersede_decision "
            "(ids: get_task_context or sidegraph-doctor)."
        )
    if rearm_commits is not None:
        reason += f" Since the last capture prompt: {rearm_commits} commits."
    return reason


def stop() -> None:
    """Stop hook (Stage 5): guarded block-to-distill.

    Fires the distillation nudge once the session looks substantial: >=
    ``_MIN_USER_PROMPTS`` real prompts (see ``_transcript_stats`` and ``_is_substantial``;
    a one-prompt headless run never arms, however much tool work it did). A session that was
    already nudged (capture ledger + ``stop_hook_active``) is nudged again only after at
    least ``_REARM_GAP`` and ``_REARM_MIN_COMMITS`` new commits (``_rearm_commits``), and
    exactly one of several parallel Stops wins that nudge (a compare-and-swap on
    ``capture_rearm``).
    It reads a Claude Code transcript, a Codex rollout and a Grok ``updates.jsonl`` alike; on
    Codex only a person's interactive thread can arm, and on Grok only a turn a person ended
    in a session that is not headless (``_grok_stop_skipped``). Disable entirely with
    ``SIDEGRAPH_CAPTURE_NUDGE=off``. Must never crash the session — any failure allows the
    stop.
    see design/superpowers/specs/2026-10-03-capture-rearm-design.md (D2-D5)

    Ordering matters: the substance gate runs BEFORE ``mark_captured`` is ever written, and
    a gate failure returns without touching the ledger at all. A session gated at turn 1 (not
    yet substantial) is therefore still eligible to nudge later once it becomes substantial —
    marking it early would have permanently suppressed that later nudge. A captured session
    skips the gate and the transcript: it passed the gate once, and the re-arm rests on
    commits.
    """
    if take_repo_root_flag(sys.argv):
        anchor_to_project()
    if len(sys.argv) > 1:
        refuse_arguments(
            "sidegraph-stop",
            "Nudges the agent to record what the session learned, once it has done enough.",
        )
    diagnostics = HookDiagnostics("Stop")
    stage = "startup"
    try:
        if os.environ.get("SIDEGRAPH_CAPTURE_NUDGE") == "off":
            print(json.dumps({}))
            return

        from ..config import _present_by_lstat, resolve_store_location
        from ..gitio import open_index_ro

        stage = "payload"
        payload = _read_payload()
        if payload.get("stop_hook_active") or _grok_stop_skipped(payload):
            print(json.dumps({}))
            return
        session_id, _ = _session_identity(payload)
        if not session_id:
            print(json.dumps({}))
            return

        # Read-only peek at the capture ledger BEFORE the transcript parse: every Stop after
        # the capturing one would otherwise re-read the whole transcript just to learn the
        # session is done. Any failure (no index, a lock, an empty index.db) falls through
        # to the authoritative `was_captured` check below; the peek never writes. The same
        # connection reads the session's `capture_rearm` stamp, so a Stop inside the gap exits
        # here, and git runs only after the peek is closed.
        stage = "store"
        store_path = Path(
            resolve_store_location(
                root=claude_project_root(),
                warn_on_create=False,
                search_ancestors=True,
            ).path
        )
        if not _present_by_lstat(str(store_path)):
            print(json.dumps({}))
            return
        # A store this version may not use (spec D6) ends the hook before the peek and the
        # transcript parse: `Store()` below would refuse it anyway, after both.
        try:
            check_store_requirement(store_path)
        except StoreRequirementError:
            print(json.dumps({}))
            return
        except OSError as error:
            diagnostics.report("store", error)
        stage = "capture_peek"
        peek = open_index_ro(
            store_path,
            on_error=lambda error: diagnostics.report("capture_peek", error),
            busy_timeout_seconds=0.0,
        )
        ledger: tuple[str, str | None] | None = None
        if peek is not None:
            try:
                ledger = _read_capture_ledger(peek, session_id)
            except sqlite3.Error as error:
                diagnostics.report("capture_peek", error)
            finally:
                try:
                    peek.close()
                except Exception as error:
                    diagnostics.report("cleanup", error)
        rearm_commits: int | None = None
        if ledger is not None:
            stage = "rearm"
            rearm_commits = _rearm_commits(store_path, *ledger, diagnostics)
            if rearm_commits is None:
                print(json.dumps({}))
                return

        if ledger is None:
            stage = "transcript"
            transcript_path = payload.get("transcript_path")
            # Must be a non-empty str, not just truthy: a malformed/adversarial payload with an
            # int here (e.g. `1`) would otherwise reach `open()`, which treats an int as a raw
            # file descriptor -- `1` is stdout -- and closes it on the `with` block's exit,
            # taking the hook's own ability to print its result down with it.
            stats = (
                _transcript_stats(transcript_path)
                if isinstance(transcript_path, str) and transcript_path
                else _TranscriptStats(0, 0, None)
            )
            if not _is_substantial(stats):
                print(json.dumps({}))  # not substantial yet -- do NOT mark_captured
                return

        # Imported here, below both early exits, the peek and the substance gate: the models cost
        # tens of milliseconds and the common Stop never reaches this point.
        # see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D6)
        from ..store import Store

        stage = "store"
        store = Store(store_path, busy_timeout_seconds=0.0)
        stage = "capture"
        rearm_key = _CAPTURE_REARM_KEY_PREFIX + session_id
        if ledger is None:
            if store.was_captured(session_id):
                print(json.dumps({}))
                return
        else:
            # Compare-and-swap: the new stamp goes in only if the stored one is still what the
            # peek read (`None` for a session that predates the key), so two parallel Stops
            # past the threshold cannot both nudge. It is taken before the drift refresh so the
            # losing Stop does none of that work.
            expected = ledger[1]
            stamp = datetime.now(UTC).isoformat()
            if not store.update_meta_if(
                rearm_key, lambda current: stamp if current == expected else None
            ):
                print(json.dumps({}))
                return

        # Drift clause (drift→supersede D5): refresh AFTER the substance gate and ledger
        # check (no git work on trivial sessions), unconditionally — same I5 option-b rule
        # as SessionStart, the kill-switch gates the prose only. Stop must REFRESH rather
        # than read SessionStart's cache: the measured mechanism is same-cycle (capture at
        # specify-time, implement commits later in the SAME session), so at Stop the
        # drifted set is precisely what SessionStart could not yet see. Own try/except:
        # a refresh failure omits the clause, never the nudge.
        drift_count = _stop_drift(store, diagnostics)

        if rearm_commits is None:
            store.mark_captured(session_id)  # before emitting: a crash cannot double-nudge
            # The stamp the re-arm counts from. A failed write only costs the fallback to
            # `captured_at`, never the nudge.
            try:
                store.set_meta(rearm_key, datetime.now(UTC).isoformat())
            except Exception as error:
                diagnostics.report("capture", error)
        reason = _render_stop(
            drift_count if os.environ.get("SIDEGRAPH_DRIFT_NUDGE") != "off" else None,
            rearm_commits,
        )
        print(json.dumps({"decision": "block", "reason": reason, "suppressOutput": True}))
    except Exception as error:
        if not isinstance(error, StoreRequirementError):
            diagnostics.report(stage, error)
        print(json.dumps({}))


# The tools whose calls deliver records (exact-match, inside the hook: `hooks.json`'s matcher is
# user-editable, so trusting it alone would deliver for any tool in a hand-wired setup). The Bash
# manifest prefilters for reader words, and the hook extracts any file operands from the line.
# see design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D3)
_POINT_OF_READ_TOOLS = frozenset({"Read", "Grep", "Edit", "Write", "Bash"})

# One claim per file per agent within each scope. The ordinary key is
# ``pretool_file:<session>:<agent or ->:<repo-relative path>`` with the claim's ISO timestamp as
# the value (SessionStart expires it after 30 days, and deletes an agent's claims when that
# agent's context was compacted or cleared). ``-`` stands for the session's own agent: without
# it that agent's key prefix would be the session alone, which every subagent's keys also start
# with, and the subagents' claims would spend the main agent's cap. Deliberately NOT the Stop
# hook's `capture_sessions` table: that table means "already nudged to *distill*", a different
# guard.
# see design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D2)
_PRETOOL_FILE_KEY_PREFIX = "pretool_file:"
# Both extensions live under the same pruning namespace and have separate claim counts.
_PRETOOL_EXACT_KEY_PREFIX = "pretool_file::"
_PRETOOL_EXPANDED_KEY_PREFIX = "pretool_file:::"

# The two one-shot prefixes older versions wrote. Nothing writes them now; SessionStart still
# clears what is left of them.
_PRETOOL_LEGACY_KEY_PREFIXES = ("pretool_nudge:", "pretool_nudge_path:")
_MCP_SENT_KEY_PREFIX = "mcp_sent:"
# When SessionStart last reset an agent's file claims, per source: an ISO timestamp under
# ``pretool_reset:<session>:<agent or ->:<source>`` (see ``_reset_file_claims``). Expires with
# the claims.
_PRETOOL_RESET_KEY_PREFIX = "pretool_reset:"
_PRETOOL_PRUNE_PREFIXES = (
    *_PRETOOL_LEGACY_KEY_PREFIXES,
    _PRETOOL_FILE_KEY_PREFIX,
    _PRETOOL_RESET_KEY_PREFIX,
)

# SessionStart expires a per-file key this many days after its claim. The value is the claim's
# ISO timestamp (the older one-shot keys held "1", which SessionStart also expires).
_PRETOOL_KEY_RETENTION_DAYS = 30

# An agent can claim this many files per scope. The call limit is shared. The claim cap is
# exact (one SQL statement counts and inserts); the per-call bound is applied before claiming, so
# the several processes Claude Code spawns for one Bash line cannot add up past it.
_FILES_PER_AGENT = 10
_FILES_PER_CALL = 3

# The block is held to HOOK_CONTEXT_MAX_CHARS (Claude Code's 10,000-character cap, see above).
# Each path can appear in the header, the Withheld line and the More line. A file whose block
# would not fit is left out unclaimed, for a later read.
_PRETOOL_OMITTED_BARE = (
    "Sidegraph: the records of {count} more file(s) were left out to fit the hook output limit."
)
_PRETOOL_OMITTED = (
    "Sidegraph: the records of {count} more file(s) were left out to fit the hook output "
    "limit; get_task_context(files=[…]) returns them."
)
_WITHHELD_FACTS = "Withheld: {count} fact(s) too long to show here; see list_facts(files={files})."

# How much of a record the block carries: the title and the first sentence of the choice, each
# clipped at a word boundary. Two records, or three when the first two are both mistakes.
_RECORD_TITLE_CHARS = 90
_RECORD_CHOICE_CHARS = 120
_RECORD_REJECTED_CHARS = 120
_RECORDS_SHOWN = 2
_RECORDS_SHOWN_WHEN_TWO_MISTAKES = 3

# Recording is a different mechanism from delivering records and needs a different tool set: a
# touch is evidence that the agent worked on a file, and a Bash read is not one (D8). Kept as its
# own frozenset because `hooks.json`'s matcher is user-editable — trusting the matcher alone would
# record arbitrary tools in a hand-wired setup, the same belt-and-braces reasoning
# `_POINT_OF_READ_TOOLS` already applies.
_TOUCH_TOOLS = frozenset({"Read", "Grep", "Edit", "Write"})

# The tools whose input is a subagent's brief (``Task`` is the older name). Compared exactly:
# ``TaskCreate`` and the other ``Task*`` tools carry no brief.
# see design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1)
_AGENT_TOOLS = frozenset({"Agent", "Task"})

# The payload's ``permission_mode`` while Claude Code's auto mode is on. That mode reviews a tool
# call before hooks run and refuses an input a hook changed, so the Agent branch leaves it alone.
# Grok sends the same value but runs hooks before its permission gate, so it keeps the brief.
_AUTO_MODE = "auto"

# The block the Agent branch appends to a brief, and what bounds it: per file two records (a
# brief covers several files, so not the Read path's two-or-three), then at most six record lines
# and 3,000 characters for the block excluding its Withheld line, whole files dropped from the end.
# see design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1, D3)
_BRIEF_OPEN = "--- Recorded decisions for the files in this task (added by Sidegraph) ---"
_BRIEF_CLOSE = "--- end of Sidegraph records ---"
_BRIEF_RECORDS_PER_FILE = 2
_BRIEF_MAX_LINES = 6
_BRIEF_MAX_CHARS = 3000


# Grok Build runs the Claude plugin's hooks and sends the Claude keys, but `tool_name` holds
# Grok's own tool name (measured on 1.0.70). Only these six are mapped; `hashline_edit` and the
# rest have no captured payload and stay unknown.
_GROK_TOOLS = {
    "run_terminal_command": "Bash",
    "read_file": "Read",
    "grep": "Grep",
    "search_replace": "Edit",
    "write": "Write",
    "spawn_subagent": "Agent",
}
# The mapped tools that name a file. Grok sends that path as the model wrote it, relative to
# the session directory (`cwd`); Claude Code sends absolute paths.
_GROK_PATH_TOOLS = frozenset({"read_file", "grep", "search_replace", "write"})


def _claude_shaped(payload: dict) -> dict:
    """A copy of ``payload`` with a Grok tool name and path rewritten the way Claude sends them.

    ``tool_name`` becomes Claude's (``read_file`` -> ``Read``; ``search_replace`` ->
    ``Edit`` and Grok's separate ``write`` -> ``Write``), ``read_file``'s ``target_file`` is
    copied to ``file_path`` when neither ``file_path`` nor ``path`` is set, and a relative path
    becomes absolute against the payload ``cwd`` when that is an existing absolute directory.
    A Claude name, an unknown name and a ``cwd`` that is not a directory pass through
    untouched, and the original is never mutated. ``Bash`` needs no path rule: the shell
    reader already resolves from ``cwd``.
    see design/superpowers/specs/2026-10-29-grok-pretooluse-if-design.md (D-G3)
    """
    name = payload.get("tool_name")
    claude_name = _GROK_TOOLS.get(name) if isinstance(name, str) else None
    if claude_name is None:
        return payload
    mapped = {**payload, "tool_name": claude_name}
    tool_input = payload.get("tool_input")
    if name not in _GROK_PATH_TOOLS or not isinstance(tool_input, dict):
        return mapped
    tool_input = dict(tool_input)
    target = tool_input.get("target_file")
    unnamed = not tool_input.get("file_path") and not tool_input.get("path")
    if name == "read_file" and unnamed and isinstance(target, str):
        tool_input["file_path"] = target
    key = "file_path" if tool_input.get("file_path") else "path"
    value = tool_input.get(key)
    cwd = payload.get("cwd")
    if (
        isinstance(value, str)
        and value.strip()
        and not os.path.isabs(value)
        and isinstance(cwd, str)
        and os.path.isabs(cwd)
        and os.path.isdir(cwd)
    ):
        tool_input[key] = os.path.join(cwd, value)
    mapped["tool_input"] = tool_input
    return mapped


def _touch_path(tool_input: object, root: str) -> str | None:
    """The repo-relative path a touch event should carry, or None when nothing can join.

    ``os.path.relpath`` is purely lexical, so BOTH sides are ``realpath``-resolved first:
    when the root is reached through a symlink (macOS ``/tmp`` -> ``/private/tmp``, a
    symlinked workspace) a lexical relpath returns a ``..``-prefixed path for every touch,
    all of them get dropped, and D9's swallow hides the silence — zero signal, zero errors.
    Returns None for a pattern-only Grep, a path outside the root, and a directory: anchors
    are files, and recording a key that can never join is worse than recording nothing.
    """
    if not isinstance(tool_input, dict):
        return None
    raw = tool_input.get("file_path") or tool_input.get("path")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        base = os.path.realpath(root)
        target = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(base, raw))
        rel = os.path.relpath(target, base)
    except (OSError, ValueError):
        return None
    if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    if os.path.isdir(target):
        return None
    return Path(rel).as_posix()  # anchors and the hot index key on POSIX spelling, Windows too


def _touch_root(location: StoreLocation) -> str:
    """The directory touch paths are made relative to: the base the store's relative value was
    anchored to, after the ancestor lookup. A launch in ``R/sub`` that finds ``R/.sidegraph``
    roots at ``R``, so a touch reads ``sub/a.py`` and joins the repo-relative anchors; a nested
    ``.config/sidegraph`` at ``R`` still roots at ``R``, not at the store's parent. An absolute
    store has no base: Claude Code's ``$CLAUDE_PROJECT_DIR``, else the cwd.
    see design/superpowers/specs/2026-10-01-subdirectory-launch-design.md (D2)
    """
    return location.base or claude_project_root() or os.getcwd()


class _HotOpener:
    """Opens the hot index at most once per hook run, however many steps ask for it.

    Touch recording and the nudge both need the index and both resolve the same store, so the
    second step reuses the first one's handle (or its refusal: ``None`` is remembered too, so a
    store that cannot be used is looked at once). A handle whose read or write lost its lock
    wait (``HotIndex.lock_lost``) is not handed out again, and a marked handle's record reads and
    optional journal writes return at once, so a run ends its waiting after one refused wait.
    Each wait is at most ``HOOK_BUSY_SECONDS`` for a lock another process holds; waits that end
    in time are not counted, so they can add up. ``close`` releases the handle at the end of
    the run.
    see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D3)
    """

    def __init__(
        self, diagnostics: HookDiagnostics | None = None, run: hook_log.Run | None = None
    ) -> None:
        self.diagnostics = diagnostics
        self._run = run
        self._asked = False
        self._index: HotIndex | None = None

    def __call__(
        self, store_path: str | os.PathLike[str], *, delivery: bool = True
    ) -> HotIndex | None:
        """The shared handle. ``delivery=False`` is the touch row's call: the open it makes when
        delivery never asked is bookkeeping, so a failure of it is not a withheld delivery.
        A missing index counts only for delivery.
        see design/superpowers/specs/2026-11-20-pretooluse-coverage-design.md (D7)
        """
        if not self._asked:
            from ..hot_index import HotIndex

            self._asked = True
            errors: list[Exception] = []

            def open_error(error: Exception) -> None:
                errors.append(error)
                self.report("index", error)

            def missing() -> None:
                if self._run is not None and delivery:
                    self._run.store_dir = store_path
                    self._run.cause = hook_log.NO_INDEX

            self._index = HotIndex.open(
                store_path,
                on_error=open_error,
                on_missing=missing,
                busy_timeout_seconds=HOOK_BUSY_SECONDS,
            )
            # The run log. An error the open reported while still returning a handle (the journal
            # pragma refused because another connection holds the file in WAL) withheld nothing,
            # so the run learns of the errors only when there is no handle. A run is written only
            # when its delivery used the index, lost it to a lock, or found it missing. An
            # index the hook cannot use (a newer format, a symlink, corrupt) is left exactly
            # as it was, and a run whose delivery never opened the index (switched off, or an
            # early exit) is not counted, locked or not. Delivery always asks before the touch row.
            if self._run is not None and delivery:
                if self._index is None:
                    for error in errors:
                        self._run.note(error)
                if self._index is not None or self._run.lock_seen:
                    self._run.store_dir = store_path
        if self._index is not None and self._index.lock_lost:
            return None
        return self._index

    def report(self, stage: str, error: Exception) -> None:
        if self.diagnostics is not None:
            self.diagnostics.report(stage, error)

    def note(self, error: Exception) -> None:
        """Tell the run's outcome tally about a failure of a delivery step (opening the index,
        selecting records, claiming a file), never about bookkeeping such as the touch row."""
        if self._run is not None:
            self._run.note(error)

    def empty_because(self, cause: str) -> None:
        """Name why this run delivers nothing (one of ``hook_log.CAUSES``), for the run log."""
        if self._run is not None:
            self._run.cause = cause

    def close(self) -> None:
        if self._index is not None:
            self._index.close()
            self._index = None


def _select_error(hot: _HotOpener, error: Exception) -> None:
    """A failure while reading the records of a file the hook meant to deliver."""
    hot.note(error)
    hot.report("delivery", error)


def _record_touch_event(payload: dict, hot: _HotOpener) -> None:
    """Record one touch. Runs in ``pre_tool_use`` after the delivery, and independently of its
    gates (D4).

    Delivery's early exits belong to delivery: inheriting them would record nothing after an
    agent's first read of a file, nothing in a store without memory yet, and nothing when
    delivery is switched off. When the delivery's claim lost its lock wait the handle is
    withheld and no touch is recorded for that call. The single gate shared with it is
    ``session_id``, because a touch that cannot be attributed cannot be written at all.
    Never raises (D9) — this runs inside a PreToolUse hook, where an exception would
    interfere with the user's own tool call.

    The row goes through the hot index (``hot_index.HotIndex``), not ``Store``: no package import,
    no digest walk, and no store created as a side effect of a tool call. A project with no usable
    index records nothing.
    see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D3)
    """
    try:
        from ..config import resolve_store_location, telemetry_enabled

        if not telemetry_enabled():
            return
        tool = payload.get("tool_name")
        if tool not in _TOUCH_TOOLS:
            return
        session_id, _ = _session_identity(payload)
        if not session_id:
            return
        agent_id = _agent_identity(payload)
        # warn_on_create=False: recording runs on every matching tool call regardless of
        # delivery's own gates (D4), including SIDEGRAPH_GREP_NUDGE=off, and the location is only
        # looked up here, never created: printing "creating new store" on a path the user
        # explicitly silenced and cannot act on is noise. Resolved before the path is made
        # because the touch root depends on where the store was found (spec D2).
        location = resolve_store_location(
            root=claude_project_root(), warn_on_create=False, search_ancestors=True
        )
        path = _touch_path(payload.get("tool_input"), _touch_root(location))
        if path is None:
            return
        index = hot(location.path, delivery=False)
        if index is None:
            return
        index.record_touch(session_id, path, str(tool), agent=agent_id)
    except Exception as error:
        hot.report("touch", error)
        return


def _records_for_path(store, rel_path: str) -> list[tuple]:
    """The live decisions anchored to ``rel_path``, each with whether it is a proposal, in the
    order a reader should meet them: accepted mistakes, accepted rest, proposed last, newest
    first within each bucket. On decision-only fixtures, the reference ``HotIndex.records_for``
    must equal this byte for byte (``tests/test_hot_index.py``); its fact path has a separate
    typed eligibility oracle. The hook itself never builds a ``Store``.

    Mistakes-first is this block's ranking rule (``MISTAKE_KINDS``, imported, never
    re-spelled). WITHIN each bucket the order is newest-first: the scan order is ULID mint
    order, so without this a cap would spend itself on the OLDEST records of a busy path.

    Pure read. A row that fails to parse is skipped individually.
    see design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D1, D6)
    """
    from ..retrieval import partition_by_trust

    mistakes: list = []
    rest: list = []
    seen: set[str] = set()
    try:
        entities = list(store.iter_concrete_entities())
    except Exception:
        return []
    for e in entities:
        try:
            if e.descriptor is None or e.descriptor.file_path != rel_path:
                continue
            for d in store.valid_decisions_for_entity(e.entity_id):
                if d.id in seen:
                    continue
                seen.add(d.id)
                (mistakes if d.kind.value in MISTAKE_KINDS else rest).append(d)
        except Exception:
            continue
    accepted_mistakes, proposed_mistakes = partition_by_trust(mistakes)
    accepted_rest, proposed_rest = partition_by_trust(rest)
    ordered = sorted(accepted_mistakes, key=lambda d: d.valid_from, reverse=True)
    ordered += sorted(accepted_rest, key=lambda d: d.valid_from, reverse=True)
    proposals = sorted(
        [*proposed_mistakes, *proposed_rest], key=lambda d: d.valid_from, reverse=True
    )
    return [(d, False) for d in ordered] + [(d, True) for d in proposals]


def _titles_for_path(store, rel_path: str) -> list[str]:
    """The titles of :func:`_records_for_path`, clipped as the hook clips them and tagged
    ``[unratified]`` when proposed: the part of the block that a test of a regulated mode reads."""
    return [
        clip_line(" ".join(d.title.split()), _RECORD_TITLE_CHARS)
        + (" [unratified]" if proposed else "")
        for d, proposed in _records_for_path(store, rel_path)
    ]


# A full stop after one of these does not end a sentence: "(e.g. the rows)" would otherwise
# leave "…(e.g." as the whole gist. Matched case-insensitively, as a whole word.
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "cf.")


def _ends_in_abbreviation(text: str, end: int) -> bool:
    """Whether ``text[: end + 1]`` ends in one of :data:`_ABBREVIATIONS` as a whole word."""
    head = text[: end + 1].lower()
    for abbreviation in _ABBREVIATIONS:
        if head.endswith(abbreviation):
            before = head[: -len(abbreviation)]
            if not before or not before[-1].isalnum():
                return True
    return False


def _first_sentence(text: str) -> str:
    """``text`` with its whitespace collapsed, up to and including the first sentence end: a
    ``.``, ``!`` or ``?`` followed by a space, except a full stop that closes an abbreviation
    (:data:`_ABBREVIATIONS`). All of it when there is none."""
    collapsed = " ".join(text.split())
    for i in range(len(collapsed) - 1):
        if collapsed[i] in ".!?" and collapsed[i + 1] == " ":
            if collapsed[i] == "." and _ends_in_abbreviation(collapsed, i):
                continue
            return collapsed[: i + 1]
    return collapsed


def _clip_choice(sentence: str, limit: int) -> str:
    """:func:`clip_line` of ``sentence``, without the opening backtick of an inline code span the
    clip cut in two: a lone backtick would read as the start of code that never ends. A sentence
    whose own backticks do not pair is left alone."""
    clipped = clip_line(sentence, limit)
    if clipped != sentence and clipped.count("`") % 2 == 1 and sentence.count("`") % 2 == 0:
        dangling = clipped.rfind("`")
        clipped = clipped[:dangling] + clipped[dangling + 1 :]
    return clipped


def _rejected_excerpt(rejected: object) -> str:
    """Clip authored negative guidance for a file block, preferring a marked current rule."""
    if not isinstance(rejected, str):
        return ""
    text = " ".join(rejected.split())
    prefix = ""
    if marker := re.search(r"\bstill rejected:\s*(?=\S)", text, re.IGNORECASE):
        text = text[marker.end() :]
        prefix = "… "
    room = _RECORD_REJECTED_CHARS - len(prefix)
    return prefix + (text if len(text) <= room else _clip_choice(text, room - 1))


def _record_line(record: Record, *, include_rejected: bool = False) -> str:
    decision = record.decision
    if record.record_type == "fact":
        trust = " [unratified]" if record.proposed else ""
        statement = " ".join(decision["statement"].split())
        source = " ".join(decision["source"].split())
        return f"- [fact]{trust} {statement} — Source: {source} (id {decision['id']})"
    title = clip_line(" ".join(decision["title"].split()), _RECORD_TITLE_CHARS)
    if record.proposed:
        title += " [unratified]"
    choice = _clip_choice(_first_sentence(decision["choice"]), _RECORD_CHOICE_CHARS)
    gist = f" — {choice}" if choice else ""
    if include_rejected and (excerpt := _rejected_excerpt(decision.get("rejected"))):
        gist += f" (rejected: {excerpt})"
    return f"- [{decision['kind']}] {title}{gist} (id {decision['id']})"


def _answer_record_line(
    record: Record, seen: list[Record] | None, *, include_rejected: bool = False
) -> str:
    """Reference only an identical full copy already rendered in this answer.

    Compare whole snapshots, including hidden authored fields and trust, rather than IDs
    or clipped gists. Callers own the small list; it never outlives one assembled answer.
    """
    full = _record_line(record, include_rejected=include_rejected)
    if seen is None:
        return full
    if record in seen:
        kind = "fact" if record.record_type == "fact" else record.decision["kind"]
        trust = " [unratified]" if record.proposed else ""
        body = f"{trust} See above" if record.record_type == "fact" else f" See above{trust}"
        reference = f"- [{kind}]{body} (id {record.decision['id']})"
        if len(reference) < len(full):
            return reference
    else:
        seen.append(record)
    return full


# Whole fact lines only: never clip away the qualifiers or the required source.
_FACT_LINE_CHARS = 512
_FILE_BOUND_TAG = " [file-bound]"


def _renderable_records(records: Sequence[Record], *, exact_path: bool = False) -> list[Record]:
    limit = _FACT_LINE_CHARS - (len(_FILE_BOUND_TAG) if exact_path else 0)
    return [r for r in records if r.record_type != "fact" or len(_record_line(r)) <= limit]


def _shown_slice(records: Sequence[Record]) -> Sequence[Record]:
    """The records a file's block prints: the top two, three when the first two are both
    mistakes. One definition for the block and for the journal of what it printed."""
    top_two_are_mistakes = len(records) >= 2 and all(
        r.record_type == "decision" and r.decision["kind"] in MISTAKE_KINDS for r in records[:2]
    )
    count = _RECORDS_SHOWN_WHEN_TWO_MISTAKES if top_two_are_mistakes else _RECORDS_SHOWN
    return records[:count]


def _records_block(
    rel: str,
    records: Sequence[Record],
    *,
    seen: list[Record] | None = None,
    withheld: int = 0,
    exact_path: bool = False,
    never_synced: bool = False,
) -> str:
    """The block for one file: a header, the top two records (three when the first two are both
    mistakes), a line for withheld facts when present, and a More line for undisplayed records.

    ``seen`` optionally references identical full copies from earlier winning file blocks
    in this answer; counts and the remaining-record pointer still use the original records.
    The order is the one :meth:`HotIndex.records_for` returns, which is the model layer's
    per-file order and not ``get_task_context(files=[f])``'s (that orders per entity), so the
    last line promises the remaining records and not the same sequence.
    see design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D1)
    """
    shown = _shown_slice(records)
    lines = [f"Recorded for {rel} ({len(shown)} of {len(records)}, mistakes first):"]
    lines += [_answer_record_line(r, seen, include_rejected=True) for r in shown]
    if exact_path:
        lines[1:] = [line.replace("]", f"]{_FILE_BOUND_TAG}", 1) for line in lines[1:]]
    more = len(records) > len(shown) and not never_synced
    if withheld > 0 or more:
        files = json.dumps([rel], ensure_ascii=False)
        if withheld > 0:
            lines.append(_WITHHELD_FACTS.format(count=withheld, files=files))
        if more:
            lines.append(f"More: get_task_context(files={files}).")
    return "\n".join(lines)


def _files_named(
    tool: object, payload: dict, tool_input: dict, root: str, expanded: set[str]
) -> list[str]:
    """The repo-relative files this call reads or edits, in the order the call names them.

    Read, Edit, Write and Grep typically name one through ``_touch_path``. Grep can also name
    one regular file through a literal glob. Bash readers name files through
    ``bash_paths.read_paths``, starting from the payload's ``cwd``.
    """
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command.strip():
            return []
        from ..bash_paths import read_paths

        cwd = payload.get("cwd")
        ordinary: list[str] = []
        paths = read_paths(
            command, cwd if isinstance(cwd, str) and cwd else root, root, ordinary=ordinary
        )
        expanded.update(set(paths).difference(ordinary))
        return list(dict.fromkeys(ordinary + paths))
    rel = _touch_path(tool_input, root)
    glob = tool_input.get("glob")
    if tool != "Grep" or not isinstance(glob, str) or not glob:
        return [rel] if rel else []
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd else root
    path = tool_input.get("path")
    base = os.path.join(cwd, path) if isinstance(path, str) and path else cwd
    if rel is not None and (tool_input.get("file_path") or not os.path.isdir(base)):
        return [rel]
    if any(char in glob for char in "*?[]{}\\"):
        return []
    if glob.startswith("!") or Path(glob).anchor or {"", ".", ".."}.intersection(glob.split("/")):
        return []
    match = next(Path(base).glob(glob, case_sensitive=True), None)
    rel = _touch_path({"file_path": str(match)}, root) if match and match.is_file() else None
    if not rel:
        return []
    expanded.add(rel)
    return [rel]


def _journals_showings() -> bool:
    """Whether the hook journals what it hands over (``SIDEGRAPH_TELEMETRY`` is not ``off``)."""
    from ..config import telemetry_enabled

    return telemetry_enabled()


def _journal_delivery(
    payload: dict,
    index: HotIndex,
    surface: str,
    groups: Sequence[tuple[str, Sequence[Record]]],
    on_error: Callable[[Exception], None],
) -> None:
    """Optional whole-occurrence evidence after final assembly; no task text is retained."""
    try:
        if not _journals_showings():
            return
        session_id, _ = _session_identity(payload)
        if not session_id:
            return
        from ..delivery import Delivery, Placement, Snapshot

        placements = [
            Placement(
                Snapshot(
                    record.decision["id"],
                    record.record_type,
                    "fact" if record.record_type == "fact" else record.decision["kind"],
                    record.decision["status"],
                ),
                rel,
            )
            for rel, records in groups
            for record in records
        ]
        index.record_delivery(
            Delivery(
                surface,
                placements,
                session_id=session_id,
                agent_id=_agent_identity(payload) if surface == "hook_read" else None,
                host_call_id=payload.get("tool_use_id"),
                unresolved=None,
            ),
            on_error=on_error,
        )
    except Exception as error:
        with contextlib.suppress(Exception):
            on_error(error)


def _file_delivery_output(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def _select_delivery(
    files: list[str],
    index: HotIndex,
    hot: _HotOpener,
    root: str,
    expanded: set[str],
    *,
    byte_budget: int | None = None,
) -> (
    tuple[
        dict[str, list[str]],
        list[tuple[str, list[Record]]],
        int,
        dict[str, int],
        tuple[set[str], bool],
    ]
    | None
):
    """Select the files that fit before making any delivery claims."""
    anchored = index.anchored_entities(files)
    if not anchored:
        hot.empty_because(hook_log.NO_ENTITY)
        return None
    selection_failed = False

    def selection_error(error: Exception) -> None:
        nonlocal selection_failed
        selection_failed = True
        hot.note(error)
        hot.report("delivery", error)

    def membership_error(error: Exception) -> None:
        # Older indexes have no membership data. Their ordinary reads can still proceed.
        if str(error) != "no such table: graph_files":
            selection_error(error)

    files_exact, never_synced = index.exact_path_files(anchored, on_error=membership_error)
    if selection_failed and len(anchored) > 1:
        return None  # Uncertain membership must not shift the three-file selection.
    files_exact = {rel for rel in files_exact if os.path.isfile(os.path.join(root, rel))}
    new_reach = files_exact | expanded
    selection_failed = False  # One anchored file can fall back without shifting selection.
    chosen: list[tuple[str, list[Record]]] = []
    withheld_by_file: dict[str, int] = {}
    # Room for the guard line and the omission line; a block's length without `seen` is its
    # longest, so the same files fit in every process of one Bash line.
    omission = _PRETOOL_OMITTED_BARE if never_synced else _PRETOOL_OMITTED
    room = HOOK_CONTEXT_MAX_CHARS - len(MEMORY_GUARD_LINE) - len(omission.format(count=9999)) - 1
    left_out = 0
    legend_room = len(FILE_BOUND_LEGEND) + 1
    blocks: list[str] = []
    for rel in sorted(dict.fromkeys(files), key=new_reach.__contains__):
        if rel not in anchored:
            continue
        exact_path = rel in files_exact
        raw = index.records_for(anchored[rel], exact_path=exact_path, on_error=selection_error)
        if selection_failed:
            # Unknown is not empty: skipping an unreadable early file would let parallel
            # hooks choose different three-file sets. No claims have been made yet.
            return None
        records = _renderable_records(raw, exact_path=exact_path)
        if records:
            withheld = len(raw) - len(records)
            block = _records_block(
                rel, records, withheld=withheld, exact_path=exact_path, never_synced=never_synced
            )
            size = len(block) + 1 + (legend_room if exact_path else 0)
            if size > room:
                left_out += 1
                continue
            if byte_budget is not None:
                # Reserve the envelope, legend, and omission line before claiming. Repeated
                # records and refused claims can only shorten the final serialization.
                lines = [MEMORY_GUARD_LINE, *blocks, block]
                if exact_path or legend_room == 0:
                    lines.append(FILE_BOUND_LEGEND)
                lines.append(omission.format(count=len(files)))
                stdout = json.dumps(_file_delivery_output("\n".join(lines))) + "\n"
                if len(stdout.encode("utf-8")) > byte_budget:
                    left_out += 1
                    continue
                blocks.append(block)
            room -= size
            if exact_path:
                legend_room = 0
            chosen.append((rel, records))
            withheld_by_file[rel] = withheld
            if len(chosen) == _FILES_PER_CALL:
                break
    return anchored, chosen, left_out, withheld_by_file, (files_exact, never_synced)


def _render_delivery(
    winning: Sequence[tuple[str, Sequence[Record]]],
    left_out: int,
    *,
    withheld: Mapping[str, int] | None = None,
    exact: tuple[set[str] | frozenset[str], bool] = (frozenset(), False),
) -> str | None:
    """Render the blocks for successful claims and the pointer for omitted files."""
    files_exact, never_synced = exact
    omission = _PRETOOL_OMITTED_BARE if never_synced else _PRETOOL_OMITTED
    omitted = omission.format(count=left_out) if left_out else None
    if not winning:
        return omitted
    seen: list[Record] = []
    withheld = withheld or {}
    lines = [
        MEMORY_GUARD_LINE,
        *(
            _records_block(
                rel,
                records,
                seen=seen,
                withheld=withheld.get(rel, 0),
                exact_path=rel in files_exact,
                never_synced=never_synced,
            )
            for rel, records in winning
        ),
    ]
    if any(rel in files_exact for rel, _ in winning):
        lines.append(FILE_BOUND_LEGEND)
    if omitted:
        lines.append(omitted)
    return "\n".join(lines)


def _delivery(payload: dict, hot: _HotOpener, *, byte_budget: int | None = None) -> str | None:
    """The text :func:`pre_tool_use` hands the agent for this call, or ``None`` for nothing.

    The order is the one the three delivery rules need: the files are taken first (no index is
    opened for a call that names none), then ONE scan of the entities finds the anchored ones,
    the first three that have records are chosen (the same three in every process of one Bash
    line), and only then does each claim go through, so a file another process or an earlier
    call already delivered, or an agent already at its cap, costs nothing and prints nothing.
    see design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D2, D3, D5)
    """
    if os.environ.get("SIDEGRAPH_GREP_NUDGE") == "off":
        return None
    tool = payload.get("tool_name")
    if tool not in _POINT_OF_READ_TOOLS:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    session_id, _ = _session_identity(payload)
    if not session_id:
        return None

    from ..config import resolve_store_location

    # warn_on_create=False: a tool call never creates a store (D3), so the "creating new
    # store" notice would announce something that is not going to happen.
    location = resolve_store_location(
        root=claude_project_root(), warn_on_create=False, search_ancestors=True
    )
    root = _touch_root(location)
    expanded: set[str] = set()
    files = _files_named(tool, payload, tool_input, root, expanded)
    if not files:
        return None
    index = hot(location.path)
    if index is None:
        return None

    selected = _select_delivery(files, index, hot, root, expanded, byte_budget=byte_budget)
    if selected is None:
        return None
    anchored, chosen, left_out, withheld_by_file, exact = selected

    agent_id = _agent_identity(payload)
    identity = f"{session_id}:{agent_id or '-'}:"
    keys = (_PRETOOL_FILE_KEY_PREFIX, _PRETOOL_EXACT_KEY_PREFIX, _PRETOOL_EXPANDED_KEY_PREFIX)
    prefixes = tuple(p + identity for p in keys)
    prefix, exact_prefix, expanded_prefix = prefixes
    scopes = dict.fromkeys(exact[0], exact_prefix) | dict.fromkeys(expanded, expanded_prefix)
    now = datetime.now(UTC).isoformat()
    journal = _journals_showings()
    from ..hot_index import Shown  # already loaded: the index above is a HotIndex

    if not chosen and not left_out:
        entity_ids = [entity for rel in dict.fromkeys(files) for entity in anchored.get(rel, ())]
        claim_paths = [
            (scopes.get(rel, prefix), rel, prefixes if rel in scopes else (prefix,))
            for rel in sorted(dict.fromkeys(files), key=scopes.__contains__)
            if rel in anchored
        ]
        hot.empty_because(_cold_or_no_record(index, entity_ids, hot, claim_paths))
        return None

    winning: list[tuple[str, Sequence[Record]]] = []
    refused: list[str] = []
    repeated = False
    for rel, records in chosen:
        # Claim BEFORE emitting, in one statement that also counts: a crash cannot deliver a
        # file twice in one scope, and each scope stops at ten claims. The printed slice is
        # journaled in the same transaction, so a claim and its showing commit together.
        shown = (
            Shown(session_id, agent_id, [r.decision["id"] for r in _shown_slice(records)])
            if journal
            else None
        )
        try:
            scope = scopes.get(rel, prefix)
            if scope != prefix and any(index.has_meta_now(p + rel) for p in prefixes):
                repeated = True
                continue
            if index.claim_file(scope, rel, now, _FILES_PER_AGENT, shown=shown):
                winning.append((rel, records))
            else:
                refused.append(scope + rel)
        except sqlite3.OperationalError as error:
            hot.note(error)
            hot.report("claim", error)
            break  # contention refusal: deliver what is already claimed, claim no more
    text = _render_delivery(winning, left_out, withheld=withheld_by_file, exact=exact)
    if winning:
        _journal_delivery(
            payload,
            index,
            "hook_read",
            [(rel, _shown_slice(records)) for rel, records in winning],
            lambda error: hot.report("delivery", error),
        )
    elif text is None and (refused or repeated):
        hot.empty_because(_refusal_cause(index, refused, hot))
    return text


def _cold_or_no_record(
    index: HotIndex,
    entity_ids: Sequence[str],
    hot: _HotOpener,
    claim_paths: Sequence[tuple[str, str, Sequence[str]]] = (),
) -> str:
    """Why a call whose files have entities found nothing to hand over: ``cold`` when a record
    the hook would have printed sits behind a binding whose status was not computed, else
    ``no-record``. Asked only for a run that delivers nothing; the index stops at the first
    such record and does not wait for a lock. A read that fails, or that another process's
    lock refuses, leaves ``unknown``: the run is not kept waiting to learn why it was empty.

    With ``claim_paths`` (the Read path, which claims files) the claim rules still win over
    ``cold``, as they do on an index that is not cold: ``cap`` when a named file is not held
    and its scope is full, else ``repeat`` when the agent holds a named file in an eligible
    scope. These point reads cover the first three named files and never wait for a lock."""
    try:
        if not index.cold_withholds(entity_ids, lambda record: bool(_renderable_records([record]))):
            return hook_log.NO_RECORD
        held = [
            (scope, any(index.has_meta_now(p + rel) for p in prefixes))
            for scope, rel, prefixes in claim_paths[:_FILES_PER_CALL]
        ]
        scopes = {prefix for prefix, exists in held if not exists}
        if any(index.claims_held_now(prefix) >= _FILES_PER_AGENT for prefix in scopes):
            return hook_log.CAP
        if any(exists for _, exists in held):
            return hook_log.REPEAT
    except Exception as error:
        if not hook_log.is_lock_error(error):
            hot.report("cause", error)
        return hook_log.UNKNOWN
    return hook_log.COLD


def _refusal_cause(index: HotIndex, refused: Sequence[str], hot: _HotOpener) -> str:
    """Why the claims of a run that delivered nothing were refused: ``repeat`` when this agent
    already holds every refused file, ``cap`` when one of them is a file it does not hold (the
    claim statement refuses both the same way). One point read per refused file, at most three,
    without waiting for a lock; a read that fails or is refused leaves ``unknown``."""
    try:
        for key in refused:
            if not index.has_meta_now(key):
                return hook_log.CAP
    except Exception as error:
        if not hook_log.is_lock_error(error):
            hot.report("cause", error)
        return hook_log.UNKNOWN
    return hook_log.REPEAT


def _brief_plan(
    chosen: Sequence[tuple[str | None, str, Sequence[Record]]],
) -> list[tuple[str | None, str, Sequence[Record]]]:
    """The groups a brief prints: ``(document that named the file or None, file, its top
    records)``. The ONE place the caps are decided, so the printed block and the journal of what
    it printed cannot drift. ``chosen`` is in the order D2 fixes (the brief's files, then the
    hop's) and each file has records.

    Files are taken in order while the record lines stay within six and the block, excluding
    the Withheld line, within 3,000 characters. The first file that does not fit ends the list,
    with one exception: when only the line cap stops it and a line is left, its first record
    fills that line (a file whose second record is cut is still the top of its list, and the
    block shows no per-file counts).
    A file the character cap stops is dropped whole.
    see design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1, D3)
    """
    plan: list[tuple[str | None, str, Sequence[Record]]] = []
    lines = 0
    for doc, rel, records in chosen:
        # the file's top records, cut to the lines left (the first record fills a last line)
        top = records[: min(_BRIEF_RECORDS_PER_FILE, _BRIEF_MAX_LINES - lines)]
        if not top:
            break
        if len(_render_brief([*plan, (doc, rel, top)])) > _BRIEF_MAX_CHARS:
            break
        plan.append((doc, rel, top))
        lines += len(top)
    return plan


def _render_brief(
    plan: Sequence[tuple[str | None, str, Sequence[Record]]],
    *,
    compact: bool = False,
    withheld: Mapping[str, frozenset[str]] | None = None,
) -> str:
    """The text of a brief for ``plan`` (non-empty): the opening marker, the guard, one group per
    file (the file, labelled with the document that named it when the brief did not, and its
    records), one line for withheld facts when present, the More line, and the closing marker."""
    seen: list[Record] | None = [] if compact else None
    shown = [rel for _, rel, _ in plan]
    groups = [
        [
            f"{rel}:" if doc is None else f"{rel} (named in {doc}):",
            *(_answer_record_line(r, seen) for r in top),
        ]
        for doc, rel, top in plan
    ]
    more = f"More: get_task_context(files={json.dumps(shown, ensure_ascii=False)})."
    lines = [_BRIEF_OPEN, MEMORY_GUARD_LINE, *(ln for g in groups for ln in g)]
    if withheld and (files := [rel for rel in shown if withheld.get(rel)]):
        count = len(set().union(*(withheld[rel] for rel in files)))
        lines.append(
            _WITHHELD_FACTS.format(count=count, files=json.dumps(files, ensure_ascii=False))
        )
    return "\n".join([*lines, more, _BRIEF_CLOSE])


def _brief_block(
    plan: Sequence[tuple[str | None, str, Sequence[Record]]],
    *,
    withheld: Mapping[str, frozenset[str]] | None = None,
) -> str | None:
    """The block for a brief, rendered from :func:`_brief_plan`'s groups; ``None`` when the plan
    is empty (not even the first file fits). The optional ``withheld`` map adds a notice to the
    final rendering. ``More:`` names exactly the files shown.
    Record lines share the Read path's within-answer references and original full renderer;
    its ``_records_block`` layout is not reused, because a brief covers several files.
    see design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1, D3)
    """
    # Selection uses full-body costs; saved space never buys additional records.
    return _render_brief(plan, compact=True, withheld=withheld) if plan else None


def _journal_brief(
    payload: dict,
    index: HotIndex,
    plan: Sequence[tuple[str | None, str, Sequence[Record]]],
    on_error: Callable[[Exception], None] | None = None,
) -> None:
    """Journal the records a brief printed (``inject_brief`` rows and shows bumps), from the same
    plan that rendered it. Nothing without telemetry or a session id (the touch rule: a row that
    cannot be attributed is not written). Never raises: a brief must not fail on a journal. This
    makes the Agent path a writer: under a held lock the optional journal refuses promptly.
    see design/superpowers/specs/2026-10-11-hook-showings-journal-design.md (D4)"""
    try:
        if not _journals_showings():
            return
        session_id, _ = _session_identity(payload)
        if not session_id:
            return
        index.record_shows(
            session_id, [(rel, r.decision["id"]) for _, rel, top in plan for r in top]
        )
    except Exception as error:
        if on_error is not None:
            with contextlib.suppress(Exception):
                on_error(error)
        return


def _build_agent_brief(
    prompt: str, root: str, cwd: str | None, index: HotIndex, hot: _HotOpener
) -> tuple[str | None, list[tuple[str | None, str, Sequence[Record]]]]:
    """Select and render the appended text, and return the groups it shows for journaling."""
    from ..text_paths import brief_files

    anchored = index.anchored_files()
    chosen: list[tuple[str | None, str, list[Record]]] = []
    withheld: dict[str, frozenset[str]] = {}
    named: list[str] = []  # the entities of the anchored files the brief names
    for doc, rel in brief_files(prompt, root, anchored, cwd):
        named.extend(anchored.get(rel, ()))
        raw = (
            index.records_for(anchored[rel], on_error=lambda error: _select_error(hot, error))
            if rel in anchored
            else []
        )
        records = _renderable_records(raw)
        if records:
            chosen.append((doc, rel, records))
            if len(raw) > len(records):
                withheld[rel] = frozenset(r.decision["id"] for r in raw) - {
                    r.decision["id"] for r in records
                }
            if len(chosen) == _BRIEF_MAX_LINES:  # every file shown costs a line at least
                break
    plan = _brief_plan(chosen)
    block = _brief_block(plan, withheld=withheld)
    if block is None:
        if chosen:
            hot.empty_because(hook_log.NO_RECORD)  # the first file's records do not fit
        elif named:
            hot.empty_because(_cold_or_no_record(index, named, hot))
        else:
            hot.empty_because(hook_log.NO_ENTITY)
    return (f"\n\n{block}" if block is not None else None), plan


def _agent_brief(payload: dict, hot: _HotOpener, host_family: str) -> dict | None:
    """The ``hookSpecificOutput`` for an ``Agent`` call: its tool input with the records for the
    files its brief names appended to ``prompt``, or ``None`` for nothing to add.

    ``None`` when ``SIDEGRAPH_AGENT_BRIEF`` is ``off``, the session is in Claude Code's auto mode
    (not Grok's), ``prompt`` is not a string, the prompt already holds the opening marker (a brief
    forwarded from another agent), the store has no usable index, or no file the brief names has
    records. The files are the ones ``text_paths`` finds in the brief and, one hop away, in the
    text documents it names (``brief_files``); each resolves against the payload's ``cwd`` and
    then the store's project root, and the suffix fallback matches against the one scan of the
    anchored files. The call's other fields are copied through untouched and no
    ``permissionDecision`` is set. It claims none of the Read path's per-agent keys: the parent
    cannot see the block, so claiming them would only suppress the parent's own first delivery.
    see design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1-D4)
    """
    if os.environ.get("SIDEGRAPH_AGENT_BRIEF") == "off":
        return None
    if payload.get("permission_mode") == _AUTO_MODE and host_family != "grok":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    prompt = tool_input.get("prompt")
    if not isinstance(prompt, str) or _BRIEF_OPEN in prompt:
        return None

    from ..config import resolve_store_location

    location = resolve_store_location(
        root=claude_project_root(host_family), warn_on_create=False, search_ancestors=True
    )
    index = hot(location.path)
    if index is None:
        return None
    cwd = payload.get("cwd")
    addition, plan = _build_agent_brief(
        prompt,
        _touch_root(location),
        cwd if isinstance(cwd, str) else None,
        index,
        hot,
    )
    if addition is None:
        return None
    _journal_brief(payload, index, plan, lambda error: hot.report("brief_journal", error))
    _journal_delivery(
        payload,
        index,
        "hook_brief",
        [(rel, top) for _, rel, top in plan],
        lambda error: hot.report("brief_journal", error),
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {**tool_input, "prompt": prompt + addition},
        }
    }


# Mirrors transcripts._SIDEGRAPH_SERVERS without loading its stats imports.
_SIDEGRAPH_MCP_SERVERS = frozenset({"sidegraph", "plugin_sidegraph_sidegraph"})


def _bind_mcp_caller(payload: dict, hot: _HotOpener) -> bool:
    """Handle a Sidegraph MCP read without opening the file-delivery path."""
    parts = tool.split("__") if isinstance(tool := payload.get("tool_name"), str) else []
    if len(parts) != 3 or parts[0] != "mcp":
        return False
    if parts[1] not in _SIDEGRAPH_MCP_SERVERS or parts[2] not in SENT_SET_TOOLS:
        return False
    if _host_family() == "grok":
        return True
    use_id = payload.get("tool_use_id")
    session, _ = _session_identity(payload)
    if not isinstance(use_id, str) or not use_id or not session:
        return True
    try:
        from ..config import resolve_store_location
        from ..hot_index import HotIndex

        location = resolve_store_location(
            root=claude_project_root(), warn_on_create=False, search_ancestors=True
        )
        index = HotIndex.open(
            location.path,
            on_error=lambda error: hot.report("index", error),
            busy_timeout_seconds=HOOK_BUSY_SECONDS,
        )
        if index is not None:
            with contextlib.closing(index):
                row = caller_row(session, _agent_identity(payload), datetime.now(UTC))
                index.claim_meta(MCP_CALLER_KEY_PREFIX + use_id, row)
    except Exception as error:
        hot.report("mcp-caller", error)
    return True


def _hook_output(payload: dict, hot: _HotOpener, *, grok: bool = False) -> dict:
    """What :func:`pre_tool_use` prints: the Agent branch's ``updatedInput`` for a subagent
    spawn, else the Read path's ``additionalContext``, else ``{}``."""
    if _bind_mcp_caller(payload, hot):
        return {}
    if payload.get("tool_name") in _AGENT_TOOLS:
        return _agent_brief(payload, hot, _host_family()) or {}
    text = _delivery(payload, hot, byte_budget=_GROK_PRETOOL_OUTPUT_MAX_BYTES if grok else None)
    if text is None:
        return {}
    return _file_delivery_output(text)


def pre_tool_use() -> None:
    """PreToolUse hook (M6, FR8.3): hand the agent the records anchored to the file it
    is about to read or edit.

    Prints a non-blocking ``additionalContext`` block — no ``permissionDecision`` field is
    emitted, so the call never touches the permission decision (it neither allows, denies, nor
    asks) — for a Read, Grep, Edit, Write or supported Bash line that names a file with records.
    Each agent claims files independently (see :func:`_agent_identity`). Exact-path and expanded
    readers skip files already held. Each scope allows ten files, with three total per call.
    An agent regains the allowances after its context was compacted or
    cleared (see :func:`_reset_file_claims`). Switch it off with ``SIDEGRAPH_GREP_NUDGE=off``
    (the name is older than the behaviour; touch recording is not affected). Must never crash
    or block the tool call:
    any failure — or nothing to deliver — prints ``{}`` (the run log names why a run that used
    the index delivered nothing); either way the normal permission flow applies untouched.

    On an ``Agent`` (or ``Task``) call, the one that spawns a subagent, it prints the call's own
    input with the records for the files the brief names appended to ``prompt`` (``updatedInput``,
    see :func:`_agent_brief`). The subagent receives the block in its first message; the parent's
    view of its own call is unchanged. On by default; ``SIDEGRAPH_AGENT_BRIEF=off`` disables it. In
    Claude Code's auto mode (``permission_mode: auto``) it prints ``{}``: that mode reviews a call
    before hooks run and refuses an input a hook changed. Grok runs hooks first, so it keeps the
    brief.

    Runs on every Read, Grep, Edit, Write, Agent and matching Bash call, so it never imports the
    models and never constructs a ``Store``: both the touch row and the delivery go through one
    ``hot_index.HotIndex`` opened once, which trusts the index as the last full open left it and
    does nothing when it cannot use it. A tool call therefore never creates a store (SessionStart
    and the MCP server still do).
    see design/superpowers/specs/2026-10-03-hot-path-light-index-design.md (D3),
    design/superpowers/specs/2026-10-03-records-at-the-point-of-reading-design.md (D1-D3) and
    design/superpowers/specs/2026-10-03-records-in-subagent-briefs-design.md (D1)
    """
    run = hook_log.Run("PreToolUse")  # first: the run log's elapsed time starts here
    if take_repo_root_flag(sys.argv):
        anchor_to_project()
    if len(sys.argv) > 1:
        refuse_arguments(
            "sidegraph-pre-tool-use",
            "Hands the agent the records anchored to the file it is about to read or edit.",
        )
    diagnostics = HookDiagnostics("PreToolUse")
    delivered = False
    # Payload first: stdin can only be read once, and recording (D4) must see it even when
    # delivery is switched off. Then deliver, then record.
    try:
        payload = _read_payload()
    except Exception as error:
        diagnostics.report("payload", error)
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    # The Claude-compatible Grok registration can leave SIDEGRAPH_HOST set to Claude.
    raw_tool = payload.get("tool_name")
    grok = _host_family() == "grok" or (isinstance(raw_tool, str) and raw_tool in _GROK_TOOLS)
    hot = _HotOpener(diagnostics, run)
    try:
        try:
            payload = _claude_shaped(payload)
        except Exception as error:
            diagnostics.report("payload", error)
        # Deliver first, record second: the records are the product and the touch row is
        # telemetry. A touch that fails sets ``lock_lost`` and the opener then hands out no
        # handle, so touch-first let a refused telemetry write take the delivery with it.
        # The delivery does not read the touch row. see design/superpowers/specs/
        # 2026-11-05-hook-wait-and-digest-recheck.md (D2)
        try:
            output = _hook_output(payload, hot, grok=grok)
        except Exception as error:
            run.note(error)
            diagnostics.report("delivery", error)
            output = {}
        delivered = bool(output)
        print(json.dumps(output), flush=True)
        _record_touch_event(payload, hot)
    finally:
        try:
            hot.close()
        except Exception as error:
            diagnostics.report("cleanup", error)
        run.finish(delivered)


def _hook_usage(prog: str, summary: str) -> str:
    return (
        f"usage: {prog} [-h] [--repo-root]\n"
        f"{summary} Reads the host's JSON payload on stdin and prints a JSON answer;\n"
        "Your coding agent's hooks run it, not you. Takes no arguments except --repo-root,\n"
        "which moves it to the project root first. Documented in docs/reference/hooks.md.\n"
    )


def refuse_arguments(prog: str, summary: str) -> None:
    """Answer an argument on the command line of a hook entry point, then exit.

    The hooks take their input from stdin, so a person's ``--help`` used to run the hook against
    the repository. Called first, before stdin, the store or any cache, and only when ``argv``
    is not empty, so the no-argument hot path costs one list check. ``-h``/``--help`` prints
    the usage and exits 0 when it appears anywhere in the arguments (as ``sidegraph-mcp`` and
    ``sidegraph-prepare-commit-msg`` treat it); anything else is a usage error naming the first
    argument on stderr and exits 2.
    """
    args = sys.argv[1:]
    usage = _hook_usage(prog, summary)
    if any(a in ("-h", "--help") for a in args):
        sys.stdout.write(usage)
        raise SystemExit(0)
    sys.stderr.write(f"{prog}: error: unexpected argument '{args[0]}'\n{usage}")
    raise SystemExit(2)


def _read_payload() -> dict:
    # The hosts send UTF-8, but Windows decodes a piped stdin with the ANSI code page, which
    # garbles non-ASCII paths. Decode the bytes ourselves; only test doubles lack a buffer.
    buffer = getattr(sys.stdin, "buffer", None)
    raw = buffer.read().decode("utf-8") if buffer is not None else sys.stdin.read()
    return json.loads(raw) if raw.strip() else {}
