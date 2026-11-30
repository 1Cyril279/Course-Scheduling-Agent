from __future__ import annotations

from pathlib import Path

from backend.ports.files import FileStoragePort
from backend.shared.config import get_settings


class LocalFileStorage(FileStoragePort):
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path(get_settings().local_storage_root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, path: str, content: bytes, content_type: str) -> str:
        destination = (self.root / path).resolve()
        root = self.root.resolve()
        if root not in destination.parents:
            raise ValueError("非法存储路径")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        return path

    def get(self, path: str) -> bytes:
        source = (self.root / path).resolve()
        root = self.root.resolve()
        if root not in source.parents:
            raise ValueError("非法存储路径")
        return source.read_bytes()


class S3FileStorage(FileStoragePort):
    def __init__(self) -> None:
        import boto3

        settings = get_settings()
        self.bucket = settings.object_storage_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.object_storage_endpoint,
            aws_access_key_id=settings.object_storage_access_key,
            aws_secret_access_key=settings.object_storage_secret_key,
        )
        existing = [item["Name"] for item in self.client.list_buckets().get("Buckets", [])]
        if self.bucket not in existing:
            self.client.create_bucket(Bucket=self.bucket)

    def put(self, path: str, content: bytes, content_type: str) -> str:
        self.client.put_object(
            Bucket=self.bucket, Key=path, Body=content, ContentType=content_type
        )
        return path

    def get(self, path: str) -> bytes:
        content = self.client.get_object(Bucket=self.bucket, Key=path)["Body"].read()
        return bytes(content)


def get_file_storage() -> FileStoragePort:
    settings = get_settings()
    if settings.object_storage_driver == "s3":
        return S3FileStorage()
    return LocalFileStorage()
