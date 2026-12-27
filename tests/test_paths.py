"""Tests for RM27_ASSETS_ROOT cross-OS path resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from rm27_sdr.paths import assets_root, datasets_dir, docs_dir, hardware_dir, resolve_asset


def test_assets_root_precedence(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("RM27_ASSETS_ROOT=/from/dotenv\n", encoding="utf-8")

    assert assets_root(env={}, env_file=env_file) == Path("/from/dotenv")
    assert assets_root(env={"RM27_ASSETS_ROOT": "/from/env"}, env_file=env_file) == Path("/from/env")
    assert (
        assets_root(
            cli_override="/from/cli",
            env={"RM27_ASSETS_ROOT": "/from/env"},
            env_file=env_file,
        )
        == Path("/from/cli")
    )


def test_assets_root_missing_raises(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.env"
    with pytest.raises(RuntimeError, match="RM27_ASSETS_ROOT"):
        assets_root(env={}, env_file=missing)


def test_resolve_subdirs_and_reject_drive_prefix() -> None:
    env = {"RM27_ASSETS_ROOT": "/mnt/fake_assets"}
    assert datasets_dir(env=env) == Path("/mnt/fake_assets/Datasets")
    assert docs_dir(env=env) == Path("/mnt/fake_assets/Docs")
    assert hardware_dir(env=env) == Path("/mnt/fake_assets/Hardware")
    assert resolve_asset("Docs/venue_photos", env=env) == Path("/mnt/fake_assets/Docs/venue_photos")

    bad_drive = "E" + ":" + "\\Datasets"
    with pytest.raises(ValueError, match="drive"):
        resolve_asset(bad_drive, env=env)
    with pytest.raises(ValueError, match="relative"):
        resolve_asset("/abs/path", env=env)
