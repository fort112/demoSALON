from __future__ import annotations

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message
from aiogram.fsm.context import FSMContext

from keyboards.client import main_menu, info_menu, profile_menu, contacts_menu
from utils.ui_messages import cleanup_ui_messages


MAIN_MENU_TEXTS = {
    "✏️ ЗАПИСАТЬСЯ ОНЛАЙН",
    "📋 ИНФОРМАЦИЯ И УСЛУГИ",
    "👤 ЛИЧНЫЙ КАБИНЕТ",
    "📍 КОНТАКТЫ И ВОПРОСЫ",
    "🛡️ ГАРАНТИЯ И БЕЗОПАСНОСТЬ",
    "⬅️ НАЗАД В ГЛАВНОЕ МЕНЮ",
}

# Также считаем "навигационными" кнопки подменю, потому что они должны прерывать текущие сценарии
SUB_MENU_TEXTS = {
    # info menu
    "💰 ПРАЙС-ЛИСТ",
    "📸 ПОРТФОЛИО",
    "⭐ ОТЗЫВЫ",
    # profile menu
    "📅 МОИ ЗАПИСИ",
    "🏆 МОЙ РЕЙТИНГ",
    "🎁 МОИ БОНУСЫ",
    "👥 ПРИГЛАСИТЬ ДРУЗЕЙ",
    # contacts menu
    "🗺️ АДРЕС И КАРТА",
    "✉️ НАПИСАТЬ МАСТЕРУ",
    "❓ ЧАСТЫЕ ВОПРОСЫ",
    "⏰ ГРАФИК РАБОТЫ",
}


class MenuCleanupMiddleware(BaseMiddleware):
    """
    Если пользователь нажимает кнопки меню (reply keyboard) во время сценария (FSM),
    мы:
      1) удаляем служебные сообщения (календарь/выбор времени/списки и т.п.)
      2) сбрасываем состояние (чтобы сценарий записи не продолжал висеть)
    Это решает проблему, когда в чате "остаётся" выбор времени/календарь.
    """

    async def __call__(self, handler, event: TelegramObject, data: dict):
        if isinstance(event, Message):
            text = (event.text or "").strip()
            if text in MAIN_MENU_TEXTS or text in SUB_MENU_TEXTS:
                state: FSMContext | None = data.get("state")
                bot = data.get("bot")
                if state and bot:
                    # подчистим UI-экраны и сбросим FSM
                    await cleanup_ui_messages(bot, chat_id=event.chat.id, state=state)
                    await state.clear()
        return await handler(event, data)
