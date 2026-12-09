"""The memory helper: the opt-in SessionStart text and the agent the Claude plugin ships.

see design/superpowers/specs/2026-12-08-memory-helper-agent-design.md
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from sidegraph import server
from sidegraph.host import hooks

_PLUGIN = Path(__file__).resolve().parent.parent / "plugin" / "sidegraph"
_TOOL_PREFIX = "mcp__plugin_sidegraph_sidegraph__"


def _agent() -> tuple[dict, str, Path]:
    manifest = json.loads((_PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    (entry,) = manifest["agents"]
    path = _PLUGIN / entry
    _, front, body = path.read_text(encoding="utf-8").split("---\n", 2)
    return yaml.safe_load(front), body, path


@pytest.mark.parametrize(
    ("value", "host"),
    [(None, "claude"), ("", "claude"), ("ON", "claude"), ("1", "claude"), ("off", "claude")]
    + [("on", host) for host in ("codex", "grok", "muse", "antigravity", "")],
)
def test_the_standing_text_is_unchanged_unless_claude_opted_in(
    monkeypatch: pytest.MonkeyPatch, value: str | None, host: str
) -> None:
    monkeypatch.setenv("SIDEGRAPH_HOST", host)
    if value is not None:
        monkeypatch.setenv("SIDEGRAPH_MEMORY_HELPER", value)
    assert hooks.session_start_instruction() == hooks.SESSION_START_INSTRUCTION
    assert "memory-helper" not in hooks.SESSION_START_INSTRUCTION


def test_opted_in_session_start_orders_memory_first_then_the_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIDEGRAPH_HOST", "claude")
    monkeypatch.setenv("SIDEGRAPH_MEMORY_HELPER", "on")
    printed = json.loads(hooks._render_session_start([], [], []))
    lines = printed["hookSpecificOutput"]["additionalContext"].splitlines()
    assert lines[0].startswith("Before you search or read files to answer a question")
    assert "retrieve_decisions(query=" in lines[0]
    assert lines[1].startswith("Before you change code, start the sidegraph:memory-helper agent")
    assert "check-plan" not in "\n".join(lines)


def test_a_preview_follows_the_previewed_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The portal renders another host's SessionStart from its own process."""
    monkeypatch.setenv("SIDEGRAPH_MEMORY_HELPER", "on")
    for ambient, previewed in (("claude", "codex"), ("", "claude")):
        monkeypatch.setenv("SIDEGRAPH_HOST", ambient)
        text = hooks._render_session_start([], [], [], previewed)
        assert ("memory-helper" in text) == (previewed == "claude")


def test_the_agent_is_read_only_and_its_tools_exist() -> None:
    front, body, _ = _agent()
    assert front["name"] == "memory-helper"
    assert front["model"] == "sonnet"
    tools = [tool.strip() for tool in front["tools"].split(",")]
    sidegraph = {t.removeprefix(_TOOL_PREFIX) for t in tools if t.startswith(_TOOL_PREFIX)}
    assert {t for t in tools if not t.startswith(_TOOL_PREFIX)} == {"Read", "ToolSearch"}
    assert sidegraph and sidegraph <= server._READ_TOOLS | server._LAZY_READ_TOOLS
    assert "at most two records" in body


def test_only_the_claude_manifest_offers_the_agent() -> None:
    """Grok and Antigravity scan a plugin's root ``agents/`` folder."""
    assert not (_PLUGIN / "agents").exists()
    for manifest in _PLUGIN.glob(".*-plugin/plugin.json"):
        offered = "memory-helper" in manifest.read_text(encoding="utf-8")
        assert offered == (manifest.parent.name == ".claude-plugin"), manifest
