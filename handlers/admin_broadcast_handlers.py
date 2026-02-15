from __future__ import annotations

from utils.admin_ui import admin_answer, admin_answer_photo, admin_answer_video, track_admin_ui_msg
import asyncio
import logging

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter, TelegramNetworkError

from config import Config
from database import Database
from states.admin_states import Broadcast
from keyboards.inline import broadcast_type_kb, broadcast_confirm_kb, broadcast_need_text_kb, broadcast_cancel_kb
from keyboards.admin import admin_menu

log = logging.getLogger(__name__)
router = Router()

async def _remember_admin_ui_msg(state: FSMContext, message_id: int) -> None:
    """Сохраняем id служебных сообщений админки, чтобы потом удалить при 'Закрыть админку'."""
    if not isinstance(message_id, int) or message_id <= 0:
        return
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    ids = list(data.get("admin_ui_msgs", []) or [])
    if message_id not in ids:
        ids.append(message_id)
    # ограничим размер, чтобы не раздувать state
    ids = ids[-300:]
    try:
        await state.update_data(admin_ui_msgs=ids)
    except Exception:
        pass


async def _admin_soft_clear(state: FSMContext):
    """Очищает FSM, но сохраняет служебные данные админки (id сообщений и т.п.),
    чтобы "Закрыть админку" мог удалить всё, что админ открывал в этой сессии.
    """
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    keep = {}
    for k in ("admin_ui_msgs"):
        if k in (data or {}):
            keep[k] = data.get(k)

    # Сбрасываем состояние и данные FSM (НО НЕ рекурсией!)
    try:
        await state.clear()
    except Exception:
        # на всякий случай: если clear недоступен/падает
        try:
            await state.set_state(None)
        except Exception:
            pass

    if keep:
        try:
            await state.update_data(**keep)
        except Exception:
            pass



def is_admin(user_id: int, config: Config) -> bool:
    return user_id in getattr(config, "admin_ids", [])


# ---------- Entry points ----------

@router.callback_query(F.data == "admin:broadcast")
async def broadcast_entry(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    await _admin_soft_clear(state)
    await state.set_state(Broadcast.choosing_type)

    try:
        await cb.message.edit_text(
            "📣 Рассылка\n\nВыбери тип сообщения:",
            reply_markup=broadcast_type_kb(),
        )
        await _remember_admin_ui_msg(state, cb.message.message_id)
    except TelegramBadRequest:
        sent = await admin_answer(cb.message, state, "📣 Рассылка\n\nВыбери тип сообщения:", reply_markup=broadcast_type_kb())
        await _remember_admin_ui_msg(state, sent.message_id)

    await cb.answer()


@router.message(F.text == "📣 Рассылка")
async def broadcast_entry_reply(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    await _admin_soft_clear(state)
    await state.set_state(Broadcast.choosing_type)
    sent = await admin_answer(message, state, "📣 Рассылка\n\nВыбери тип сообщения:", reply_markup=broadcast_type_kb())
    await _remember_admin_ui_msg(state, sent.message_id)


# ---------- Choose type ----------

@router.callback_query(Broadcast.choosing_type, F.data.startswith("bc:type:"))
async def broadcast_choose_type(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    bc_type = cb.data.split(":")[-1]
    await state.update_data(bc_type=bc_type, file_id=None, text=None)

    if bc_type == "text":
        await state.set_state(Broadcast.waiting_content)
        await cb.message.edit_text("✉️ Отправь текст рассылки одним сообщением.", reply_markup=broadcast_cancel_kb())
        await _remember_admin_ui_msg(state, cb.message.message_id)
        # NOTE: второй месседж только чтобы была кнопка отмены в чате, не обязательно
        await cb.answer()
        return

    if bc_type == "photo":
        prompt = "🖼 Отправь фото (можно сразу с текстом в подписи)."
    elif bc_type == "video":
        prompt = "🎥 Отправь видео (можно сразу с текстом в подписи)."
    else:
        prompt = "🎬 Отправь кружочек (video note).\nТекст к нему добавим отдельным сообщением (по желанию)."

    await state.set_state(Broadcast.waiting_content)
    await cb.message.edit_text(prompt, reply_markup=broadcast_cancel_kb())
    await _remember_admin_ui_msg(state, cb.message.message_id)
    await cb.answer()


# ---------- Receive content ----------

@router.message(Broadcast.waiting_content)
async def broadcast_receive_content(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return

    data = await state.get_data()
    bc_type = data.get("bc_type")

    if bc_type == "text":
        if not message.text:
            return await admin_answer(message, state, "Отправь именно текст одним сообщением.")
        await state.update_data(text=message.text)
        await state.set_state(Broadcast.confirm)
        return await _broadcast_preview(message, state)

    if bc_type == "photo":
        if not message.photo:
            return await admin_answer(message, state, "Нужно фото. Пришли изображение (можно с подписью).")
        file_id = message.photo[-1].file_id
        caption = message.caption or None
        await state.update_data(file_id=file_id, text=caption)
        if caption:
            await state.set_state(Broadcast.confirm)
            return await _broadcast_preview(message, state)
        await state.set_state(Broadcast.waiting_text)
        sent = await admin_answer(message, state, "Добавить текст к фото?", reply_markup=broadcast_need_text_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    if bc_type == "video":
        if not message.video:
            return await admin_answer(message, state, "Нужно видео. Пришли видео (можно с подписью).")
        file_id = message.video.file_id
        caption = message.caption or None
        await state.update_data(file_id=file_id, text=caption)
        if caption:
            await state.set_state(Broadcast.confirm)
            return await _broadcast_preview(message, state)
        await state.set_state(Broadcast.waiting_text)
        sent = await admin_answer(message, state, "Добавить текст к видео?", reply_markup=broadcast_need_text_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    if bc_type == "video_note":
        if not message.video_note:
            return await admin_answer(message, state, "Нужен кружочек (video note). Пришли кружочек.")
        file_id = message.video_note.file_id
        await state.update_data(file_id=file_id, text=None)
        await state.set_state(Broadcast.waiting_text)
        sent = await admin_answer(message, state, "Добавить текст к кружочку отдельным сообщением?", reply_markup=broadcast_need_text_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    await admin_answer(message, state, "Не понял тип рассылки. Попробуй заново: /admin")


# ---------- Optional text ----------

@router.callback_query(Broadcast.waiting_text, F.data == "bc:skip_text")
async def broadcast_skip_text(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    await state.update_data(text=None)
    await state.set_state(Broadcast.confirm)
    await cb.answer()
    # preview in chat (new messages)
    await _broadcast_preview(cb.message, state)


@router.message(Broadcast.waiting_text)
async def broadcast_receive_text(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    if not message.text:
        sent = await admin_answer(message, state, "Отправь текст обычным сообщением, или нажми «Без текста».", reply_markup=broadcast_need_text_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    await state.update_data(text=message.text)
    await state.set_state(Broadcast.confirm)
    await _broadcast_preview(message, state)


# ---------- Preview + send ----------

async def _broadcast_preview(message_or_cbmsg: Message, state: FSMContext):
    data = await state.get_data()
    bc_type = data.get("bc_type")
    file_id = data.get("file_id")
    text = data.get("text")

    sent0 = await message_or_cbmsg.answer("👀 Предпросмотр рассылки (как увидят клиенты):")
    await _remember_admin_ui_msg(state, sent0.message_id)

    if bc_type == "text":
        sent = await message_or_cbmsg.answer(text or "", reply_markup=broadcast_confirm_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    if bc_type == "photo":
        sent = await message_or_cbmsg.answer_photo(file_id, caption=text or "", reply_markup=broadcast_confirm_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    if bc_type == "video":
        sent = await message_or_cbmsg.answer_video(file_id, caption=text or "", reply_markup=broadcast_confirm_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

    if bc_type == "video_note":
        # кружочек без подписи; текст (если есть) отправим отдельно
        sent_vn = await message_or_cbmsg.answer_video_note(file_id)
        await _remember_admin_ui_msg(state, sent_vn.message_id)

        sent = await message_or_cbmsg.answer(text or "Без текста", reply_markup=broadcast_confirm_kb())
        await _remember_admin_ui_msg(state, sent.message_id)
        return

@router.callback_query(Broadcast.confirm, F.data == "bc:send")
async def broadcast_send(cb: CallbackQuery, state: FSMContext, db: Database, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    data = await state.get_data()
    bc_type = data.get("bc_type")
    file_id = data.get("file_id")
    text = data.get("text")

    await cb.answer()
    await cb.message.edit_text("🚀 Начинаю рассылку всем клиентам...")

    ids = await db.get_all_client_telegram_ids()
    total = len(ids)

    sent = 0
    failed = 0
    blocked = 0

    bot = cb.bot

    for i, uid in enumerate(ids, start=1):
        try:
            if bc_type == "text":
                await bot.send_message(uid, text or "")
            elif bc_type == "photo":
                await bot.send_photo(uid, file_id, caption=text or "")
            elif bc_type == "video":
                await bot.send_video(uid, file_id, caption=text or "")
            elif bc_type == "video_note":
                await bot.send_video_note(uid, file_id)
                if text:
                    await bot.send_message(uid, text)
            else:
                raise RuntimeError(f"Unknown bc_type={bc_type}")

            sent += 1
            await asyncio.sleep(0.05)

        except TelegramRetryAfter as e:
            # Telegram попросил подождать
            await asyncio.sleep(float(getattr(e, "retry_after", 2)) + 0.5)
            failed += 1
        except TelegramForbiddenError:
            blocked += 1
            failed += 1
            try:
                await db.mark_user_blocked(uid)
            except Exception:
                pass
        except (TelegramNetworkError, TelegramBadRequest) as e:
            failed += 1
            log.warning("Broadcast send failed to %s: %s", uid, e)
        except Exception as e:
            failed += 1
            log.exception("Broadcast unexpected error to %s: %s", uid, e)

    await _admin_soft_clear(state)

    await admin_answer(cb.message, state, 
        f"✅ Рассылка завершена.\n\n"
        f"Всего клиентов: {total}\n"
        f"Отправлено: {sent}\n"
        f"Не доставлено: {failed}\n"
        f"Заблокировали бота: {blocked}",
        reply_markup=admin_menu(),
    )


@router.callback_query(F.data == "bc:cancel")
async def broadcast_cancel(cb: CallbackQuery, state: FSMContext, config: Config):
    """Кнопка «Отмена» в рассылке работает как «назад на шаг»."""
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    cur = await state.get_state()
    data = await state.get_data()
    bc_type = data.get("bc_type")

    # 1) Ждём контент -> назад к выбору типа
    if cur == Broadcast.waiting_content.state:
        await state.update_data(bc_type=None, file_id=None, text=None)
        await state.set_state(Broadcast.choosing_type)
        try:
            await cb.message.edit_text(
                "📣 Рассылка\n\nВыбери тип сообщения:",
                reply_markup=broadcast_type_kb(),
            )
            await _remember_admin_ui_msg(state, cb.message.message_id)
        except TelegramBadRequest:
            sent = await admin_answer(cb.message, state, 
                "📣 Рассылка\n\nВыбери тип сообщения:",
                reply_markup=broadcast_type_kb(),
            )
            await _remember_admin_ui_msg(state, sent.message_id)
        await cb.answer()
        return

    # 2) Ждём текст к медиа -> назад к отправке контента
    if cur == Broadcast.waiting_text.state:
        await state.update_data(file_id=None, text=None)
        await state.set_state(Broadcast.waiting_content)

        if bc_type == "photo":
            prompt = "🖼 Отправь фото (можно сразу с текстом в подписи)."
        elif bc_type == "video":
            prompt = "🎥 Отправь видео (можно сразу с текстом в подписи)."
        elif bc_type == "video_note":
            prompt = "🎬 Отправь кружочек (video note).\nТекст к нему добавим отдельным сообщением (по желанию)."
        else:
            prompt = "✉️ Отправь текст рассылки одним сообщением."

        try:
            await cb.message.edit_text(prompt, reply_markup=broadcast_cancel_kb())
            await _remember_admin_ui_msg(state, cb.message.message_id)
        except TelegramBadRequest:
            sent = await admin_answer(cb.message, state, prompt, reply_markup=broadcast_cancel_kb())
            await _remember_admin_ui_msg(state, sent.message_id)
        await cb.answer()
        return

    # 3) Подтверждение -> назад к правке текста
    if cur == Broadcast.confirm.state:
        if bc_type == "text":
            await state.update_data(text=None)
            await state.set_state(Broadcast.waiting_content)
            try:
                await cb.message.edit_text(
                    "✉️ Отправь текст рассылки одним сообщением.",
                    reply_markup=broadcast_cancel_kb(),
                )
                await _remember_admin_ui_msg(state, cb.message.message_id)
            except TelegramBadRequest:
                sent = await admin_answer(cb.message, state, 
                    "✉️ Отправь текст рассылки одним сообщением.",
                    reply_markup=broadcast_cancel_kb(),
                )
                await _remember_admin_ui_msg(state, sent.message_id)
            await cb.answer()
            return

        if bc_type in ("photo", "video", "video_note"):
            await state.update_data(text=None)
            await state.set_state(Broadcast.waiting_text)
            msg = "✏️ Отправь текст (обычным сообщением) или нажми «➡️ Без текста»."
            try:
                await cb.message.edit_text(msg, reply_markup=broadcast_need_text_kb())
                await _remember_admin_ui_msg(state, cb.message.message_id)
            except TelegramBadRequest:
                sent = await admin_answer(cb.message, state, msg, reply_markup=broadcast_need_text_kb())
                await _remember_admin_ui_msg(state, sent.message_id)
            await cb.answer()
            return

    # Фолбэк: если потеряли состояние — выходим в меню админки
    await _admin_soft_clear(state)
    try:
        await cb.message.edit_text("📊 УПРАВЛЕНИЕ:", reply_markup=admin_menu())
    except TelegramBadRequest:
        sent = await admin_answer(cb.message, state, "📊 УПРАВЛЕНИЕ:", reply_markup=admin_menu())
        await _remember_admin_ui_msg(state, sent.message_id)
    await cb.answer("Отменено")