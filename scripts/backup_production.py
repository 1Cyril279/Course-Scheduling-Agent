"""Offline coherent backup; explicit downtime drains normal workers before snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

SERVICES = ["web", "api", "beat", "worker", "scheduler-worker", "ai-worker"]


def compose(env: Path, project: str) -> list[str]:
    return [
        "docker",
        "compose",
        "--env-file",
        str(env),
        "-p",
        project,
        "-f",
        str(Path(__file__).resolve().parents[1] / "deploy/compose.production.yml"),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, required=True)
    parser.add_argument("--project", default="scheduler-production")
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--retention-days", type=int, default=14)
    parser.add_argument("--allow-downtime", action="store_true", required=True)
    args = parser.parse_args()
    from scripts.production_preflight import read_env, validate

    values = read_env(args.env)
    validate(values)
    if args.retention_days < 1:
        raise ValueError("retention must be positive")
    destination = args.destination.resolve()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    os.chmod(destination, 0o700)
    command = compose(args.env.resolve(), args.project)
    image_names = [
        "scheduler-api:production",
        "scheduler-web:production",
        "scheduler-ai:production",
    ]
    images = json.loads(
        subprocess.check_output(["docker", "image", "inspect", *image_names], text=True)
    )
    image_ids = {name: info["Id"] for name, info in zip(image_names, images, strict=True)}
    stopped = False
    try:
        # Request/worker graceful shutdown budget exceeds the 30-minute solver limit.
        stopped = True
        subprocess.run(command + ["stop", "--timeout", "2100", *SERVICES], check=True)
        with (destination / "database.dump").open("wb") as output:
            subprocess.run(
                command
                + [
                    "exec",
                    "-T",
                    "postgres",
                    "pg_dump",
                    "-U",
                    "scheduler_root",
                    "-d",
                    "scheduler",
                    "--format=custom",
                    "--no-owner",
                ],
                stdout=output,
                check=True,
            )
        # MinIO must be stopped while its full volume is archived.
        subprocess.run(command + ["stop", "minio"], check=True)
        stopped = True
        for volume, filename in [("minio_data", "objects.tar.gz")]:
            with (destination / filename).open("wb") as output:
                subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        "none",
                        "--entrypoint",
                        "tar",
                        "-v",
                        f"{args.project}_{volume}:/snapshot:ro",
                        "scheduler-api:production",
                        "czf",
                        "-",
                        "-C",
                        "/snapshot",
                        ".",
                    ],
                    stdout=output,
                    check=True,
                )
        (destination / "production.env").write_bytes(args.env.read_bytes())
        import shutil

        shutil.copytree(values["TLS_DIR"], destination / "tls")
        manifest = {
            "backup_kind": "scheduler-production",
            "created_at": datetime.now(UTC).isoformat(),
            "project": args.project,
            "consistent_offline": True,
            "images": image_ids,
            "sha256": {},
        }
        for file in destination.rglob("*"):
            if file.is_file():
                os.chmod(file, 0o600)
                manifest["sha256"][str(file.relative_to(destination))] = hashlib.sha256(
                    file.read_bytes()
                ).hexdigest()
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2))
        os.chmod(destination / "manifest.json", 0o600)
    finally:
        if stopped:
            subprocess.run(command + ["up", "-d", "minio", *SERVICES], check=True)
    from datetime import timedelta
    from shutil import rmtree

    cutoff = datetime.now(UTC) - timedelta(days=args.retention_days)
    for old in destination.parent.iterdir():
        if old == destination or old.is_symlink() or not old.is_dir():
            continue
        marker = old / "manifest.json"
        if not marker.is_file():
            continue
        try:
            info = json.loads(marker.read_text())
            if (
                info.get("backup_kind") == "scheduler-production"
                and info.get("project") == args.project
                and datetime.fromisoformat(info["created_at"]) < cutoff
            ):
                rmtree(old)
        except (ValueError, KeyError):
            continue
    print("一致性备份完成；包含密钥，必须限制访问并加密转存")


if __name__ == "__main__":
    main()
