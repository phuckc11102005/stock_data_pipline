"""Airflow DAG 1: Daily EOD HOSE Data Pipeline (15:30 ICT, Mon-Fri).

Schedule: `30 15 * * 1-5` (Asia/Ho_Chi_Minh), right after HOSE closes at 15:00.
Flow: fetch_raw_data >> clean_and_normalize >> calculate_indicators >> detect_signals
"""

import logging
from datetime import timedelta
from typing import Any

import pendulum
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from orchestration.dags.callbacks import notify_dag_failure
except ImportError:
    from callbacks import notify_dag_failure  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

LOCAL_TZ = pendulum.timezone("Asia/Ho_Chi_Minh")

DEFAULT_ARGS: dict[str, Any] = {
    "owner": "data-engineering",
    "depends_on_past": False,
    "retries": 3,
    "retry_delay": timedelta(minutes=2),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=15),
    "on_failure_callback": notify_dag_failure,
}


def _task_fetch_raw_data(**_context: Any) -> dict[str, int]:
    """Task 1: Fetch HOSE OHLCV data via vnstock and store Snappy Parquet in Bronze."""
    from ingestion.run_ingestion import run_ingestion

    results = run_ingestion()
    success = sum(1 for r in results if r.status == "success")
    failed = len(results) - success
    if results and success == 0:
        raise RuntimeError("Toàn bộ mã HOSE đều thất bại ở bước fetch_raw_data.")
    logger.info("Task fetch_raw_data hoàn tất | success=%d | failed=%d", success, failed)
    return {"success": success, "failed": failed}


def _task_clean_and_normalize(**_context: Any) -> dict[str, int]:
    """Task 2: Clean Bronze files, convert to UTC+7, and write monthly Silver Parquet."""
    from processing.run_silver import run_silver

    results = run_silver()
    success = sum(1 for r in results if r.status == "success")
    failed = len(results) - success
    if results and success == 0:
        raise RuntimeError("Toàn bộ mã HOSE đều thất bại ở bước clean_and_normalize.")
    logger.info(
        "Task clean_and_normalize hoàn tất | success=%d | failed=%d",
        success,
        failed,
    )
    return {"success": success, "failed": failed}


def _task_calculate_indicators(**_context: Any) -> dict[str, int]:
    """Task 3: Compute technical indicators from Silver and upsert into stock_indicators."""
    import polars as pl

    from config.symbols import load_symbols_config
    from ingestion.storage.minio_client import SILVER_BUCKET, MinIOClient
    from processing.run_gold import compute_all_indicators
    from processing.storage.postgres_writer import PostgresGoldWriter

    cfg = load_symbols_config()
    storage = MinIOClient()
    writer = PostgresGoldWriter()

    success = 0
    total_rows = 0
    for symbol in cfg.all_symbols:
        keys = [
            k
            for k in storage.list_objects(bucket=SILVER_BUCKET, prefix=f"{symbol}/")
            if k.endswith(".parquet")
        ]
        if not keys:
            logger.warning("Không có Silver Parquet cho %s — bỏ qua.", symbol)
            continue
        combined = pl.concat(
            [storage.download_parquet(SILVER_BUCKET, k) for k in keys],
            how="vertical",
        )
        indicators_df = compute_all_indicators(combined)
        total_rows += writer.upsert_indicators(indicators_df)
        success += 1

    if cfg.all_symbols and success == 0:
        raise RuntimeError("Không tính được chỉ số Gold cho bất kỳ mã HOSE nào.")
    logger.info(
        "Task calculate_indicators hoàn tất | symbols=%d | rows=%d",
        success,
        total_rows,
    )
    return {"symbols": success, "rows": total_rows}


def _task_detect_signals(**_context: Any) -> dict[str, int]:
    """Task 4: Detect 7 TA signals + HOSE ceiling/floor alerts and upsert stock_signals."""
    import polars as pl

    from config.symbols import load_symbols_config
    from ingestion.storage.minio_client import SILVER_BUCKET, MinIOClient
    from processing.run_gold import compute_all_indicators
    from processing.signals.detector import detect_signals
    from processing.storage.postgres_writer import PostgresGoldWriter

    cfg = load_symbols_config()
    storage = MinIOClient()
    writer = PostgresGoldWriter()

    total_signals = 0
    for symbol in cfg.all_symbols:
        keys = [
            k
            for k in storage.list_objects(bucket=SILVER_BUCKET, prefix=f"{symbol}/")
            if k.endswith(".parquet")
        ]
        if not keys:
            continue
        combined = pl.concat(
            [storage.download_parquet(SILVER_BUCKET, k) for k in keys],
            how="vertical",
        )
        indicators_df = compute_all_indicators(combined)
        signals_df = detect_signals(
            indicators_df,
            latest_only=False,
            hose_limit_pct=cfg.market.price_limit_pct - 0.5,
        )
        total_signals += writer.upsert_signals(signals_df)

    logger.info("Task detect_signals hoàn tất | signals=%d", total_signals)
    return {"signals": total_signals}


with DAG(
    dag_id="daily_stock_pipeline",
    description="Thu thập, làm sạch và tính chỉ số/tín hiệu cuối ngày sàn HOSE (15:30 ICT)",
    default_args=DEFAULT_ARGS,
    schedule="30 15 * * 1-5",
    start_date=pendulum.datetime(2026, 1, 1, tz=LOCAL_TZ),
    catchup=False,
    max_active_runs=1,
    tags=["hose", "batch", "eod", "medallion"],
) as dag:
    fetch_raw_data = PythonOperator(
        task_id="fetch_raw_data",
        python_callable=_task_fetch_raw_data,
    )

    clean_and_normalize = PythonOperator(
        task_id="clean_and_normalize",
        python_callable=_task_clean_and_normalize,
    )

    calculate_indicators = PythonOperator(
        task_id="calculate_indicators",
        python_callable=_task_calculate_indicators,
    )

    detect_signals = PythonOperator(
        task_id="detect_signals",
        python_callable=_task_detect_signals,
    )

    fetch_raw_data >> clean_and_normalize >> calculate_indicators >> detect_signals
