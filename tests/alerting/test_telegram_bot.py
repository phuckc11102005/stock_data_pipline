"""Unit tests for alerting/telegram_bot.py (retry on 429 & non-crashing failures)."""

from typing import Any

import pytest

from alerting.telegram_bot import TelegramBotClient


def test_telegram_bot_sends_message_successfully() -> None:
    """Successful HTTP 200 delivery returns True and passes expected payload."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_transport(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        calls.append((url, payload))
        return 200, '{"ok": true}'

    bot = TelegramBotClient(
        bot_token="test_token",
        default_chat_id="123456",
        retry_base_seconds=0.0,
        transport=_fake_transport,
    )

    assert bot.send_message(text="<b>Test HOSE</b>", parse_mode="HTML") is True
    assert len(calls) == 1
    assert "/bottest_token/sendMessage" in calls[0][0]
    assert calls[0][1]["chat_id"] == "123456"
    assert calls[0][1]["parse_mode"] == "HTML"


def test_telegram_bot_retries_on_429_rate_limit() -> None:
    """HTTP 429 triggers up to 3 attempts with exponential backoff before succeeding."""
    responses = [
        (429, '{"ok": false, "description": "Too Many Requests"}'),
        (429, '{"ok": false, "description": "Too Many Requests"}'),
        (200, '{"ok": true}'),
    ]
    attempts = 0

    def _fake_transport(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        nonlocal attempts
        status, body = responses[attempts]
        attempts += 1
        return status, body

    bot = TelegramBotClient(
        bot_token="test_token",
        default_chat_id="123456",
        max_retries=3,
        retry_base_seconds=0.0,
        transport=_fake_transport,
    )

    assert bot.send_message(text="HOSE Alert") is True
    assert attempts == 3


def test_telegram_bot_does_not_crash_when_api_is_down() -> None:
    """When Telegram API is unreachable, send_message logs error and returns False."""
    attempts = 0

    def _down_transport(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        nonlocal attempts
        attempts += 1
        raise ConnectionError("Telegram API unreachable")

    bot = TelegramBotClient(
        bot_token="test_token",
        default_chat_id="123456",
        max_retries=3,
        retry_base_seconds=0.0,
        transport=_down_transport,
    )

    assert bot.send_message(text="HOSE Alert") is False
    assert attempts == 3

    with pytest.raises(ConnectionError):
        bot.send_message(text="HOSE Alert", raise_on_failure=True)


def test_telegram_bot_skips_empty_message() -> None:
    """Blank messages are ignored without making an HTTP call."""
    called = False

    def _transport(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        nonlocal called
        called = True
        return 200, '{"ok": true}'

    bot = TelegramBotClient(bot_token="t", default_chat_id="1", transport=_transport)
    assert bot.send_message(text="   ") is False
    assert called is False
