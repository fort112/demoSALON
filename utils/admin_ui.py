from __future__ import annotations

from typing import Any, Optional

from aiogram.types import Message
from aiogram.fsm.context import FSMContext

ADMIN_UI_KEY = "admin_ui_msgs"
DEFAULT_LIMIT = 300
async def admin_soft_clear(state: Optional[FSMContext]) -> None:
    """Очищает FSM-состояние, но сохраняет данные админки (списки служебных сообщений и т.п.).
    Нужен, чтобы '❌ Закрыть админку' мог удалить ВСЁ, даже если внутри админки были шаги со state.clear().
    """
    if state is None:
        return
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    keep: dict[str, Any] = {}
    # Сохраняем все ключи, относящиеся к админке
    for k, v in (data or {}).items():
        if k == ADMIN_UI_KEY or (isinstance(k, str) and k.startswith("admin_")):
            keep[k] = v

    try:
        await state.clear()
    except Exception:
        try:
            await state.set_state(None)
        except Exception:
            pass

    if keep:
        try:
            await state.update_data(**keep)
        except Exception:
            pass



async def track_admin_ui_msg(state: Optional[FSMContext], message_id: int, limit: int = DEFAULT_LIMIT) -> None:
    """Remember admin UI message ids so they can be deleted on 'Close admin panel'."""
    if state is None:
        return
    if not isinstance(message_id, int) or message_id <= 0:
        return
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    ids = list((data or {}).get(ADMIN_UI_KEY, []) or [])
    if message_id not in ids:
        ids.append(message_id)
    # keep tail
    if limit and isinstance(limit, int) and limit > 0:
        ids = ids[-limit:]
    try:
        await state.update_data(**{ADMIN_UI_KEY: ids})
    except Exception:
        pass


async def admin_answer(message: Message, state: Optional[FSMContext], *args: Any, **kwargs: Any) -> Message:
    """Send a service message to admin and automatically track it."""
    m = await message.answer(*args, **kwargs)
    try:
        await track_admin_ui_msg(state, m.message_id)
    except Exception:
        pass
    return m


async def admin_answer_photo(message: Message, state: Optional[FSMContext], *args: Any, **kwargs: Any) -> Message:
    m = await message.answer_photo(*args, **kwargs)
    try:
        await track_admin_ui_msg(state, m.message_id)
    except Exception:
        pass
    return m


async def admin_answer_video(message: Message, state: Optional[FSMContext], *args: Any, **kwargs: Any) -> Message:
    m = await message.answer_video(*args, **kwargs)
    try:
        await track_admin_ui_msg(state, m.message_id)
    except Exception:
        pass
    return m
