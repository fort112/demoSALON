from __future__ import annotations
import datetime as dt
import json
from typing import Optional

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardMarkup

from database import Database
from config import Config
from services.rating_service import STATUS_LABEL
from services.booking_service import is_day_closed
from utils.helpers import iso_to_dt

router = Router()


def _row_get(row, key: str, default=None):
    """Безопасное получение значения из sqlite3.Row или dict.

    sqlite3.Row поддерживает доступ через row["col"], но не имеет .get().
    """
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    # sqlite3.Row / mapping-like
    try:
        keys = row.keys()  # type: ignore[attr-defined]
        if key in keys:
            return row[key]
    except Exception:
        pass
    return default


async def _set_or_edit_message(bot, chat_id: int, msg_id: int | None, text: str, reply_markup=None) -> int:
    """Если msg_id задан — пытаемся edit_text, иначе отправляем новое сообщение."""
    if msg_id:
        try:
            await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=text, reply_markup=reply_markup)
            return msg_id
        except Exception:
            pass
    m = await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
    return m.message_id

async def _safe_delete(bot, chat_id: int, msg_id: int | None) -> None:
    if not msg_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def _cleanup_profile_ui(message: Message, state: FSMContext | None) -> None:
    """Удаляет предыдущее служебное сообщение ЛК, чтобы при переключении кнопок чат не захламлялся."""
    if state is None:
        return
    try:
        data = await state.get_data()
    except Exception:
        return

    to_delete = []
    for key in ("ui_profile_msg_id", "move_appts_msg_id"):
        mid = (data or {}).get(key)
        if isinstance(mid, int) and mid > 0:
            to_delete.append(mid)

    if to_delete:
        import asyncio
        await asyncio.gather(
            *[message.bot.delete_message(chat_id=message.chat.id, message_id=mid) for mid in to_delete],
            return_exceptions=True,
        )

    try:
        await state.update_data(ui_profile_msg_id=None, move_appts_msg_id=None)
    except Exception:
        pass



def my_appts_list_kb(rows: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for r in rows:
        appt_id = r['id']
        kb.button(text=f"❌ Отменить #{appt_id}", callback_data=f"me:cancel:{appt_id}")
        kb.button(text=f"🔁 Перенести #{appt_id}", callback_data=f"me:move:{appt_id}:0")
    # В «Мои будущие записи» кнопка «Назад» не нужна — экран является конечным
    kb.adjust(2)
    return kb.as_markup()


async def _render_my_appointments_text(db, user_id: int) -> str:
    rows = await db.get_future_appointments_by_user(user_id)
    if not rows:
        return "📌 У вас нет будущих записей."
    lines = ["📌 Ваши будущие записи:"]
    for r in rows:
        rr = dict(r)
        appt_id = rr.get('id')
        dt_s = rr.get('start_dt')
        svc = rr.get('service_name') or "Услуга"
        price = rr.get('price')
        lines.append(f"• #{appt_id} — {dt_s} — {svc} ({price}₽)")
    lines.append("\nЧтобы перенести, выберите запись и новую дату/время.")
    return "\n".join(lines)


async def render_my_appointments(target_message: Message, db: Database, state: FSMContext | None = None):
    u = await db.fetchone("SELECT id FROM users WHERE telegram_id=?", (target_message.chat.id,))
    if not u:
        return await target_message.answer("Профиль не найден. Сначала сделайте запись.")

    user_id = int(u["id"])
    now_iso = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    rows = await db.fetchall(
        """SELECT a.id,a.start_dt,a.status,s.name as service_name,s.price
           FROM appointments a
           JOIN services s ON s.id=a.service_id
           WHERE a.user_id=? AND a.start_dt>=? AND a.status IN ('pending','confirmed')
           ORDER BY a.start_dt""",
        (user_id, now_iso)
    )

    if not rows:
        return await target_message.answer("Будущих записей нет.")

    lines = ["📅 Ваши будущие записи:\n"]
    for r in rows:
        start_dt = iso_to_dt(r["start_dt"])
        lines.append(
            f"• #{r['id']} — {start_dt:%d.%m %H:%M}\n"
            f"  {r['service_name']} · {r['price']}₽ · {r['status']}"
        )

    sent = await target_message.answer(
        "\n".join(lines),
        reply_markup=my_appts_list_kb([dict(x) for x in rows])
    )
    # Сохраняем msg_id списка записей, чтобы потом можно было его удалить при переносе (чистим чат)
    if state is not None:
        await state.update_data(move_appts_msg_id=sent.message_id, ui_profile_msg_id=sent.message_id)


@router.message(F.text == "📅 МОИ ЗАПИСИ")
async def my_appointments(message: Message, db: Database, state: FSMContext):
    await _cleanup_profile_ui(message, state)
    await render_my_appointments(message, db, state=state)



def _date_page_kb(prefix: str, appt_id: int, page: int, days_total: int = 30, per_page: int = 7) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    today = dt.date.today()
    start = page * per_page
    end = min(start + per_page, days_total)
    for i in range(start, end):
        d = today + dt.timedelta(days=i)
        kb.button(text=d.strftime("%d.%m (%a)").replace("Mon","Пн").replace("Tue","Вт").replace("Wed","Ср").replace("Thu","Чт").replace("Fri","Пт").replace("Sat","Сб").replace("Sun","Вс"),
                  callback_data=f"{prefix}:{appt_id}:{d.isoformat()}:{page}")
    nav = InlineKeyboardBuilder()
    if start > 0:
        nav.button(text="◀️", callback_data=f"{prefix}_page:{appt_id}:{page-1}")
    if end < days_total:
        nav.button(text="▶️", callback_data=f"{prefix}_page:{appt_id}:{page+1}")
    nav_buttons = list(nav.buttons)
    if nav_buttons:
        for b in nav_buttons:
            kb.add(b)
    kb.button(text="⬅️ Назад к записям", callback_data="me:list")
    kb.adjust(4)
    return kb.as_markup()

async def _move_dates_kb(db: Database, appt_id: int, year: int, month: int) -> InlineKeyboardMarkup:
    """Месячный календарь для переноса: показывает все даты месяца,
    но не дает выбрать нерабочие/закрытые/занятые (🏖 — выходной/закрыто, ⛔ — нет мест, ⭐ — сегодня).
    """
    kb = InlineKeyboardBuilder()

    # Заголовок
    month_name = dt.date(year, month, 1).strftime("%B %Y")
    kb.button(text=f"🗓 {month_name}", callback_data="book:noop")
    kb.adjust(1)

    # Шапка дней недели
    for wd in ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]:
        kb.button(text=wd, callback_data="book:noop")
    kb.adjust(7)

    today = dt.date.today()
    first = dt.date(year, month, 1)
    if month == 12:
        last = dt.date(year+1, 1, 1) - dt.timedelta(days=1)
    else:
        last = dt.date(year, month+1, 1) - dt.timedelta(days=1)

    # горизонты переноса — как раньше: 30 дней вперед
    horizon_end = today + dt.timedelta(days=30)

    # длительность услуги текущей записи — чтобы проверять свободные слоты корректно
    dur_row = await db.fetchone(
        """SELECT s.duration_min
             FROM appointments a
             JOIN services s ON s.id=a.service_id
            WHERE a.id=?""",
        (appt_id,)
    )
    duration_min = int(_row_get(dur_row, "duration_min", 0) or 0)

    first_wd = first.weekday()  # 0=Mon
    for _ in range(first_wd):
        kb.button(text=" ", callback_data="book:noop")

    d = first
    while d <= last:
        iso = d.isoformat()

        if d < today or d > horizon_end:
            kb.button(text=" ", callback_data="book:noop")
            d += dt.timedelta(days=1)
            continue

        st, en = await _get_work_window(db, d)
        if st == en or await is_day_closed(db, d):
            kb.button(text=f"{d.day}🏖", callback_data="book:noop")
            d += dt.timedelta(days=1)
            continue

        # есть ли свободные слоты (для переноса учитываем длительность и исключаем текущую запись)
        times = await _available_times(db, d, duration_min, exclude_appt_id=appt_id)
        if times:
            label = f"⭐{d.day}" if d == today else str(d.day)
            kb.button(text=label, callback_data=f"me:move_date:{appt_id}:{iso}:{year:04d}-{month:02d}")
        else:
            kb.button(text=f"{d.day}⛔", callback_data="book:noop")

        d += dt.timedelta(days=1)

    total_cells = first_wd + last.day
    pad = (7 - (total_cells % 7)) % 7
    for _ in range(pad):
        kb.button(text=" ", callback_data="book:noop")

    weeks = (first_wd + last.day + pad)//7
    kb.adjust(1, 7, *([7]*weeks))

    # Навигация
    def _shift_month(y: int, m: int, delta: int) -> tuple[int,int]:
        mm = m - 1 + delta
        yy = y + mm // 12
        mm = (mm % 12) + 1
        return yy, mm

    max_month_day = horizon_end
    max_y, max_m = max_month_day.year, max_month_day.month

    can_prev = (year, month) > (today.year, today.month)
    can_next = (year, month) < (max_y, max_m)

    nav = InlineKeyboardBuilder()
    if can_prev:
        nav.button(text="◀️", callback_data=f"me:movecal:{appt_id}:{year:04d}-{month:02d}:prev")
    else:
        nav.button(text=" ", callback_data="book:noop")
    nav.button(text="Сегодня", callback_data=f"me:movecal:{appt_id}:{year:04d}-{month:02d}:today")
    if can_next:
        nav.button(text="▶️", callback_data=f"me:movecal:{appt_id}:{year:04d}-{month:02d}:next")
    else:
        nav.button(text=" ", callback_data="book:noop")

    for b in nav.buttons:
        kb.add(b)

    kb.button(text="⬅️ Назад к записям", callback_data="me:list")

    kb.adjust(1, 7, *([7]*weeks), 3, 1)
    return kb.as_markup()



async def _get_work_window(db: Database, day: dt.date) -> tuple[dt.time, dt.time]:
    """Рабочее окно на конкретную дату.

    Логика:
    1) schedule_overrides (разовые изменения):
       - is_working=0 => день закрыт => (00:00,00:00)
       - is_working=1 + start_time/end_time заданы => используем их
       - is_working=1, но часы не заданы => падаем назад на базовое расписание schedule
    2) schedule (недельное расписание по day.weekday()):
       - is_working=0 => выходной
       - иначе используем start_time/end_time
    Если ничего не нашли — считаем день нерабочим.
    Возвращает (start,end). Если день нерабочий -> (00:00, 00:00)
    """
    # 1) overrides
    try:
        ov = await db.fetchone(
            "SELECT start_time, end_time, is_working FROM schedule_overrides WHERE date=?",
            (day.isoformat(),),
        )
    except Exception:
        ov = None

    if ov:
        try:
            if int(ov["is_working"]) == 0:
                return dt.time(0, 0), dt.time(0, 0)
        except Exception:
            return dt.time(0, 0), dt.time(0, 0)

        st_s = ov["start_time"]
        en_s = ov["end_time"]
        if st_s and en_s:
            try:
                return dt.time.fromisoformat(st_s), dt.time.fromisoformat(en_s)
            except Exception:
                pass  # если формат странный — попробуем взять базовое расписание

    # 2) базовое расписание
    try:
        base = await db.fetchone(
            "SELECT start_time, end_time, is_working FROM schedule WHERE day_of_week=?",
            (day.weekday(),),
        )
    except Exception:
        base = None

    if not base:
        return dt.time(0, 0), dt.time(0, 0)

    try:
        if int(base["is_working"]) == 0:
            return dt.time(0, 0), dt.time(0, 0)
    except Exception:
        pass

    st_s = base["start_time"]
    en_s = base["end_time"]
    if not (st_s and en_s):
        return dt.time(0, 0), dt.time(0, 0)

    try:
        return dt.time.fromisoformat(st_s), dt.time.fromisoformat(en_s)
    except Exception:
        return dt.time(0, 0), dt.time(0, 0)


async def _busy_intervals(db: Database, day: dt.date) -> list[tuple[dt.datetime, dt.datetime]]:
    start_iso = f"{day:%Y-%m-%d} 00:00"
    end_iso = f"{day:%Y-%m-%d} 23:59"
    rows = await db.fetchall(
        """SELECT a.start_dt, s.duration_min
            FROM appointments a
            JOIN services s ON s.id=a.service_id
            WHERE a.start_dt BETWEEN ? AND ?
              AND a.status IN ('pending','confirmed')""",
        (start_iso, end_iso)
    )
    out=[]
    for r in rows:
        try:
            st = iso_to_dt(r["start_dt"])
            rr = dict(r)
            dur = int(rr.get("duration_min") or 0)
            out.append((st, st + dt.timedelta(minutes=dur)))
        except Exception:
            pass
    return out


def _overlaps(a_start: dt.datetime, a_end: dt.datetime, b_start: dt.datetime, b_end: dt.datetime) -> bool:
    return max(a_start, b_start) < min(a_end, b_end)


async def _available_times(db: Database, day: dt.date, duration_min: int, exclude_appt_id: int | None = None) -> list[str]:
    # Если день закрыт через "Выходные/Отпуск" — слотов нет
    if await is_day_closed(db, day):
        return []
    work_start, work_end = await _get_work_window(db, day)
    start_dt = dt.datetime.combine(day, work_start)
    end_dt = dt.datetime.combine(day, work_end)
    step = dt.timedelta(minutes=15)
    dur = dt.timedelta(minutes=duration_min)

    busy = await _busy_intervals(db, day)
    # если переносим существующую запись — исключим её интервал из занятости
    if exclude_appt_id:
        row = await db.fetchone(
            """SELECT a.start_dt, s.duration_min
                FROM appointments a JOIN services s ON s.id=a.service_id
                WHERE a.id=?""",
            (exclude_appt_id,)
        )
        if row:
            try:
                st = iso_to_dt(row["start_dt"])
                rrow = dict(row)
                en = st + dt.timedelta(minutes=int(rrow.get("duration_min") or 0))
                busy = [(b1,b2) for (b1,b2) in busy if not (b1==st and b2==en)]
            except Exception:
                pass

    times=[]
    cur = start_dt
    while cur + dur <= end_dt:
        cand_start=cur
        cand_end=cur+dur
        if not any(_overlaps(cand_start,cand_end,b1,b2) for (b1,b2) in busy):
            # не показываем прошедшее время для сегодняшней даты
            if day == dt.date.today() and cand_start < dt.datetime.now():
                cur += step
                continue
            times.append(cand_start.strftime("%H:%M"))
        cur += step
    return times


def _times_kb(appt_id: int, date_iso: str, times: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for t in times:
        t_key = t.replace(":", "")
        kb.button(text=t, callback_data=f"me:move_time:{appt_id}:{date_iso}:{t_key}")
    kb.button(text="⬅️ Назад к датам", callback_data=f"me:move:{appt_id}:0")
    # 4 кнопки в ряд для времени, последняя строка — "назад"
    rows = [4] * ((len(times) + 3) // 4)
    rows.append(1)
    kb.adjust(*rows)
    return kb.as_markup()


@router.callback_query(F.data.startswith("me:cancel:"))
async def cancel_my(cb: CallbackQuery, db: Database, config: Config):
    appt_id = int(cb.data.split(":")[-1])
    row = await db.fetchone(
        """SELECT a.id,a.start_dt,a.status,a.user_id,u.telegram_id,s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,)
    )
    if not row or int(row["telegram_id"]) != cb.from_user.id:
        return await cb.answer("Запись не найдена.", show_alert=True)

    start_dt = iso_to_dt(row["start_dt"])
    if (start_dt - dt.datetime.now()) < dt.timedelta(hours=24):
        return await cb.answer("Отмена возможна минимум за 24 часа.", show_alert=True)

    if row["status"] not in ("pending", "confirmed"):
        return await cb.answer("Эту запись нельзя отменить.", show_alert=True)

    await db.execute(
        "UPDATE appointments SET status='cancelled', cancelled_by='client', cancel_reason='client_cancel' WHERE id=?",
        (appt_id,)
    )

    # убираем отложенные напоминания, чтобы клиент не получил их после отмены
    try:
        await db.execute(
            "UPDATE notifications SET status='cancelled' WHERE appointment_id=? AND target='client' AND kind IN ('remind_24h','remind_2h') AND status='pending'",
            (appt_id,),
        )
    except Exception:
        pass


    # уведомляем админа сразу
    for admin_id in config.admin_ids:
        try:
            await cb.bot.send_message(
                chat_id=admin_id,
                text=f"❌ Клиент отменил запись #{appt_id}\n{start_dt:%d.%m.%Y %H:%M} · {row['service_name']} · {row['price']}₽"
            )
        except Exception:
            pass

    # уведомление мастеру с деталями, чтобы было понятно какая запись отменена
    await db.execute(
        "INSERT INTO notifications(target,kind,run_at,payload_json) VALUES('master','client_cancel',datetime('now'),?)",
        (json.dumps({
            "text": f"❌ Отмена записи клиентом: #{appt_id}\n{start_dt:%d.%m.%Y %H:%M} · {row['service_name']} · {row['price']}₽"
        }, ensure_ascii=False),)
    )

    await cb.answer("Отменено ✅")

    # убираем клавиатуру у старого сообщения (чтобы не тыкали по старым кнопкам)
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    # рисуем актуальный список
    await render_my_appointments(cb.message, db)



@router.callback_query(F.data.startswith("me:move:"))
async def move_start(cb: CallbackQuery, db: Database, config: Config, state: FSMContext):
    parts = cb.data.split(":")
    appt_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 0

    row = await db.fetchone(
        """SELECT a.id,a.start_dt,a.status,a.user_id,u.telegram_id,s.id as service_id,s.duration_min
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,)
    )
    if not row or int(row["telegram_id"]) != cb.from_user.id:
        return await cb.answer("Запись не найдена.", show_alert=True)
    if row["status"] not in ("pending", "confirmed"):
        return await cb.answer("Эту запись нельзя перенести.", show_alert=True)

    start_dt = iso_to_dt(row["start_dt"])
    if (start_dt - dt.datetime.now()) < dt.timedelta(hours=12):
        return await cb.answer("Перенос возможен минимум за 12 часов.", show_alert=True)

    # Для чистоты чата: убираем сообщение со списком "Ваши будущие записи" (оно же cb.message)
    # и показываем выбор даты отдельным сообщением.
    await state.update_data(move_appts_msg_id=cb.message.message_id)

    today = dt.date.today()

    sent = await cb.message.answer(
        f"🔁 Перенос записи #{appt_id}\nВыберите новую дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
        reply_markup=await _move_dates_kb(db, appt_id, today.year, today.month),
    )
    await state.update_data(move_dates_msg_id=sent.message_id)

    # Список записей больше не нужен – удаляем
    try:
        await cb.message.delete()
    except Exception:
        pass
    await cb.answer()


@router.callback_query(F.data.startswith("me:movecal:"))
async def move_calendar_nav(cb: CallbackQuery, db: Database, state: FSMContext):
    """Навигация по месяцу в календаре переноса."""
    parts = cb.data.split(":")
    # me:movecal:APPT_ID:YYYY-MM:prev|next|today
    appt_id = int(parts[2])
    ym = parts[3]
    action = parts[4] if len(parts) > 4 else "today"

    try:
        base_year, base_month = map(int, ym.split("-"))
    except Exception:
        base_year, base_month = dt.date.today().year, dt.date.today().month

    def _shift_month(y: int, m: int, delta: int) -> tuple[int,int]:
        mm = m - 1 + delta
        yy = y + mm // 12
        mm = (mm % 12) + 1
        return yy, mm

    if action == "today":
        year, month = dt.date.today().year, dt.date.today().month
    elif action == "prev":
        year, month = _shift_month(base_year, base_month, -1)
    elif action == "next":
        year, month = _shift_month(base_year, base_month, 1)
    else:
        year, month = base_year, base_month

    # Ограничим горизонтом 30 дней вперед (как в старом варианте)
    today = dt.date.today()
    horizon_end = today + dt.timedelta(days=30)
    max_y, max_m = horizon_end.year, horizon_end.month

    if (year, month) < (today.year, today.month):
        year, month = today.year, today.month
    if (year, month) > (max_y, max_m):
        year, month = max_y, max_m

    try:
        await cb.message.edit_reply_markup(reply_markup=await _move_dates_kb(db, appt_id, year, month))
    except Exception:
        sent = await cb.message.answer(
            f"🔁 Перенос записи #{appt_id}\nВыберите новую дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
            reply_markup=await _move_dates_kb(db, appt_id, year, month),
        )
        await state.update_data(move_dates_msg_id=sent.message_id)

    await cb.answer()


@router.callback_query(F.data.startswith("me:move_page:"))
async def move_page(cb: CallbackQuery, db: Database, state: FSMContext):
    """Backward compatibility: старая пагинация."""
    try:
        _, _, appt_id_s, page_s = cb.data.split(":")
        appt_id = int(appt_id_s)
    except Exception:
        return await cb.answer()
    # покажем текущий месяц
    today = dt.date.today()
    await cb.message.edit_reply_markup(reply_markup=await _move_dates_kb(db, appt_id, today.year, today.month))
    await cb.answer()





async def _edit_or_replace(cb: CallbackQuery, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> int:
    """Пытаемся отредактировать текущее сообщение.
    Если Telegram не даёт редактировать (например, слишком старое сообщение) — удаляем старое и шлём новое,
    чтобы в чате оставалось одно актуальное сообщение.
    Возвращает message_id актуального сообщения.
    """
    try:
        await cb.message.edit_text(text, reply_markup=reply_markup)
        return cb.message.message_id
    except Exception:
        try:
            await cb.message.delete()
        except Exception:
            pass
        msg = await cb.message.answer(text, reply_markup=reply_markup)
        return msg.message_id


@router.callback_query(F.data.startswith("me:move_date:"))
async def move_pick_date(cb: CallbackQuery, db: Database, state: FSMContext):
    _, _, appt_id_s, date_iso, page_s = cb.data.split(":")
    appt_id = int(appt_id_s)

    row = await db.fetchone(
        """SELECT a.id,a.status,a.user_id,u.telegram_id,s.duration_min
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,)
    )
    if not row or int(row["telegram_id"]) != cb.from_user.id:
        return await cb.answer("Запись не найдена.", show_alert=True)
    if row["status"] not in ("pending", "confirmed"):
        return await cb.answer("Эту запись нельзя перенести.", show_alert=True)

    day = dt.date.fromisoformat(date_iso)
    rrow = dict(row)
    duration = int(rrow.get("duration_min") or 0)
    if await is_day_closed(db, day):
        return await cb.answer("День закрыт 🏖", show_alert=True)
    times = await _available_times(db, day, duration, exclude_appt_id=appt_id)
    if not times:
        return await cb.answer("Нет свободного времени в этот день.", show_alert=True)

    text = f"🕒 Выберите время на {day:%d.%m.%Y}:"
    await _edit_or_replace(cb, text, reply_markup=_times_kb(appt_id, date_iso, times))
    await cb.answer()


@router.callback_query(F.data.startswith("me:move_time:"))
async def move_pick_time(cb: CallbackQuery, db: Database, config: Config, state: FSMContext):
    parts = cb.data.split(":")
    appt_id = int(parts[2])
    date_iso = parts[3]
    hhmm_key = parts[4]
    # callback_data хранит время без двоеточия (HHMM)
    if len(hhmm_key) == 4 and hhmm_key.isdigit():
        hhmm = f"{hhmm_key[:2]}:{hhmm_key[2:]}"
    else:
        hhmm = hhmm_key

    await cb.answer()

    # Получаем длительность услуги, чтобы корректно фильтровать занятые слоты
    appt_row = await db.fetchone(
        """
        SELECT a.id,
               a.user_id,
               a.service_id,
               a.start_dt,
               s.duration_min,
               s.name AS service_name,
               s.price AS service_price,
               u.full_name AS client_name,
               u.phone AS client_phone
        FROM appointments a
        JOIN services s ON s.id = a.service_id
        LEFT JOIN users u ON u.id = a.user_id
        WHERE a.id = ?
        """,
        (appt_id,),
    )
    if not appt_row:
        await cb.message.answer("Запись не найдена.")
        return

    appt = dict(appt_row)
    duration_min = int(appt.get("duration_min") or 60)

    day = dt.date.fromisoformat(date_iso)
    # Если день уже закрыт админом через "Выходные/Отпуск" — перенос невозможен
    if await is_day_closed(db, day):
        # покажем выбор даты заново
        try:
            await cb.message.edit_text(
                f"🔁 Перенос записи #{appt_id}\nВыберите новую дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
                reply_markup=await _move_dates_kb(db, appt_id, dt.date.today().year, dt.date.today().month),
            )
        except Exception:
            await cb.message.answer(
                f"🔁 Перенос записи #{appt_id}\nВыберите новую дату:\n⭐ — сегодня\n🏖 — выходной/закрыто\n⛔ — нет мест",
                reply_markup=await _move_dates_kb(db, appt_id, dt.date.today().year, dt.date.today().month),
            )
        return
    available = await _available_times(db, day, duration_min, exclude_appt_id=appt_id)

    # Если слот уже заняли — просто обновим клавиатуру (не создаём запрос)
    if hhmm not in available:
        try:
            await cb.message.edit_text(
                f"🔁 Перенос записи #{appt_id}\n"
                f"Дата: {day.strftime('%d.%m.%Y')}\n"
                f"Выберите новое время:",
                reply_markup=_times_kb(appt_id, date_iso, available),
            )
        except Exception:
            text = (
                f"🔁 Перенос записи #{appt_id}\n"
                f"Дата: {day.strftime('%d.%m.%Y')}\n"
                f"Выберите новое время:"
            )
            await _edit_or_replace(
                cb,
                text,
                reply_markup=_times_kb(appt_id, date_iso, available),
            )
        return

    new_start_dt = f"{date_iso}T{hhmm}:00"

    # Создаём запрос на перенос
    # В БД таблица move_requests хранит appt_id (а не appointment_id)
    # и user_id (внутренний id пользователя из таблицы users).
    user_id = int(appt.get("user_id"))
    await db.execute(
        """
        INSERT INTO move_requests (appt_id, user_id, new_start_dt, status, created_at)
        VALUES (?, ?, ?, 'pending', CURRENT_TIMESTAMP)
        """,
        (appt_id, user_id, new_start_dt),
    )
    rid_row = await db.fetchone("SELECT last_insert_rowid() AS id")
    move_req_id = int(dict(rid_row)["id"])

    # Уведомляем админа(ов) + даём кнопки подтверждения/отклонения
    # Сообщение админу — максимум контекста по записи и клиенту
    try:
        old_dt = dt.datetime.strptime(str(appt.get("start_dt")), "%Y-%m-%d %H:%M")
        old_dt_label = old_dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        old_dt_label = str(appt.get("start_dt") or "")

    client_name = (appt.get("client_name") or "Клиент").strip()
    client_phone = (appt.get("client_phone") or "").strip()
    service_name = (appt.get("service_name") or "Услуга").strip()
    service_price = appt.get("service_price")
    svc_label = f"{service_name}" + (f" ({service_price}₽)" if service_price is not None else "")

    admin_text = (
        f"🔁 Запрос на перенос записи #{appt_id}\n\n"
        f"Клиент: {client_name}\n"
        f"Телефон: {client_phone or '—'}\n"
        f"Услуга: {svc_label}\n\n"
        f"Было: {old_dt_label}\n"
        f"Хочет: {day.strftime('%d.%m.%Y')} {hhmm}\n\n"
        "Подтвердить перенос?"
    )
    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подтвердить перенос", callback_data=f"adm:move_ok:{move_req_id}")],
            [InlineKeyboardButton(text="❌ Отклонить перенос", callback_data=f"adm:move_no:{move_req_id}")],
        ]
    )
    for admin_id in (config.admin_ids or set()):
        try:
            await cb.bot.send_message(chat_id=admin_id, text=admin_text, reply_markup=admin_kb)
        except Exception:
            pass

    # Для чистоты чата клиента: удаляем предыдущие окна (список записей, выбор дат/времени)
    data = await state.get_data()
    to_delete: set[int] = set()
    for key in ("move_appts_msg_id", "move_dates_msg_id", "move_times_msg_id"):
        mid = data.get(key)
        if isinstance(mid, int):
            to_delete.add(mid)

    # И текущее сообщение с выбором времени (на всякий случай)
    if cb.message:
        to_delete.add(cb.message.message_id)

    for mid in to_delete:
        try:
            await cb.bot.delete_message(chat_id=cb.message.chat.id, message_id=mid)
        except Exception:
            pass

    # Оставляем у клиента только сообщение "Запрос отправлен мастеру"
    pending_text = (
        f"⏳ Запрос на перенос записи #{appt_id} отправлен мастеру.\n"
        f"Новая дата/время: {day.strftime('%d.%m.%Y')} {hhmm}\n"
        "Ожидайте подтверждения."
    )
    pending_msg = await cb.message.answer(pending_text)

    # Сохраняем message_id, чтобы удалить это сообщение после подтверждения админом
    await db.set_move_request_client_msg_id(move_req_id, pending_msg.message_id)
    await state.update_data(move_pending_msg_id=pending_msg.message_id)


@router.message(F.text == "🏆 МОЙ РЕЙТИНГ")
async def my_rating(message: Message, db: Database, state: FSMContext | None = None):
    await _cleanup_profile_ui(message, state)
    u = await db.fetchone("SELECT rating,status FROM users WHERE telegram_id=?", (message.from_user.id,))
    if not u:
        return await message.answer("Профиль не найден. Сначала сделайте запись.")
    points = int(u["rating"])
    label = STATUS_LABEL.get(u["status"], u["status"])
    sent = await message.answer(f"🏆 Ваш рейтинг: {points} баллов\nСтатус: {label}")
    if state is not None:
        try:
            await state.update_data(ui_profile_msg_id=sent.message_id)
        except Exception:
            pass


@router.message(F.text == "🎁 МОИ БОНУСЫ")
async def my_bonuses(message: Message, state: FSMContext | None = None):
    await _cleanup_profile_ui(message, state)
    sent = await message.answer("🎁 Бонусы: в этой версии — заглушка.\nДальше добавим промокоды/подарки по ТЗ.")
    if state is not None:
        try:
            await state.update_data(ui_profile_msg_id=sent.message_id)
        except Exception:
            pass


@router.message(F.text == "👥 ПРИГЛАСИТЬ ДРУЗЕЙ")
async def invite_friends(message: Message, db: Database, state: FSMContext | None = None):
    await _cleanup_profile_ui(message, state)
    u = await db.fetchone("SELECT ref_code FROM users WHERE telegram_id=?", (message.from_user.id,))
    if not u:
        return await message.answer("Профиль не найден. Сначала сделайте запись.")
    bot_username = (await message.bot.get_me()).username
    link = f"https://t.me/{bot_username}?start={u['ref_code']}"
    sent = await message.answer(f"👥 Ваша ссылка: {link}\nЕсли друг посетит — вам начислим +150 баллов.")
    if state is not None:
        try:
            await state.update_data(ui_profile_msg_id=sent.message_id)
        except Exception:
            pass

async def _notify_admins(bot, config, text: str) -> None:
    try:
        admin_ids = getattr(config, "admin_ids", None)
        if not admin_ids:
            one = getattr(config, "admin_id", None)
            admin_ids = [one] if one else []
        admin_ids = [int(x) for x in admin_ids if x]
        for aid in admin_ids:
            try:
                await bot.send_message(aid, text)
            except Exception:
                pass
    except Exception:
        pass