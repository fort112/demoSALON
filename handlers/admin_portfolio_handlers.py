from __future__ import annotations
from utils.admin_ui import admin_answer, admin_answer_photo, admin_answer_video, track_admin_ui_msg, admin_soft_clear
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InputMediaPhoto
from aiogram.fsm.context import FSMContext

from database import Database
from config import Config
from keyboards.portfolio import slider
from states.admin_states import PortfolioAdd

router = Router()

def is_admin(uid: int, cfg: Config) -> bool:
    return uid in cfg.admin_ids

async def _all(db: Database):
    rows = await db.fetchall("SELECT id,file_id,caption,category,is_active FROM portfolio ORDER BY id DESC")
    return [dict(r) for r in rows]

def _cap(p: dict) -> str:
    cap = (p.get("caption") or "").strip()
    if p.get("category"):
        pref = f"🏷 {p['category']}"
        return (pref + ("\n\n" + cap if cap else "")).strip()
    return cap

@router.callback_query(F.data == "pfadm:start")
async def pfadm_start(cb: CallbackQuery, db: Database, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    items = await _all(db)
    if not items:
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        kb = InlineKeyboardBuilder()
        kb.button(text="➕ Добавить фото", callback_data="pfadm:add")
        kb.adjust(1)
        await admin_answer(cb.message, state, "Портфолио пусто.", reply_markup=kb.as_markup())
        await cb.answer()
        return
    p = items[0]
    await admin_answer_photo(cb.message, state, 
        p["file_id"],
        caption=_cap(p),
        reply_markup=slider(0, len(items), admin=True, pid=p["id"], active=p["is_active"])
    )
    await cb.answer()

@router.callback_query(F.data == "pfadm:add")
async def pfadm_add(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await admin_soft_clear(state)
    await state.set_state(PortfolioAdd.waiting_photo)
    await admin_answer(cb.message, state, "Отправьте фото для портфолио:")
    await cb.answer()

@router.callback_query(F.data.startswith("pfadm:toggle:"))
async def pfadm_toggle(cb: CallbackQuery, db: Database, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    parts = cb.data.split(":")
    # pfadm:toggle:<pid>:<idx>
    pid = int(parts[2])
    idx = int(parts[3]) if len(parts) > 3 else 0
    row = await db.fetchone("SELECT is_active FROM portfolio WHERE id=?", (pid,))
    if not row:
        return await cb.answer("Не найдено", show_alert=True)
    new = 0 if int(row["is_active"]) == 1 else 1
    await db.execute("UPDATE portfolio SET is_active=? WHERE id=?", (new, pid))
    # обновим текущее сообщение, чтобы кнопки/статус соответствовали
    items = await _all(db)
    if not items:
        await cb.answer("Готово ✅")
        return
    idx = max(0, min(idx, len(items) - 1))
    p = items[idx]
    try:
        await cb.message.edit_media(
            InputMediaPhoto(media=p["file_id"], caption=_cap(p)),
            reply_markup=slider(idx, len(items), admin=True, pid=p["id"], active=p["is_active"]),
        )
    except Exception:
        # если не получилось редактировать (например, сообщение уже удалено) — просто игнорируем
        pass
    await cb.answer("Готово ✅")

@router.callback_query(F.data.startswith("pfadm:delete:"))
async def pfadm_delete(cb: CallbackQuery, db: Database, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    parts = cb.data.split(":")
    # pfadm:delete:<pid>:<idx>
    pid = int(parts[2])
    idx = int(parts[3]) if len(parts) > 3 else 0
    await db.execute("DELETE FROM portfolio WHERE id=?", (pid,))

    items = await _all(db)
    if not items:
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        kb = InlineKeyboardBuilder()
        kb.button(text="➕ Добавить фото", callback_data="pfadm:add")
        kb.adjust(1)
        try:
            await cb.message.delete()
        except Exception:
            pass
        try:
            await cb.message.answer("Портфолио пусто.", reply_markup=kb.as_markup())
        except Exception:
            pass
        await cb.answer("Удалено 🗑")
        return

    idx = max(0, min(idx, len(items) - 1))
    p = items[idx]
    try:
        await cb.message.edit_media(
            InputMediaPhoto(media=p["file_id"], caption=_cap(p)),
            reply_markup=slider(idx, len(items), admin=True, pid=p["id"], active=p["is_active"]),
        )
    except Exception:
        pass
    await cb.answer("Удалено 🗑")


@router.callback_query(F.data.startswith("pfadm:"))
async def pfadm_nav(cb: CallbackQuery, db: Database, config: Config):
    """Навигация по портфолио в админ-режиме (чтобы кнопки Скрыть/Удалить были на каждом фото)."""
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    parts = cb.data.split(":")
    # pfadm:prev:<idx> | pfadm:next:<idx> | pfadm:noop
    action = parts[1] if len(parts) > 1 else "noop"
    if action == "noop":
        return await cb.answer()

    items = await _all(db)
    if not items:
        return await cb.answer("Портфолио пусто")

    idx = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    if action == "next":
        idx = (idx + 1) % len(items)
    elif action == "prev":
        idx = (idx - 1) % len(items)

    p = items[idx]
    try:
        await cb.message.edit_media(
            InputMediaPhoto(media=p["file_id"], caption=_cap(p)),
            reply_markup=slider(idx, len(items), admin=True, pid=p["id"], active=p["is_active"]),
        )
    except Exception:
        pass
    await cb.answer()

@router.message(F.text == "/portfolio_add")
async def pf_add_start(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    await admin_soft_clear(state)
    await state.set_state(PortfolioAdd.waiting_photo)
    await admin_answer(message, state, "Отправьте фото (можно по одному).")

@router.message(PortfolioAdd.waiting_photo)
async def pf_add_photo(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    if not message.photo:
        return await admin_answer(message, state, "Нужно отправить именно ФОТО (не файл).")
    fid = message.photo[-1].file_id
    await state.update_data(file_id=fid)
    await state.set_state(PortfolioAdd.waiting_category)
    await admin_answer(message, state, "Категория (например: Френч / Нюд / Дизайн / Другое):")

@router.message(PortfolioAdd.waiting_category)
async def pf_add_category(message: Message, state: FSMContext, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    cat = (message.text or "").strip()
    if len(cat) < 2:
        return await admin_answer(message, state, "Введите категорию текстом:")
    await state.update_data(category=cat)
    await state.set_state(PortfolioAdd.waiting_caption)
    await admin_answer(message, state, "Подпись (или '-' чтобы без подписи):")

@router.message(PortfolioAdd.waiting_caption)
async def pf_add_caption(message: Message, state: FSMContext, db: Database, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    cap = (message.text or "").strip()
    if cap == "-":
        cap = ""
    data = await state.get_data()
    await db.execute(
        "INSERT INTO portfolio(file_id,caption,category,is_active) VALUES(?,?,?,1)",
        (data["file_id"], cap, data.get("category",""))
    )
    await admin_soft_clear(state)
    await admin_answer(message, state, "✅ Фото добавлено в портфолио. Добавить ещё? Просто отправьте /portfolio_add снова.")