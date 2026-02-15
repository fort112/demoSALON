from __future__ import annotations
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InputMediaPhoto
from aiogram.fsm.context import FSMContext
from database import Database
from keyboards.portfolio import slider
from keyboards.client import main_menu

router = Router()


async def _safe_delete(bot, chat_id: int, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=int(message_id))
    except Exception:
        pass


async def _cleanup_info_ui(message: Message, state: FSMContext | None) -> None:
    """Удаляет последнее служебное сообщение раздела «Информация и услуги» (прайс/портфолио/отзывы и т.п.)."""
    if state is None:
        return
    try:
        data = await state.get_data()
    except Exception:
        return
    mid = data.get("ui_info_msg_id")
    await _safe_delete(message.bot, message.chat.id, mid)
    try:
        await state.update_data(ui_info_msg_id=None)
    except Exception:
        pass

async def _items(db: Database):
    rows = await db.fetchall("SELECT id,file_id,caption,category FROM portfolio WHERE is_active=1 ORDER BY id DESC")
    return [dict(r) for r in rows]

def _cap(p: dict) -> str:
    cap = (p.get("caption") or "").strip()
    if p.get("category"):
        pref = f"🏷 {p['category']}"
        return (pref + ("\n\n" + cap if cap else "")).strip()
    return cap

@router.message(F.text == "📸 ПОРТФОЛИО")
async def show_portfolio(message: Message, db: Database, state: FSMContext | None = None):
    # делаем портфолио «служебным» сообщением раздела «Информация и услуги», чтобы оно удалялось при переключении
    await _cleanup_info_ui(message, state)
    items = await _items(db)
    if not items:
        return await message.answer("Портфолио пока пусто.")
    p = items[0]
    msg = await message.answer_photo(p["file_id"], caption=_cap(p), reply_markup=slider(0, len(items)))
    if state is not None:
        try:
            await state.update_data(ui_info_msg_id=msg.message_id)
        except Exception:
            pass

@router.callback_query(F.data.startswith("pf:"))
async def nav(cb: CallbackQuery, db: Database):
    parts = cb.data.split(":")
    action = parts[1]
    if action == "noop":
        return await cb.answer()
    if action == "exit":
        # убрать сообщение портфолио, чтобы не оставалось в чате
        try:
            await cb.message.delete()
        except Exception:
            pass
        await cb.message.answer("Главное меню 👇", reply_markup=main_menu())
        await cb.answer()
        return
    items = await _items(db)
    if not items:
        await cb.answer("Портфолио пусто")
        return
    idx = int(parts[2]) if len(parts) > 2 else 0
    if action == "next":
        idx = (idx + 1) % len(items)
    elif action == "prev":
        idx = (idx - 1) % len(items)
    p = items[idx]
    await cb.message.edit_media(InputMediaPhoto(media=p["file_id"], caption=_cap(p)), reply_markup=slider(idx, len(items)))
    await cb.answer()
