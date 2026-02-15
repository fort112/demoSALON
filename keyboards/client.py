from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✏️ ЗАПИСАТЬСЯ ОНЛАЙН")],
            [KeyboardButton(text="📋 ИНФОРМАЦИЯ И УСЛУГИ")],
            [KeyboardButton(text="👤 ЛИЧНЫЙ КАБИНЕТ")],
            [KeyboardButton(text="📍 КОНТАКТЫ И ВОПРОСЫ")],
            [KeyboardButton(text="🛡️ ГАРАНТИЯ И БЕЗОПАСНОСТЬ")],
        ],
        resize_keyboard=True
    )

def info_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💰 ПРАЙС-ЛИСТ")],
            [KeyboardButton(text="📸 ПОРТФОЛИО")],
            [KeyboardButton(text="⭐ ОТЗЫВЫ")],
            [KeyboardButton(text="⬅️ НАЗАД В ГЛАВНОЕ МЕНЮ")],
        ],
        resize_keyboard=True
    )

def profile_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📅 МОИ ЗАПИСИ")],
            [KeyboardButton(text="🏆 МОЙ РЕЙТИНГ")],
            [KeyboardButton(text="🎁 МОИ БОНУСЫ")],
            [KeyboardButton(text="👥 ПРИГЛАСИТЬ ДРУЗЕЙ")],
            [KeyboardButton(text="⬅️ НАЗАД В ГЛАВНОЕ МЕНЮ")],
        ],
        resize_keyboard=True
    )

def contacts_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🗺️ АДРЕС И КАРТА")],
            [KeyboardButton(text="✉️ НАПИСАТЬ МАСТЕРУ")],
            [KeyboardButton(text="❓ ЧАСТЫЕ ВОПРОСЫ")],
            [KeyboardButton(text="⏰ ГРАФИК РАБОТЫ")],
            [KeyboardButton(text="⬅️ НАЗАД В ГЛАВНОЕ МЕНЮ")],
        ],
        resize_keyboard=True
    )
