"""Read-only health-check skill contract, using only isolated synthetic inputs."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from sidegraph.schema import Decision, DecisionKind, DecisionStatus, Provenance
from sidegraph.store import Store
from sidegraph.store_layout import SCHEMA_VERSION
from tests.git_trap_support import plant_git_dir, plant_marker, trap_is_armed

_ROOT = Path(__file__).resolve().parents[1]
_COLLECTOR = _ROOT / "plugin/sidegraph/skills/health-check/scripts/collect.py"
_GIT = shutil.which("git")


def _test_path() -> str:
    git_dir = str(Path(_GIT).parent) if _GIT else ""
    return os.pathsep.join(part for part in (git_dir, os.defpath) if part)


def _collector():
    spec = importlib.util.spec_from_file_location("sidegraph_health_check", _COLLECTOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    project = tmp_path / "project"
    project.mkdir()
    store = project / ".sidegraph"
    store.mkdir()
    (store / "format").write_text(f"sidegraph-store {SCHEMA_VERSION}\n", encoding="utf-8")
    for name in ("decisions", "facts", "domains", "entities", "bindings", "archive"):
        (store / name).mkdir()
    (project / "graphify-out").mkdir()
    (project / "graphify-out/graph.json").write_text(
        '{"graph": {"graphify_version": "0.9.90"}, "built_at_commit": "unknown", '
        '"nodes": [], "links": []}\n',
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("PATH", _test_path())
    for name in (
        "SIDEGRAPH_DIR",
        "SIDEGRAPH_DB",
        "SIDEGRAPH_GRAPH",
        "PLUGIN_ROOT",
        "CLAUDE_PLUGIN_ROOT",
    ):
        monkeypatch.delenv(name, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)
    return project, store


def _manifest(
    root: Path, *, allow_locked_shm: bool = False
) -> dict[str, bytes | tuple[str, int, int]]:
    result: dict[str, bytes | tuple[str, int, int]] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        name = str(path.relative_to(root))
        try:
            result[name] = path.read_bytes()
        except PermissionError:
            if not allow_locked_shm or path.name != "index.db-shm":
                raise
            stat = path.stat()
            result[name] = ("locked_sqlite_shm_bytes_unverified", stat.st_size, stat.st_mtime_ns)
    return result


def test_collect_returns_six_sections_and_unknown_active_mcp_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    assert [section["name"] for section in report["sections"]] == [
        "plugin_and_wiring",
        "versions",
        "graphify",
        "store_integrity",
        "anchors_and_entities",
        "inventory_and_usage",
    ]
    assert {section["status"] for section in report["sections"]} <= {
        "OK",
        "warning",
        "broken",
    }
    assert report["overall"] == "warning"
    assert report["sections"][0]["evidence"]["active_mcp"]["status"] == "UNKNOWN"


@pytest.mark.parametrize("unsafe_state", ["open_wal", "nonempty_journal", "corrupt_header"])
def test_other_unsafe_indexes_are_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsafe_state: str
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    index = store / "index.db"
    live_connection: sqlite3.Connection | None = None
    if unsafe_state == "open_wal":
        live_connection = sqlite3.connect(index)
        live_connection.execute("CREATE TABLE fixture (value TEXT)")
        live_connection.execute("PRAGMA journal_mode=WAL")
        live_connection.execute("INSERT INTO fixture VALUES ('held-open')")
        assert (store / "index.db-wal").is_file()
        assert (store / "index.db-shm").is_file()
    elif unsafe_state == "nonempty_journal":
        connection = sqlite3.connect(index)
        try:
            connection.execute("CREATE TABLE fixture (value TEXT)")
        finally:
            connection.close()
        (store / "index.db-journal").write_bytes(b"synthetic nonempty journal")
    else:
        index.write_bytes(b"not a recognized sqlite database")
    before = _manifest(project, allow_locked_shm=unsafe_state == "open_wal")
    events: list[str] = []
    active = [True]

    def capture(event: str, args: tuple[object, ...]) -> None:
        if active[0] and event == "sqlite3.connect" and args and "index.db" in str(args[0]):
            events.append(str(args[0]))

    sys.addaudithook(capture)

    try:
        audit_probe_dir = tmp_path / "audit probe with spaces"
        audit_probe_dir.mkdir()
        audit_probe_path = audit_probe_dir / "index.db"
        audit_probe_uri = f"{audit_probe_path.as_uri()}?mode=rwc"
        probe_connection = sqlite3.connect(audit_probe_uri, uri=True)
        probe_connection.close()
        assert len(events) == 1
        events.clear()

        report = _collector().collect(
            project=project, store=store, graph=project / "graphify-out/graph.json"
        )
        assert report["sections"][4]["evidence"]["doctor_advisories"]["counts_by_code"] == "UNKNOWN"
        assert report["sections"][5]["evidence"]["statistics"]["status"] == "UNKNOWN"
        after = _manifest(project, allow_locked_shm=unsafe_state == "open_wal")
        assert after == before
        if any(
            isinstance(value, tuple) and value[0] == "locked_sqlite_shm_bytes_unverified"
            for value in before.values()
        ):
            assert report["preservation"]["status"] == "unstable_or_unverified"
            assert report["preservation"]["unreadable_input_count"] >= 1
    finally:
        active[0] = False
        if live_connection is not None:
            live_connection.close()
    assert events == []


def test_wal_guard_does_not_attempt_a_sqlite_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unsafe (WAL-mode) index is never opened, by any doctor or stats path, and no source
    file changes. The audit hook has a positive control, so it cannot pass vacuously."""
    project, store = _sandbox(tmp_path, monkeypatch)
    index = store / "index.db"
    connection = sqlite3.connect(index)
    try:
        connection.execute("CREATE TABLE anchor_bindings (value TEXT)")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO anchor_bindings VALUES ('fixture')")
    finally:
        connection.close()
    assert index.read_bytes()[18:20] == b"\x02\x02"
    assert not (store / "index.db-wal").exists()
    assert not (store / "index.db-shm").exists()
    before = _manifest(project)
    events: list[str] = []
    active = [True]

    def capture(event: str, args: tuple[object, ...]) -> None:
        if active[0] and event == "sqlite3.connect" and args and "index.db" in str(args[0]):
            events.append(str(args[0]))

    sys.addaudithook(capture)
    try:
        audit_probe_dir = tmp_path / "audit probe with spaces"
        audit_probe_dir.mkdir()
        audit_probe_uri = f"{(audit_probe_dir / 'index.db').as_uri()}?mode=rwc"
        sqlite3.connect(audit_probe_uri, uri=True).close()
        assert len(events) == 1, "the audit hook must see an index.db open"
        events.clear()

        report = _collector().collect(
            project=project,
            store=store,
            graph=project / "graphify-out/graph.json",
            host="claude",
        )
    finally:
        active[0] = False

    assert _manifest(project) == before
    assert report["sections"][4]["evidence"]["doctor_advisories"]["counts_by_code"] == "UNKNOWN"
    assert report["sections"][4]["evidence"]["doctor_advisories"]["status"] == "UNKNOWN"
    assert report["sections"][5]["evidence"]["statistics"]["status"] == "UNKNOWN"
    assert report["overall"] == "warning"
    assert events == []


def test_missing_index_keeps_canonical_doctor_curation_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    doctor = report["sections"][4]["evidence"]["doctor_advisories"]
    assert doctor["status"] == "available"
    assert "binding-status" in doctor["skipped"]
    assert not (store / "index.db").exists()
    assert any(
        item["priority"] == "usage" and item["argv"][:2] == ["sidegraph-sync", "--json"]
        for item in report["recommendations"]
    )


def test_missing_index_still_reports_a_canonical_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    record = Decision(
        title="synthetic decision",
        kind=DecisionKind.ADR,
        status=DecisionStatus.ACCEPTED,
        context="private fixture context",
        choice="synthetic fixture choice",
        valid_from=datetime.now(UTC),
        provenance=Provenance(source="manual"),
    )
    (store / "decisions/synthetic.json").write_text(record.model_dump_json(), encoding="utf-8")

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    doctor = report["sections"][4]["evidence"]["doctor_advisories"]
    assert doctor["findings_by_code"]["dangling-record"] == 1
    assert doctor["skipped"]
    assert not (store / "index.db").exists()


def test_cold_index_status_is_preserved_in_stats_and_doctor_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    initialized = Store(store)
    initialized.close()

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    stats = report["sections"][5]["evidence"]["statistics"]
    assert stats["status"] == "available"
    assert stats["binding_statuses_computed"] is False
    assert "orphaned-records" in report["sections"][4]["evidence"]["doctor_advisories"]["skipped"]


def test_malformed_config_and_record_canary_do_not_reach_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    secret = "health-check-canary-do-not-print"
    (project / ".claude").mkdir()
    (project / ".claude/settings.json").write_text(f"{{broken {secret}", encoding="utf-8")
    (store / "decisions/corrupt.json").write_text(f"{{broken {secret}", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)

    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / ".mcp.json").write_text(
        '{"mcpServers":{"sidegraph":{"command":"hidden"}}}', encoding="utf-8"
    )
    (plugin / "hooks").mkdir()
    (plugin / "hooks/hooks.json").write_text(f"{{{secret}", encoding="utf-8")
    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json", plugin_root=plugin
    )

    serialized = json.dumps(report)
    assert secret not in serialized
    assert report["sections"][3]["status"] == "broken"
    assert report["sections"][3]["evidence"]["verification"]["status"] == "broken"
    wiring = report["sections"][0]["evidence"]["static_wiring"]
    assert wiring["status"] == "warning"
    assert wiring["files"][".mcp.json"]["server_names"] == ["sidegraph"]
    assert wiring["files"][".mcp.json"]["sidegraph_declared"] is True
    assert "hooks/hooks.json" in wiring["malformed_files"]


def test_claude_project_only_scope_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    (project / ".claude").mkdir()
    (project / ".claude/settings.json").write_text(
        '{"enabledPlugins":{"sidegraph@sidegraph":true}}', encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)
    monkeypatch.setenv("SIDEGRAPH_HOST", "claude")

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json", host="claude"
    )

    reach = report["sections"][0]["evidence"]["claude_reach"]
    assert reach["status"] == "available"
    assert reach["project_only"] is True


def test_nested_claude_off_scope_and_graph_refresh_guard_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    (project / ".claude").mkdir()
    (project / ".claude/settings.json").write_text(
        '{"enabledPlugins":{"sidegraph@sidegraph":true}}', encoding="utf-8"
    )
    nested = project / "packages/nested"
    (nested / ".claude").mkdir(parents=True)
    (nested / ".claude/settings.json").write_text(
        '{"enabledPlugins":{"sidegraph@sidegraph":false}}', encoding="utf-8"
    )
    (nested / "README.md").write_text("nested project fixture\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)
    plugin = tmp_path / "plugin"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "hooks/hooks.json").write_text(
        '{"hooks":{"SessionStart":[{"command":"GRAPHIFY_NO_AUTO_REFRESH=1"}]}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("SIDEGRAPH_HOST", "claude")

    report = _collector().collect(
        project=project,
        store=store,
        graph=project / "graphify-out/graph.json",
        plugin_root=plugin,
        host="claude",
    )

    assert report["sections"][0]["evidence"]["claude_reach"]["nested_off"] == 1
    assert report["sections"][2]["evidence"]["refresh_hook_guard"] == {"status": "declared"}
    assert report["sections"][5]["evidence"]["canonical_counts"]["entities"] == 0
    activation_advice = [
        item for item in report["recommendations"] if item["priority"] == "activation"
    ]
    assert activation_advice
    assert activation_advice[0]["argv"] == [
        "sidegraph-doctor",
        "--json",
        "--db",
        str(store),
        "--graph",
        str(project / "graphify-out/graph.json"),
    ]
    assert activation_advice[0]["scope"] == (
        f"project={project}; launch={project}; settings=.claude/settings.json"
    )


def test_subprocess_invocation_preserves_project_and_git_index_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    before = _manifest(project)
    env = os.environ.copy()
    env.update(
        {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "home/.claude")}
    )
    env["PATH"] = _test_path()
    env["SIDEGRAPH_HOST"] = "unknown"
    for name in (
        "SIDEGRAPH_DIR",
        "SIDEGRAPH_DB",
        "SIDEGRAPH_GRAPH",
        "PLUGIN_ROOT",
        "CLAUDE_PLUGIN_ROOT",
    ):
        env.pop(name, None)

    result = subprocess.run(
        [sys.executable, "-B", str(_COLLECTOR), "--project", str(project), "--store", str(store)],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    report = json.loads(result.stdout)
    assert len(report["sections"]) == 6
    assert report["preservation"]["status"] == "verified"
    assert _manifest(project) == before


def test_plugin_version_mismatch_is_reported_without_restart_advice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    plugin = tmp_path / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin/plugin.json").write_text(
        '{"name":"sidegraph","version":"99.0.0"}', encoding="utf-8"
    )

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json", plugin_root=plugin
    )

    versions = report["sections"][1]
    assert versions["status"] == "warning"
    assert versions["evidence"]["collector_manifest_match"] is False
    assert all("restart" not in item["action"].lower() for item in report["recommendations"])
    assert any("metadata" in item["action"].lower() for item in report["recommendations"])


def test_missing_graph_is_a_warning_with_all_sections_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)

    report = _collector().collect(
        project=project,
        store=store,
        graph=project / "graphify-out/missing.json",
    )

    assert report["sections"][2]["status"] == "warning"
    assert report["sections"][2]["evidence"]["status"] == "UNKNOWN"
    assert len(report["sections"]) == 6


def test_stale_graph_is_reported_without_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    subprocess.run(
        ["git", "rm", "--cached", "-qr", "graphify-out"],
        cwd=project,
        check=True,
        capture_output=True,
    )
    (project / ".gitignore").write_text("graphify-out/\n", encoding="utf-8")
    (project / "tracked.py").write_text("value = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)
    git_identity = ["-c", "user.name=Health Check Fixture", "-c", "user.email=fixture@example.test"]
    subprocess.run(["git", *git_identity, "commit", "-qm", "initial"], cwd=project, check=True)
    built_at = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project, check=True, capture_output=True, text=True
    ).stdout.strip()
    graph = project / "graphify-out/graph.json"
    graph.write_text(
        json.dumps(
            {
                "graph": {"graphify_version": "0.9.90"},
                "built_at_commit": built_at,
                "nodes": [
                    {
                        "id": "tracked-function",
                        "label": "tracked_function",
                        "norm_label": "tracked_function",
                        "file_type": "code",
                        "source_file": "tracked.py",
                        "source_location": "L1",
                        "community": 1,
                    }
                ],
                "links": [],
            }
        ),
        encoding="utf-8",
    )
    (project / "tracked.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.py"], cwd=project, check=True, capture_output=True)
    subprocess.run(
        ["git", *git_identity, "commit", "-qm", "change source"], cwd=project, check=True
    )

    source = project / "tracked.py"
    graph_mtime_ns = graph.stat().st_mtime_ns
    # The reader treats equality as fresh; stale evidence requires a strictly later source mtime.
    os.utime(source, ns=(graph_mtime_ns, graph_mtime_ns))
    reader = _collector()._imports()["GraphifyReader"](str(graph))
    equal_mtime = reader.freshness(root=project)
    assert equal_mtime.state == "fresh"
    assert equal_mtime.changed == 0

    later_mtime_ns = graph_mtime_ns + 1_000_000_000
    os.utime(source, ns=(later_mtime_ns, later_mtime_ns))

    report = _collector().collect(project=project, store=store, graph=graph)

    assert report["sections"][2]["status"] == "warning"
    assert report["sections"][2]["evidence"]["freshness"]["state"] == "stale"
    assert any(item["argv"] == ["graphify", "update", "."] for item in report["recommendations"])


def test_dirty_worktree_and_stale_stats_preserve_git_index_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    initialized = Store(store)
    initialized.close()
    tracked = project / "tracked.txt"
    tracked.write_text("staged content\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=project, check=True, capture_output=True)
    tracked.write_text("dirty content\n", encoding="utf-8")
    record = Decision(
        title="synthetic dirty-index decision",
        kind=DecisionKind.ADR,
        status=DecisionStatus.ACCEPTED,
        context="private fixture context",
        choice="synthetic fixture choice",
        valid_from=datetime.now(UTC),
        provenance=Provenance(source="manual"),
    )
    (store / "decisions/dirty-index.json").write_text(record.model_dump_json(), encoding="utf-8")
    before = _manifest(project)

    report = _collector().collect(
        project=project,
        store=store,
        graph=project / "graphify-out/graph.json",
    )

    after = _manifest(project)
    assert after == before
    assert report["sections"][3]["evidence"]["git"]["dirty"] is True
    assert report["sections"][5]["evidence"]["statistics"]["index_stale"] is True
    assert report["preservation"]["status"] == "verified"
    assert any(
        item["priority"] == "usage" and item["argv"][:2] == ["sidegraph-sync", "--json"]
        for item in report["recommendations"]
    )


def test_unsupported_path_cli_is_unknown_not_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector = _collector()
    modules = collector._imports()
    monkeypatch.setattr(modules["hooks"], "_path_install", lambda: None)
    monkeypatch.setattr(
        collector.shutil, "which", lambda _name, path=None: str(tmp_path / "sidegraph-mcp")
    )

    result = collector._path_install_metadata(modules["hooks"])

    assert result["status"] == "UNKNOWN"
    monkeypatch.setattr(collector.shutil, "which", lambda _name, path=None: None)
    assert collector._path_install_metadata(modules["hooks"]) == {
        "status": "absent",
        "optional": True,
    }


def test_bundled_mcp_config_reports_nested_sidegraph_declaration() -> None:
    wiring = _collector()._wiring_declarations(_ROOT / "plugin/sidegraph")

    assert wiring["status"] == "available"
    assert wiring["files"][".mcp.json"]["server_names"] == ["sidegraph"]
    assert wiring["files"][".mcp.json"]["sidegraph_declared"] is True


def test_explicit_host_and_structured_scoped_recommendations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    custom_store = tmp_path / "store ;$(echo not-a-command)"
    store.rename(custom_store)
    plugin = tmp_path / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin/plugin.json").write_text(
        '{"name":"sidegraph","version":"99.0.0"}', encoding="utf-8"
    )
    monkeypatch.delenv("SIDEGRAPH_HOST", raising=False)

    report = _collector().collect(
        project=project,
        store=custom_store,
        graph=project / "graphify-out/graph.json",
        plugin_root=plugin,
        host="claude",
    )

    assert report["sections"][0]["evidence"]["host"] == "claude"
    recommendations = report["recommendations"]
    assert recommendations
    assert all({"argv", "cwd", "env", "scope", "reason"} <= item.keys() for item in recommendations)
    assert all("command" not in item for item in recommendations)
    assert any(str(custom_store) in item["argv"] for item in recommendations)
    assert len({(tuple(item["argv"]), item["scope"]) for item in recommendations}) == len(
        recommendations
    )


def test_verify_and_git_unknown_are_warnings_not_false_ok_or_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    collector = _collector()
    modules = collector._imports()

    def failed_verify(_store: Path) -> list[object]:
        raise OSError("synthetic verify failure")

    monkeypatch.setattr(modules["verify"], "verify_snapshot", failed_verify)
    original_git = collector._git

    def missing_status(args: list[str], cwd: Path, run_git: object) -> str | None:
        if args == ["status", "--porcelain"]:
            return None
        return original_git(args, cwd, run_git)

    monkeypatch.setattr(collector, "_git", missing_status)
    report = collector.collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    integrity = report["sections"][3]
    assert integrity["status"] == "warning"
    assert integrity["evidence"]["verification"]["status"] == "UNKNOWN"
    assert integrity["evidence"]["git"]["dirty"] == "UNKNOWN"


def test_inventory_reports_invalid_pending_ulid_as_unknown_age() -> None:
    class FakeDoctor:
        _ulid_datetime = staticmethod(_collector()._imports()["doctor"]._ulid_datetime)

        @staticmethod
        def _iter_records(_store: Path, directory: str) -> list[tuple[Path, dict[str, str]]]:
            if directory == "decisions":
                return [(Path("record.json"), {"id": "not-a-ulid", "status": "proposed"})]
            return []

        @staticmethod
        def _check_archive_dir(_path: Path) -> SimpleNamespace:
            return SimpleNamespace(decisions=[], domains=[])

    inventory = _collector()._inventory(Path("/synthetic/store"), FakeDoctor)

    assert inventory["proposed_count"] == 1
    assert inventory["oldest_pending_age_days"] == "UNKNOWN"
    assert inventory["pending_age_unknown_count"] == 1
    assert "pending_age_unparseable_id" in inventory["unknown_reasons"]


def test_failed_inventory_reader_withholds_partial_pending_totals_and_keeps_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    initialized = Store(store)
    initialized.set_meta("volatile_stale", "0")
    initialized.close()
    collector = _collector()
    doctor = collector._imports()["doctor"]
    original_iter_records = doctor._iter_records

    def fail_decisions(store_path: Path, directory: str):
        if directory == "decisions":
            raise OSError("synthetic decisions read failure")
        return original_iter_records(store_path, directory)

    monkeypatch.setattr(doctor, "_iter_records", fail_decisions)

    report = collector.collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    assert len(report["sections"]) == 6
    inventory = report["sections"][5]
    assert inventory["status"] == "warning"
    assert inventory["evidence"]["statistics"]["status"] == "available"
    assert inventory["evidence"]["proposed_count"] == "UNKNOWN"
    assert inventory["evidence"]["oldest_pending_age_days"] == "UNKNOWN"
    assert inventory["evidence"]["pending_age_unknown_count"] == "UNKNOWN"
    assert "decisions_unreadable" in inventory["evidence"]["unknown_reasons"]


def test_unexpected_inventory_exception_preserves_other_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    collector = _collector()

    def fail_inventory(_store: Path, _doctor: object) -> dict[str, object]:
        raise RuntimeError("synthetic inventory implementation failure")

    monkeypatch.setattr(collector, "_inventory", fail_inventory)

    report = collector.collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    assert len(report["sections"]) == 6
    assert report["sections"][5]["status"] == "warning"
    assert report["sections"][5]["evidence"]["unknown_reasons"] == ["inventory_read_failed"]


def test_symlink_fingerprint_tracks_referent_changes(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("first", encoding="utf-8")
    link = tmp_path / "settings.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"file symlink unavailable: {type(exc).__name__}")
    collector = _collector()

    before, before_errors = collector._fingerprint([("settings", link)])
    target.write_text("second", encoding="utf-8")
    after, after_errors = collector._fingerprint([("settings", link)])

    assert before_errors == after_errors == []
    assert before["settings"] != after["settings"]


def test_recursive_protected_directory_fingerprint_tracks_symlink_referent(
    tmp_path: Path,
) -> None:
    protected_dir = tmp_path / "store"
    protected_dir.mkdir()
    target = tmp_path / "record.json"
    target.write_text('{"value":"before"}', encoding="utf-8")
    try:
        (protected_dir / "linked-record.json").symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"file symlink unavailable: {type(exc).__name__}")
    collector = _collector()

    before, before_errors = collector._fingerprint([("store", protected_dir)])
    target.write_text('{"value":"after"}', encoding="utf-8")
    after, after_errors = collector._fingerprint([("store", protected_dir)])

    assert before_errors == after_errors == []
    assert before != after


def test_candidate_settings_directories_do_not_escape_selected_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    collector = _collector()
    modules = collector._imports()

    candidates, complete = collector._candidate_settings_dirs(
        project,
        project,
        None,
        modules["run_git"],
        modules["claude_settings"],
    )

    assert complete is True
    assert candidates == [project]


def test_git_root_and_default_store_preserve_trailing_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("Windows does not preserve trailing spaces in path names")
    project, _store = _sandbox(tmp_path, monkeypatch)
    spaced_project = tmp_path / "project "
    project.rename(spaced_project)
    (tmp_path / "project").mkdir()
    collector = _collector()
    modules = collector._imports()
    assert collector._git_root(spaced_project, modules["run_git"]) == spaced_project

    resolved_roots: list[str] = []
    resolve_store_path = modules["resolve_store_path"]

    def capture_default_store(store: str | None = None, *, root: str, warn_on_create: bool):
        resolved_roots.append(root)
        return resolve_store_path(store, root=root, warn_on_create=warn_on_create)

    modules["resolve_store_path"] = capture_default_store
    monkeypatch.setattr(collector, "_imports", lambda: modules)
    report = collector.collect(project=spaced_project, host="unknown")

    assert resolved_roots == [str(spaced_project)]
    assert any(item["cwd"] == str(spaced_project) for item in report["recommendations"])
    assert (
        collector._git_index(spaced_project, spaced_project, modules["run_git"])
        == spaced_project / ".git/index"
    )

    external_git_index = tmp_path / "external git dir " / "index"

    def git_path(args: list[str], _cwd: Path, _run_git: object) -> str | None:
        if args == ["rev-parse", "--git-path", "index"]:
            return f"{external_git_index}\n"
        return None

    monkeypatch.setattr(collector, "_git", git_path)
    assert collector._git_index(spaced_project, None, modules["run_git"]) == external_git_index

    def empty_git_path(_args: list[str], _cwd: Path, _run_git: object) -> str:
        return "\n"

    monkeypatch.setattr(collector, "_git", empty_git_path)
    assert collector._git_index(spaced_project, None, modules["run_git"]) is None

    monkeypatch.setattr(collector, "_git", lambda *_args: None)
    assert collector._git_index(spaced_project, None, modules["run_git"]) is None


def test_cached_git_listing_preserves_leading_and_trailing_path_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    collector = _collector()
    modules = collector._imports()

    def listing(args: list[str], _cwd: Path, _run_git: object) -> str | None:
        return (
            " leading and trailing /file.txt\0" if args == ["ls-files", "--cached", "-z"] else None
        )

    monkeypatch.setattr(collector, "_git", listing)
    candidates, complete = collector._candidate_settings_dirs(
        root, root, root, modules["run_git"], modules["claude_settings"]
    )

    assert complete is True
    assert root / " leading and trailing " in candidates


def test_failed_settings_directory_discovery_withholds_verified_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    collector = _collector()
    original_git = collector._git

    def fail_settings_listing(args: list[str], cwd: Path, run_git: object) -> str | None:
        if args == ["ls-files", "--cached", "-z"]:
            return None
        return original_git(args, cwd, run_git)

    monkeypatch.setattr(collector, "_git", fail_settings_listing)

    report = collector.collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    assert report["preservation"]["status"] == "unstable_or_unverified"
    assert report["preservation"]["unreadable_input_count"] >= 1
    assert report["preservation"]["unverified_reasons"] == [
        "claude_settings_directory_listing_unavailable"
    ]


def test_nested_settings_change_during_collection_invalidates_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    (project / ".claude").mkdir()
    (project / ".claude/settings.json").write_text(
        '{"enabledPlugins":{"sidegraph@sidegraph":true}}', encoding="utf-8"
    )
    nested_settings = project / "packages/nested/.claude/settings.json"
    nested_settings.parent.mkdir(parents=True)
    nested_settings.write_text('{"enabledPlugins":{"sidegraph@sidegraph":true}}', encoding="utf-8")
    (project / "packages/nested/tracked.py").write_text("# tracked candidate\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True, capture_output=True)
    collector = _collector()
    original_fingerprint = collector._fingerprint
    calls = [0]
    snapshots: list[dict[str, str]] = []
    mutated = False

    def mutate_after_before_snapshot(
        paths: list[tuple[str, Path]],
    ) -> tuple[dict[str, str], list[str]]:
        nonlocal mutated
        result = original_fingerprint(paths)
        if any(label in {"store", "graph", "git-index"} for label, _path in paths):
            snapshots.append(result[0])
            calls[0] += 1
        if not mutated and any(label == "store" for label, _path in paths):
            mutated = True
            nested_settings.write_text(
                '{"enabledPlugins":{"sidegraph@sidegraph":false}}', encoding="utf-8"
            )
        return result

    monkeypatch.setattr(collector, "_fingerprint", mutate_after_before_snapshot)

    report = collector.collect(
        project=project,
        store=store,
        graph=project / "graphify-out/graph.json",
        host="claude",
    )

    assert calls[0] >= 2
    nested_settings_label = f"claude-settings-{nested_settings.parent.parent}-settings.json"
    assert nested_settings_label in snapshots[0]
    assert snapshots[0] != snapshots[1]
    assert report["preservation"]["status"] == "unstable_or_unverified"
    assert report["preservation"]["changed_input_count"] >= 1


def test_graph_location_mismatch_gets_inspection_advice_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    foreign = tmp_path / "foreign"
    graph = foreign / "graphify-out/graph.json"
    graph.parent.mkdir(parents=True)
    graph.write_text(
        '{"graph":{"graphify_version":"0.9.90"},"built_at_commit":"unknown","nodes":[],"links":[]}',
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=foreign, check=True, capture_output=True)

    report = _collector().collect(project=project, store=store, graph=graph)

    evidence = report["sections"][2]["evidence"]
    assert evidence["location_root_match"] is False
    assert evidence["freshness_root"] == str(project)
    assert report["sections"][2]["status"] == "warning"
    advice = [item for item in report["recommendations"] if item["priority"] == "freshness"]
    assert advice and advice[0]["argv"] == [
        "sidegraph-doctor",
        "--json",
        "--db",
        str(store),
        "--graph",
        str(graph),
    ]


def test_healthy_fresh_graph_and_computed_index_need_no_graph_advice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    subprocess.run(
        ["git", "config", "--local", "sidegraph.graphRefresh", "false"], cwd=project, check=True
    )
    identity = ["-c", "user.name=Health Check Fixture", "-c", "user.email=fixture@example.test"]
    subprocess.run(["git", *identity, "commit", "-qm", "healthy baseline"], cwd=project, check=True)
    built_at = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project, check=True, capture_output=True, text=True
    ).stdout.strip()
    graph = project / "graphify-out/graph.json"
    graph.write_text(
        json.dumps(
            {
                "graph": {"graphify_version": "0.9.90"},
                "built_at_commit": built_at,
                "nodes": [],
                "links": [],
            }
        ),
        encoding="utf-8",
    )
    # The X.Y.Z release of the running version: a pre-release such as 0.24.1rc1 gives 0.24.1.
    running_release = re.match(r"\d+\.\d+\.\d+", _collector()._imports()["__version__"])[0]
    (store / "format").write_text(
        f"sidegraph-store 1.0.0\nrequires-sidegraph >= {running_release}\n",
        encoding="utf-8",
    )
    initialized = Store(store)
    initialized.set_meta("volatile_stale", "0")
    initialized.close()
    collector = _collector()
    modules = collector._imports()
    package_version = modules["__version__"]
    graphify_package = modules["GRAPHIFY_PACKAGE"]
    plugin = tmp_path / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "sidegraph", "version": package_version}), encoding="utf-8"
    )
    (plugin / ".mcp.json").write_text('{"mcpServers":{"sidegraph":{}}}', encoding="utf-8")
    (plugin / "hooks").mkdir()
    (plugin / "hooks/hooks.json").write_text(
        '{"hooks":{"SessionStart":[{"command":"GRAPHIFY_NO_AUTO_REFRESH=1"}]}}',
        encoding="utf-8",
    )
    original_version = collector.importlib.metadata.version

    def known_graphify_version(name: str) -> str:
        if name == graphify_package:
            return "0.9.90"
        return original_version(name)

    monkeypatch.setattr(collector.importlib.metadata, "version", known_graphify_version)

    report = collector.collect(project=project, store=store, graph=graph, plugin_root=plugin)

    assert report["sections"][2]["status"] == "OK"
    assert report["sections"][2]["evidence"]["freshness"]["state"] == "fresh"
    assert report["sections"][3]["status"] == "OK"
    assert report["sections"][4]["status"] == "OK", report["sections"][4]
    assert report["sections"][4]["evidence"]["doctor_advisories"]["skipped"] == []
    assert not any(item["priority"] == "freshness" for item in report["recommendations"])


def test_missing_store_subprocess_does_not_create_store_or_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    shutil.rmtree(store)
    before = _manifest(project)
    env = os.environ.copy()
    env.update(
        {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "home/.claude")}
    )
    env["PATH"] = _test_path()
    for name in (
        "SIDEGRAPH_DIR",
        "SIDEGRAPH_DB",
        "SIDEGRAPH_GRAPH",
        "PLUGIN_ROOT",
        "CLAUDE_PLUGIN_ROOT",
    ):
        env.pop(name, None)

    result = subprocess.run(
        [sys.executable, "-B", str(_COLLECTOR), "--project", str(project)],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    report = json.loads(result.stdout)
    assert report["preservation"]["status"] == "verified"
    assert not store.exists()
    assert _manifest(project) == before


def test_copied_skill_uses_existing_interpreter_without_provisioning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _store = _sandbox(tmp_path, monkeypatch)
    copied_skill = tmp_path / "copy/plugin/sidegraph/skills/health-check"
    shutil.copytree(_ROOT / "plugin/sidegraph/skills/health-check", copied_skill)
    before = _manifest(tmp_path)
    env = os.environ.copy()
    env.update(
        {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "home/.claude")}
    )
    env["PATH"] = _test_path()

    result = subprocess.run(
        [sys.executable, "-B", str(copied_skill / "scripts/collect.py"), "--project", str(project)],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    report = json.loads(result.stdout)
    runtime = report["sections"][1]["evidence"]["collector_runtime"]
    assert len(report["sections"]) == 6
    assert runtime["interpreter"] == str(Path(sys.executable).resolve())
    assert "sidegraph" in Path(runtime["package_file"]).parts
    assert runtime["source_root"] is None
    assert _manifest(tmp_path) == before


def test_skill_lists_all_sections_when_runtime_cannot_be_identified() -> None:
    skill = (_ROOT / "plugin/sidegraph/skills/health-check/SKILL.md").read_text()
    assert "no existing interpreter" in skill
    assert "nonzero" in skill and "PowerShell" in skill
    for title in (
        "Plugin and wiring",
        "CLI and runtime versions",
        "Graphify",
        "Store integrity",
        "Anchors and entities",
        "Inventory and usage",
    ):
        assert title in skill


def test_skill_and_docs_name_direct_existing_interpreter_and_manual_only_actions() -> None:
    skill = (_ROOT / "plugin/sidegraph/skills/health-check/SKILL.md").read_text()

    assert "-B" in skill
    assert "already-existing" in skill and "Python interpreter" in skill
    assert '--project "$LAUNCH_DIR"' in skill
    assert "six sections" in skill
    assert "Do not execute them during this health check" in " ".join(skill.split())


def test_inventory_counts_the_ratify_queue_and_leaves_attached_facts_out() -> None:
    """SessionStart and ratify count decisions, standalone facts and domains; a fact that
    supports a proposed decision rides that decision's verdict. Red against counting every
    proposed record: it reported 3 where the queue holds 2."""
    from ulid import ULID

    decision, attached, standalone, accepted = (str(ULID()) for _ in range(4))

    class FakeDoctor:
        _ulid_datetime = staticmethod(_collector()._imports()["doctor"]._ulid_datetime)

        @staticmethod
        def _iter_records(_store: Path, directory: str) -> list[tuple[Path, dict[str, object]]]:
            if directory == "decisions":
                return [(Path("d.json"), {"id": decision, "status": "proposed"})]
            if directory == "facts":
                return [
                    (
                        Path("a.json"),
                        {"id": attached, "status": "proposed", "supports": [decision]},
                    ),
                    (Path("s.json"), {"id": standalone, "status": "proposed", "supports": []}),
                    (Path("x.json"), {"id": accepted, "status": "accepted", "supports": []}),
                ]
            return []

        @staticmethod
        def _check_archive_dir(_path: Path) -> SimpleNamespace:
            return SimpleNamespace(decisions=[], domains=[])

    inventory = _collector()._inventory(Path("/synthetic/store"), FakeDoctor)

    assert inventory["proposed_count"] == 2
    assert inventory["attached_facts_pending"] == 1


def test_delivery_summary_reports_hook_and_mcp_placements() -> None:
    """The usage section used to show only the legacy MCP-side activation, so a store whose
    hooks delivered 135 records read as "shows 0". It now carries the delivery counts."""
    collector = _collector()
    group = SimpleNamespace(occurrences=34, reported_placements=135, reported_anchor_links=135)
    quiet = SimpleNamespace(occurrences=0, reported_placements=0, reported_anchor_links=0)
    evidence = SimpleNamespace(available=True, recording_since="2026-10-26", hooks=group, mcp=quiet)

    summary = collector._delivery_summary(evidence)

    assert summary == {
        "available": True,
        "recording_since": "2026-10-26",
        "hooks": {"occurrences": 34, "placements": 135, "anchor_links": 135},
        "mcp": {"occurrences": 0, "placements": 0, "anchor_links": 0},
    }
    assert collector._delivery_summary(None) == {"available": False}
    assert collector._delivery_summary(SimpleNamespace(available=False)) == {"available": False}


def test_stats_summary_carries_the_delivery_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    initialized = Store(store)
    initialized.set_meta("volatile_stale", "0")
    initialized.close()

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    statistics = report["sections"][5]["evidence"]["statistics"]
    assert statistics["status"] == "available"
    # the real stats report, not a stand-in: its evidence group exists and the summary reads it
    delivery = statistics["delivery"]
    assert delivery["available"] is True
    assert set(delivery) == {"available", "recording_since", "hooks", "mcp"}
    assert delivery["hooks"] == {"occurrences": 0, "placements": 0, "anchor_links": 0}


def test_usage_carries_the_hook_run_log_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run log is the field data the journal-mode decision waits for; the health report is
    how it reaches us. Red against a collector that leaves it out."""
    from sidegraph.host import hook_log

    project, store = _sandbox(tmp_path, monkeypatch)
    Store(store).close()
    monkeypatch.setenv("SIDEGRAPH_TELEMETRY", "on")
    for outcome, elapsed, cause in (
        ("delivered", 40, None),
        ("lock", 520, None),
        ("empty", 30, "cap"),
    ):
        hook_log.record(store, "PreToolUse", outcome, elapsed, cause)
    hook_log.record(store, "SessionStart", "delivered", 300)

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    runs = report["sections"][5]["evidence"]["hook_runs"]
    assert runs["available"] is True and runs["runs"] == 4
    assert runs["first_ms"] <= runs["last_ms"]
    pretool = runs["hooks"]["PreToolUse"]
    assert (pretool["runs"], pretool["delivered"], pretool["lock"], pretool["empty"]) == (
        3,
        1,
        1,
        1,
    )
    assert pretool["p95_ms"] == 520
    assert runs["hooks"]["SessionStart"]["delivered"] == 1
    assert runs["empty_causes"] == {"PreToolUse": {"cap": 1}}


def test_a_store_with_no_hook_run_log_reports_zero_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    Store(store).close()

    report = _collector().collect(
        project=project, store=store, graph=project / "graphify-out/graph.json"
    )

    assert report["sections"][5]["evidence"]["hook_runs"] == {
        "available": True,
        "runs": 0,
        "hooks": {},
    }


def test_a_python_without_sidegraph_prints_a_fixed_hint_not_the_exception(
    tmp_path: Path,
) -> None:
    """The first run of the field report failed on a Python without the package and printed
    only "could not be collected". The error JSON now names the way out, with no exception
    text."""
    copied_skill = tmp_path / "copy/plugin/sidegraph/skills/health-check"
    shutil.copytree(_ROOT / "plugin/sidegraph/skills/health-check", copied_skill)

    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "-S",
            str(copied_skill / "scripts/collect.py"),
            "--project",
            str(tmp_path),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["error"] == "ImportError"
    assert payload["hint"].startswith("This Python has no Sidegraph")
    assert "sidegraph-mcp" in payload["hint"] and "SKILL.md" in payload["hint"]
    assert "ModuleNotFoundError" not in result.stdout and "No module" not in result.stdout


@pytest.mark.parametrize("failure", ["plain-import-error", "missing-submodule"])
def test_a_sidegraph_that_cannot_be_fully_loaded_is_not_called_absent(
    tmp_path: Path, failure: str
) -> None:
    """A Python that has an older Sidegraph (a session kept running across a plugin update) or
    lacks a dependency fails on a later import. It must not be told it has no Sidegraph: the hint
    would send the agent to the interpreter that just failed. Two real shapes: an empty package
    makes `from sidegraph import doctor` raise a plain ImportError, and an older release lacks a
    submodule (`sidegraph.adr_cli`), which raises ModuleNotFoundError with a dotted name. Red
    against the first version, which answered every ImportError with "has no Sidegraph", and the
    submodule case is red against a handler that tests only the exception type."""
    copied_skill = tmp_path / "copy/plugin/sidegraph/skills/health-check"
    shutil.copytree(_ROOT / "plugin/sidegraph/skills/health-check", copied_skill)
    stub = tmp_path / "stub"
    (stub / "sidegraph").mkdir(parents=True)
    (stub / "sidegraph/__init__.py").write_text('__version__ = "0.0.1"\n')
    if failure == "missing-submodule":
        (stub / "sidegraph/doctor.py").write_text("")
        (stub / "sidegraph/verify.py").write_text("")
    # a Windows interpreter needs SYSTEMROOT to start; nothing else of the environment is passed
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT")}
    env["PYTHONPATH"] = str(stub)

    result = subprocess.run(
        [sys.executable, "-B", "-S", str(copied_skill / "scripts/collect.py"), "--project", "."],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["error"] == "ImportError"
    assert "has no Sidegraph" not in payload["hint"]
    assert "could not be loaded" in payload["hint"]
    assert "installed-plugin.md" in payload["hint"]
    assert "No module" not in result.stdout and "sidegraph.adr_cli" not in result.stdout


def test_skill_gives_a_recipe_for_an_installed_plugin_and_the_host_values() -> None:
    skill_dir = _ROOT / "plugin/sidegraph/skills/health-check"
    skill = " ".join((skill_dir / "SKILL.md").read_text().split())
    recipe = " ".join((skill_dir / "references/installed-plugin.md").read_text().split())
    # SKILL.md names no CLI (the public-twin gate reads `sidegraph-` plus a letter as one), so
    # the process recipe lives in the note it points at.
    assert "references/installed-plugin.md" in skill
    assert "sidegraph-mcp" in recipe and "working directory" in recipe
    # field review: the first word of a command line is not the interpreter when a directory name
    # holds a space; two sessions of different plugin versions are told apart by version; the
    # PowerShell listing needs the CommandLine column
    assert 'never "the first word"' in recipe
    assert "importlib.metadata" in recipe and "plugin.json" in recipe
    assert "Select-Object ProcessId,ParentProcessId,CommandLine" in recipe
    assert "same interpreter" not in recipe.replace("give the same interpreter", "")
    # a project's own `.venv` is not a Sidegraph environment; PowerShell needs the call operator
    assert "source checkout itself" in skill
    assert "call operator" in skill
    # the one retry after the no-Sidegraph hint, and the stop rule that must not contradict it
    assert "follow the installed-plugin note once" in skill
    assert "after the one retry above where it applies" in skill
    assert "`claude`, `codex` or `unknown`" in skill
    # the spec's rules stay: no launcher that can provision, no guessing
    assert "Do not use `uv`, `uvx`" in skill


def test_skill_points_at_an_existing_without_the_mcp_note() -> None:
    skill_dir = _ROOT / "plugin/sidegraph/skills/health-check"
    skill = " ".join((skill_dir / "SKILL.md").read_text().split())
    note = skill_dir / "references/without-the-mcp.md"
    # SKILL.md names no CLI (the public-twin gate reads `sidegraph-` plus a letter as one), so the
    # command line recipe lives in the note it points at.
    assert "references/without-the-mcp.md" in skill
    assert note.is_file()
    text = " ".join(note.read_text().split())
    assert "sidegraph-export-adr --json" in text and "sidegraph-doctor" in text


def test_collect_does_not_run_a_command_planted_in_git_directory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The collector starts git through the guarded launcher: a directory that holds the files
    of a git directory but no ``.git`` entry is never handed to git."""
    project, _store = _sandbox(tmp_path, monkeypatch)
    command, marker = plant_marker(tmp_path)
    planted = project / "planted"
    (planted / ".sidegraph").mkdir(parents=True)
    plant_git_dir(planted, command)
    config = planted / "config"
    config.write_text(
        config.read_text(encoding="utf-8").replace("worktree = ..", "worktree = ."),
        encoding="utf-8",
    )
    assert trap_is_armed(planted, marker), "control: plain git runs the planted command here"

    report = _collector().collect(project=planted)

    assert not marker.exists()
    assert report["overall"] in {"OK", "warning", "broken"}
    assert [section["name"] for section in report["sections"]][0] == "plugin_and_wiring"


_WATCHED: list[Path] = []
_TOUCHED: list[str] = []


def _record_touch(event: str, args: tuple[object, ...]) -> None:
    """Audit hook (it cannot be removed, so it is inert while ``_WATCHED`` is empty): note every
    open, listing and database connection below a watched directory."""
    if not _WATCHED or event not in {"open", "os.listdir", "os.scandir", "sqlite3.connect"}:
        return
    target = args[0]
    if not isinstance(target, (str, bytes, os.PathLike)) or isinstance(target, int):
        return
    try:
        resolved = Path(os.fsdecode(target)).resolve()
    except (OSError, ValueError):
        return
    for watched in _WATCHED:
        if resolved.is_relative_to(watched):
            _TOUCHED.append(f"{event}:{resolved.relative_to(watched).as_posix()}")


sys.addaudithook(_record_touch)


def _add_record(store: Path) -> str:
    with Store(store) as handle:
        record = handle.add_decision(
            Decision(
                title="Linked store record",
                kind=DecisionKind.GOTCHA,
                status=DecisionStatus.ACCEPTED,
                context="linked context",
                choice="linked choice",
                valid_from=datetime.now(UTC),
                provenance=Provenance(source="manual"),
            )
        )
    return record.id


def _link_store(project: Path, store: Path, target: Path) -> None:
    shutil.rmtree(store)
    store.symlink_to(os.path.relpath(target, project), target_is_directory=True)


def test_collect_does_not_read_a_store_that_leaves_the_repository_through_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    external = tmp_path / "external" / ".sidegraph"
    record_id = _add_record(external)
    _link_store(project, store, external)
    _WATCHED[:] = [external.resolve()]
    _TOUCHED.clear()
    try:
        report = _collector().collect(project=project)
    finally:
        _WATCHED.clear()

    assert _TOUCHED == []
    assert record_id not in json.dumps(report)
    integrity = next(s for s in report["sections"] if s["name"] == "store_integrity")
    assert integrity["status"] == "warning"
    assert integrity["evidence"]["verification"]["status"] == "UNKNOWN"
    reason = integrity["evidence"]["index"]["reason"]
    assert "leaves its repository through a link" in reason and str(external.resolve()) in reason
    inventory = next(s for s in report["sections"] if s["name"] == "inventory_and_usage")
    assert inventory["evidence"]["canonical_counts"] == "UNKNOWN"
    assert inventory["evidence"]["hook_runs"]["available"] is False
    assert report["overall"] == "warning"


def test_collect_does_not_read_a_graph_that_lies_inside_a_refused_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The graph named through the refused link is the store's own file: it is neither
    fingerprinted nor opened, and the graph section states the refusal."""
    project, store = _sandbox(tmp_path, monkeypatch)
    external = tmp_path / "external" / ".sidegraph"
    _add_record(external)
    shutil.copy(project / "graphify-out/graph.json", external / "graph.json")
    _link_store(project, store, external)
    _WATCHED[:] = [external.resolve()]
    _TOUCHED.clear()
    try:
        report = _collector().collect(project=project, graph=project / ".sidegraph" / "graph.json")
    finally:
        _WATCHED.clear()

    assert _TOUCHED == []
    graphify = next(s for s in report["sections"] if s["name"] == "graphify")
    assert graphify["status"] == "warning"
    assert graphify["evidence"]["status"] == "UNKNOWN"
    assert "leaves its repository through a link" in graphify["evidence"]["reason"]


def test_collect_reads_a_graph_outside_a_refused_store_as_usual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    external = tmp_path / "external" / ".sidegraph"
    _add_record(external)
    _link_store(project, store, external)

    report = _collector().collect(project=project, graph=project / "graphify-out/graph.json")

    graphify = next(s for s in report["sections"] if s["name"] == "graphify")
    assert graphify["evidence"]["status"] == "available"
    assert "link" not in str(graphify["evidence"])


def test_collect_still_reads_a_store_link_that_stays_inside_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, store = _sandbox(tmp_path, monkeypatch)
    inside = project / "stores" / "real"
    _add_record(inside)
    _link_store(project, store, inside)

    report = _collector().collect(project=project)

    inventory = next(s for s in report["sections"] if s["name"] == "inventory_and_usage")
    assert inventory["evidence"]["canonical_counts"]["decisions"] == 1
    integrity = next(s for s in report["sections"] if s["name"] == "store_integrity")
    assert "link" not in str(integrity["evidence"]["index"]["reason"])


_CODEX_EVENTS = ("session_start", "stop", "subagent_start")
_CODEX_ITEMS = (*_CODEX_EVENTS, "session_briefing")
_CODEX_LIMITATION = (
    "A Codex trust entry goes stale when a hook command changes; Codex then lists the hook as "
    "modified and skips it. The published plugin's commands name the Sidegraph version, so every "
    "update changes them. This check cannot tell a current entry from a stale one: after an "
    "update or a wiring change, open /hooks once."
)


@pytest.fixture
def codex_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project, store = _sandbox(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    plugin = tmp_path / "plugins/cache/sidegraph/sidegraph/0.0.0"
    shutil.copytree(_ROOT / "plugin/sidegraph", plugin)
    collector = _collector()

    def report(**overrides):
        return collector.collect(
            **{
                "project": project,
                "store": store,
                "plugin_root": plugin,
                "host": "codex",
                **overrides,
            }
        )

    return collector, report, project, plugin


def _trust_toml(*keys: str) -> str:
    return "".join(f'[hooks.state."{key}"]\ntrusted_hash = "synthetic-hash"\n' for key in keys)


def _state_key(event: str, *, marketplace: str = "sidegraph", slot: str = "0:0") -> str:
    return f"sidegraph@{marketplace}:codex/hooks.json:{event}:{slot}"


def _codex_recommendations(report: dict) -> list[dict]:
    return [
        item
        for item in report["recommendations"]
        if item["action"].startswith("In Codex, open /hooks")
    ]


def test_codex_trust_reports_missing_events_and_manual_action(tmp_path, codex_wiring):
    _, collect, _, _ = codex_wiring
    config = tmp_path / "config.toml"
    config.write_text(
        _trust_toml(
            _state_key("session_start"), _state_key("session_start", slot="0:1"), _state_key("stop")
        ),
        encoding="utf-8",
    )
    report = collect()
    section = report["sections"][0]
    assert section["evidence"]["host_trust"]["items"] == {
        "session_start": "present",
        "session_briefing": "present",
        "stop": "present",
        "subagent_start": "missing",
    }
    assert _CODEX_LIMITATION in section["limitations"]
    (rec,) = _codex_recommendations(report)
    assert rec["action"] == "In Codex, open /hooks and trust Sidegraph's hooks: subagent_start."
    assert (
        rec["reason"]
        == "Codex records no trust for these Sidegraph hooks, so it does not run them."
    )
    assert rec["scope"] == f"codex_config={config}" and rec["argv"] == []


def test_codex_trust_reports_present_without_manual_action(tmp_path, codex_wiring):
    _, collect, _, _ = codex_wiring
    (tmp_path / "config.toml").write_text(
        _trust_toml(*map(_state_key, _CODEX_EVENTS), _state_key("session_start", slot="0:1")),
        encoding="utf-8",
    )
    report = collect()
    section = report["sections"][0]
    assert section["evidence"]["host_trust"]["items"] == dict.fromkeys(_CODEX_ITEMS, "present")
    assert _CODEX_LIMITATION in section["limitations"]
    assert _codex_recommendations(report) == []


def test_codex_trust_reports_partial_session_start_approval_as_advisory(tmp_path, codex_wiring):
    _, collect, _, _ = codex_wiring
    config = tmp_path / "config.toml"
    standing = _trust_toml(*map(_state_key, _CODEX_EVENTS))
    config.write_text(standing, encoding="utf-8")

    report = collect()
    assert report["sections"][0]["evidence"]["host_trust"]["items"] == {
        "session_start": "present",
        "session_briefing": "missing",
        "stop": "present",
        "subagent_start": "present",
    }
    (rec,) = _codex_recommendations(report)
    assert rec["priority"] == "advisory" and rec["argv"] == []
    assert "/hooks" in rec["action"] and "optional SessionStart briefing handler" in rec["action"]

    config.write_text(
        standing + _trust_toml(_state_key("session_start", slot="0:1")), encoding="utf-8"
    )
    report = collect()
    assert report["sections"][0]["evidence"]["host_trust"]["items"] == dict.fromkeys(
        _CODEX_ITEMS, "present"
    )
    assert _codex_recommendations(report) == []


@pytest.mark.parametrize("config", [None, "broken = ["], ids=["missing", "malformed"])
def test_unavailable_codex_config_is_unknown(tmp_path, codex_wiring, config):
    _, collect, _, _ = codex_wiring
    if config is not None:
        (tmp_path / "config.toml").write_text(config, encoding="utf-8")
    report = collect()
    assert len(report["sections"]) == 6
    section = report["sections"][0]
    trust = section["evidence"]["host_trust"]
    assert trust["status"] == "UNKNOWN" and trust["reason"]
    assert trust["items"] == dict.fromkeys(_CODEX_ITEMS, "UNKNOWN")
    assert _CODEX_LIMITATION in section["limitations"]
    assert _codex_recommendations(report) == []


@pytest.mark.parametrize("manifest", ["hooks.json", "hooks.public.json"])
def test_project_local_codex_wiring_is_unknown(tmp_path, codex_wiring, manifest):
    _, collect, project, plugin = codex_wiring
    (tmp_path / "config.toml").write_text(
        _trust_toml(*map(_state_key, _CODEX_EVENTS)), encoding="utf-8"
    )
    (project / ".codex").mkdir()
    source = plugin / "codex" / manifest
    if not source.exists():  # the public tree ships the twin as hooks.json
        source = plugin / "codex" / "hooks.json"
    shutil.copyfile(source, project / ".codex/hooks.json")
    report = collect()
    trust = report["sections"][0]["evidence"]["host_trust"]
    assert trust["status"] == "UNKNOWN" and "project" in trust["reason"]
    assert trust["items"] == dict.fromkeys(_CODEX_ITEMS, "UNKNOWN")
    assert _codex_recommendations(report) == []


@pytest.mark.parametrize("host", ["claude", "unknown"])
def test_codex_trust_reader_is_not_called_for_other_hosts(codex_wiring, monkeypatch, host):
    """Green on base. Fails if the reader is called even without a Codex host."""
    collector, collect, _, _ = codex_wiring

    def unexpected(*args):
        raise AssertionError("read Codex trust outside the Codex host")

    monkeypatch.setattr(collector, "_codex_trust", unexpected, raising=False)
    report = collect(host=host)
    assert "host_trust" not in report["sections"][0]["evidence"]


def test_codex_trust_does_not_report_config_values(tmp_path, codex_wiring):
    """Green on base. Guards disclosure of real config values in the new report."""
    _, collect, _, _ = codex_wiring
    canary = "health-check-private-value-canary"
    (tmp_path / "config.toml").write_text(
        _trust_toml(_state_key("stop")) + f'[mcp_servers.x.env]\nTOKEN = "{canary}"\n',
        encoding="utf-8",
    )
    report = json.dumps(collect())
    assert canary not in report and "synthetic-hash" not in report


def test_health_check_skill_documents_codex_and_muse_trust():
    skill = " ".join((_COLLECTOR.parents[1] / "SKILL.md").read_text().split())
    assert "reads `$CODEX_HOME/config.toml` for hook trust" in skill
    assert "render `host_trust`" in skill
    assert "muse plugins inspect sidegraph" in skill
    assert "`review_needed` needs `muse plugins approve sidegraph`" in skill


def test_codex_trust_checks_marketplace_and_slot_and_refuses_unknown_origin(tmp_path, codex_wiring):
    _, collect, _, plugin = codex_wiring
    (tmp_path / "config.toml").write_text(
        _trust_toml(
            _state_key("session_start"),
            _state_key("session_start", slot="0:1"),
            _state_key("subagent_start"),
            _state_key("stop", marketplace="former"),
            _state_key("stop", slot="1:0"),
        ),
        encoding="utf-8",
    )
    trust = collect()["sections"][0]["evidence"]["host_trust"]
    assert trust["items"] == {
        "session_start": "present",
        "session_briefing": "present",
        "stop": "missing",
        "subagent_start": "present",
    }
    outside = tmp_path / "plain-plugin"
    shutil.copytree(plugin, outside)
    trust = collect(plugin_root=outside)["sections"][0]["evidence"]["host_trust"]
    assert trust["status"] == "UNKNOWN" and trust["reason"]
    assert trust["items"] == dict.fromkeys(_CODEX_ITEMS, "UNKNOWN")


def test_codex_trust_uses_declared_handler_positions(tmp_path, codex_wiring):
    _, collect, _, plugin = codex_wiring
    manifest = plugin / "codex/hooks.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    stop = raw["hooks"]["Stop"][0]["hooks"][0]
    raw["hooks"]["Stop"] = [{"hooks": []}, {"hooks": [stop, stop]}]
    manifest.write_text(json.dumps(raw) + "\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text(
        _trust_toml(_state_key("stop", slot="1:0"), _state_key("stop", slot="1:1")),
        encoding="utf-8",
    )
    trust = collect()["sections"][0]["evidence"]["host_trust"]
    assert trust["items"]["stop"] == "present"


@pytest.mark.parametrize("layout", ["directory-link", "file-link", "nonregular"])
def test_codex_project_hook_read_stays_inside_project(tmp_path, codex_wiring, monkeypatch, layout):
    collector, collect, project, _ = codex_wiring
    declaration = project / ".codex/hooks.json"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "hooks.json").write_text('{"hooks":{}}\n', encoding="utf-8")
    try:
        if layout == "directory-link":
            declaration.parent.symlink_to(outside, target_is_directory=True)
        else:
            declaration.parent.mkdir()
            if layout == "file-link":
                declaration.symlink_to(outside / "hooks.json")
            else:
                declaration.mkdir()
    except OSError:
        pytest.skip("cannot create the synthetic link on this filesystem")
    load_json = collector._load_json

    def reject_unsafe_read(path):
        assert path not in {declaration, outside / "hooks.json"}, "unsafe project hook read"
        return load_json(path)

    monkeypatch.setattr(collector, "_load_json", reject_unsafe_read)
    report = collect()
    trust = report["sections"][0]["evidence"]["host_trust"]
    assert trust["items"] == dict.fromkeys(_CODEX_ITEMS, "UNKNOWN")
    assert "project" in trust["reason"]
    assert _codex_recommendations(report) == []


def test_codex_local_hook_check_distinguishes_unrelated_and_unreadable(
    tmp_path, codex_wiring, monkeypatch
):
    collector, collect, project, _ = codex_wiring
    (tmp_path / "config.toml").write_text("[hooks.state]\n", encoding="utf-8")
    declaration = project / ".codex/hooks.json"
    declaration.parent.mkdir()
    declaration.write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "echo sidegraph-stop"}]}]}}) + "\n",
        encoding="utf-8",
    )
    report = collect()
    assert report["sections"][0]["evidence"]["host_trust"]["items"] == dict.fromkeys(
        _CODEX_ITEMS, "missing"
    )
    standing, briefing = _codex_recommendations(report)
    assert standing["priority"] == "activation" and "session_briefing" not in standing["action"]
    assert briefing["priority"] == "advisory" and "briefing handler" in briefing["action"]
    load_json = collector._load_json
    monkeypatch.setattr(
        collector,
        "_load_json",
        lambda path: (None, "unreadable_or_malformed") if path == declaration else load_json(path),
    )
    report = collect()
    trust = report["sections"][0]["evidence"]["host_trust"]
    assert trust["items"] == dict.fromkeys(_CODEX_ITEMS, "UNKNOWN")
    assert _codex_recommendations(report) == []


def test_codex_trust_ignores_other_commands_in_the_same_event(tmp_path, codex_wiring):
    _, collect, _, plugin = codex_wiring
    manifest = plugin / "codex/hooks.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": "echo sidegraph-stop"})
    manifest.write_text(json.dumps(raw) + "\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text(_trust_toml(_state_key("stop")), encoding="utf-8")
    assert collect()["sections"][0]["evidence"]["host_trust"]["items"]["stop"] == "present"


def test_codex_trust_does_not_invent_hooks_for_an_empty_manifest(tmp_path, codex_wiring):
    _, collect, _, plugin = codex_wiring
    (plugin / "codex/hooks.json").write_text('{"hooks":{}}\n', encoding="utf-8")
    (tmp_path / "config.toml").write_text("[hooks.state]\n", encoding="utf-8")
    report = collect()
    assert report["sections"][0]["evidence"]["host_trust"]["items"] == {}
    assert _codex_recommendations(report) == []


def test_codex_trust_resolves_home_alias_with_default_plugin_root(
    tmp_path, codex_wiring, monkeypatch
):
    collector, collect, _, plugin = codex_wiring
    alias = tmp_path / "profile-alias"
    try:
        alias.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create the synthetic home alias on this filesystem")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", alias.name)
    monkeypatch.setattr(
        collector,
        "__file__",
        str(
            alias
            / plugin.relative_to(tmp_path)
            / _COLLECTOR.relative_to(_ROOT / "plugin/sidegraph")
        ),
    )
    config = tmp_path / "config.toml"
    config.write_text(
        _trust_toml(
            _state_key("session_start"), _state_key("session_start", slot="0:1"), _state_key("stop")
        ),
        encoding="utf-8",
    )
    report = collect(plugin_root=None)
    assert report["sections"][0]["evidence"]["host_trust"]["items"] == {
        "session_start": "present",
        "session_briefing": "present",
        "stop": "present",
        "subagent_start": "missing",
    }
    (rec,) = _codex_recommendations(report)
    assert rec["scope"] == f"codex_config={alias / 'config.toml'}"
