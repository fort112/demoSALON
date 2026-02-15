from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

# aiogram exceptions are optional at import time for tooling; in runtime they exist.
try:
    from aiogram.exceptions import TelegramNetworkError, TelegramBadRequest, TelegramRetryAfter
except Exception:  # pragma: no cover
    TelegramNetworkError = TelegramBadRequest = TelegramRetryAfter = Exception  # type: ignore


async def safe_await(
    make_coro: Callable[[], Awaitable[Any]],
    *,
    retries: int = 4,
    base_delay: float = 0.35,
) -> Optional[Any]:
    """
    Run an awaitable-producing callable with simple retry on network-ish Telegram errors.
    Returns result or None if ultimately failed.

    IMPORTANT:
    We accept a *callable* (factory) rather than a coroutine object.
    A coroutine object cannot be awaited twice; retries must create a fresh coroutine.
    """
    for i in range(max(1, retries)):
        try:
            return await make_coro()
        except TelegramRetryAfter as e:
            # Flood control: respect retry_after if present
            delay = getattr(e, "retry_after", None)
            await asyncio.sleep(float(delay) if delay else base_delay * (2 ** i))
        except TelegramNetworkError:
            if i >= retries - 1:
                return None
            await asyncio.sleep(base_delay * (2 ** i))
        except TelegramBadRequest:
            # Includes: query is too old, message to delete not found, etc.
            return None
        except asyncio.TimeoutError:
            if i >= retries - 1:
                return None
            await asyncio.sleep(base_delay * (2 ** i))
        except Exception:
            return None
    return None


async def safe_answer(message: Any, text: str, **kwargs: Any) -> Optional[Any]:
    return await safe_await(lambda: message.answer(text, **kwargs))


async def safe_edit_text(message: Any, text: str, **kwargs: Any) -> Optional[Any]:
    return await safe_await(lambda: message.edit_text(text, **kwargs))


async def safe_delete(bot: Any, chat_id: int, message_id: int) -> Optional[Any]:
    return await safe_await(lambda: bot.delete_message(chat_id=chat_id, message_id=message_id))


async def safe_cb_answer(cb: Any, text: str | None = None, **kwargs: Any) -> Optional[Any]:
    if text is None:
        return await safe_await(lambda: cb.answer(**kwargs))
    return await safe_await(lambda: cb.answer(text, **kwargs))


async def safe_bot_send_message(bot: Any, chat_id: int, text: str, **kwargs: Any) -> Optional[Any]:
    return await safe_await(lambda: bot.send_message(chat_id=chat_id, text=text, **kwargs))
