"""Restore into a new isolated Compose project; existing volumes are refused."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.backup_production import compose
from scripts.production_preflight import read_env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"scheduler-restore-[a-z0-9-]+", args.project):
        raise ValueError("隔离项目必须以 scheduler-restore- 开头")
    names = subprocess.check_output(["docker", "volume", "ls", "--format", "{{.Name}}"], text=True)
    if any(name.startswith(args.project + "_") for name in names.splitlines()):
        raise ValueError("隔离项目已存在数据卷；拒绝覆盖")
    backup = args.backup.resolve()
    manifest = json.loads((backup / "manifest.json").read_text())
    if not manifest.get("consistent_offline"):
        raise ValueError("不是一致性离线备份")
    for name, digest in manifest["sha256"].items():
        path = (backup / name).resolve()
        if backup not in path.parents or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("备份文件缺失或校验失败")
    for image, expected in manifest.get("images", {}).items():
        actual = json.loads(
            subprocess.check_output(["docker", "image", "inspect", image], text=True)
        )
        if actual[0]["Id"] != expected:
            raise ValueError("本地应用镜像与备份版本不一致；先加载备份时保存的镜像")
    destination = args.directory.resolve()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    values = read_env(backup / "production.env")
    import shutil

    shutil.copytree(backup / "tls", destination / "tls")
    values["TLS_DIR"] = str(destination / "tls")
    env = destination / "production.env"
    env.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    os.chmod(env, 0o600)
    command = compose(env, args.project)
    # Start only dependencies: no 443 listener, no worker, no AI external calls.
    subprocess.run(command + ["up", "-d", "--wait", "postgres", "redis", "minio"], check=True)
    subprocess.run(command + ["run", "--rm", "db-roles"], check=True)
    with (backup / "database.dump").open("rb") as source:
        subprocess.run(
            command
            + [
                "exec",
                "-T",
                "postgres",
                "pg_restore",
                "-U",
                "scheduler_root",
                "-d",
                "scheduler",
                "--no-owner",
                "--exit-on-error",
            ],
            stdin=source,
            check=True,
        )
    subprocess.run(command + ["run", "--rm", "db-roles"], check=True)
    subprocess.run(command + ["stop", "minio"], check=True)
    with (backup / "objects.tar.gz").open("rb") as source:
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                "none",
                "--entrypoint",
                "tar",
                "-v",
                f"{args.project}_minio_data:/snapshot",
                "scheduler-api:production",
                "xzf",
                "-",
                "-C",
                "/snapshot",
            ],
            stdin=source,
            check=True,
        )
    subprocess.run(command + ["up", "-d", "minio"], check=True)
    print("隔离恢复完成；未启动Web/Worker，不会占用生产443或向AI供应商发送资料")
    print("请在隔离环境完成数据审计与文件抽查后，再决定是否切换流量")


if __name__ == "__main__":
    main()
