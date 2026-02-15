from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder


def admin_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    # Главный рабочий раздел
    kb.button(text="📋 Записи", callback_data="admin:records")
    kb.button(text="📣 Рассылка", callback_data="admin:broadcast")

    # Доп. разделы (если у тебя реализованы соответствующие хендлеры — оставляем)
    kb.button(text="💰 Услуги", callback_data="svc:list")
    kb.button(text="📸 Портфолио", callback_data="pfadm:start")

    kb.button(text="➕ Добавить услугу", callback_data="admin:add_service")

    kb.adjust(1, 1, 2, 1)
    return kb.as_markup()


def admin_reply_menu() -> ReplyKeyboardMarkup:
    """Админ-меню под полем ввода (не засоряет чат)."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📋 Записи"), KeyboardButton(text="⏱ График работы")],
            [KeyboardButton(text="🏖 Выходные/Отпуск")],
            [KeyboardButton(text="💰 Услуги"), KeyboardButton(text="📸 Портфолио")],
            [KeyboardButton(text="📍 Адрес/Карта")],
            [KeyboardButton(text="📣 Рассылка"), KeyboardButton(text="🧹 Очистить базу (тест)")],
            [KeyboardButton(text="❌ Закрыть админку")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Админ-панель",
    )


def admin_wipe_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, очистить", callback_data="admin:wipe:yes")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:wipe:no")],
    ])

def admin_timeoff_menu_kb() -> ReplyKeyboardMarkup:
    """Меню управления выходными и отпуском."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📅 Закрыть день"), KeyboardButton(text="📆 Закрыть период")],
            [KeyboardButton(text="📋 Список выходных")],
            [KeyboardButton(text="⬅️ Назад в админку")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
        input_field_placeholder="Выходные / Отпуск",
    )
