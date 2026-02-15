from __future__ import annotations
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

def services_list_kb(items: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for s in items:
        status = "✅" if int(s.get("is_active", 1)) == 1 else "⛔"
        kb.button(text=f"{status} {s['name']} — {s['price']}₽", callback_data=f"svc:view:{s['id']}")
    kb.button(text="⬅️ Назад", callback_data="svc:back_admin")
    kb.adjust(1)
    return kb.as_markup()

def service_card_kb(service_id: int, is_active: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="💰 Изменить цену", callback_data=f"svc:edit_price:{service_id}")
    kb.button(text="⏱ Изменить время", callback_data=f"svc:edit_duration:{service_id}")

    kb.button(text="✏️ Переименовать", callback_data=f"svc:edit_name:{service_id}")
    kb.button(text="📝 Изменить описание", callback_data=f"svc:edit_desc:{service_id}")

    kb.button(text=("⛔ Скрыть услугу" if int(is_active) == 1 else "✅ Включить услугу"), callback_data=f"svc:toggle:{service_id}")
    kb.button(text="🗑 Удалить", callback_data=f"svc:del:{service_id}")

    kb.button(text="⬅️ К списку", callback_data="svc:list")
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()
