"""The two notices of the packed store format: ``store-not-migrated`` (urgent) and
``maintenance-due`` (soft), on the SessionStart and doctor surfaces.

Every test builds a store on disk and runs the real detectors; the surface tests run the real
hook and the real ``sidegraph-doctor``.
# see design/superpowers/specs/2026-10-20-packed-store-format-design.md (§6.3, §9 T-N1)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sidegraph import integrity
from sidegraph.cli import doctor_main
from sidegraph.integrity import Inputs, run
from sidegraph.store import Store
from tests.store_format2_support import (
    archived_decision,
    check_body,
    decision_body,
    ids_in_bucket,
    make_store,
    put_archive,
    put_check,
    put_file,
    put_packed,
    put_shard_line,
    shard_name,
)
from tests.test_host_integrity import assert_human_notice

NOW = datetime.now(UTC)
GUIDE = "docs/guides/migrating-to-0.17.md"


def notices(store: Path, surface: str = "session") -> dict[str, integrity.Problem]:
    """The two notices' problems by check id, from the real registry."""
    result = run(Inputs(store_dir=store, now=NOW), surface)  # type: ignore[arg-type]
    return {p.check: p for p in result.problems if p.check in _IDS}


_IDS = {"store-not-migrated", "maintenance-due"}
LIMIT = 3  # the file threshold the tests run under: the real 200 would mean writing 201 files


def test_the_documented_file_threshold_is_200():
    assert integrity._MAINTENANCE_FILE_THRESHOLD == 200  # docs/reference/cli.md names it


@pytest.fixture
def low_threshold(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(integrity, "_MAINTENANCE_FILE_THRESHOLD", LIMIT)
    return LIMIT


def ids_of(store: Path, surface: str = "session") -> set[str]:
    return set(notices(store, surface))


def with_one_file(tmp_path: Path, *, fmt: int) -> Path:
    store = make_store(tmp_path, fmt=fmt)
    put_file(store, "decision", decision_body("D1"))
    return store


# -- urgent -------------------------------------------------------------------------------------


@pytest.mark.parametrize("surface", ["session", "doctor"])
def test_urgent_notice_on_unmigrated_store_with_records(tmp_path, surface):
    store = with_one_file(tmp_path, fmt=1)
    problem = notices(store, surface)["store-not-migrated"]
    assert problem.line is None
    notice = problem.notice
    assert notice is not None
    assert "sidegraph-migrate" in notice and GUIDE in notice and "sidegraph:compact" in notice
    assert problem.severity == "degraded"
    assert problem.findings and GUIDE in problem.findings[0][1]
    assert "maintenance-due" not in ids_of(store, surface)


def test_urgent_notice_on_a_store_with_only_an_archive_segment(tmp_path):
    store = make_store(tmp_path, fmt=1)
    put_archive(store, "seg1", [archived_decision("ARCH1")])
    assert "store-not-migrated" in ids_of(store)


def test_urgent_notice_on_a_major_zero_marker(tmp_path):
    store = tmp_path / ".sidegraph"
    store.mkdir()
    (store / "format").write_text("sidegraph-store 0.6.0\n", encoding="utf-8")
    put_file(store, "entity", {"entity_id": "E1", "canonical_name": "e", "kind": "concrete"})
    assert "store-not-migrated" in ids_of(store)


def test_a_store_without_a_marker_file_says_nothing_until_a_store_open_stamps_it(tmp_path):
    store = tmp_path / ".sidegraph"
    put_file(store, "entity", {"entity_id": "E1", "canonical_name": "e", "kind": "concrete"})
    assert not (store / "format").exists()
    assert ids_of(store) == set()
    Store(store).close()  # the first open backfills the major-0 marker
    assert (store / "format").exists()
    assert "store-not-migrated" in ids_of(store)


@pytest.mark.parametrize("fmt", [1, 2])
def test_no_notice_on_empty_store(tmp_path, fmt):
    store = make_store(tmp_path, fmt=fmt)
    assert ids_of(store) == set()
    assert ids_of(store, "doctor") == set()


def test_no_notice_on_a_store_without_a_marker_or_directory(tmp_path):
    assert ids_of(tmp_path / "nowhere") == set()


# -- soft ---------------------------------------------------------------------------------------


def soft_store(tmp_path: Path, trigger: str) -> Path:
    store = make_store(tmp_path, n=64)
    (a,) = ids_in_bucket(3, 1, prefix="XA")
    (b,) = ids_in_bucket(17, 1, prefix="YB")
    put_shard_line(store, "decision", a, decision_body(a))  # a healthy packed store
    if trigger == "over_threshold":
        for i in range(LIMIT + 1):
            put_file(store, "decision", decision_body(f"F{i:05d}"))
    elif trigger == "deletable_segment":
        archived = archived_decision(b)
        put_shard_line(
            store, "decision", b, {k: v for k, v in archived.items() if k != "record_type"}
        )
        put_archive(store, "seg1", [archived])
    elif trigger == "misplaced":
        put_shard_line(store, "decision", b, decision_body(b), bucket=shard_name(3))
    elif trigger == "equal_duplicate":
        put_shard_line(store, "decision", a, decision_body(a))  # the same line twice
    elif trigger == "stray":
        put_shard_line(store, "decision", b, decision_body(b), bucket="ff.shard")
    else:  # pragma: no cover
        raise AssertionError(trigger)
    return store


@pytest.mark.parametrize(
    "trigger", ["over_threshold", "deletable_segment", "misplaced", "equal_duplicate", "stray"]
)
@pytest.mark.parametrize("surface", ["session", "doctor"])
def test_soft_notice(tmp_path, low_threshold, trigger, surface):
    store = soft_store(tmp_path, trigger)
    problem = notices(store, surface)["maintenance-due"]
    assert problem.severity == "advisory"
    assert problem.line is None
    assert problem.notice is not None and "sidegraph-compact" in problem.notice
    assert "store-not-migrated" not in ids_of(store, surface)


def test_healthy_packed_store_has_no_notice(tmp_path):
    store = make_store(tmp_path, n=64)
    (a,) = ids_in_bucket(3, 1, prefix="XA")
    put_shard_line(store, "decision", a, decision_body(a))
    assert ids_of(store) == set()


def test_files_at_the_threshold_give_no_soft_notice(tmp_path, low_threshold):
    store = make_store(tmp_path, n=64)
    for i in range(low_threshold):
        put_file(store, "decision", decision_body(f"F{i:05d}"))
    assert "maintenance-due" not in ids_of(store)


def test_undeletable_segment_does_not_trigger(tmp_path):
    store = make_store(tmp_path, n=64)
    (b,) = ids_in_bucket(17, 1, prefix="YB")
    archived = archived_decision(b)
    packed = {k: v for k, v in archived.items() if k != "record_type"}
    put_shard_line(store, "decision", b, packed)
    put_archive(store, "seg1", [{**archived, "note": "a key the shard line lacks"}])
    assert ids_of(store) == set()


# -- the surfaces -------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_unmigrated_store_notice_is_user_only_and_doctor_reports_it(
    tmp_path, monkeypatch, capsys, host
):
    unmigrated = with_one_file(tmp_path / "old", fmt=1)
    assert_human_notice(
        monkeypatch, capsys, unmigrated, graph=None, host=host, marker="sidegraph-migrate"
    )
    doctor_main(["--db", str(unmigrated)])
    printed = capsys.readouterr().out
    assert any(
        line.startswith("store-not-migrated  ") and "sidegraph-migrate" in line
        for line in printed.splitlines()
    )


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_maintenance_notice_is_user_only_and_doctor_reports_it(tmp_path, monkeypatch, capsys, host):
    packed = soft_store(tmp_path, "misplaced")
    assert_human_notice(
        monkeypatch, capsys, packed, graph=None, host=host, marker="sidegraph-compact"
    )
    doctor_main(["--db", str(packed)])
    printed = capsys.readouterr().out
    assert any(line.startswith("maintenance-due  ") for line in printed.splitlines())


def test_doctor_check_ignores_maintenance_due_but_not_store_not_migrated(
    tmp_path, capsys, monkeypatch
):
    # Closed records only, so maintenance-due (one misplaced line) is the store's one finding.
    # A 0.17.0 marker also draws the record-fields-requirement advisory from 0.24.0 on, a
    # finding about the marker that --check counts; it has its own tests
    # (tests/test_record_fields_notice.py).
    from sidegraph import integrity
    from sidegraph.store_format import FORMAT2_MIN_SIDEGRAPH

    monkeypatch.setattr(integrity, "RECORD_FIELDS_REQUIREMENT", FORMAT2_MIN_SIDEGRAPH)
    packed = make_store(tmp_path / "new", n=64)
    (a,) = ids_in_bucket(3, 1, prefix="XA")
    (b,) = ids_in_bucket(17, 1, prefix="YB")
    closed = {"status": "rejected", "valid_to": "2026-01-02T00:00:00Z"}
    put_shard_line(packed, "decision", a, decision_body(a, **closed))
    put_shard_line(packed, "decision", b, decision_body(b, **closed), bucket=shard_name(3))
    assert doctor_main(["--db", str(packed)]) == 0
    assert doctor_main(["--db", str(packed), "--check"]) == 0
    assert any(
        line.startswith("maintenance-due  ") for line in capsys.readouterr().out.splitlines()
    )
    doctor_main(["--db", str(packed), "--check", "--json"])
    codes = [f["code"] for f in json.loads(capsys.readouterr().out)["findings"]]
    assert codes == ["maintenance-due"]

    unmigrated = make_store(tmp_path / "old", fmt=1)
    put_file(unmigrated, "decision", decision_body("D1", **closed))
    capsys.readouterr()
    doctor_main(["--db", str(unmigrated), "--json"])
    codes = [f["code"] for f in json.loads(capsys.readouterr().out)["findings"]]
    assert codes == ["store-not-migrated"]
    assert doctor_main(["--db", str(unmigrated), "--check"]) == 2


def test_the_new_checks_run_last_in_the_registry():
    """Hosts splice their checks into the registry by index (``CHECKS[:5]``)."""
    assert [c.id for c in integrity.CHECKS][-2:] == ["store-not-migrated", "maintenance-due"]


# -- cost ---------------------------------------------------------------------------------------


def test_many_records_are_decided_without_reading_them_all(tmp_path, monkeypatch, low_threshold):
    """Over the file threshold the soft notice is known from the directory listing alone."""
    store = make_store(tmp_path, n=64)
    for i in range(low_threshold + 1):
        put_file(store, "decision", decision_body(f"F{i:05d}"))

    def boom(*_a, **_k):
        raise AssertionError("the shards were read")

    monkeypatch.setattr(integrity, "inventory_from_disk", boom)
    assert "maintenance-due" in ids_of(store)


def test_directories_named_json_are_not_records(tmp_path, low_threshold):
    store = make_store(tmp_path, n=64)
    for i in range(low_threshold + 1):
        (store / "decisions" / f"F{i:05d}.json").mkdir(parents=True)
    assert ids_of(store) == set()
    old = make_store(tmp_path / "old", fmt=1)
    (old / "decisions" / "D1.json").mkdir(parents=True)
    assert ids_of(old) == set()


def test_urgent_notice_counts_initiatives(tmp_path):
    store = make_store(tmp_path, fmt=1)
    (store / "initiatives").mkdir()
    (store / "initiatives" / "I1.json").write_text("{}", encoding="utf-8")
    assert "store-not-migrated" in ids_of(store)


def test_guide_is_the_public_url(tmp_path):
    line = notices(with_one_file(tmp_path, fmt=1))["store-not-migrated"].notice
    assert (
        line is not None
        and f"https://github.com/SantyagoSeaman/sidegraph/blob/main/{GUIDE}" in line
    )


def test_a_line_that_fails_the_model_check_keeps_its_segment(tmp_path):
    """The planner's own check applies: a segment of an unreadable line is not removable."""
    store = make_store(tmp_path, n=64)
    (b,) = ids_in_bucket(17, 1, prefix="YB")
    thin = {"record_type": "decision", "id": b, "status": "rejected"}
    full = archived_decision(b)
    put_shard_line(store, "decision", b, {k: v for k, v in full.items() if k != "record_type"})
    put_archive(store, "seg1", [thin])  # every key of it is in the shard line: only the model
    # check keeps the segment
    (c,) = ids_in_bucket(40, 1, prefix="ZC")
    put_shard_line(store, "decision", c, decision_body(c), bucket="ff.shard")  # a stray: due
    # the detector itself, not the registry (which swallows an exception as "not run")
    problem = integrity._detect_maintenance_due(Inputs(store_dir=store, now=NOW))
    assert problem is not None and problem.notice is not None
    assert "stray shard file" in problem.notice and "archive segment" not in problem.notice


def test_a_directory_named_like_a_segment_is_not_a_segment(tmp_path):
    store = make_store(tmp_path, fmt=1)
    (store / "archive" / "seg.jsonl").mkdir(parents=True)
    assert ids_of(store) == set()


def test_untracked_file_beside_a_terminal_archive_is_not_due(tmp_path):
    """No shard line covers the archived record, so maintenance would keep the segment unless
    the per-record file folds; without a clock that is not promised."""
    store = make_store(tmp_path, n=64)
    (b,) = ids_in_bucket(17, 1, prefix="YB")
    archived = archived_decision(b)
    put_file(store, "decision", {k: v for k, v in archived.items() if k != "record_type"})
    put_archive(store, "seg1", [archived])
    assert ids_of(store) == set()


@pytest.mark.parametrize("check", ["store-not-migrated", "maintenance-due"])
def test_surfaces_are_session_and_doctor(check):
    found = next(c for c in integrity.CHECKS if c.id == check)
    assert found.surfaces == frozenset({"session", "doctor"})


def test_check_files_count_toward_maintenance_due(tmp_path):
    """N1: 200 check files and one decision file pass the real threshold of 200."""
    store = make_store(tmp_path, n=64)
    (a,) = ids_in_bucket(3, 1, prefix="XA")
    put_file(store, "decision", decision_body(a))
    for i in range(integrity._MAINTENANCE_FILE_THRESHOLD):
        put_check(store, check_body(f"C{i:05d}", a))
    problem = notices(store)["maintenance-due"]
    assert f"more than {integrity._MAINTENANCE_FILE_THRESHOLD} per-record files" in (
        problem.notice or ""
    )


def test_guard_the_packed_check_file_does_not_count(tmp_path, low_threshold):
    """Guard (passes before the change): a packed.shard is not a *.json file."""
    store = make_store(tmp_path, n=64)
    (a,) = ids_in_bucket(3, 1, prefix="XA")
    put_shard_line(store, "decision", a, decision_body(a))
    put_packed(store, [check_body(f"C{i:05d}", a) for i in range(LIMIT + 2)])
    assert "maintenance-due" not in ids_of(store)
