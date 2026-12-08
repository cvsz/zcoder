from __future__ import annotations

import subprocess

import pytest

from scripts import local_postgres


def test_setup_creates_network_and_database_before_role_provisioning(monkeypatch):
    events: list[str] = []
    provision_sql: list[str] = []

    monkeypatch.setattr(local_postgres.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(local_postgres, "_password", lambda create=False: "a" * 64)
    monkeypatch.setattr(local_postgres, "_ensure_network", lambda: events.append("network"))
    monkeypatch.setattr(local_postgres, "_migrate_legacy_volume", lambda: events.append("volume"))
    monkeypatch.setattr(
        local_postgres, "_container_name", lambda: events.append("container") or "zpostgresql"
    )
    monkeypatch.setattr(local_postgres, "_ensure_global_network", lambda _: events.append("attach"))

    def fake_run(command, *, input_text=None):
        if command[:4] == ["docker", "compose", "up", "-d"]:
            events.append("compose")
        elif command[:3] == ["docker", "exec", "-i"]:
            events.append("provision")
            provision_sql.append(input_text or "")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(local_postgres, "_run", fake_run)
    monkeypatch.setattr(local_postgres, "status", lambda: events.append("status"))

    local_postgres.setup()

    assert events == ["network", "volume", "compose", "container", "attach", "provision", "status"]
    assert "CREATE DATABASE %I OWNER %I" in provision_sql[0]
    assert "'zcoder_test_db'" in provision_sql[0]


def test_legacy_volume_is_copied_and_retained(monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(
        local_postgres,
        "_compose_volume_names",
        lambda: ("zcoder_zpostgressql_data", "zcoder_zpostgresql_data", "zcoder"),
    )
    monkeypatch.setattr(local_postgres, "_volume_exists", lambda name: name.endswith("zpostgressql_data"))
    monkeypatch.setattr(local_postgres, "_volume_has_pgdata", lambda _: True)
    monkeypatch.setattr(local_postgres, "_stop_volume_consumers", lambda name: events.append(f"stop:{name}"))
    monkeypatch.setattr(
        local_postgres,
        "_create_compose_volume",
        lambda name, project, source: events.append(f"create:{name}:{project}:{source}"),
    )
    monkeypatch.setattr(
        local_postgres, "_copy_volume", lambda source, target: events.append(f"copy:{source}:{target}")
    )

    local_postgres._migrate_legacy_volume()

    assert events == [
        "stop:zcoder_zpostgressql_data",
        "create:zcoder_zpostgresql_data:zcoder:zcoder_zpostgressql_data",
        "copy:zcoder_zpostgressql_data:zcoder_zpostgresql_data",
    ]


def test_existing_non_database_destination_fails_closed(monkeypatch):
    monkeypatch.setattr(
        local_postgres,
        "_compose_volume_names",
        lambda: ("zcoder_zpostgressql_data", "zcoder_zpostgresql_data", "zcoder"),
    )
    monkeypatch.setattr(local_postgres, "_volume_exists", lambda _: True)
    monkeypatch.setattr(
        local_postgres,
        "_volume_has_pgdata",
        lambda name: name == "zcoder_zpostgressql_data",
    )
    monkeypatch.setattr(
        local_postgres,
        "_stop_volume_consumers",
        lambda _: pytest.fail("must not stop source when target is ambiguous"),
    )

    with pytest.raises(RuntimeError, match="destination volume.*not a valid PostgreSQL data directory"):
        local_postgres._migrate_legacy_volume()


def test_two_valid_volumes_without_migration_marker_fail_closed(monkeypatch):
    monkeypatch.setattr(
        local_postgres,
        "_compose_volume_names",
        lambda: ("zcoder_zpostgressql_data", "zcoder_zpostgresql_data", "zcoder"),
    )
    monkeypatch.setattr(local_postgres, "_volume_exists", lambda _: True)
    monkeypatch.setattr(local_postgres, "_volume_has_pgdata", lambda _: True)
    monkeypatch.setattr(local_postgres, "_volume_migration_source", lambda _: None)
    monkeypatch.setattr(
        local_postgres,
        "_stop_volume_consumers",
        lambda _: pytest.fail("must not stop either database when both volumes are ambiguous"),
    )

    with pytest.raises(RuntimeError, match="both legacy and destination volumes contain PostgreSQL data"):
        local_postgres._migrate_legacy_volume()


def test_marked_destination_makes_legacy_volume_migration_idempotent(monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(
        local_postgres,
        "_compose_volume_names",
        lambda: ("zcoder_zpostgressql_data", "zcoder_zpostgresql_data", "zcoder"),
    )
    monkeypatch.setattr(local_postgres, "_volume_exists", lambda _: True)
    monkeypatch.setattr(local_postgres, "_volume_has_pgdata", lambda _: True)
    monkeypatch.setattr(
        local_postgres,
        "_volume_migration_source",
        lambda _: "zcoder_zpostgressql_data",
    )
    monkeypatch.setattr(local_postgres, "_stop_volume_consumers", lambda name: events.append(name))

    local_postgres._migrate_legacy_volume()

    assert events == ["zcoder_zpostgressql_data"]


def test_volume_inspection_permission_failure_does_not_look_like_missing_volume(monkeypatch):
    def fail_inspect(command, *, input_text=None):
        raise subprocess.CalledProcessError(1, command, stderr="permission denied")

    monkeypatch.setattr(local_postgres, "_run", fail_inspect)

    with pytest.raises(RuntimeError, match="Could not inspect Docker volume"):
        local_postgres._volume_exists("zcoder_zpostgresql_data")


def test_network_inspection_permission_failure_does_not_attempt_creation(monkeypatch):
    def fail_inspect(command, *, input_text=None):
        raise subprocess.CalledProcessError(1, command, stderr="permission denied")

    monkeypatch.setattr(local_postgres, "_run", fail_inspect)

    with pytest.raises(RuntimeError, match="Could not inspect Docker network"):
        local_postgres._ensure_network()


def test_missing_network_is_created(monkeypatch):
    calls = []

    def inspect_missing(command, *, input_text=None):
        calls.append(command)
        if command[-2:] == ["inspect", local_postgres.POSTGRES_NETWORK]:
            raise subprocess.CalledProcessError(1, command, stderr="network not found")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(local_postgres, "_run", inspect_missing)

    local_postgres._ensure_network()

    assert calls[-1] == ["docker", "network", "create", "--driver", "bridge", local_postgres.POSTGRES_NETWORK]


def test_pytest_command_uses_isolated_test_database(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        local_postgres,
        "_dsn",
        lambda database=local_postgres.DATABASE: f"postgresql://user@host/{database}",
    )
    monkeypatch.setattr(
        local_postgres.subprocess,
        "run",
        lambda command, **kwargs: captured.update(command=command, environment=kwargs["env"])
        or subprocess.CompletedProcess(command, 0),
    )

    assert local_postgres.run_command(["python", "-m", "pytest", "tests/integration"]) == 0
    assert captured["environment"]["DATABASE_URL"].endswith(f"/{local_postgres.TEST_DATABASE}")
    assert captured["environment"]["TEST_DATABASE_URL"].endswith(f"/{local_postgres.TEST_DATABASE}")


def test_application_command_keeps_primary_database(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        local_postgres,
        "_dsn",
        lambda database=local_postgres.DATABASE: f"postgresql://user@host/{database}",
    )
    monkeypatch.setattr(
        local_postgres.subprocess,
        "run",
        lambda command, **kwargs: captured.update(environment=kwargs["env"])
        or subprocess.CompletedProcess(command, 0),
    )

    assert local_postgres.run_command(["python", "-m", "zcoder.api.server"]) == 0
    assert captured["environment"]["DATABASE_URL"].endswith(f"/{local_postgres.DATABASE}")
    assert captured["environment"]["TEST_DATABASE_URL"].endswith(f"/{local_postgres.TEST_DATABASE}")
