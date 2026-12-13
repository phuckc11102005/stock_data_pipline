"""End-to-end HOSE pipeline test: Bronze -> Silver -> Gold -> Morning Briefing."""

from pathlib import Path

import polars as pl
import pytest
from sqlalchemy import create_engine, text

from alerting.run_morning_briefing import run_morning_briefing
from config.settings import settings
from ingestion.storage.minio_client import BRONZE_BUCKET, MinIOClient, build_bronze_path
from processing.run_gold import run_gold
from processing.run_silver import run_silver
from processing.storage.postgres_writer import PostgresGoldWriter

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_ohlcv.parquet"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "scripts" / "sql" / "schema.sql"


def _prepare_database(postgres_url: str) -> None:
    """Ensure Gold tables exist before executing E2E pipeline."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    engine = create_engine(postgres_url, pool_pre_ping=True)
    with engine.begin() as conn:
        for statement in ddl.split(";"):
            cleaned = statement.strip()
            if cleaned:
                conn.execute(text(cleaned))
    engine.dispose()


@pytest.mark.e2e
def test_hose_bronze_silver_gold_briefing_e2e() -> None:
    """Run Bronze -> Silver -> Gold -> Morning Briefing (dry-run) on live services."""
    _prepare_database(settings.postgres_url)
    storage = MinIOClient(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )
    writer = PostgresGoldWriter(postgres_url=settings.postgres_url)

    fpt_df = pl.read_parquet(FIXTURE_PATH)
    vnindex_df = fpt_df.with_columns(
        pl.lit("VNINDEX").alias("symbol"),
        (pl.col("open") / 70.0).alias("open"),
        (pl.col("high") / 70.0).alias("high"),
        (pl.col("low") / 70.0).alias("low"),
        (pl.col("close") / 70.0).alias("close"),
    )

    storage.upload_parquet(
        fpt_df, bucket=BRONZE_BUCKET, path=build_bronze_path("FPT", "2026-09-30")
    )
    storage.upload_parquet(
        vnindex_df,
        bucket=BRONZE_BUCKET,
        path=build_bronze_path("VNINDEX", "2026-09-30"),
    )

    silver_results = run_silver(
        symbols_override=["FPT", "VNINDEX"],
        storage=storage,
    )
    assert len(silver_results) == 2
    assert all(item.status == "success" for item in silver_results)

    gold_results = run_gold(
        symbols_override=["FPT", "VNINDEX"],
        storage=storage,
        writer=writer,
    )
    assert len(gold_results) == 2
    assert all(item.status == "success" for item in gold_results)
    assert all(item.indicator_rows == fpt_df.height for item in gold_results)

    briefing = run_morning_briefing(engine=writer.engine, dry_run=True)
    assert briefing.status == "dry_run"
    assert briefing.preview_messages
    combined_preview = "\n".join(briefing.preview_messages)
    assert "HOSE" in combined_preview
    assert "FPT" in combined_preview
    assert "VNINDEX" in combined_preview
