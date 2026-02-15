from __future__ import annotations

from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext

_UI_KEY = "ui_message_id"

async def _get_ui_id(state: FSMContext) -> int | None:
    data = await state.get_data()
    return data.get(_UI_KEY)

async def _set_ui_id(state: FSMContext, message_id: int) -> None:
    await state.update_data(**{_UI_KEY: message_id})

async def render_ui(event: Message | CallbackQuery, state: FSMContext, text: str, reply_markup=None) -> None:
    """Render content into a single UI message using edit_text when possible."""
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=reply_markup)
        except Exception:
            msg = await event.message.answer(text, reply_markup=reply_markup)
            await _set_ui_id(state, msg.message_id)
        await event.answer()
        return

    # Message
    ui_id = await _get_ui_id(state)
    if ui_id:
        try:
            await event.bot.edit_message_text(
                chat_id=event.chat.id,
                message_id=ui_id,
                text=text,
                reply_markup=reply_markup,
            )
            return
        except Exception:
            pass

    msg = await event.answer(text, reply_markup=reply_markup)
    await _set_ui_id(state, msg.message_id)
