"""Unit tests for ingestion/storage/minio_client.py."""

import io
from datetime import date, datetime
from types import SimpleNamespace

import polars as pl
import pytest

from ingestion.storage.minio_client import (
    BRONZE_BUCKET,
    MinIOClient,
    StorageError,
    build_bronze_path,
)


class _FakeResponse:
    """Minimal in-memory response object matching MinIO HTTPResponse contract."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.closed = False
        self.released = False

    def read(self) -> bytes:
        return self._payload

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class _FakeMinioSDK:
    """In-memory mock of minio.Minio SDK."""

    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}

    def bucket_exists(self, bucket_name: str) -> bool:
        return bucket_name in self.buckets

    def make_bucket(self, bucket_name: str) -> None:
        self.buckets.add(bucket_name)

    def put_object(
        self,
        bucket_name: str,
        object_name: str,
        data: io.BytesIO,
        length: int,
        content_type: str = "application/octet-stream",
    ) -> None:
        payload = data.read(length)
        self.objects[(bucket_name, object_name)] = payload

    def get_object(self, bucket_name: str, object_name: str) -> _FakeResponse:
        key = (bucket_name, object_name)
        if key not in self.objects:
            raise KeyError(f"Object not found: {key}")
        return _FakeResponse(self.objects[key])

    def list_objects(
        self,
        bucket_name: str,
        prefix: str = "",
        recursive: bool = True,
    ) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(object_name=obj_name)
            for (b, obj_name) in self.objects
            if b == bucket_name and obj_name.startswith(prefix)
        ]


def test_build_bronze_path_formats_correctly() -> None:
    """Bronze object key follows {SYMBOL}/{YYYY-MM-DD}/raw.parquet."""
    assert build_bronze_path("fpt", date(2026, 10, 23)) == "FPT/2026-10-23/raw.parquet"
    assert (
        build_bronze_path("VCB", datetime(2026, 10, 23, 15, 30))
        == "VCB/2026-10-23/raw.parquet"
    )
    assert (
        build_bronze_path("vnindex", "2026-10-23") == "VNINDEX/2026-10-23/raw.parquet"
    )


def test_build_bronze_path_rejects_invalid_inputs() -> None:
    """Blank symbol or invalid ISO date raises ValueError."""
    with pytest.raises(ValueError, match="symbol"):
        build_bronze_path("   ", "2026-10-23")

    with pytest.raises(ValueError):
        build_bronze_path("FPT", "23/10/2026")


def test_upload_and_download_parquet_roundtrip() -> None:
    """upload_parquet auto-creates bucket, compresses Snappy, and downloads cleanly."""
    fake_sdk = _FakeMinioSDK()
    storage = MinIOClient(client=fake_sdk)

    df = pl.DataFrame(
        {
            "timestamp": [datetime(2026, 10, 22, 15, 0)],
            "open": [95000.0],
            "high": [96500.0],
            "low": [94800.0],
            "close": [96000.0],
            "volume": [1_500_000],
            "symbol": ["FPT"],
        }
    )

    path = build_bronze_path("FPT", "2026-10-23")
    uri = storage.upload_parquet(df, BRONZE_BUCKET, path)

    assert uri == "minio://bronze/FPT/2026-10-23/raw.parquet"
    assert BRONZE_BUCKET in fake_sdk.buckets
    assert storage.list_objects(BRONZE_BUCKET, prefix="FPT/") == [path]

    downloaded = storage.download_parquet(BRONZE_BUCKET, path)
    assert downloaded.equals(df)


def test_storage_errors_wrapped_gracefully() -> None:
    """Underlying SDK failures raise StorageError with context."""
    fake_sdk = _FakeMinioSDK()
    storage = MinIOClient(client=fake_sdk)

    with pytest.raises(StorageError, match="Không thể tải Parquet"):
        storage.download_parquet(BRONZE_BUCKET, "MISSING/2026-10-23/raw.parquet")
