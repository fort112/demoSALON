from __future__ import annotations

import asyncio

from typing import Any, Iterable, Optional

from aiogram import Bot


_UI_LIST_KEY = "ui_message_ids"


async def track_ui_message(state, message_id: int) -> None:
    """Сохраняем message_id 'экранов' бота, чтобы потом можно было удалить их при возврате в главное меню."""
    if state is None or not message_id:
        return
    data = await state.get_data()
    ids = list(data.get(_UI_LIST_KEY, []) or [])
    if message_id not in ids:
        ids.append(int(message_id))
    # ограничим рост списка на всякий случай
    ids = ids[-50:]
    await state.update_data(**{_UI_LIST_KEY: ids})


def _collect_message_ids_from_state(data: dict[str, Any]) -> list[int]:
    ids: list[int] = []
    # список UI сообщений
    raw = data.get(_UI_LIST_KEY, []) or []
    for x in raw:
        try:
            ids.append(int(x))
        except Exception:
            pass

    # одиночные msg_id, которые проект уже хранит (move_appts_msg_id и т.п.)
    for k, v in data.items():
        if not isinstance(k, str):
            continue
        if k.endswith("_msg_id") or k.endswith("_message_id"):
            try:
                ids.append(int(v))
            except Exception:
                pass

    # уникализируем, сохраняя порядок
    seen = set()
    out = []
    for mid in ids:
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


async def cleanup_ui_messages(bot: Bot, chat_id: int, state) -> None:
    """Удаляет сохранённые UI-сообщения бота и очищает их из FSM state."""
    if state is None:
        return
    data = await state.get_data()
    ids = _collect_message_ids_from_state(data)
    # Удаление сообщений — это сетевые запросы. Делаем параллельно, чтобы UI не "тормозил".
    # Небольшими пачками, чтобы не упереться в лимиты Telegram.
    BATCH = 10
    for i in range(0, len(ids), BATCH):
        batch = ids[i : i + BATCH]
        tasks = [bot.delete_message(chat_id=chat_id, message_id=mid) for mid in batch]
        await asyncio.gather(*tasks, return_exceptions=True)

    # очищаем ключи
    to_clear = {_UI_LIST_KEY: []}
    for k in list(data.keys()):
        if isinstance(k, str) and (k.endswith("_msg_id") or k.endswith("_message_id")):
            to_clear[k] = None
    await state.update_data(**to_clear)
