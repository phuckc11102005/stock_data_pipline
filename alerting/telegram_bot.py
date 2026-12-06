"""Telegram Bot client with tenacity retry and non-crashing error handling."""

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from alerting.templates import MAX_TELEGRAM_MESSAGE_LENGTH, split_telegram_message
from config.settings import settings

logger = logging.getLogger(__name__)

DEFAULT_TELEGRAM_RETRIES: int = 3
TELEGRAM_API_BASE_URL: str = "https://api.telegram.org"


class TelegramAPIError(Exception):
    """Base exception raised on Telegram Bot API errors."""


class TelegramRateLimitError(TelegramAPIError):
    """Raised when Telegram returns HTTP 429 Too Many Requests."""


TransportFn = Callable[[str, dict[str, Any], float], tuple[int, str]]


def _default_http_transport(
    url: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> tuple[int, str]:
    """Send JSON POST request to Telegram Bot API via stdlib urllib."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status_code = int(getattr(resp, "status", 200))
            response_text = resp.read().decode("utf-8", errors="replace")
            return status_code, response_text
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return int(exc.code), error_body


def _log_retry(retry_state: RetryCallState) -> None:
    """Log retry attempts when Telegram API throttles or times out."""
    wait_sec = retry_state.next_action.sleep if retry_state.next_action else 0.0
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    logger.warning(
        "Retry gửi tin nhắn Telegram sau %.1fs | attempt=%d | error=%s",
        wait_sec,
        retry_state.attempt_number,
        exc,
    )


class TelegramBotClient:
    """Client for delivering HOSE briefings and alerts via Telegram Bot API."""

    def __init__(
        self,
        bot_token: str | None = None,
        default_chat_id: str | None = None,
        max_retries: int = DEFAULT_TELEGRAM_RETRIES,
        retry_base_seconds: float = 1.0,
        timeout_seconds: float = 10.0,
        transport: TransportFn | None = None,
    ) -> None:
        """Initialize TelegramBotClient.

        Args:
            bot_token: Telegram Bot token from @BotFather (defaults to settings).
            default_chat_id: Target chat/group/channel ID (defaults to settings).
            max_retries: Maximum retry attempts on HTTP 429 or transient network errors.
            retry_base_seconds: Base backoff delay in seconds (1->2->4s).
            timeout_seconds: HTTP request timeout in seconds.
            transport: Optional injectable HTTP POST callable for unit testing.
        """
        self.bot_token = bot_token or settings.telegram_bot_token
        self.default_chat_id = default_chat_id or settings.telegram_chat_id
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.timeout_seconds = timeout_seconds
        self.transport: TransportFn = transport or _default_http_transport

    def _send_single_chunk(
        self,
        chat_id: str,
        text: str,
        parse_mode: str,
    ) -> None:
        """Send one Telegram message chunk with retry on 429 / transient network errors."""
        url = f"{TELEGRAM_API_BASE_URL}/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }

        def _attempt() -> None:
            status_code, body = self.transport(url, payload, self.timeout_seconds)
            if status_code == 429:
                raise TelegramRateLimitError(f"Telegram rate limit (HTTP 429): {body}")
            if status_code >= 500:
                raise ConnectionError(
                    f"Telegram server error (HTTP {status_code}): {body}"
                )
            if status_code >= 400:
                raise TelegramAPIError(
                    f"Telegram client error (HTTP {status_code}): {body}"
                )

        retrying = Retrying(
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(multiplier=self.retry_base_seconds, exp_base=2),
            retry=retry_if_exception_type(
                (
                    TelegramRateLimitError,
                    ConnectionError,
                    TimeoutError,
                    urllib.error.URLError,
                )
            ),
            before_sleep=_log_retry,
            reraise=True,
        )
        retrying(_attempt)

    def send_message(
        self,
        chat_id: str | None = None,
        text: str = "",
        parse_mode: str = "HTML",
        raise_on_failure: bool = False,
    ) -> bool:
        """Send a Telegram message (auto-splitting if > 4096 chars).

        Does not crash the caller when Telegram API is down unless raise_on_failure=True.

        Args:
            chat_id: Target chat ID (defaults to default_chat_id from settings).
            text: Message body to send.
            parse_mode: Telegram parse mode ('HTML' or 'Markdown').
            raise_on_failure: Re-raise exception on failure when True.

        Returns:
            True if all message chunks were delivered successfully, False otherwise.
        """
        target_chat_id = chat_id or self.default_chat_id
        if not text.strip():
            logger.warning("Bỏ qua gửi tin nhắn Telegram vì nội dung rỗng.")
            return False

        chunks = split_telegram_message(text, max_length=MAX_TELEGRAM_MESSAGE_LENGTH)
        try:
            for chunk in chunks:
                self._send_single_chunk(
                    chat_id=target_chat_id,
                    text=chunk,
                    parse_mode=parse_mode,
                )
        except Exception as exc:
            logger.error(
                "Không thể gửi tin nhắn Telegram tới chat_id=%s: %s",
                target_chat_id,
                exc,
            )
            if raise_on_failure:
                raise
            return False

        logger.info(
            "Đã gửi tin nhắn Telegram thành công | chat_id=%s | chunks=%d",
            target_chat_id,
            len(chunks),
        )
        return True


def send_message(
    chat_id: str,
    text: str,
    parse_mode: str = "HTML",
    bot_token: str | None = None,
) -> bool:
    """Module-level convenience helper matching ALERT-02 interface."""
    client = TelegramBotClient(bot_token=bot_token, default_chat_id=chat_id)
    return client.send_message(chat_id=chat_id, text=text, parse_mode=parse_mode)
