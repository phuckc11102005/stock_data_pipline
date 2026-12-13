"""Integration tests verifying live MinIO object storage and PostgreSQL upserts."""

from pathlib import Path

import polars as pl
import pytest
from sqlalchemy import create_engine, text

from config.settings import settings
from ingestion.storage.minio_client import BRONZE_BUCKET, MinIOClient, build_bronze_path
from processing.cleaners.silver_transformer import transform_bronze_to_silver
from processing.run_gold import compute_all_indicators
from processing.signals.detector import detect_signals
from processing.storage.postgres_writer import PostgresGoldWriter

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_ohlcv.parquet"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "scripts" / "sql" / "schema.sql"


def _apply_schema(postgres_url: str) -> None:
    """Apply idempotent Gold Layer DDL to the target PostgreSQL database."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    engine = create_engine(postgres_url, pool_pre_ping=True)
    with engine.begin() as conn:
        for statement in ddl.split(";"):
            cleaned = statement.strip()
            if cleaned:
                conn.execute(text(cleaned))
    engine.dispose()


@pytest.mark.integration
def test_minio_upload_and_download_roundtrip() -> None:
    """Upload sample Parquet to live MinIO Bronze bucket and read it back intact."""
    storage = MinIOClient(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )
    sample_df = pl.read_parquet(FIXTURE_PATH)
    object_key = build_bronze_path("FPT", "2026-09-30")

    uri = storage.upload_parquet(sample_df, bucket=BRONZE_BUCKET, path=object_key)
    assert uri == f"minio://{BRONZE_BUCKET}/{object_key}"

    objects = storage.list_objects(bucket=BRONZE_BUCKET, prefix="FPT/")
    assert object_key in objects

    downloaded = storage.download_parquet(bucket=BRONZE_BUCKET, path=object_key)
    assert downloaded.height == sample_df.height
    assert set(downloaded.columns) == set(sample_df.columns)


@pytest.mark.integration
def test_postgres_gold_upsert_is_idempotent() -> None:
    """Upserting the same indicators/signals twice into PostgreSQL does not duplicate rows."""
    _apply_schema(settings.postgres_url)
    sample_df = pl.read_parquet(FIXTURE_PATH)
    silver_df = transform_bronze_to_silver(sample_df, symbol="FPT")
    indicators_df = compute_all_indicators(silver_df)
    signals_df = detect_signals(indicators_df)

    writer = PostgresGoldWriter(postgres_url=settings.postgres_url)
    first_count = writer.upsert_indicators(indicators_df)
    second_count = writer.upsert_indicators(indicators_df)
    assert first_count == indicators_df.height
    assert second_count == indicators_df.height

    if not signals_df.is_empty():
        writer.upsert_signals(signals_df)
        writer.upsert_signals(signals_df)

    with writer.engine.connect() as conn:
        db_rows = conn.execute(
            text("SELECT COUNT(*) FROM stock_indicators WHERE symbol = 'FPT'")
        ).scalar()
    assert db_rows == indicators_df.height
