"""Regression coverage for portable health readiness probes."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from zcoder.core import health


@pytest.mark.parametrize(
    ("free", "expected"),
    [(1024**3 - 1, False), (1024**3, True), (1024**3 + 512 * 1024**2, True)],
)
def test_disk_space_uses_one_gib_boundary_and_config_volume(monkeypatch, tmp_path, free, expected):
    directory = tmp_path / "config-volume"
    directory.mkdir()
    monkeypatch.setattr(health, "CONFIG_PATH", str(directory / "config.json"))
    paths = []

    def disk_usage(path):
        paths.append(Path(path))
        return SimpleNamespace(total=4 * 1024**3, used=4 * 1024**3 - free, free=free)

    monkeypatch.setattr(health.shutil, "disk_usage", disk_usage)

    result = health._check_disk_space()

    assert result.ok is expected
    assert paths == [directory]
    assert f"{free / 1024**3:.2f} GiB" in result.detail
    if not expected:
        assert "minimum 1 GiB" in result.detail


def test_disk_space_checks_existing_parent_when_config_directory_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(health, "CONFIG_PATH", str(tmp_path / "nested" / "new" / "config.json"))
    paths = []

    def disk_usage(path):
        paths.append(Path(path))
        return SimpleNamespace(total=4 * 1024**3, used=0, free=4 * 1024**3)

    monkeypatch.setattr(health.shutil, "disk_usage", disk_usage)

    assert health._check_disk_space().ok
    assert paths == [tmp_path]
    assert not (tmp_path / "nested").exists()


def test_config_writable_probe_preserves_existing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(health, "CONFIG_PATH", str(tmp_path / "config.json"))
    existing = tmp_path / ".zcoder_health_probe"
    existing.write_text("preserve me", encoding="utf-8")

    assert health._check_config_writable().ok

    assert existing.read_text(encoding="utf-8") == "preserve me"
    assert list(tmp_path.iterdir()) == [existing]
