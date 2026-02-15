from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

def inline_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Записаться онлайн", callback_data="ui:book")],
        [InlineKeyboardButton(text="📋 Информация и услуги", callback_data="ui:info")],
        [InlineKeyboardButton(text="💰 Прайс-лист", callback_data="ui:price")],
        [InlineKeyboardButton(text="📍 Контакты и вопросы", callback_data="ui:contacts")],
        [InlineKeyboardButton(text="👤 Личный кабинет", callback_data="ui:profile")],
        [InlineKeyboardButton(text="🛡️ Гарантия и безопасность", callback_data="ui:safety")],
    ])

def inline_back_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="ui:home")]
    ])
