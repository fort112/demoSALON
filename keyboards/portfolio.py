from __future__ import annotations
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

def slider(idx: int, total: int, admin: bool = False, pid: int | None = None, active: int = 1) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    # Навигация по слайдеру
    if total > 1:
        if admin:
            kb.button(text="⬅️", callback_data=f"pfadm:prev:{idx}")
            kb.button(text=f"{idx+1}/{total}", callback_data="pfadm:noop")
            kb.button(text="➡️", callback_data=f"pfadm:next:{idx}")
        else:
            kb.button(text="⬅️", callback_data=f"pf:prev:{idx}")
            kb.button(text=f"{idx+1}/{total}", callback_data="pf:noop")
            kb.button(text="➡️", callback_data=f"pf:next:{idx}")

    # Админ-действия
    if admin:
        kb.button(text="➕ Добавить фото", callback_data="pfadm:add")

    if admin and pid is not None:
        kb.button(
            text=("⛔ Скрыть" if int(active) == 1 else "✅ Показать"),
            callback_data=f"pfadm:toggle:{pid}:{idx}",
        )
        kb.button(text="🗑 Удалить", callback_data=f"pfadm:delete:{pid}:{idx}")
        # В админ-слайдере "Назад" убираем — выход через "❌ Закрыть админку"/админ-меню
    else:
        kb.button(text="⬅️ Назад", callback_data="pf:exit")

    # Красивое выравнивание рядов
    if admin:
        # [⬅️ 1/3 ➡️] / [➕] / [toggle delete]
        if total > 1 and pid is not None:
            kb.adjust(3, 1, 2)
        elif total > 1 and pid is None:
            kb.adjust(3, 1)
        elif total <= 1 and pid is not None:
            kb.adjust(1, 2)
        else:
            kb.adjust(1)
    else:
        # [⬅️ 1/3 ➡️] / [назад]
        if total > 1:
            kb.adjust(3, 1)
        else:
            kb.adjust(1)

    return kb.as_markup()
