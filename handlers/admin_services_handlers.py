from __future__ import annotations
from utils.admin_ui import admin_answer, admin_answer_photo, admin_answer_video, track_admin_ui_msg, admin_soft_clear
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext

from config import Config
from database import Database
from states.admin_states import AddService

router = Router()

def is_admin(user_id: int, config: Config) -> bool:
    return user_id in config.admin_ids

@router.callback_query(F.data == "admin:add_service")
async def add_service_cb(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await admin_soft_clear(state)
    await state.set_state(AddService.name)
    await admin_answer(cb.message, state, "Введите название услуги:")
    await cb.answer()

@router.message(F.text == "/add_service")
async def add_service_cmd(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    await admin_soft_clear(state)
    await state.set_state(AddService.name)
    await admin_answer(message, state, "Введите название услуги:")

@router.message(AddService.name)
async def add_service_name(message: Message, state: FSMContext):
    await state.update_data(name=(message.text or "").strip())
    await state.set_state(AddService.category)
    await admin_answer(message, state, "Категория (можно '-', чтобы пропустить):")

@router.message(AddService.category)
async def add_service_category(message: Message, state: FSMContext):
    cat = (message.text or "").strip()
    if cat == "-":
        cat = ""
    await state.update_data(category=cat)
    await state.set_state(AddService.price)
    await admin_answer(message, state, "Цена (числом):")

@router.message(AddService.price)
async def add_service_price(message: Message, state: FSMContext):
    try:
        price = int((message.text or "").strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        return await admin_answer(message, state, "Введите цену числом, например 2500:")
    await state.update_data(price=price)
    await state.set_state(AddService.duration)
    await admin_answer(message, state, "Длительность в минутах (например 120):")

@router.message(AddService.duration)
async def add_service_duration(message: Message, state: FSMContext):
    try:
        duration = int((message.text or "").strip())
        if duration <= 0:
            raise ValueError
    except ValueError:
        return await admin_answer(message, state, "Введите длительность числом, например 120:")
    await state.update_data(duration_min=duration)
    await state.set_state(AddService.description)
    await admin_answer(message, state, "Описание (можно '-', чтобы пропустить):")

@router.message(AddService.description)
async def add_service_desc(message: Message, state: FSMContext, db: Database):
    desc = (message.text or "").strip()
    if desc == "-":
        desc = ""
    data = await state.get_data()
    await db.execute(
        "INSERT INTO services(name,category,price,duration_min,description,is_active) VALUES(?,?,?,?,?,1)",
        (data["name"], data.get("category",""), data["price"], data["duration_min"], desc)
    )
    await admin_soft_clear(state)
    await admin_answer(message, state, "✅ Услуга добавлена.")