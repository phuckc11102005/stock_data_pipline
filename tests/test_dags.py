"""DAG integrity, schedule, timezone, and failure callback tests."""

import importlib
import sys
import types
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

from pytest_mock import MockerFixture
from sqlalchemy import create_engine, text

from alerting.telegram_bot import TelegramBotClient
from orchestration.dags.callbacks import format_dag_failure_message, notify_dag_failure


@contextmanager
def _airflow_import_env() -> Any:
    """Provide lightweight Airflow/pendulum stubs only when apache-airflow is absent."""
    try:
        import airflow  # noqa: F401
        import pendulum  # noqa: F401

        yield
        return
    except ImportError:
        pass

    active_dag: list[Any] = []

    class _StubTZ:
        def __init__(self, name: str) -> None:
            self.name = name

    class _StubDateTime:
        def __init__(self, year: int, month: int, day: int, tz: _StubTZ) -> None:
            self.year = year
            self.month = month
            self.day = day
            self.tz = tz

    class _StubDAG:
        def __init__(self, **kwargs: Any) -> None:
            self.dag_id: str = kwargs["dag_id"]
            self.schedule: str = kwargs["schedule"]
            self.start_date: Any = kwargs["start_date"]
            self.catchup: bool = kwargs["catchup"]
            self.default_args: dict[str, Any] = kwargs["default_args"]
            self.tags: list[str] = kwargs.get("tags", [])
            self.task_dict: dict[str, Any] = {}

        def __enter__(self) -> "_StubDAG":
            active_dag.append(self)
            return self

        def __exit__(self, *_exc: Any) -> None:
            active_dag.pop()

    class _StubPythonOperator:
        def __init__(self, task_id: str, python_callable: Any, **_kw: Any) -> None:
            self.task_id = task_id
            self.python_callable = python_callable
            self.downstream_task_ids: set[str] = set()
            self.upstream_task_ids: set[str] = set()
            if active_dag:
                active_dag[-1].task_dict[task_id] = self

        def __rshift__(self, other: "_StubPythonOperator") -> "_StubPythonOperator":
            self.downstream_task_ids.add(other.task_id)
            other.upstream_task_ids.add(self.task_id)
            return other

    pendulum_mod = types.ModuleType("pendulum")
    pendulum_mod.timezone = _StubTZ  # type: ignore[attr-defined]
    pendulum_mod.datetime = _StubDateTime  # type: ignore[attr-defined]

    airflow_mod = types.ModuleType("airflow")
    airflow_mod.DAG = _StubDAG  # type: ignore[attr-defined]
    operators_mod = types.ModuleType("airflow.operators")
    python_op_mod = types.ModuleType("airflow.operators.python")
    python_op_mod.PythonOperator = _StubPythonOperator  # type: ignore[attr-defined]

    injected = {
        "pendulum": pendulum_mod,
        "airflow": airflow_mod,
        "airflow.operators": operators_mod,
        "airflow.operators.python": python_op_mod,
    }
    previous = {k: sys.modules.get(k) for k in injected}
    sys.modules.update(injected)
    try:
        yield
    finally:
        for mod_name in (
            "orchestration.dags.daily_stock_pipeline",
            "orchestration.dags.morning_hose_briefing",
        ):
            sys.modules.pop(mod_name, None)
        for key, old_val in previous.items():
            if old_val is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old_val


def _has_cycle(task_dict: dict[str, Any]) -> bool:
    """Return True if the directed task dependency graph contains any cycle."""
    visited: set[str] = set()
    in_stack: set[str] = set()

    def _dfs(node: str) -> bool:
        visited.add(node)
        in_stack.add(node)
        for nxt in task_dict[node].downstream_task_ids:
            if nxt in in_stack or (nxt not in visited and _dfs(nxt)):
                return True
        in_stack.remove(node)
        return False

    return any(node not in visited and _dfs(node) for node in task_dict)


def test_daily_stock_pipeline_dag_integrity() -> None:
    """DAG 1 runs at 15:30 Mon-Fri Asia/Ho_Chi_Minh with 4 sequential acyclic tasks."""
    with _airflow_import_env():
        mod = importlib.import_module("orchestration.dags.daily_stock_pipeline")
        dag = mod.dag

        assert dag.dag_id == "daily_stock_pipeline"
        assert dag.schedule == "30 15 * * 1-5"
        assert dag.start_date.tz.name == "Asia/Ho_Chi_Minh"
        assert dag.catchup is False
        assert dag.default_args["retries"] == 3
        assert dag.default_args["retry_exponential_backoff"] is True
        assert dag.default_args["on_failure_callback"] is notify_dag_failure

        expected_tasks = [
            "fetch_raw_data",
            "clean_and_normalize",
            "calculate_indicators",
            "detect_signals",
        ]
        assert list(dag.task_dict.keys()) == expected_tasks
        assert dag.task_dict["fetch_raw_data"].downstream_task_ids == {
            "clean_and_normalize"
        }
        assert dag.task_dict["clean_and_normalize"].downstream_task_ids == {
            "calculate_indicators"
        }
        assert dag.task_dict["calculate_indicators"].downstream_task_ids == {
            "detect_signals"
        }
        assert dag.task_dict["detect_signals"].downstream_task_ids == set()
        assert _has_cycle(dag.task_dict) is False


def test_morning_hose_briefing_dag_integrity_and_freshness_check(
    mocker: MockerFixture,
) -> None:
    """DAG 2 runs at 09:00 Mon-Fri Asia/Ho_Chi_Minh and refreshes stale/empty Gold DB."""
    with _airflow_import_env():
        mod = importlib.import_module("orchestration.dags.morning_hose_briefing")
        dag = mod.dag

        assert dag.dag_id == "morning_hose_briefing"
        assert dag.schedule == "0 9 * * 1-5"
        assert dag.start_date.tz.name == "Asia/Ho_Chi_Minh"
        assert dag.catchup is False
        assert dag.default_args["retries"] == 3
        assert dag.default_args["on_failure_callback"] is notify_dag_failure
        assert list(dag.task_dict.keys()) == [
            "ensure_latest_data",
            "send_morning_briefing",
        ]
        assert dag.task_dict["ensure_latest_data"].downstream_task_ids == {
            "send_morning_briefing"
        }
        assert _has_cycle(dag.task_dict) is False

        # Fresh Friday data checked on Monday 09:00 -> no refresh needed
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE stock_indicators (timestamp TEXT NOT NULL, symbol TEXT)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO stock_indicators VALUES ('2026-10-23 15:00:00+0700', 'FPT')"
                )
            )

        res_fresh = mod.ensure_latest_gold_data(
            engine=engine,
            reference_date=date(2026, 10, 26),  # Monday
        )
        assert res_fresh == {"refreshed": False, "latest_session": "2026-10-23"}

        # Empty DB -> triggers catch-up Bronze -> Silver -> Gold
        empty_engine = create_engine("sqlite:///:memory:")
        with empty_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE stock_indicators (timestamp TEXT NOT NULL, symbol TEXT)"
                )
            )

        mock_ing = mocker.patch("ingestion.run_ingestion.run_ingestion")
        mock_sil = mocker.patch("processing.run_silver.run_silver")
        mock_gold = mocker.patch("processing.run_gold.run_gold")

        res_stale = mod.ensure_latest_gold_data(
            engine=empty_engine,
            reference_date=date(2026, 10, 26),
        )
        assert res_stale["refreshed"] is True
        mock_ing.assert_called_once()
        mock_sil.assert_called_once()
        mock_gold.assert_called_once()


def test_notify_dag_failure_sends_telegram_alert_with_log_link() -> None:
    """on_failure_callback sends Telegram message with DAG, task, ICT time, and log link."""
    sent: list[dict[str, Any]] = []

    def _mock_transport(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        sent.append(payload)
        return 200, '{"ok": true}'

    bot = TelegramBotClient(
        bot_token="tok",
        default_chat_id="-1001",
        retry_base_seconds=0.0,
        transport=_mock_transport,
    )

    class _FakeTI:
        dag_id = "daily_stock_pipeline"
        task_id = "fetch_raw_data"
        log_url = "http://localhost:8080/log?dag_id=daily_stock_pipeline&task_id=fetch_raw_data"

    ok = notify_dag_failure(
        {
            "task_instance": _FakeTI(),
            "logical_date": datetime(2026, 10, 23, 8, 30, tzinfo=UTC),
            "exception": RuntimeError("vnstock 429 rate limit"),
        },
        bot_client=bot,
    )

    assert ok is True
    assert len(sent) == 1
    body = sent[0]["text"]
    assert "daily_stock_pipeline" in body
    assert "fetch_raw_data" in body
    assert "15:30:00 ICT" in body
    assert "vnstock 429 rate limit" in body
    assert "http://localhost:8080/log" in body

    fallback = format_dag_failure_message(
        dag_id="morning_hose_briefing",
        task_id="send_morning_briefing",
        logical_date=None,
        exception="Timeout",
    )
    assert "/dags/morning_hose_briefing/grid" in fallback
