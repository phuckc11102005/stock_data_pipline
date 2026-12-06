"""OHLCV data validation utilities before Bronze Layer persistence."""

import logging

import polars as pl

logger = logging.getLogger(__name__)

REQUIRED_OHLCV_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
)
PRICE_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
DEFAULT_MAX_DAILY_RETURN_PCT: float = 20.0


def validate_ohlcv(
    df: pl.DataFrame,
    max_daily_return_pct: float = DEFAULT_MAX_DAILY_RETURN_PCT,
) -> pl.DataFrame:
    """Validate OHLCV DataFrame schema, reject invalid negative values, and log outliers.

    Args:
        df: Input OHLCV Polars DataFrame.
        max_daily_return_pct: Absolute percentage threshold for logging abnormal jumps.

    Returns:
        Validated Polars DataFrame with missing close values forward-filled.

    Raises:
        ValueError: If DataFrame is empty, missing required columns, or contains
            negative prices or negative volume.
    """
    if df.is_empty():
        raise ValueError("DataFrame OHLCV rỗng, không thể validate.")

    missing_columns = [col for col in REQUIRED_OHLCV_COLUMNS if col not in df.columns]
    if missing_columns:
        raise ValueError(f"Thiếu các cột OHLCV bắt buộc: {missing_columns}")

    # 1. Từ chối giá âm
    for col in PRICE_COLUMNS:
        neg_count = df.filter(pl.col(col) < 0).height
        if neg_count > 0:
            logger.error(
                "Phát hiện giá âm ở cột '%s' (%d dòng) — từ chối DataFrame",
                col,
                neg_count,
            )
            raise ValueError(
                f"Phát hiện giá âm không hợp lệ ở cột '{col}' ({neg_count} dòng)."
            )

    # 2. Từ chối khối lượng âm
    neg_vol_count = df.filter(pl.col("volume") < 0).height
    if neg_vol_count > 0:
        logger.error(
            "Phát hiện volume âm (%d dòng) — từ chối DataFrame",
            neg_vol_count,
        )
        raise ValueError(
            f"Phát hiện khối lượng âm không hợp lệ ({neg_vol_count} dòng)."
        )

    # 3. Cảnh báo bất thường (outlier) mà không xoá dữ liệu gốc
    invalid_hl_count = df.filter(pl.col("high") < pl.col("low")).height
    if invalid_hl_count > 0:
        logger.warning(
            "Phát hiện %d dòng có high < low (nghi vấn outlier dữ liệu nguồn).",
            invalid_hl_count,
        )

    zero_close_count = df.filter(pl.col("close") == 0).height
    if zero_close_count > 0:
        logger.warning(
            "Phát hiện %d dòng có giá close = 0.",
            zero_close_count,
        )

    # 4. Forward-fill cột close bị thiếu (và loại bỏ dòng đầu tiên nếu vẫn còn null)
    null_close_before = int(df.get_column("close").null_count())
    validated = df
    if null_close_before > 0:
        logger.warning(
            "Phát hiện %d giá trị null ở cột 'close' — tiến hành forward-fill.",
            null_close_before,
        )
        validated = validated.with_columns(pl.col("close").forward_fill())
        remaining_nulls = int(validated.get_column("close").null_count())
        if remaining_nulls > 0:
            logger.warning(
                "Loại bỏ %d dòng đầu vẫn còn null ở cột 'close' sau forward-fill.",
                remaining_nulls,
            )
            validated = validated.filter(pl.col("close").is_not_null())
            if validated.is_empty():
                raise ValueError(
                    "Toàn bộ giá trị cột 'close' đều null, không còn dữ liệu hợp lệ."
                )

    # 5. Cảnh báo biến động giá bất thường vượt ngưỡng
    if validated.height > 1:
        returns = (
            validated.get_column("close").pct_change().abs() * 100.0
        ).drop_nulls()
        outlier_returns = int((returns > max_daily_return_pct).sum())
        if outlier_returns > 0:
            logger.warning(
                "Phát hiện %d phiên có biến động giá vượt %.1f%% (nghi vấn outlier/chia tách cổ tức).",
                outlier_returns,
                max_daily_return_pct,
            )

    return validated
