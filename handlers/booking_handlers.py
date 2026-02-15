from __future__ import annotations

import datetime as dt
from typing import Iterable, Optional

from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from aiogram.fsm.context import FSMContext

from config import Config
from database import Database
from states.booking_states import Booking
from keyboards.client import main_menu
from keyboards.inline import (
    booking_services_kb,
    booking_dates_kb,
    booking_calendar_kb,
    booking_times_kb,
    confirm_kb,
    admin_appt_actions_kb,
)
from services.booking_service import (
    ensure_seed_data,
    list_active_services,
    get_service,
    list_free_times,
    is_day_closed,
    get_working_window,
    create_appointment,
    update_user_profile,
)

from utils.telegram_safe import safe_answer, safe_cb_answer
from utils.validators import is_valid_phone, normalize_phone
from utils.helpers import to_date_label

router = Router()


async def _collect_available_dates(db: Database, service: dict, *, horizon_days: int = 60, max_buttons: int = 21) -> list[tuple[str, str]]:
    """Собирает список дат (ISO + label), где есть свободные слоты.
    По умолчанию смотрим далеко вперёд, чтобы в начале месяца можно было записаться на конец месяца.
    """
    today = dt.date.today()
    out: list[tuple[str, str]] = []
    for i in range(horizon_days):
        d = today + dt.timedelta(days=i)
        free = await list_free_times(db, d, int(service["duration_min"]))
        if free:
            out.append((d.isoformat(), to_date_label(d)))
            if len(out) >= max_buttons:
                break
    return out


async def _collect_month_availability(
    db: Database,
    service: dict,
    *,
    year: int,
    month: int,
) -> tuple[set[str], set[str], set[str]]:
    """Возвращает (enabled_dates, off_dates, full_dates) в рамках указанного месяца.

    enabled_dates — даты (YYYY-MM-DD), где есть свободные слоты.
    off_dates — нерабочие/закрытые даты (выходные/отпуск/график)
    full_dates — рабочие даты без свободных слотов.
    """
    today = dt.date.today()
    enabled: set[str] = set()
    off: set[str] = set()
    full: set[str] = set()

    first = dt.date(year, month, 1)
    # last day of month
    if month == 12:
        last = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        last = dt.date(year, month + 1, 1) - dt.timedelta(days=1)

    d = first
    while d <= last:
        iso = d.isoformat()

        # прошлое — просто показываем пустыми клетками (без ×), чтобы не путать
        if d < today:
            d += dt.timedelta(days=1)
            continue

        # Не рабочий день (weekly schedule / override)
        window = await get_working_window(db, d)
        if window is None:
            off.add(iso)
            d += dt.timedelta(days=1)
            continue

        # Доп. закрытие через "Выходные/Отпуск" (override is_working=0)
        if await is_day_closed(db, d):
            off.add(iso)
            d += dt.timedelta(days=1)
            continue

        free = await list_free_times(db, d, int(service["duration_min"]))
        if free:
            enabled.add(iso)
        else:
            off.add(iso)

        d += dt.timedelta(days=1)

    return enabled, off, full


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """delta in months"""
    m = month - 1 + delta
    y = year + m // 12
    m2 = (m % 12) + 1
    return y, m2

# ----------- UI helpers -----------


def name_choice_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Как в Telegram")],
            [KeyboardButton(text="✍️ Ввести другое")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def phone_request_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Отправить номер телефона", request_contact=True)],
            ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _admin_card(appt_id: int, client_name: str, phone: str, service: dict, start_dt: dt.datetime) -> str:
    return (
        "📅 Новая заявка (ожидает подтверждения)\n\n"
        f"Запись #{appt_id}\n"
        f"Дата/время: {start_dt:%d.%m.%Y %H:%M}\n"
        f"Услуга: {service['name']} ({service['price']}₽, {service['duration_min']}м)\n"
        f"Клиент: {client_name}\n"
        f"Телефон: {phone}"
    )


async def _safe_delete(bot, chat_id: int, message_id: Optional[int]) -> None:
    if not isinstance(message_id, int):
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


async def _delete_many(bot, chat_id: int, message_ids: Iterable[Optional[int]]) -> None:
    mids: list[int] = []
    for mid in message_ids:
        if isinstance(mid, int) and mid > 0:
            mids.append(mid)
    if not mids:
        return
    import asyncio

    BATCH = 10
    for i in range(0, len(mids), BATCH):
        batch = mids[i : i + BATCH]
        await asyncio.gather(
            *[bot.delete_message(chat_id=chat_id, message_id=mid) for mid in batch],
            return_exceptions=True,
        )


async def _upsert_times_message(
    *,
    bot,
    chat_id: int,
    state: FSMContext,
    free_times: list[str],
    send_via: Message | CallbackQuery,
) -> None:
    """Показывает клавиатуру времени без спама: стараемся редактировать existing msg, иначе отправляем новое.
    Максимально предпочитаем редактирование, а удаление используем только как fallback.
    """
    data = await state.get_data()
    tid = data.get("booking_times_msg_id")

    if isinstance(tid, int):
        # 1) Самый надежный вариант — обновить только клавиатуру
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=tid,
                reply_markup=booking_times_kb(free_times),
            )
            return
        except Exception:
            pass

        # 2) Иногда помогает редактирование текста + клавиатуры
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=tid,
                text="3) Выберите время:",
                reply_markup=booking_times_kb(free_times),
            )
            return
        except Exception:
            pass

        # 3) Совсем не редактируется — удаляем и шлем новое
        await _safe_delete(bot, chat_id, tid)

    # отправляем новое
    if isinstance(send_via, CallbackQuery):
        msg = await send_via.message.answer("3) Выберите время:", reply_markup=booking_times_kb(free_times))
    else:
        msg = await send_via.answer("3) Выберите время:", reply_markup=booking_times_kb(free_times))
    await state.update_data(booking_times_msg_id=msg.message_id)


# ----------- Handlers -----------


@router.callback_query(F.data == "book:noop")
async def noop(cb: CallbackQuery):
    await cb.answer()


@router.message(F.text == "✏️ ЗАПИСАТЬСЯ ОНЛАЙН")
async def start_booking(message: Message, state: FSMContext, db: Database):
    await ensure_seed_data(db)
    services = await list_active_services(db)
    if not services:
        await message.answer("Сейчас нет активных услуг. Напишите мастеру.")
        return

    await state.clear()
    await state.set_state(Booking.choose_service)

    # Два сообщения: заголовок и список (для красивого удаления потом)
    msg1 = await message.answer("1) Выберите услугу:")
    msg2 = await message.answer("Доступные услуги:", reply_markup=booking_services_kb(services))
    await state.update_data(
        booking_service_title_msg_id=msg1.message_id,
        booking_service_list_msg_id=msg2.message_id,
    )


@router.callback_query(F.data == "book:cancel")
async def book_cancel(cb: CallbackQuery, state: FSMContext):
    # ВАЖНО: отвечаем на callback сразу.
    # Иначе при долгих операциях (удаления сообщений/локи/БД) Telegram может вернуть:
    # "query is too old and response timeout expired or query ID is invalid".
    try:
        await cb.answer()
    except TelegramBadRequest:
        # Кнопка могла "протухнуть" или быть нажата повторно — не валим обработчик.
        pass

    data = await state.get_data()
    bot = cb.bot
    chat_id = cb.message.chat.id

    # Чистим все служебные сообщения, которые могли остаться
    await _delete_many(
        bot,
        chat_id,
        [
            data.get("booking_service_title_msg_id"),
            data.get("booking_service_list_msg_id"),
            data.get("booking_dates_msg_id"),
            data.get("booking_times_msg_id"),
            data.get("booking_name_prompt_id"),
            data.get("booking_phone_prompt_id"),
            data.get("booking_confirm_msg_id"),
        ],
    )

    await state.clear()
    await cb.message.answer("Ок, отменили запись. Главное меню 👇", reply_markup=main_menu())



@router.callback_query(F.data.startswith("book:service:"))

async def pick_service(cb: CallbackQuery, state: FSMContext, db: Database):
    service_id = int(cb.data.split(":")[-1])
    service = await get_service(db, service_id)
    if not service:
        await cb.answer("Услуга недоступна", show_alert=True)
        return

    await state.update_data(service_id=service_id)
    await state.set_state(Booking.choose_date)

    today = dt.date.today()
    cal_year, cal_month = today.year, today.month
    enabled, off, full = await _collect_month_availability(db, service, year=cal_year, month=cal_month)

    msg = await cb.message.answer(
        "2) Выберите дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
        reply_markup=booking_calendar_kb(
            year=cal_year,
            month=cal_month,
            enabled_dates=enabled,
            off_dates=off,
            full_dates=full,
            can_prev=False,
            can_next=True,
        ),
    )
    await state.update_data(booking_dates_msg_id=msg.message_id, cal_year=cal_year, cal_month=cal_month)
    await cb.answer()



@router.callback_query(F.data.startswith("book:cal:"))
async def booking_calendar_nav(cb: CallbackQuery, state: FSMContext, db: Database):
    """Навигация по месяцу в календаре записи."""
    parts = cb.data.split(":")
    # book:cal:YYYY-MM:prev|next|today
    ym = parts[2]
    action = parts[3] if len(parts) > 3 else "today"

    try:
        base_year, base_month = map(int, ym.split("-"))
    except Exception:
        base_year, base_month = dt.date.today().year, dt.date.today().month

    if action == "today":
        year, month = dt.date.today().year, dt.date.today().month
    elif action == "prev":
        year, month = _shift_month(base_year, base_month, -1)
    elif action == "next":
        year, month = _shift_month(base_year, base_month, 1)
    else:
        year, month = base_year, base_month

    data = await state.get_data()
    service = await get_service(db, int(data.get("service_id") or 0))
    if not service:
        await cb.answer("Услуга недоступна", show_alert=True)
        return

    today = dt.date.today()
    max_day = today + dt.timedelta(days=180)
    max_year, max_month = max_day.year, max_day.month

    # ограничения навигации
    if (year, month) < (today.year, today.month):
        year, month = today.year, today.month
    if (year, month) > (max_year, max_month):
        year, month = max_year, max_month

    enabled, off, full = await _collect_month_availability(db, service, year=year, month=month)

    can_prev = (year, month) > (today.year, today.month)
    can_next = (year, month) < (max_year, max_month)

    try:
        await cb.message.edit_reply_markup(
            reply_markup=booking_calendar_kb(
                year=year,
                month=month,
                enabled_dates=enabled,
                off_dates=off,
                full_dates=full,
                can_prev=can_prev,
                can_next=can_next,
            )
        )
    except Exception:
        # fallback: отправим новое сообщение, если редактирование невозможно
        msg = await cb.message.answer(
            "2) Выберите дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
            reply_markup=booking_calendar_kb(
                year=year,
                month=month,
                enabled_dates=enabled,
                off_dates=off,
                full_dates=full,
                can_prev=can_prev,
                can_next=can_next,
            ),
        )
        await state.update_data(booking_dates_msg_id=msg.message_id)

    await state.update_data(cal_year=year, cal_month=month)
    await cb.answer()


@router.callback_query(F.data == "book:date_custom")
async def date_custom(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Booking.enter_custom_date)
    await cb.message.answer(
        "Введите дату в формате ДД.ММ.ГГГГ (например: 28.02.2026).\n"
        "Можно записаться хоть на конец месяца 👌",
        reply_markup=ReplyKeyboardRemove(),
    )
    await cb.answer()


@router.message(Booking.enter_custom_date)
async def enter_custom_date(message: Message, state: FSMContext, db: Database):
    raw = (message.text or "").strip()

    day: dt.date | None = None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            day = dt.datetime.strptime(raw, fmt).date()
            break
        except ValueError:
            continue
    if not day:
        await message.answer("Не понял дату. Формат: ДД.ММ.ГГГГ (например 28.02.2026).")
        return

    today = dt.date.today()
    if day < today:
        await message.answer("Эта дата уже в прошлом. Введите дату заново.")
        return
    if day > (today + dt.timedelta(days=365)):
        await message.answer("Слишком далеко. Можно выбрать дату максимум на 12 месяцев вперёд.")
        return

    data = await state.get_data()
    service = await get_service(db, int(data.get("service_id") or 0))
    if not service:
        await state.clear()
        await message.answer("Услуга недоступна. Начните запись заново.")
        return

    free = await list_free_times(db, day, int(service["duration_min"]))
    if not free:
        window = await get_working_window(db, day)
        if window is None or await is_day_closed(db, day):
            await message.answer("Этот день нерабочий/закрыт 🏖. Введите другую дату.")
        else:
            await message.answer("На эту дату нет свободных слотов. Введите другую дату.")
        return

    await state.update_data(iso_date=day.isoformat())
    await state.set_state(Booking.choose_time)

    await _upsert_times_message(
        bot=message.bot,
        chat_id=message.chat.id,
        state=state,
        free_times=free,
        send_via=message,
    )


@router.callback_query(F.data.startswith("book:date:"))
async def pick_date(cb: CallbackQuery, state: FSMContext, db: Database):
    data = await state.get_data()
    service = await get_service(db, int(data.get("service_id") or 0))
    if not service:
        await cb.answer("Услуга недоступна", show_alert=True)
        return

    day = dt.date.fromisoformat(cb.data.split(":")[-1])
    free = await list_free_times(db, day, int(service["duration_min"]))
    if not free:
        window = await get_working_window(db, day)
        if window is None or await is_day_closed(db, day):
            await cb.answer("День нерабочий/закрыт 🏖", show_alert=True)
        else:
            await cb.answer("На эту дату слотов нет", show_alert=True)
        return

    await state.update_data(iso_date=day.isoformat())
    await state.set_state(Booking.choose_time)

    await _upsert_times_message(
        bot=cb.bot,
        chat_id=cb.message.chat.id,
        state=state,
        free_times=free,
        send_via=cb,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("book:time:"))
async def pick_time(cb: CallbackQuery, state: FSMContext):
    # IMPORTANT: answer callback immediately to avoid "query is too old" on slow networks
    await safe_cb_answer(cb)

    # callback_data = book:time:10-15
    t = cb.data.split("book:time:", 1)[1].replace("-", ":")

    parts = t.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        await safe_cb_answer(cb, "Некорректное время. Выберите слот заново.", show_alert=True)
        return

    await state.update_data(time_hhmm=t)

    # Имя берём из Telegram профиля (чтобы объединить шаги имя+телефон)
    name = (cb.from_user.full_name or "").strip() if cb.from_user else ""
    if len(name) < 2:
        name = "Клиент"
    await state.update_data(client_name=name)

    await state.set_state(Booking.enter_phone)

    # Убираем служебные сообщения 1-3 (услуга, дата, время)
    data_cleanup = await state.get_data()
    bot = cb.bot
    chat_id = cb.message.chat.id

    await _delete_many(
        bot,
        chat_id,
        [
            data_cleanup.get("booking_service_title_msg_id"),
            data_cleanup.get("booking_service_list_msg_id"),
            data_cleanup.get("booking_dates_msg_id"),
            data_cleanup.get("booking_times_msg_id"),
        ],
    )
    await state.update_data(
        booking_service_title_msg_id=None,
        booking_service_list_msg_id=None,
        booking_dates_msg_id=None,
        booking_times_msg_id=None,
    )

    msg = await safe_answer(
        cb.message,
        f"4) Поделитесь номером телефона кнопкой ниже.\nИмя возьмём из Telegram: *{name}*",
        reply_markup=phone_request_kb(),
        parse_mode="Markdown",
    )
    if msg:
        await state.update_data(booking_phone_prompt_id=msg.message_id)


@router.message(Booking.enter_name)
async def enter_name(message: Message, state: FSMContext):
    data = await state.get_data()
    txt = (message.text or "").strip()

    # По возможности удаляем сообщение пользователя (имя или нажатие кнопки), чтобы чат был чище
    try:
        await message.bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
    except Exception:
        pass

    # 4) Выбор имени кнопкой
    if txt == "✅ Как в Telegram":
        name = (message.from_user.full_name or "").strip()
        if len(name) < 2:
            name = "Клиент"
        await state.update_data(client_name=name, name_mode=None)
        await message.answer(f"Имя: {name}", reply_markup=ReplyKeyboardRemove())
        await state.set_state(Booking.enter_phone)

        msg5 = await message.answer(
            "5) Отправьте номер телефона кнопкой ниже:",
            reply_markup=phone_request_kb(),
        )
        await state.update_data(booking_phone_prompt_id=msg5.message_id)
        return

    if txt == "✍️ Ввести другое" and not data.get("name_mode"):
        await state.update_data(name_mode="manual_wait")
        await message.answer("Введите ваше имя:", reply_markup=ReplyKeyboardRemove())
        return

    # 4) Ручной ввод имени
    name = txt
    if len(name) < 2:
        await message.answer("Имя слишком короткое. Введите ещё раз:")
        return

    await state.update_data(client_name=name, name_mode=None)
    await state.set_state(Booking.enter_phone)

    msg5 = await message.answer(
        "5) Отправьте номер телефона кнопкой ниже:",
        reply_markup=phone_request_kb(),
    )
    await state.update_data(booking_phone_prompt_id=msg5.message_id)


@router.message(Booking.enter_phone, F.contact)
async def enter_phone_contact(message: Message, state: FSMContext, db: Database):
    # Убираем сообщение с контактом (если возможно), чтобы не захламлять чат
    try:
        await message.bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
    except Exception:
        pass

    phone = normalize_phone(message.contact.phone_number or "")
    if not is_valid_phone(phone):
        await message.answer("Не удалось распознать номер. Нажмите кнопку ещё раз или введите вручную.")
        return

    await state.update_data(phone=phone)
    await state.set_state(Booking.confirm)

    data = await state.get_data()
    service = await get_service(db, int(data.get("service_id") or 0))
    iso_date = data.get("iso_date")
    hhmm = data.get("time_hhmm")
    when_label = "—"
    if iso_date and hhmm:
        try:
            day = dt.date.fromisoformat(iso_date)
            when_label = f"{day:%d.%m.%Y} {hhmm}"
        except Exception:
            when_label = f"{iso_date} {hhmm}"

    svc_label = service["name"] if service else "Услуга"
    msg6 = await message.answer(
        "6) Подтвердите заявку:\n\n"
        f"Услуга: {svc_label}\n"
        f"Дата/время: {when_label}\n"
        "\nНажмите «✅ Подтвердить», чтобы отправить заявку мастеру.",
        reply_markup=confirm_kb(),
    )
    await state.update_data(booking_confirm_msg_id=msg6.message_id)


@router.message(Booking.enter_phone)
async def enter_phone_text(message: Message, state: FSMContext):
    # Удаляем сообщение пользователя (если возможно)
    try:
        await message.bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
    except Exception:
        pass

    msgp = await message.answer(
        "Пожалуйста, отправьте номер *только* через кнопку «📱 Отправить номер телефона».",
        reply_markup=phone_request_kb(),
        parse_mode="Markdown",
    )
    await state.update_data(booking_phone_prompt_id=msgp.message_id)


@router.callback_query(F.data.in_({"book:confirm", "book:reject"}))
async def confirm_or_reject(cb: CallbackQuery, state: FSMContext, db: Database, config: Config):
    action = cb.data.split("book:", 1)[1]  # confirm / reject
    data = await state.get_data()

    # Чистим служебные сообщения (шаги 4-6) при любом результате
    bot = cb.bot
    chat_id = cb.message.chat.id
    await _delete_many(
        bot,
        chat_id,
        [
            data.get("booking_name_prompt_id"),
            data.get("booking_phone_prompt_id"),
            data.get("booking_confirm_msg_id"),
        ],
    )
    await state.update_data(
        booking_name_prompt_id=None,
        booking_phone_prompt_id=None,
        booking_confirm_msg_id=None,
    )

    if action == "reject":
        await state.clear()
        await cb.message.answer("❌ Заявка отменена. Главное меню 👇", reply_markup=main_menu())
        await cb.answer()
        return

    service = await get_service(db, int(data.get("service_id") or 0))
    if not service:
        await cb.answer("Услуга недоступна", show_alert=True)
        return

    day = dt.date.fromisoformat(data["iso_date"])

    # Финальная проверка: день мог быть закрыт админом уже после того,
    # как клиент открыл список дат/времени.
    if await is_day_closed(db, day):
        await cb.answer("Этот день закрыт 🏖", show_alert=True)
        # Возвращаем на выбор даты
        await state.set_state(Booking.choose_date)
        date_labels = await _collect_available_dates(db, service, horizon_days=60, max_buttons=21)
        msg = await cb.message.answer("2) Выберите дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест", reply_markup=booking_dates_kb(date_labels))
        await state.update_data(booking_dates_msg_id=msg.message_id)
        return
    parts = (data.get("time_hhmm") or "").split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        await cb.answer("Время выбрано некорректно. Выберите слот заново.", show_alert=True)
        free = await list_free_times(db, day, int(service["duration_min"]))
        await state.set_state(Booking.choose_time)
        await _upsert_times_message(
            bot=cb.bot,
            chat_id=cb.message.chat.id,
            state=state,
            free_times=free,
            send_via=cb,
        )
        return

    hh, mm = map(int, parts)
    start_dt = dt.datetime.combine(day, dt.time(hh, mm))

    free = await list_free_times(db, day, int(service["duration_min"]))
    if data.get("time_hhmm") not in free:
        await cb.answer("Слот уже занят. Выберите другое время.", show_alert=True)
        await state.set_state(Booking.choose_time)
        await _upsert_times_message(
            bot=cb.bot,
            chat_id=cb.message.chat.id,
            state=state,
            free_times=free,
            send_via=cb,
        )
        return

    await update_user_profile(db, cb.from_user.id, data["client_name"], data["phone"])
    appt_id = await create_appointment(
        db,
        cb.from_user.id,
        int(service["id"]),
        start_dt,
        int(service["duration_min"]),
    )

    admin_text = _admin_card(appt_id, data["client_name"], data["phone"], service, start_dt)
    for admin_id in config.admin_ids:
        try:
            await cb.bot.send_message(admin_id, admin_text, reply_markup=admin_appt_actions_kb(appt_id, "pending"))
        except Exception:
            pass

    await state.clear()
    await cb.message.answer(
        "✅ Заявка создана!\n\n"
        f"Услуга: {service['name']}\n"
        f"Дата/время: {day:%d.%m.%Y} {data['time_hhmm']}\n"
        f"Цена: {service['price']}₽\n\n"
        "Мастер подтвердит в течение часа.",
        reply_markup=main_menu(),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("book:back:"))
async def back_steps(cb: CallbackQuery, state: FSMContext, db: Database):
    step = cb.data.split(":")[-1]
    data = await state.get_data()

    match step:
        case "service":
            services = await list_active_services(db)
            await state.set_state(Booking.choose_service)

            msg1 = await cb.message.answer("1) Выберите услугу:")
            msg2 = await cb.message.answer("Доступные услуги:", reply_markup=booking_services_kb(services))
            await state.update_data(
                booking_service_title_msg_id=msg1.message_id,
                booking_service_list_msg_id=msg2.message_id,
            )

        case "date":
            service = await get_service(db, int(data.get("service_id") or 0))
            if not service:
                await cb.answer("Услуга недоступна", show_alert=True)
                return

            date_labels = await _collect_available_dates(db, service, horizon_days=60, max_buttons=21)

            await state.set_state(Booking.choose_date)
            msg = await cb.message.answer("2) Выберите дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест", reply_markup=booking_dates_kb(date_labels))
            await state.update_data(booking_dates_msg_id=msg.message_id)

        case "phone":
            await state.set_state(Booking.enter_phone)
            msg5 = await cb.message.answer(
                "5) Отправьте номер телефона кнопкой ниже:",
                reply_markup=phone_request_kb(),
            )
            await state.update_data(booking_phone_prompt_id=msg5.message_id)

        case _:
            pass

    await cb.answer()
