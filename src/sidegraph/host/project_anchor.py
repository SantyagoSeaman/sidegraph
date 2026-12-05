"""Move a host entry point to the project root, which the plugin manifests ask for with a flag.

The flag is ``--repo-root``. ``sidegraph-mcp`` and the five hook programs share one copy.
Standard library only, through ``gitenv``: the hook hot path imports this on every call
and never loads pydantic for the git top level.
see design/superpowers/specs/2026-11-03-claude-plugin-bundled-runtime-design.md (§4.6),
design/superpowers/specs/2026-10-13-sh-free-plugin-launch-design.md (D3) and
design/superpowers/specs/2026-11-15-hook-launch-form-design.md (D3)
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ..gitenv import run_git

REPO_ROOT_FLAG = "--repo-root"
HOST_FAMILIES = frozenset({"claude", "codex", "muse", "grok", "antigravity"})


def host_family() -> str:
    """Read the host family from the launch environment. Payload shapes overlap across hosts."""
    value = os.environ.get("SIDEGRAPH_HOST", "").strip().lower()
    return value if value in HOST_FAMILIES else "unknown"


def claude_project_root(family: str | None = None) -> str | None:
    """Return the raw Claude Code project directory if it is absolute and exists."""
    if (host_family() if family is None else family) != "claude":
        return None
    value = os.environ.get("CLAUDE_PROJECT_DIR")
    if value is None or not os.path.isabs(value):
        return None
    try:
        return value if Path(value).is_dir() else None
    except OSError:
        return None


def take_repo_root_flag(argv: list[str]) -> bool:
    """Remove every ``--repo-root`` from ``argv`` in place; say whether one was there.

    Called first by each entry, so the flag never reaches the entry's own argument handling
    (``refuse_arguments`` still refuses anything else).
    """
    present = REPO_ROOT_FLAG in argv
    if present:
        argv[:] = [a for a in argv if a != REPO_ROOT_FLAG]
    return present


def anchor_to_project() -> None:
    """Move the process to the project root.

    On Claude Code, an absolute ``CLAUDE_PROJECT_DIR`` naming an existing directory wins.
    Otherwise the git top-level of the cwd applies, and outside a repository nothing moves.
    Anchoring never raises: the entry runs wherever it is.
    """
    try:
        os.chdir(claude_project_root() or _git_top_level())
    except Exception:  # noqa: BLE001 - anchoring must never stop the entry point
        return


def _git_top_level() -> Path:
    """The git top level of the cwd, else the resolved cwd.

    Use the standard-library git launcher to keep the hook hot path lightweight.
    see design/superpowers/specs/2026-11-15-hook-launch-form-design.md (D3)
    """
    try:
        done = run_git(
            ["rev-parse", "--show-toplevel"],
            Path.cwd(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        ending = "\r\n" if os.name == "nt" else "\n"
        top = done.stdout.decode("utf-8", "surrogateescape").rstrip(ending)
        if done.returncode == 0 and top:
            return Path(top).resolve()
    except (ValueError, OSError):
        pass
    return Path.cwd().resolve()
