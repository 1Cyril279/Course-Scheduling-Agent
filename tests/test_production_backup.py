from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import backup_production, restore_production


def test_backup_restarts_services_when_dump_fails(tmp_path: Path, monkeypatch) -> None:
    env = tmp_path / "production.env"
    env.write_text("probe")
    calls = []
    monkeypatch.setattr(
        "scripts.production_preflight.read_env", lambda _: {"TLS_DIR": str(tmp_path)}
    )
    monkeypatch.setattr("scripts.production_preflight.validate", lambda _: None)
    monkeypatch.setattr(
        subprocess, "check_output", lambda *args, **kwargs: '[{"Id":"a"},{"Id":"b"},{"Id":"c"}]'
    )

    def run(command, **kwargs):
        calls.append(command)
        if "pg_dump" in command:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backup",
            "--env",
            str(env),
            "--destination",
            str(tmp_path / "backup"),
            "--allow-downtime",
        ],
    )
    with pytest.raises(subprocess.CalledProcessError):
        backup_production.main()
    assert any("stop" in command for command in calls)
    assert calls[-1][-9:] == ["up", "-d", "minio", *backup_production.SERVICES]
    assert not (tmp_path / "backup/manifest.json").exists()


def test_restore_refuses_existing_volume_before_starting_services(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda *args, **kwargs: "scheduler-restore-probe_postgres_data\n",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "restore",
            "--backup",
            str(tmp_path),
            "--project",
            "scheduler-restore-probe",
            "--directory",
            str(tmp_path / "restore"),
        ],
    )
    with pytest.raises(ValueError, match="拒绝覆盖"):
        restore_production.main()
    assert not (tmp_path / "restore").exists()


def test_restore_refuses_changed_application_image(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "consistent_offline": True,
                "sha256": {},
                "images": {"scheduler-api:production": "expected"},
            }
        )
    )
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda command, **kwargs: "" if "volume" in command else '[{"Id":"different"}]',
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "restore",
            "--backup",
            str(tmp_path),
            "--project",
            "scheduler-restore-probe",
            "--directory",
            str(tmp_path / "restore"),
        ],
    )
    with pytest.raises(ValueError, match="备份版本不一致"):
        restore_production.main()
    assert not (tmp_path / "restore").exists()
