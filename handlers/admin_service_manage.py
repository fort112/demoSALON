from __future__ import annotations
from utils.admin_ui import admin_answer, admin_answer_photo, admin_answer_video, track_admin_ui_msg, admin_soft_clear
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext

from config import Config
from database import Database
from keyboards.admin import admin_menu
from keyboards.service_manage import services_list_kb, service_card_kb
from states.admin_states import ServiceEdit

router = Router()

def is_admin(user_id: int, config: Config) -> bool:
    return user_id in config.admin_ids

async def _fetch_services(db: Database) -> list[dict]:
    rows = await db.fetchall("SELECT id,name,category,price,duration_min,description,is_active FROM services ORDER BY is_active DESC, id ASC")
    return [dict(r) for r in rows]

async def _fetch_service(db: Database, service_id: int) -> dict | None:
    r = await db.fetchone("SELECT id,name,category,price,duration_min,description,is_active FROM services WHERE id=?", (service_id,))
    return dict(r) if r else None

def _card_text(s: dict) -> str:
    status = "✅ Активна" if int(s["is_active"]) == 1 else "⛔ Скрыта"
    return (
        "🧾 УСЛУГА\n\n"
        f"ID: {s['id']}\n"
        f"Статус: {status}\n"
        f"Название: {s['name']}\n"
        f"Категория: {s.get('category') or '-'}\n"
        f"Цена: {s['price']}₽\n"
        f"Длительность: {s['duration_min']} мин\n"
        f"Описание: {s.get('description') or '-'}"
    )

@router.callback_query(F.data == "svc:back_admin")
async def back_admin(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await admin_answer(cb.message, state, "📊 УПРАВЛЕНИЕ:", reply_markup=admin_menu())
    await cb.answer()

@router.callback_query(F.data == "svc:list")
async def svc_list(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    items = await _fetch_services(db)
    if not items:
        await admin_answer(cb.message, state, "Список услуг пуст. Добавьте через «➕ Добавить услугу».")
    else:
        await admin_answer(cb.message, state, "💰 УСЛУГИ (нажмите, чтобы открыть):", reply_markup=services_list_kb(items))
    await cb.answer()

@router.callback_query(F.data.startswith("svc:view:"))
async def svc_view(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    s = await _fetch_service(db, service_id)
    if not s:
        return await cb.answer("Услуга не найдена", show_alert=True)
    await admin_answer(cb.message, state, _card_text(s), reply_markup=service_card_kb(service_id, int(s["is_active"])))
    await cb.answer()

@router.callback_query(F.data.startswith("svc:toggle:"))
async def svc_toggle(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    s = await _fetch_service(db, service_id)
    if not s:
        return await cb.answer("Услуга не найдена", show_alert=True)
    new_active = 0 if int(s["is_active"]) == 1 else 1
    await db.execute("UPDATE services SET is_active=? WHERE id=?", (new_active, service_id))
    s2 = await _fetch_service(db, service_id)
    await admin_answer(cb.message, state, "✅ Обновлено:")
    await admin_answer(cb.message, state, _card_text(s2), reply_markup=service_card_kb(service_id, int(s2["is_active"])))
    await cb.answer()

async def _start_edit(cb: CallbackQuery, state: FSMContext, field: str, service_id: int, prompt: str):
    await admin_soft_clear(state)
    await state.set_state(ServiceEdit.waiting_value)
    await state.update_data(field=field, service_id=service_id)
    await admin_answer(cb.message, state, prompt)
    await cb.answer()

@router.callback_query(F.data.startswith("svc:edit_price:"))
async def svc_edit_price(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    if not await _fetch_service(db, service_id):
        return await cb.answer("Услуга не найдена", show_alert=True)
    await _start_edit(cb, state, "price", service_id, "Введите новую цену (числом), например 2700:")

@router.callback_query(F.data.startswith("svc:edit_duration:"))
async def svc_edit_duration(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    if not await _fetch_service(db, service_id):
        return await cb.answer("Услуга не найдена", show_alert=True)
    await _start_edit(cb, state, "duration_min", service_id, "Введите новую длительность (в минутах), например 120:")

@router.callback_query(F.data.startswith("svc:edit_name:"))
async def svc_edit_name(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    if not await _fetch_service(db, service_id):
        return await cb.answer("Услуга не найдена", show_alert=True)
    await _start_edit(cb, state, "name", service_id, "Введите новое название услуги:")


@router.callback_query(F.data.startswith("svc:edit_desc:"))
async def svc_edit_desc(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    if not await _fetch_service(db, service_id):
        return await cb.answer("Услуга не найдена", show_alert=True)
    await _start_edit(cb, state, "description", service_id,
                      "Введите новое описание услуги (можно несколько строк)."
                      "Чтобы очистить описание — отправьте «-»:")

def _confirm_delete_kb(service_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Да, удалить", callback_data=f"svc:del_yes:{service_id}")
    kb.button(text="❌ Отмена", callback_data=f"svc:view:{service_id}")
    kb.adjust(2)
    return kb.as_markup()

@router.callback_query(F.data.startswith("svc:del:"))
async def svc_delete_confirm(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])
    s = await _fetch_service(db, service_id)
    if not s:
        return await cb.answer("Услуга не найдена", show_alert=True)
    await admin_answer(cb.message, state,
                       f"⚠️ Удалить услугу навсегда?\n\n{s['name']} — {s['price']}₽\nID: {s['id']}",
                       reply_markup=_confirm_delete_kb(service_id))
    await cb.answer()

@router.callback_query(F.data.startswith("svc:del_yes:"))
async def svc_delete_apply(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    service_id = int(cb.data.split(":")[-1])

    # Если по услуге уже есть записи — удалять нельзя (FK). Предлагаем скрыть.
    cnt = await db.fetchone("SELECT COUNT(*) AS c FROM appointments WHERE service_id=?", (service_id,))
    if cnt and int(cnt["c"]) > 0:
        await admin_answer(cb.message, state,
                           "❗ Нельзя удалить услугу, по которой уже есть записи в базе."
                           "Решение: используйте «⛔ Скрыть услугу», чтобы она не показывалась клиентам.")
        await cb.answer()
        s = await _fetch_service(db, service_id)
        if s:
            await admin_answer(cb.message, state, _card_text(s), reply_markup=service_card_kb(service_id, int(s["is_active"])))
        return

    await db.execute("DELETE FROM services WHERE id=?", (service_id,))
    await admin_answer(cb.message, state, "🗑 Услуга удалена.")
    items = await _fetch_services(db)
    if not items:
        await admin_answer(cb.message, state, "Список услуг пуст. Добавьте через «➕ Добавить услугу».")
    else:
        await admin_answer(cb.message, state, "💰 УСЛУГИ (нажмите, чтобы открыть):", reply_markup=services_list_kb(items))
    await cb.answer()

@router.message(ServiceEdit.waiting_value)
async def svc_apply_edit(message: Message, config: Config, db: Database, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    data = await state.get_data()
    field = data.get("field")
    service_id = int(data.get("service_id"))
    s = await _fetch_service(db, service_id)
    if not s:
        await admin_soft_clear(state)
        return await admin_answer(message, state, "Услуга не найдена.")
    raw = (message.text or "").strip()
    if field in ("price", "duration_min"):
        try:
            val = int(raw)
            if val <= 0: raise ValueError
        except ValueError:
            return await admin_answer(message, state, "Введите положительное число:")
    else:
        if field == "description":
            # Можно очистить описание символом "-"
            if raw in ("-", "—"):
                val = None
            else:
                if len(raw) < 2:
                    return await admin_answer(message, state, "Слишком коротко. Введите ещё раз:")
                if len(raw) > 1000:
                    return await admin_answer(message, state, "Слишком длинно (макс 1000 символов). Введите ещё раз:")
                val = raw
        else:
            if len(raw) < 2:
                return await admin_answer(message, state, "Слишком коротко. Введите ещё раз:")
            val = raw
    await db.execute(f"UPDATE services SET {field}=? WHERE id=?", (val, service_id))
    await admin_soft_clear(state)
    s2 = await _fetch_service(db, service_id)
    await admin_answer(message, state, "✅ Сохранено.")
    await admin_answer(message, state, _card_text(s2), reply_markup=service_card_kb(service_id, int(s2["is_active"])))