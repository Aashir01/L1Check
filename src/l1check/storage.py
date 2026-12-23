"""Where uploaded files are kept: a folder, or an S3 bucket when several machines have to share them."""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Any, Protocol

from .config import Settings


def _new_key(workspace_id: str) -> str:
    return f"{workspace_id}/{secrets.token_hex(16)}"


def _checked(key: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}/[0-9a-f]{32}", key):
        raise ValueError("Bad storage key")
    return key


class Storage(Protocol):
    def put(self, workspace_id: str, data: bytes) -> str: ...

    def get(self, key: str) -> bytes:
        """Raises FileNotFoundError when there is no such file."""
        ...

    def delete(self, key: str) -> None: ...


class FolderStorage:
    def __init__(self, root: Path):
        self.root = root / "files"

    def put(self, workspace_id: str, data: bytes) -> str:
        key = _new_key(workspace_id)
        path = self.root / _checked(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return key

    def get(self, key: str) -> bytes:
        return (self.root / _checked(key)).read_bytes()

    def delete(self, key: str) -> None:
        (self.root / _checked(key)).unlink(missing_ok=True)


class S3Storage:
    """Works with Amazon S3 and with services that speak its protocol, such as Cloudflare R2 and MinIO."""

    def __init__(self, bucket: str, client: Any):
        self.bucket, self.client = bucket, client

    def put(self, workspace_id: str, data: bytes) -> str:
        key = _new_key(workspace_id)
        self.client.put_object(Bucket=self.bucket, Key=_checked(key), Body=data)
        return key

    def get(self, key: str) -> bytes:
        try:
            body: bytes = self.client.get_object(Bucket=self.bucket, Key=_checked(key))["Body"].read()
        except self.client.exceptions.NoSuchKey:
            raise FileNotFoundError(key) from None
        return body

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_checked(key))


def open_storage(settings: Settings) -> Storage:
    if not settings.s3_bucket:
        return FolderStorage(settings.data_dir)
    try:
        import boto3
    except ImportError:
        raise RuntimeError('L1CHECK_S3_BUCKET is set, but boto3 is missing. Install it with: pip install "l1check[s3]"') from None  # fmt: skip
    # Credentials come from the usual AWS places: environment, profile or the machine's role.
    return S3Storage(settings.s3_bucket, boto3.client("s3", endpoint_url=settings.s3_endpoint or None))
