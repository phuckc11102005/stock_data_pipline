"""Bronze to Silver OHLCV data cleaner and partition writer for HOSE."""

import logging
from datetime import date, datetime

import polars as pl

from ingestion.storage.minio_client import SILVER_BUCKET, MinIOClient

logger = logging.getLogger(__name__)

ICT_TIMEZONE_NAME: str = "Asia/Ho_Chi_Minh"
PRICE_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
REQUIRED_BRONZE_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
)
SILVER_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "prev_close",
    "pct_change",
    "volume",
    "symbol",
)


def cast_silver_dtypes(
    df: pl.DataFrame,
    symbol: str | None = None,
) -> pl.DataFrame:
    """Standardize OHLCV column dtypes (Float64 prices, Int64 volume, Utf8 symbol).

    Args:
        df: Input Bronze Polars DataFrame.
        symbol: Optional ticker symbol to attach/override as uppercase Utf8.

    Returns:
        DataFrame with standardized column types.

    Raises:
        ValueError: If required columns are missing or symbol cannot be determined.
    """
    missing = [col for col in REQUIRED_BRONZE_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Thiếu cột bắt buộc khi chuyển sang Silver: {missing}")

    if symbol is not None:
        cleaned_symbol = symbol.strip().upper()
        if not cleaned_symbol:
            raise ValueError("symbol không được để trống.")
        symbol_expr = pl.lit(cleaned_symbol).cast(pl.Utf8).alias("symbol")
    elif "symbol" in df.columns:
        symbol_expr = (
            pl.col("symbol").cast(pl.Utf8).str.strip_chars().str.to_uppercase()
        )
    else:
        raise ValueError("Cần cột 'symbol' trong DataFrame hoặc truyền tham số symbol.")

    return df.with_columns(
        [
            pl.col("open").cast(pl.Float64),
            pl.col("high").cast(pl.Float64),
            pl.col("low").cast(pl.Float64),
            pl.col("close").cast(pl.Float64),
            pl.col("volume").fill_null(0).cast(pl.Int64),
            symbol_expr,
        ]
    )


def convert_timestamp_to_utc7(
    df: pl.DataFrame,
    assume_utc: bool = False,
) -> pl.DataFrame:
    """Convert timestamp column to Vietnam timezone (Asia/Ho_Chi_Minh, UTC+7).

    - Timezone-aware datetimes are converted directly to Asia/Ho_Chi_Minh.
    - Naive datetimes are interpreted as UTC when assume_utc=True, or as local
      Vietnam trading timestamps (HOSE/vnstock default) when assume_utc=False.

    Args:
        df: DataFrame containing a 'timestamp' column.
        assume_utc: Whether naive timestamps should be treated as UTC before converting.

    Returns:
        DataFrame with 'timestamp' as Datetime('us', 'Asia/Ho_Chi_Minh').
    """
    ts_dtype = df.schema["timestamp"]

    if ts_dtype == pl.Utf8:
        df = df.with_columns(pl.col("timestamp").str.to_datetime(strict=False))
        ts_dtype = df.schema["timestamp"]
    elif ts_dtype == pl.Date:
        df = df.with_columns(pl.col("timestamp").cast(pl.Datetime("us")))
        ts_dtype = df.schema["timestamp"]

    if isinstance(ts_dtype, pl.Datetime):
        if ts_dtype.time_zone is not None:
            ts_expr = (
                pl.col("timestamp")
                .cast(pl.Datetime("us", ts_dtype.time_zone))
                .dt.convert_time_zone(ICT_TIMEZONE_NAME)
            )
        elif assume_utc:
            ts_expr = (
                pl.col("timestamp")
                .cast(pl.Datetime("us"))
                .dt.replace_time_zone("UTC")
                .dt.convert_time_zone(ICT_TIMEZONE_NAME)
            )
        else:
            ts_expr = (
                pl.col("timestamp")
                .cast(pl.Datetime("us"))
                .dt.replace_time_zone(ICT_TIMEZONE_NAME)
            )
    else:
        ts_expr = (
            pl.col("timestamp")
            .cast(pl.Datetime("us"))
            .dt.replace_time_zone(ICT_TIMEZONE_NAME)
        )

    return df.with_columns(ts_expr.alias("timestamp"))


def deduplicate_and_sort(df: pl.DataFrame) -> pl.DataFrame:
    """Remove duplicate (symbol, timestamp) rows keeping the latest record, and sort."""
    before = df.height
    cleaned = df.unique(subset=["symbol", "timestamp"], keep="last").sort(
        ["symbol", "timestamp"]
    )
    removed = before - cleaned.height
    if removed > 0:
        logger.info("Đã loại bỏ %d dòng trùng lặp theo (symbol, timestamp).", removed)
    return cleaned


def fill_missing_values(df: pl.DataFrame) -> pl.DataFrame:
    """Forward-fill missing OHLC prices per symbol and fill missing volume with 0."""
    return df.with_columns(
        [
            *[
                pl.col(col).forward_fill().over("symbol").alias(col)
                for col in PRICE_COLUMNS
            ],
            pl.col("volume").fill_null(0).cast(pl.Int64).alias("volume"),
        ]
    )


def add_session_change_columns(df: pl.DataFrame) -> pl.DataFrame:
    """Compute previous trading session close and daily percentage change per symbol."""
    with_prev = df.with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close")
    )
    return with_prev.with_columns(
        pl.when(pl.col("prev_close").is_not_null() & (pl.col("prev_close") != 0.0))
        .then(
            (
                (pl.col("close") - pl.col("prev_close")) / pl.col("prev_close") * 100.0
            ).round(4)
        )
        .otherwise(None)
        .cast(pl.Float64)
        .alias("pct_change")
    )


def transform_bronze_to_silver(
    df: pl.DataFrame,
    symbol: str | None = None,
    assume_utc: bool = False,
) -> pl.DataFrame:
    """Run the full Bronze -> Silver cleaning and normalization pipeline.

    Args:
        df: Raw Bronze OHLCV Polars DataFrame.
        symbol: Optional symbol code to set/normalize.
        assume_utc: Whether naive timestamps are UTC (default False for HOSE/vnstock).

    Returns:
        Cleaned Polars DataFrame adhering strictly to SILVER_COLUMNS.

    Raises:
        ValueError: If input DataFrame is empty or invalid.
    """
    if df.is_empty():
        raise ValueError("DataFrame Bronze rỗng, không thể transform sang Silver.")

    result = cast_silver_dtypes(df, symbol=symbol)
    result = convert_timestamp_to_utc7(result, assume_utc=assume_utc)
    result = deduplicate_and_sort(result)
    result = fill_missing_values(result)
    result = add_session_change_columns(result)
    return result.select(list(SILVER_COLUMNS))


def get_last_trading_date(
    df: pl.DataFrame,
    reference_date: date | datetime | None = None,
) -> date:
    """Resolve the most recent actual trading date in Vietnam time (skipping weekends/holidays).

    Args:
        df: Silver (or OHLCV) Polars DataFrame with a 'timestamp' column.
        reference_date: Optional upper-bound date (inclusive). For example, on Monday
            09:00 AM ICT, passing Sunday/Monday resolves Friday's trading session.

    Returns:
        Latest trading session date.

    Raises:
        ValueError: If DataFrame is empty or has no sessions on/before reference_date.
    """
    if df.is_empty() or "timestamp" not in df.columns:
        raise ValueError(
            "Không thể xác định phiên giao dịch gần nhất từ DataFrame rỗng."
        )

    dates_df = df.select(
        pl.col("timestamp").dt.date().alias("trading_date")
    ).drop_nulls()
    if reference_date is not None:
        cutoff = (
            reference_date.date()
            if isinstance(reference_date, datetime)
            else reference_date
        )
        dates_df = dates_df.filter(pl.col("trading_date") <= cutoff)

    if dates_df.is_empty():
        raise ValueError(
            f"Không tìm thấy phiên giao dịch nào trước hoặc bằng {reference_date}."
        )

    latest = dates_df.get_column("trading_date").max()
    if not isinstance(latest, date):
        raise ValueError(f"Giá trị ngày giao dịch không hợp lệ: {latest!r}")
    return latest


def build_silver_path(symbol: str, year: int, month: int) -> str:
    """Build Silver object key: {SYMBOL}/{YYYY}/{MM}/data.parquet.

    Combined with bucket 'silver', full path is:
    silver/{symbol}/{YYYY}/{MM}/data.parquet.
    """
    cleaned_symbol = symbol.strip().upper()
    if not cleaned_symbol:
        raise ValueError("symbol không được để trống khi tạo đường dẫn Silver.")
    if not (1 <= month <= 12):
        raise ValueError(f"Tháng partition phải trong khoảng 1..12, nhận được: {month}")
    return f"{cleaned_symbol}/{year:04d}/{month:02d}/data.parquet"


def save_silver_partitioned(
    df: pl.DataFrame,
    storage: MinIOClient,
    bucket: str = SILVER_BUCKET,
) -> list[str]:
    """Partition a Silver DataFrame by (symbol, year, month) and upload to MinIO.

    Args:
        df: Cleaned Silver DataFrame matching SILVER_COLUMNS.
        storage: MinIOClient instance for Parquet persistence.
        bucket: Destination bucket (defaults to 'silver').

    Returns:
        Sorted list of uploaded MinIO URIs.
    """
    if df.is_empty():
        raise ValueError("Không thể lưu Silver DataFrame rỗng lên MinIO.")

    partitioned = df.with_columns(
        [
            pl.col("timestamp").dt.year().alias("_year"),
            pl.col("timestamp").dt.month().alias("_month"),
        ]
    )

    uploaded_uris: list[str] = []
    for key, group_df in partitioned.partition_by(
        ["symbol", "_year", "_month"], as_dict=True
    ).items():
        sym, year, month = str(key[0]), int(key[1]), int(key[2])
        clean_group = group_df.select(list(SILVER_COLUMNS)).sort("timestamp")
        silver_path = build_silver_path(sym, year, month)
        uri = storage.upload_parquet(clean_group, bucket=bucket, path=silver_path)
        logger.info(
            "Đã lưu Silver partition | symbol=%s | period=%04d-%02d | rows=%d | uri=%s",
            sym,
            year,
            month,
            clean_group.height,
            uri,
        )
        uploaded_uris.append(uri)

    return sorted(uploaded_uris)
