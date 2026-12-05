"""The Antigravity CLI (``agy``) plugin: the native manifest, its MCP launch, and the SessionStart
adapter in ``plugin/sidegraph/antigravity/``.

The adapter translates agy's camelCase hook payload into the Claude-shaped one the runtime reads,
launches the pinned runtime in the project directory (offline first, then online), turns the
answer into agy ``injectSteps``, and fails open with ``{}``. The runtime is a stub ``uvx`` on a
temporary ``PATH`` that records its argv, environment, working directory and stdin; nothing here
reaches the network.
"""

from __future__ import annotations

import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import anyio
import pytest

from sidegraph.host import mcp_entry
from sidegraph.host.session_identity import hint_for

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin" / "sidegraph"
ADAPTER = PLUGIN / "antigravity"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
PIN = f"sidegraph=={VERSION}"

_STUB = """#!{python}
import json, os, sys
raw = sys.stdin.buffer.read()
with open(os.environ["STUB_LOG"], "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(),
                              "stdin": raw.decode("utf-8")}}) + "\\n")
offline = "--offline" in sys.argv
out = os.environ.get("STUB_OFFLINE_OUT" if offline else "STUB_OUT") or os.environ.get("STUB_OUT")
if out:
    sys.stdout.buffer.write(open(out, "rb").read())
code = os.environ.get("STUB_OFFLINE_EXIT" if offline else "STUB_EXIT")
sys.exit(int(code or os.environ.get("STUB_EXIT", "0")))
"""


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# --- The manifest ---------------------------------------------------------------------------


def test_the_native_manifest_names_the_plugin_at_the_release_version() -> None:
    manifest = _json(PLUGIN / ".antigravity-plugin" / "plugin.json")
    assert manifest["name"] == "sidegraph"
    assert manifest["version"] == VERSION


def test_hooks_and_mcp_sit_at_the_plugin_root_where_agy_reads_them() -> None:
    hooks = _json(PLUGIN / "hooks.json")
    (handler,) = hooks["sidegraph"]["SessionStart"]
    assert handler["command"] == "python3 antigravity/session_start.py"
    assert set(hooks["sidegraph"]) == {"SessionStart"}
    assert (PLUGIN / handler["command"].split()[1]).is_file()


def test_the_hook_timeout_matches_the_adapter_budget() -> None:
    (handler,) = _json(PLUGIN / "hooks.json")["sidegraph"]["SessionStart"]
    text = (ADAPTER / "hook.py").read_text(encoding="utf-8")
    assert f'TIMEOUTS_S = {{"SessionStart": {handler["timeout"]}}}' in text


# The release snapshot renames ``mcp_config.public.json`` onto ``mcp_config.json``: in a public
# checkout the shipped file is the release launch and there is no development twin.
_PUBLIC_TWIN = PLUGIN / "mcp_config.public.json"
_RELEASE_MCP = _PUBLIC_TWIN if _PUBLIC_TWIN.exists() else PLUGIN / "mcp_config.json"


def test_the_public_mcp_launch_runs_the_exact_pin_as_the_antigravity_host() -> None:
    server = _json(_RELEASE_MCP)["mcpServers"]["sidegraph"]
    assert server["command"] == "uvx"
    assert server["args"] == ["--from", PIN, "--python", "3.13", "sidegraph-mcp", "--repo-root"]
    assert server["env"] == {"SIDEGRAPH_HOST": "antigravity"}


@pytest.mark.skipif(not _PUBLIC_TWIN.exists(), reason="a release checkout ships no dev twin")
def test_the_development_mcp_launch_runs_the_checkout_beside_the_plugin() -> None:
    server = _json(PLUGIN / "mcp_config.json")["mcpServers"]["sidegraph"]
    assert server["command"] == "uv"
    assert "${PLUGIN_ROOT}/../.." in server["args"]
    assert server["args"][-2:] == ["sidegraph-mcp", "--repo-root"]
    assert server["env"]["SIDEGRAPH_HOST"] == "antigravity"


def test_the_adapter_pins_the_release() -> None:
    assert f'SOURCE = "{PIN}"' in (ADAPTER / "hook.py").read_text(encoding="utf-8")


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="no stock python3")
def test_the_adapter_compiles_under_the_stock_python3(tmp_path: Path) -> None:
    for name in ("hook.py", "session_start.py"):
        done = subprocess.run(
            [
                "/usr/bin/python3",
                "-c",
                "import py_compile,sys; py_compile.compile(sys.argv[1], "
                "cfile=sys.argv[2], doraise=True)",
                str(ADAPTER / name),
                str(tmp_path / "x.pyc"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    py_compile.compile(str(ADAPTER / "hook.py"), cfile=str(tmp_path / "y.pyc"), doraise=True)


# --- The adapter ----------------------------------------------------------------------------


class Rig:
    """A stub ``uvx`` on ``PATH``, a project, the plugin's adapter copied as agy installs it."""

    def __init__(self, tmp_path: Path) -> None:
        self.stubs = tmp_path / "stubs"
        self.stubs.mkdir()
        uvx = self.stubs / "uvx"
        uvx.write_text(_STUB.format(python=sys.executable))
        uvx.chmod(uvx.stat().st_mode | stat.S_IXUSR)
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.plugin = tmp_path / "installed"
        shutil.copytree(ADAPTER, self.plugin / "antigravity")
        self.log = tmp_path / "calls.jsonl"
        self.out = tmp_path / "out"
        self.out.write_bytes(b"{}\n")

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "HOME": str(self.plugin),
            "PLUGIN_ROOT": str(self.plugin),
            "STUB_LOG": str(self.log),
            "STUB_OUT": str(self.out),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CLAUDE_PROJECT_DIR": "/somewhere/else",
        }
        env.update(extra)
        return env

    def payload(self, **extra: Any) -> bytes:
        body: dict[str, Any] = {
            "conversationId": "c-1",
            "cwd": str(self.project),
            "workspacePaths": [str(self.project)],
            "hookEventName": "SessionStart",
            "modelName": "auto",
        }
        body.update(extra)
        return json.dumps(body).encode()

    def run(self, stdin: bytes, **env: str) -> dict[str, Any]:
        done = subprocess.run(
            [sys.executable, "antigravity/session_start.py"],
            input=stdin,
            capture_output=True,
            env=self.env(**env),
            cwd=self.plugin,
            timeout=30,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_the_runtime_gets_a_claude_shaped_payload_in_the_project(rig: Rig) -> None:
    rig.run(rig.payload())
    (call,) = rig.calls()
    assert call["argv"] == [
        "--from=" + PIN,
        "--python",
        "3.13",
        "--offline",
        "sidegraph-session-start",
        "--repo-root",
    ]
    assert json.loads(call["stdin"]) == {
        "hook_event_name": "SessionStart",
        "source": "startup",
        "session_id": "c-1",
        "cwd": str(rig.project),
    }
    assert os.path.realpath(call["cwd"]) == os.path.realpath(rig.project)
    assert call["env"]["SIDEGRAPH_HOST"] == "antigravity"
    assert "SIDEGRAPH_DIR" not in call["env"]
    assert call["env"]["CLAUDE_PLUGIN_ROOT"] == str(rig.plugin)
    assert "CLAUDE_PROJECT_DIR" not in call["env"]


def test_a_store_location_the_user_set_is_kept(rig: Rig) -> None:
    rig.run(rig.payload(), SIDEGRAPH_DIR="custom-store", SIDEGRAPH_GRAPH="g/graph.json")
    (call,) = rig.calls()
    assert (call["env"]["SIDEGRAPH_DIR"], call["env"]["SIDEGRAPH_GRAPH"]) == (
        "custom-store",
        "g/graph.json",
    )


def test_a_legacy_store_variable_is_not_shadowed(rig: Rig) -> None:
    rig.run(rig.payload(), SIDEGRAPH_DB="legacy/decisions.db")
    (call,) = rig.calls()
    assert call["env"]["SIDEGRAPH_DB"] == "legacy/decisions.db"
    assert "SIDEGRAPH_DIR" not in call["env"]


def test_both_launches_leave_the_store_location_to_the_environment() -> None:
    for name in ("mcp_config.json", "mcp_config.public.json"):
        if (PLUGIN / name).exists():
            env = _json(PLUGIN / name)["mcpServers"]["sidegraph"].get("env", {})
            assert not {"SIDEGRAPH_DIR", "SIDEGRAPH_DB", "SIDEGRAPH_GRAPH"} & set(env), name


def test_the_agent_cwd_wins_over_the_workspace_path(rig: Rig, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    rig.run(rig.payload(workspacePaths=[str(other)]))
    (call,) = rig.calls()
    assert json.loads(call["stdin"])["cwd"] == str(rig.project)


def test_a_workspace_path_stands_in_for_a_missing_cwd(rig: Rig) -> None:
    rig.run(rig.payload(cwd=None))
    (call,) = rig.calls()
    assert json.loads(call["stdin"])["cwd"] == str(rig.project)


def test_the_context_and_the_notice_become_one_system_message(rig: Rig) -> None:
    rig.out.write_text(
        json.dumps(
            {
                "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "MAP"},
                "systemMessage": "NOTICE",
            }
        )
    )
    assert rig.run(rig.payload()) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "MAP\n\nNOTICE"}}]
    }


def test_an_empty_answer_injects_nothing(rig: Rig) -> None:
    assert rig.run(rig.payload()) == {}


def test_a_failed_offline_launch_falls_back_to_the_online_one(rig: Rig) -> None:
    rig.out.write_text(json.dumps({"hookSpecificOutput": {"additionalContext": "MAP"}}))
    answer = rig.run(rig.payload(), STUB_OFFLINE_EXIT="1")
    assert ["--offline" in call["argv"] for call in rig.calls()] == [True, False]
    assert answer == {"injectSteps": [{"systemMessage": {"systemMessage": "MAP"}}]}


@pytest.mark.parametrize(
    "stdin",
    [b"", b"not json", b"[1]", json.dumps({"hookEventName": "PreToolUse"}).encode()],
    ids=["empty", "not-json", "not-object", "other-event"],
)
def test_an_unusable_payload_answers_empty_without_a_launch(rig: Rig, stdin: bytes) -> None:
    assert rig.run(stdin) == {}
    assert rig.calls() == []


def test_no_project_directory_answers_empty_without_a_launch(rig: Rig) -> None:
    assert rig.run(rig.payload(cwd="relative", workspacePaths=["/no/such/dir"])) == {}
    assert rig.calls() == []


def test_a_failing_runtime_answers_empty(rig: Rig) -> None:
    rig.out.write_text("garbage")
    assert rig.run(rig.payload(), STUB_EXIT="3") == {}
    assert rig.run(rig.payload()) == {}


def test_a_failed_online_launch_answers_empty_even_with_usable_output(rig: Rig) -> None:
    rig.out.write_text(json.dumps({"hookSpecificOutput": {"additionalContext": "MAP"}}))
    assert rig.run(rig.payload(), STUB_EXIT="2") == {}
    assert len(rig.calls()) == 2


_STOCK_PYTHON = "/usr/bin/python3"


@pytest.mark.parametrize(
    "python",
    sorted({sys.executable} | ({_STOCK_PYTHON} if Path(_STOCK_PYTHON).exists() else set())),
)
def test_a_closed_stdout_still_exits_zero(rig: Rig, python: str) -> None:
    # Stock macOS python3 (3.9) retried the failed flush at exit and returned 120.
    rig.out.write_text(json.dumps({"hookSpecificOutput": {"additionalContext": "MAP"}}))
    child = subprocess.Popen(
        [python, "antigravity/session_start.py"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=rig.env(),
        cwd=rig.plugin,
    )
    assert child.stdin is not None and child.stdout is not None
    child.stdout.close()
    child.stdin.write(rig.payload())
    child.stdin.close()
    assert child.wait(timeout=30) == 0


# --- Session identity and the MCP root ------------------------------------------------------


def test_an_antigravity_call_is_attributed_to_its_conversation() -> None:
    meta = {"antigravity.google/conversation_id": "c-9", "progressToken": "x"}
    hint = hint_for("antigravity-client", meta, {}, list)
    assert (hint.session_id, hint.family) == ("c-9", "antigravity")
    assert hint_for("antigravity-client", {}, {}, list).session_id is None


class _Root:
    def __init__(self, uri: str) -> None:
        self.uri = uri


class _FastContext:
    """Answers ``roots/list`` from a script: one entry per request, the last one repeated."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.asked = 0

    async def list_roots(self) -> list[_Root]:
        answer = self.answers[min(self.asked, len(self.answers) - 1)]
        self.asked += 1
        await anyio.sleep(0.05)
        if isinstance(answer, Exception):
            raise answer
        return [_Root(uri) for uri in answer]


class _Context:
    def __init__(self, fast: _FastContext) -> None:
        self.fastmcp_context = fast


async def _cwd_in_tool(_ctx: object) -> str:
    return os.path.realpath(os.getcwd())


def _concurrent(
    monkeypatch: pytest.MonkeyPatch, client: str, answers: list[Any], calls: int = 1
) -> tuple[_FastContext, list[Any]]:
    """Run ``calls`` concurrent tool calls through one middleware; return the cwd each tool body
    saw, or the error it got."""
    fast = _FastContext(answers)
    monkeypatch.setattr(mcp_entry, "_request_facts", lambda _ctx: (client, {}))
    middleware = mcp_entry._AnchorToRoots()
    outcomes: list[Any] = []

    async def one() -> None:
        try:
            outcomes.append(await middleware.on_call_tool(_Context(fast), _cwd_in_tool))  # type: ignore[arg-type]
        except Exception as error:  # noqa: BLE001
            outcomes.append(error)

    async def main() -> None:
        async with anyio.create_task_group() as group:
            for _ in range(calls):
                group.start_soon(one)

    anyio.run(main)
    return fast, outcomes


@pytest.fixture
def cold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A process started in ``tmp_path`` with no store open yet; returns a project folder."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_entry.server, "_store", None)
    return project


def test_a_call_arriving_during_the_lookup_waits_for_it(
    cold: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fast = _FastContext([[cold.as_uri()]])
    started = anyio.Event()
    original = fast.list_roots

    async def slow_roots() -> list[_Root]:
        started.set()
        await anyio.sleep(0.2)
        return await original()

    fast.list_roots = slow_roots  # type: ignore[method-assign]
    monkeypatch.setattr(mcp_entry, "_request_facts", lambda _ctx: ("antigravity-client", {}))
    middleware = mcp_entry._AnchorToRoots()
    outcomes: list[Any] = []

    async def one() -> None:
        outcomes.append(await middleware.on_call_tool(_Context(fast), _cwd_in_tool))  # type: ignore[arg-type]

    async def main() -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(one)
            await started.wait()
            group.start_soon(one)

    anyio.run(main)
    assert outcomes == [os.path.realpath(cold)] * 2
    assert fast.asked == 1


def test_a_call_without_a_transport_session_passes_through(
    cold: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_session(_ctx: object) -> tuple[str | None, dict[str, Any]]:
        raise RuntimeError("no session")

    monkeypatch.setattr(mcp_entry, "_request_facts", no_session)
    fast = _FastContext([[cold.as_uri()]])
    result = anyio.run(
        lambda: mcp_entry._AnchorToRoots().on_call_tool(_Context(fast), _cwd_in_tool)  # type: ignore[arg-type]
    )
    assert result == os.path.realpath(cold.parent)
    assert fast.asked == 0


def test_the_root_anchor_runs_after_the_rate_limiter_and_before_the_write_gate() -> None:
    from fastmcp import FastMCP

    probe = FastMCP("probe")
    for middleware in mcp_entry.server.mcp.middleware:
        probe.add_middleware(middleware)
    mcp_entry.install(probe)
    kinds = [type(m).__name__ for m in probe.middleware]
    anchor = kinds.index("_AnchorToRoots")
    assert kinds.index("ToolCallRateLimit") < anchor < kinds.index("_ArgumentNames")
    assert anchor < kinds.index("_RefreshStore")


def test_concurrent_first_calls_all_run_in_the_first_directory_root(
    cold: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = ["https://example.com/x", "file:///no/such/dir", cold.as_uri()]
    fast, outcomes = _concurrent(monkeypatch, "antigravity-client", [roots], calls=3)
    assert outcomes == [os.path.realpath(cold)] * 3
    assert fast.asked == 1


def test_a_failed_lookup_refuses_the_call_and_the_next_call_asks_again(
    cold: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fast = _FastContext([RuntimeError("no roots"), [], [cold.as_uri()]])
    monkeypatch.setattr(mcp_entry, "_request_facts", lambda _ctx: ("antigravity-client", {}))
    middleware = mcp_entry._AnchorToRoots()

    async def call() -> Any:
        try:
            return await middleware.on_call_tool(_Context(fast), _cwd_in_tool)  # type: ignore[arg-type]
        except Exception as error:  # noqa: BLE001
            return error

    first, second, third = (anyio.run(call) for _ in range(3))
    assert isinstance(first, mcp_entry.ToolError) and "workspace folder" in str(first)
    assert isinstance(second, mcp_entry.ToolError)
    assert third == os.path.realpath(cold)
    assert fast.asked == 3


def test_another_client_never_asks_for_roots(cold: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fast, outcomes = _concurrent(monkeypatch, "claude-code", [[cold.as_uri()]])
    assert fast.asked == 0
    assert outcomes == [os.path.realpath(cold.parent)]


def test_an_open_store_is_never_moved(cold: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_entry.server, "_store", object())
    _, outcomes = _concurrent(monkeypatch, "antigravity-client", [[cold.as_uri()]])
    assert isinstance(outcomes[0], mcp_entry.ToolError)
    assert os.path.realpath(os.getcwd()) == os.path.realpath(cold.parent)


def test_the_project_policy_is_applied_after_anchoring_not_at_startup(
    cold: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(mcp_entry, "apply_project_ratify_policy", lambda: seen.append(os.getcwd()))
    monkeypatch.setenv("SIDEGRAPH_HOST", "antigravity")
    monkeypatch.setattr(mcp_entry.server, "main", lambda prepare: None)
    monkeypatch.setattr(sys, "argv", ["sidegraph-mcp"])
    mcp_entry.main()
    assert seen == []
    _concurrent(monkeypatch, "antigravity-client", [[cold.as_uri()]])
    assert [os.path.realpath(p) for p in seen] == [os.path.realpath(cold)]
