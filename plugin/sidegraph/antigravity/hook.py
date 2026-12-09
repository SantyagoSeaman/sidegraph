"""Antigravity CLI lifecycle hooks for Sidegraph: translate a hook payload for the public runtime.

agy runs a plugin hook as a shell command in the plugin folder and speaks its own protocol: a
camelCase payload on stdin (``conversationId``, ``cwd``, ``workspacePaths``), and for
SessionStart an answer of ``injectSteps``. The Sidegraph runtime speaks Claude Code's protocol.
This module launches the pinned runtime in the project directory with a Claude-shaped payload,
turns its answer into ``injectSteps``, and fails open with ``{}``. It is plain Python 3.9
standard library (the stock macOS ``python3``), imported by the entry files by plain name.

Measured on agy 1.5.24 (2026-12-05): SessionStart fires in print mode as well, and an injected
``systemMessage`` reaches the model and stays in the conversation.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time

# The exact PyPI pin the adapter launches: the version bump writes it, with the manifests.
SOURCE = "sidegraph==0.41.0"

# The ``timeout`` (seconds) per event in the plugin's ``hooks.json``, pinned to it by a test.
# The child gets the rest of the budget minus the margin, so a slow runtime ends as ``{}``; the
# margin covers the bounded cleanup after a kill (one second) and the adapter's own start.
TIMEOUTS_S = {"SessionStart": 60}
CHILD_MARGIN_S = 3


def _project_dir(payload: dict) -> str | None:
    """The agent's working directory, else the first workspace path, when it is a directory."""
    candidates = [payload.get("cwd")]
    paths = payload.get("workspacePaths")
    if isinstance(paths, list):
        candidates.extend(paths)
    for candidate in candidates:
        if isinstance(candidate, str) and os.path.isabs(candidate) and os.path.isdir(candidate):
            return candidate
    return None


def _claude_payload(event: str, payload: dict, project: str | None) -> dict:
    """The Claude-shaped payload the runtime reads: the conversation id is the session id."""
    shaped: dict = {"hook_event_name": event, "source": "startup"}
    conversation = payload.get("conversationId")
    if isinstance(conversation, str) and conversation:
        shaped["session_id"] = conversation
    if project is not None:
        shaped["cwd"] = project
    return shaped


def _child_env(plugin_root: str | None) -> dict:
    """The hook's environment plus the host key. Store and graph locations are left to the
    environment, exactly as the MCP server gets them, so both select the same store.
    ``CLAUDE_PLUGIN_ROOT`` lets the runtime read the plugin's version for its update notice; an
    inherited one is dropped otherwise."""
    env = dict(os.environ)
    env["SIDEGRAPH_HOST"] = "antigravity"
    env.pop("CLAUDE_PROJECT_DIR", None)
    if plugin_root:
        env["CLAUDE_PLUGIN_ROOT"] = plugin_root
    else:
        env.pop("CLAUDE_PLUGIN_ROOT", None)
    return env


def _inject(out: bytes) -> bytes:
    """The runtime's Claude-protocol answer as one agy system message: the hook context, then a
    user-facing ``systemMessage`` notice after it. agy 1.5.24 rejects a string in a step's
    ``metadata`` (the hook panics, measured 2026-12-05), so the notice shares the model's text.
    Anything unusable answers ``{}``."""
    try:
        parsed = json.loads(out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return b"{}\n"
    if not isinstance(parsed, dict):
        return b"{}\n"
    parts = []
    specific = parsed.get("hookSpecificOutput")
    context = specific.get("additionalContext") if isinstance(specific, dict) else None
    if isinstance(context, str) and context.strip():
        parts.append(context)
    notice = parsed.get("systemMessage")
    if isinstance(notice, str) and notice.strip():
        parts.append(notice)
    if not parts:
        return b"{}\n"
    step = {"systemMessage": {"systemMessage": "\n\n".join(parts)}}
    return (json.dumps({"injectSteps": [step]}) + "\n").encode("utf-8")


def _emit(data: bytes) -> None:
    # A closed stdout (sys.stdout is None, or the write fails) has nobody to tell: exit 0 quietly.
    # The stream is swapped for devnull after a failure, so the interpreter's own flush at exit
    # cannot fail again and turn the exit status into 120.
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (OSError, ValueError, AttributeError):
        with contextlib.suppress(OSError):
            sys.stdout = open(os.devnull, "w")  # noqa: SIM115 - lives until exit


def _attempt(argv: list, raw: bytes, env: dict, cwd: str | None, timeout: float) -> bytes | None:
    """One launch: the child's stdout when it exited 0, ``None`` when it exited non-zero, and
    ``{}`` when it ran past ``timeout`` (the whole process group is killed)."""
    child = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )
    try:
        # Both output streams are drained together: reading stdout alone would deadlock on a
        # child that fills the stderr pipe. The stderr is dropped.
        out, _ = child.communicate(raw, timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        # Bounded: a runtime helper that left the group may still hold the pipes open.
        try:
            child.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            child.wait()
        return b"{}\n"
    return out if child.returncode == 0 else None


def _run(event: str, entry_point: str, payload: dict) -> bytes:
    """Launch the runtime offline first, then online when that exits non-zero, under one budget.
    ``--repo-root`` moves the runtime to the project's Git top level, as the MCP server does.
    A run with no project directory answers ``{}``: the runtime would read the plugin folder.
    see design/superpowers/specs/2026-11-15-hook-launch-form-design.md (D2)"""
    project = _project_dir(payload)
    if project is None:
        return b"{}\n"
    raw = json.dumps(_claude_payload(event, payload, project)).encode("utf-8")
    env = _child_env(os.environ.get("PLUGIN_ROOT"))
    launches = [
        ["uvx", "--from=" + SOURCE, "--python", "3.13", "--offline", entry_point, "--repo-root"],
        ["uvx", "--from=" + SOURCE, "--python", "3.13", entry_point, "--repo-root"],
    ]
    deadline = time.monotonic() + TIMEOUTS_S[event] - CHILD_MARGIN_S
    for argv in launches:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return b"{}\n"
        out = _attempt(argv, raw, env, project, remaining)
        if out is not None:
            return _inject(out)
    return b"{}\n"


def main(event: str, entry_point: str) -> None:
    """Read the payload once and print the answer, or ``{}``. Never raises. Stdin that is empty
    or not JSON, JSON that is not an object, and another event's payload answer ``{}`` without
    a spawn."""
    try:
        raw = sys.stdin.buffer.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        if not isinstance(payload, dict) or payload.get("hookEventName", event) != event:
            answer = b"{}\n"
        else:
            answer = _run(event, entry_point, payload)
    except Exception:
        answer = b"{}\n"
    _emit(answer)
