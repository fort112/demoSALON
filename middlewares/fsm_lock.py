from __future__ import annotations

import asyncio
import time
from collections import defaultdict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject

class FSMLockMiddleware(BaseMiddleware):
    def __init__(self):
        self._locks: dict[int, asyncio.Lock] = {}

        # Анти-даблклик для inline-кнопок:
        #   - одинаковые callback_data, нажатые подряд
        #   - слишком частые разные колбэки ("бешеные" клики)
        self._last_cb_ts: dict[tuple[int, str], float] = {}
        self._last_user_cb_ts: dict[int, float] = defaultdict(float)

        # Настройки (сек)
        self.CB_DEBOUNCE_SAME = 1.2  # одинаковый callback_data
        self.CB_DEBOUNCE_ANY = 0.35  # любые колбэки подряд

    def _get_lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    async def __call__(self, handler, event: TelegramObject, data: dict):
        user = data.get("event_from_user")
        if not user:
            return await handler(event, data)

        lock = self._get_lock(user.id)

        # 1) Если пользователь уже в обработке — не ставим в очередь дополнительные колбэки.
        # Это основной фикс для двойных нажатий на inline-кнопки.
        if lock.locked() and isinstance(event, CallbackQuery):
            try:
                # убираем "часики" на кнопке
                await event.answer()
            except Exception:
                pass
            return

        # 2) Дебаунс по колбэкам (даже если лок свободен)
        if isinstance(event, CallbackQuery):
            now = time.monotonic()
            cb_data = event.data or ""

            last_any = self._last_user_cb_ts.get(user.id, 0.0)
            if now - last_any < self.CB_DEBOUNCE_ANY:
                try:
                    await event.answer()
                except Exception:
                    pass
                return

            key = (user.id, cb_data)
            last_same = self._last_cb_ts.get(key, 0.0)
            if cb_data and (now - last_same) < self.CB_DEBOUNCE_SAME:
                try:
                    await event.answer()
                except Exception:
                    pass
                return

            self._last_user_cb_ts[user.id] = now
            if cb_data:
                self._last_cb_ts[key] = now

        async with lock:
            return await handler(event, data)
