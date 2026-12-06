"""MinIO S3-compatible client for uploading and downloading Parquet files."""

import io
import logging
from datetime import date, datetime
from typing import Any

import polars as pl
from minio import Minio
from minio.error import S3Error

from config.settings import settings

logger = logging.getLogger(__name__)

BRONZE_BUCKET: str = "bronze"
SILVER_BUCKET: str = "silver"


class StorageError(Exception):
    """Raised when reading from or writing to MinIO object storage fails."""


def build_bronze_path(symbol: str, run_date: date | datetime | str) -> str:
    """Build standardized Bronze object path: {symbol}/{YYYY-MM-DD}/raw.parquet.

    Combined with bucket 'bronze', the full location is:
    bronze/{symbol}/{YYYY-MM-DD}/raw.parquet.

    Args:
        symbol: Ticker code (e.g. 'FPT', 'VNINDEX').
        run_date: Partition date as date, datetime, or 'YYYY-MM-DD' string.

    Returns:
        Object key inside the 'bronze' bucket.

    Raises:
        ValueError: If symbol is empty or run_date cannot be parsed.
    """
    cleaned_symbol = symbol.strip().upper()
    if not cleaned_symbol:
        raise ValueError("symbol không được để trống khi tạo đường dẫn Bronze.")

    if isinstance(run_date, datetime):
        date_str = run_date.strftime("%Y-%m-%d")
    elif isinstance(run_date, date):
        date_str = run_date.strftime("%Y-%m-%d")
    else:
        parsed = date.fromisoformat(run_date.strip())
        date_str = parsed.strftime("%Y-%m-%d")

    return f"{cleaned_symbol}/{date_str}/raw.parquet"


class MinIOClient:
    """Wrapper around MinIO Python SDK for Parquet Data Lake operations."""

    def __init__(
        self,
        endpoint: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        secure: bool | None = None,
        client: Any | None = None,
    ) -> None:
        """Initialize MinIOClient from explicit arguments or application settings.

        Args:
            endpoint: MinIO host:port (defaults to settings.minio_endpoint).
            access_key: MinIO access key (defaults to settings.minio_access_key).
            secret_key: MinIO secret key (defaults to settings.minio_secret_key).
            secure: Whether to use HTTPS (defaults to settings.minio_secure).
            client: Optional pre-built Minio client instance (useful for testing).
        """
        self.endpoint = endpoint or settings.minio_endpoint
        self.access_key = access_key or settings.minio_access_key
        self.secret_key = secret_key or settings.minio_secret_key
        self.secure = settings.minio_secure if secure is None else secure
        self.client: Any = (
            client
            if client is not None
            else Minio(
                self.endpoint,
                access_key=self.access_key,
                secret_key=self.secret_key,
                secure=self.secure,
            )
        )

    def ensure_bucket(self, bucket: str) -> None:
        """Create a MinIO bucket if it does not already exist."""
        try:
            if not self.client.bucket_exists(bucket):
                self.client.make_bucket(bucket)
                logger.info("Đã tạo MinIO bucket mới: %s", bucket)
        except (S3Error, Exception) as exc:
            logger.error("Không thể kiểm tra/tạo bucket '%s': %s", bucket, exc)
            raise StorageError(f"Lỗi khởi tạo bucket '{bucket}': {exc}") from exc

    def upload_parquet(
        self,
        df: pl.DataFrame,
        bucket: str,
        path: str,
    ) -> str:
        """Serialize a Polars DataFrame to Snappy Parquet and upload to MinIO.

        Args:
            df: Polars DataFrame to store.
            bucket: Target MinIO bucket (e.g. 'bronze', 'silver').
            path: Object key inside the bucket.

        Returns:
            URI string of the uploaded object (e.g. 'minio://bronze/FPT/2026-10-23/raw.parquet').
        """
        self.ensure_bucket(bucket)
        buffer = io.BytesIO()
        df.write_parquet(buffer, compression="snappy")
        payload_size = buffer.tell()
        buffer.seek(0)

        try:
            self.client.put_object(
                bucket_name=bucket,
                object_name=path,
                data=buffer,
                length=payload_size,
                content_type="application/octet-stream",
            )
        except (S3Error, Exception) as exc:
            logger.error("Lỗi upload Parquet tới %s/%s: %s", bucket, path, exc)
            raise StorageError(
                f"Không thể upload Parquet tới '{bucket}/{path}': {exc}"
            ) from exc

        uri = f"minio://{bucket}/{path}"
        logger.info(
            "Đã upload Parquet | uri=%s | rows=%d | bytes=%d",
            uri,
            df.height,
            payload_size,
        )
        return uri

    def download_parquet(self, bucket: str, path: str) -> pl.DataFrame:
        """Download a Parquet object from MinIO and load it into a Polars DataFrame.

        Args:
            bucket: Source MinIO bucket.
            path: Object key inside the bucket.

        Returns:
            Polars DataFrame read from the Parquet object.
        """
        response = None
        try:
            response = self.client.get_object(bucket_name=bucket, object_name=path)
            raw_bytes = response.read()
        except (S3Error, Exception) as exc:
            logger.error("Lỗi tải Parquet từ %s/%s: %s", bucket, path, exc)
            raise StorageError(
                f"Không thể tải Parquet từ '{bucket}/{path}': {exc}"
            ) from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

        df = pl.read_parquet(io.BytesIO(raw_bytes))
        logger.info(
            "Đã tải Parquet | uri=minio://%s/%s | rows=%d",
            bucket,
            path,
            df.height,
        )
        return df

    def list_objects(self, bucket: str, prefix: str = "") -> list[str]:
        """List object keys in a MinIO bucket matching an optional prefix."""
        try:
            objects = self.client.list_objects(
                bucket_name=bucket,
                prefix=prefix,
                recursive=True,
            )
            return sorted(obj.object_name for obj in objects)
        except (S3Error, Exception) as exc:
            logger.error(
                "Lỗi liệt kê object trong %s (prefix='%s'): %s",
                bucket,
                prefix,
                exc,
            )
            raise StorageError(
                f"Không thể liệt kê object trong '{bucket}': {exc}"
            ) from exc
