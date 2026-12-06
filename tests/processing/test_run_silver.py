"""Unit tests for processing/run_silver.py orchestration entrypoint."""

from datetime import datetime
from pathlib import Path

import polars as pl
from pytest_mock import MockerFixture

from processing.run_silver import run_silver, select_latest_bronze_object


def test_select_latest_bronze_object() -> None:
    """Latest ISO-dated Bronze Parquet key is chosen chronologically."""
    keys = [
        "FPT/2026-10-20/raw.parquet",
        "FPT/2026-10-23/raw.parquet",
        "FPT/2026-10-21/raw.parquet",
        "FPT/README.txt",
    ]
    assert select_latest_bronze_object(keys) == "FPT/2026-10-23/raw.parquet"
    assert select_latest_bronze_object([]) is None


def test_run_silver_processes_latest_bronze_and_isolates_failures(
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """run_silver transforms valid symbols to Silver and isolates missing Bronze data."""
    symbols_yaml = tmp_path / "symbols.yaml"
    symbols_yaml.write_text(
        """
market:
  exchange: HOSE
indices:
  - symbol: VNINDEX
    name: VN-Index
watchlist:
  - symbol: FPT
    name: FPT Corp
""".strip(),
        encoding="utf-8",
    )

    sample_bronze = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 22, 15, 0),
                datetime(2026, 10, 23, 15, 0),
            ],
            "open": [95000.0, 96000.0],
            "high": [96500.0, 97500.0],
            "low": [94500.0, 95500.0],
            "close": [96000.0, 97000.0],
            "volume": [1_500_000, 1_800_000],
            "symbol": ["FPT", "FPT"],
        }
    )

    mock_storage = mocker.MagicMock()

    def _list_objects(bucket: str, prefix: str = "") -> list[str]:
        if prefix == "FPT/":
            return ["FPT/2026-10-23/raw.parquet"]
        return []

    mock_storage.list_objects.side_effect = _list_objects
    mock_storage.download_parquet.return_value = sample_bronze
    mock_storage.upload_parquet.side_effect = lambda df, bucket, path: (
        f"minio://{bucket}/{path}"
    )

    results = run_silver(symbols_path=symbols_yaml, storage=mock_storage)
    by_symbol = {item.symbol: item for item in results}

    assert by_symbol["FPT"].status == "success"
    assert by_symbol["FPT"].rows == 2
    assert by_symbol["FPT"].silver_uris == ["minio://silver/FPT/2026/10/data.parquet"]
    assert by_symbol["VNINDEX"].status == "failed"
    assert "Không tìm thấy file Bronze" in (by_symbol["VNINDEX"].error or "")
